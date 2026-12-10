"""TEMPORARY /migration cog: rename-only restructuring of the Metis server.

Every existing channel/category is RENAMED (so all messages are kept), given a new topic where
planned, and moved into the new category layout. Nothing is created and nothing is archived.
Only the two leftover channels (forum 📜-my-work, announcement 🏆-events) and the two leftover
categories (🚀 Support & Coding, 🏆 Events & Engagement) are deleted - and only if they are empty
(fresh API check right before deleting). A non-empty leftover channel is kept and moved to the end
of COMMUNITY.

Safety:
  * Loaded only when MIGRATION_ENABLED=true; usable only by MIGRATION_OWNER_IDS.
  * `/migration toggle` arms it; `/migration apply confirm:METIS` / `rollback confirm:ROLLBACK`.
  * A snapshot (names, topics, parents, positions, overwrites, server name, deleted items) is
    written before anything changes; `/migration rollback` restores it.
  * Each channel is edited at most once per run (name + topic in ONE call) because of Discord's
    2-renames-per-10-minutes limit; positions/parents go out as one bulk update.
  * Only guild 1355251705649958922 is touched; the server-hub guild is never.

Remove after use: set MIGRATION_ENABLED=false in bots/moderation/.env and restart the moderation bot.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import io
import json
import logging
import os
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import discord
from discord import app_commands
from discord.ext import commands


logger = logging.getLogger("metis_bot.migration")
REASON = "Metis migration"
DATA_DIR = Path(__file__).resolve().parents[1] / "data"
STATE_FILE = DATA_DIR / "migration_state.json"
LATEST_SNAPSHOT = DATA_DIR / "migration_snapshot_latest.json"
LAST_RUN_FILE = DATA_DIR / "migration_last_run.txt"

GUILD_ID = 1355251705649958922
UNTOUCHED_IDS = {1569528390547935239}  # server-hub

C_START, C_METIS, C_COMM, C_TICKETS, C_STAFF = (
    1355251706316722286, 1355254810303266991, 1355257843493634068, 1361466816513183985, 1355255635826049134)
OLD_SUPPORT_CATEGORY_ID = 1355256745450274938   # "🚀 Support & Coding"
OLD_EVENTS_CATEGORY_ID = 1355258297300549753    # "🏆 Events & Engagement"
MYWORK_FORUM_ID = 1409973661422583849           # forum 📜-my-work
EVENTS_CHANNEL_ID = 1355258423003844658         # announcement 🏆-events


def _c(kind, name, cat, pos, topic=None):
    spec = {"kind": kind, "name": name, "category": cat, "position": pos}
    if topic is not None:
        spec["topic"] = topic
    return spec


# --------------------------------------------------------------------------- PLAN
# Every entry is an EXISTING channel/category that gets renamed. "position" of a channel is its
# order inside its category.
PLAN = {
    "guild_id": GUILD_ID,
    "name": "Metis",
    "categories": {
        C_START: {"name": "👋 START HERE", "position": 0},
        C_METIS: {"name": "🤖 METIS", "position": 1},
        C_COMM: {"name": "🌍 COMMUNITY", "position": 2},
        C_TICKETS: {"name": "🎫 OPEN TICKETS", "position": 3},
        C_STAFF: {"name": "🛠 STAFF", "position": 4},
    },
    "channels": {
        # START HERE
        1363618691127840899: _c("voice", "🔗 github.com/f1shyondrugs/metis", C_START, 0),
        1355253254405099671: _c("text", "📖-rules", C_START, 1, "Read before posting."),
        1355256119508865106: _c("text", "📢-announcements", C_START, 2,
                                "News, releases and events around Metis."),
        1399138423339487284: _c("text", "🔔-changelog", C_START, 3, "Automatic release & commit feed of Metis."),
        1355294905098043482: _c("text", "🗺️-roadmap", C_START, 4,
                                "What's coming next for Metis – previews and plans."),
        1355254647996284949: _c("text", "📊-polls", C_START, 5, "Vote on what Metis should do next."),
        1361776606200336555: _c("text", "🎁-giveaways", C_START, 6, "Giveaways for the Metis community."),
        # METIS
        1355257698488156350: _c("forum", "❓-help", C_METIS, 0,
                                "Setup or usage question? Include Metis version, OS, model/provider, "
                                "the error and what you tried."),
        1355256026189926470: _c("forum", "🐞-bug-reports", C_METIS, 1,
                                "1. What happened 2. Steps to reproduce 3. Metis version, OS, "
                                "provider/model 4. Logs or screenshots"),
        1355256430558576641: _c("forum", "💡-ideas", C_METIS, 2,
                                "Feature ideas for Metis – explain the problem it solves. Search first."),
        1355256615573655572: _c("forum", "🧩-skills-and-mcp", C_METIS, 3,
                                "Share skills, MCP servers, automations and workflows you built for Metis."),
        1399207269647782011: _c("text", "🧠-models", C_METIS, 4, "Models, providers, local LLMs and benchmarks."),
        1399524911026016316: _c("forum", "🚀-showcase", C_METIS, 5, "Show what you built with Metis."),
        1361465350423707698: _c("text", "🎫-support-ticket", C_METIS, 6, "Open a private ticket with the team."),
        # COMMUNITY
        1355254327572435184: _c("text", "💭-general", C_COMM, 0, "Talk about anything – Metis or not."),
        1355256996915314769: _c("text", "💻-dev-talk", C_COMM, 1, "Coding, tooling and dev chat."),
        1355258623949017309: _c("text", "🎭-off-topic", C_COMM, 2, "Everything else."),
        1355257976910516366: _c("text", "😂-memes", C_COMM, 3, "Memes only. Keep it SFW."),
        1361479442194763776: _c("text", "🤖-bot-commands", C_COMM, 4, "Use bot commands here."),
        1355258086255759673: _c("voice", "🔊 Lounge", C_COMM, 5),
        1355258532039102545: _c("stage", "🎙 Office Hours", C_COMM, 6),
        # STAFF (no topic changes)
        1355255729216422140: _c("text", "🔒-staff-notes", C_STAFF, 0),
        1356317489763717245: _c("text", "💬-team-chat", C_STAFF, 1),
        1361467352075473098: _c("text", "🧾-logs", C_STAFF, 2),
        1361468095952195604: _c("text", "🧾-ticket-transcripts", C_STAFF, 3),
        1355888708968255548: _c("text", "🤖-bot-testing", C_STAFF, 4),
        1356317506544996485: _c("text", "🗑️-trash", C_STAFF, 5),
    },
    # Deleted ONLY if empty (no messages, no threads incl. archived; fresh API check right before
    # deleting). If not empty they are kept and moved to the end of "fallback_category".
    "delete_channels": {
        MYWORK_FORUM_ID: {"kind": "forum", "label": "📜-my-work"},
        EVENTS_CHANNEL_ID: {"kind": "text", "label": "🏆-events"},
    },
    "fallback_category": C_COMM,
    # Deleted ONLY if they have zero channels left (fresh fetch after the moves/deletions).
    "delete_categories": {
        OLD_SUPPORT_CATEGORY_ID: {"label": "🚀 Support & Coding"},
        OLD_EVENTS_CATEGORY_ID: {"label": "🏆 Events & Engagement"},
    },
}

_KIND_TYPES = {
    "text": (discord.ChannelType.text, discord.ChannelType.news),
    "voice": (discord.ChannelType.voice,),
    "stage": (discord.ChannelType.stage_voice,),
    "forum": (discord.ChannelType.forum, discord.ChannelType.media),
    "category": (discord.ChannelType.category,),
}
_TOPIC_KINDS = (discord.ChannelType.text, discord.ChannelType.news, discord.ChannelType.forum,
                discord.ChannelType.media)


def _owner_ids() -> set:
    ids = set()
    for part in (os.getenv("MIGRATION_OWNER_IDS") or "").replace(";", ",").split(","):
        part = part.strip()
        if part.isdigit():
            ids.add(int(part))
    return ids


def _now_ts() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d-%H%M%S")


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def ordered_layout() -> Tuple[List[int], List[object]]:
    """Category IDs in order and channel keys in global order (category order, then in-category order)."""
    cats = sorted(PLAN["categories"], key=lambda c: PLAN["categories"][c]["position"])
    chans: List[object] = []
    for cat in cats:
        members = [k for k, v in PLAN["channels"].items() if v["category"] == cat]
        members.sort(key=lambda k: PLAN["channels"][k]["position"])
        chans.extend(members)
    return cats, chans

def validate_plan() -> List[str]:
    """Static PLAN checks (also used by scripts/selftest.py). Returns a list of problems."""
    problems = []
    cat_ids = list(PLAN["categories"])
    chan_ids = list(PLAN["channels"])
    del_chans = list(PLAN["delete_channels"])
    del_cats = list(PLAN["delete_categories"])
    all_ids = cat_ids + chan_ids + del_chans + del_cats
    if len(all_ids) != len(set(all_ids)):
        problems.append("duplicate IDs in PLAN")
    if sorted(c["position"] for c in PLAN["categories"].values()) != list(range(len(cat_ids))):
        problems.append("category positions are not 0..n-1")
    for key, spec in PLAN["channels"].items():
        if not isinstance(key, int):
            problems.append(f"{key}: channel keys must be existing IDs (rename-only, no creation)")
        if spec["category"] not in PLAN["categories"]:
            problems.append(f"{key}: target category {spec['category']} not in PLAN")
        if spec["kind"] not in _KIND_TYPES or spec["kind"] == "category":
            problems.append(f"{key}: bad kind {spec['kind']}")
        if "topic" in spec and spec["kind"] not in ("text", "forum"):
            problems.append(f"{key}: topic on a {spec['kind']} channel")
    for cat in PLAN["categories"]:
        positions = sorted(v["position"] for v in PLAN["channels"].values() if v["category"] == cat)
        if positions != list(range(len(positions))):
            problems.append(f"category {cat}: channel positions are not 0..n-1")
    for uid in UNTOUCHED_IDS:
        if uid in all_ids:
            problems.append(f"{uid} must not be in PLAN")
    if PLAN["fallback_category"] not in PLAN["categories"]:
        problems.append("fallback category not in PLAN")
    if set(del_chans) != {MYWORK_FORUM_ID, EVENTS_CHANNEL_ID}:
        problems.append("delete_channels must be exactly my-work and events")
    if set(del_cats) != {OLD_SUPPORT_CATEGORY_ID, OLD_EVENTS_CATEGORY_ID}:
        problems.append("delete_categories must be exactly the two old categories")
    names = [PLAN["name"]] + [c["name"] for c in PLAN["categories"].values()] \
        + [c["name"] for c in PLAN["channels"].values()]
    if any("archive" in n.lower() for n in names):
        problems.append("archive names are not allowed")
    return problems

def _short(text: Optional[str], n: int = 48) -> str:
    if text is None or text == "":
        return "(none)"
    text = " ".join(str(text).split())
    return repr(text if len(text) <= n else text[: n - 1] + "…")


def render_preview(guild: Optional[discord.Guild] = None) -> Tuple[List[str], List[str]]:
    """Planned changes as text lines + warnings. With guild=None it renders offline from PLAN only
    (old values shown as '?'); with a guild it compares against the live channels."""
    lines: List[str] = []
    warnings: List[str] = []
    live = guild is not None
    if live and guild.me is not None:
        for p in ("manage_channels", "manage_guild", "manage_roles"):
            if not getattr(guild.me.guild_permissions, p):
                warnings.append(f"Bot lacks the '{p}' permission.")
    lines.append(f"Server name: {guild.name!r} -> {PLAN['name']!r}" if live else f"Server name: ? -> {PLAN['name']!r}")
    lines.append("")
    cats, chans = ordered_layout()
    for cat_id in cats:
        spec = PLAN["categories"][cat_id]
        cat = guild.get_channel(cat_id) if live else None
        if live and cat is None:
            warnings.append(f"Category {cat_id} ({spec['name']}) not found.")
            lines.append(f"[cat {spec['position']}] {cat_id}: MISSING -> {spec['name']!r}")
            continue
        if live and not isinstance(cat, discord.CategoryChannel):
            warnings.append(f"{cat_id} is a {cat.type}, expected a category.")
        old_cat = repr(cat.name) if live else "'?'"
        lines.append(f"[cat {spec['position']}] {old_cat} -> {spec['name']!r}  ({cat_id})")
        for key in [k for k in chans if PLAN["channels"][k]["category"] == cat_id]:
            cs = PLAN["channels"][key]
            ch = guild.get_channel(key) if live else None
            if live and ch is None:
                warnings.append(f"Channel {key} ({cs['name']}) not found – will be skipped.")
                lines.append(f"    [{cs['position']}] {key}: MISSING -> {cs['name']!r}")
                continue
            if live and ch.type not in _KIND_TYPES[cs["kind"]]:
                warnings.append(f"{key} {ch.name!r} is {ch.type}, PLAN expects {cs['kind']}.")
            old_name = ch.name if live else "?"
            move = ""
            if live:
                if ch.category_id != cat_id:
                    old_cat_name = ch.category.name if ch.category else "(none)"
                    move = f" | move: {old_cat_name!r} -> {spec['name']!r}"
            else:
                move = f" | category: {spec['name']!r}"
            topic = ""
            if "topic" in cs:
                if live:
                    old_topic = getattr(ch, "topic", None)
                    if old_topic != cs["topic"]:
                        topic = f" | topic: {_short(old_topic)} -> {_short(cs['topic'])}"
                else:
                    topic = f" | topic: ? -> {_short(cs['topic'])}"
            lines.append(f"    [{cs['position']}] {cs['kind']} {old_name!r} -> {cs['name']!r}{move}{topic}")
    lines.append("")
    lines.append("Deletions (never any channel with content):")
    for cid, d in PLAN["delete_channels"].items():
        state = ""
        if live:
            ch = guild.get_channel(cid)
            state = "  [NOT FOUND – nothing to do]" if ch is None else f"  [currently {ch.name!r}, {ch.type}]"
            if ch is None:
                warnings.append(f"Deletable channel {cid} ({d['label']}) not found.")
        lines.append(f"  - {d['label']} ({cid}): delete ONLY IF EMPTY (no messages, no threads incl. archived; "
                     f"fresh check right before deleting); otherwise keep it and move it to the end of "
                     f"{PLAN['categories'][PLAN['fallback_category']]['name']!r}{state}")
    for cid, d in PLAN["delete_categories"].items():
        state = ""
        if live:
            cat = guild.get_channel(cid)
            state = "  [NOT FOUND]" if cat is None else f"  [currently {len(cat.channels)} channel(s)]"
        lines.append(f"  - category {d['label']} ({cid}): delete ONLY IF it has zero channels left "
                     f"(fresh fetch after the moves){state}")
    if live:
        planned = set(PLAN["categories"]) | set(PLAN["channels"]) | set(PLAN["delete_channels"]) \
            | set(PLAN["delete_categories"])
        others = [c for c in guild.channels if c.id not in planned]
        for oc in (c for c in others if c.category_id in PLAN["delete_categories"]):
            warnings.append(f"Unplanned channel {oc.name!r} ({oc.id}) sits in a category to delete; "
                            "that category will be kept.")
        if others:
            lines.append("")
            lines.append("Untouched (not in PLAN):")
            for c in sorted(others, key=lambda c: (c.position, c.id)):
                lines.append(f"    = {c.name!r} ({c.id}, {c.type})")
    return lines, warnings

def _snapshot_channel(ch) -> dict:
    overwrites = {}
    for target, ow in ch.overwrites.items():
        allow, deny = ow.pair()
        kind = "role" if isinstance(target, discord.Role) else "member"
        overwrites[str(target.id)] = [kind, allow.value, deny.value]
    return {
        "id": ch.id,
        "name": ch.name,
        "type": str(ch.type),
        "topic": getattr(ch, "topic", None),
        "parent_id": ch.category_id if not isinstance(ch, discord.CategoryChannel) else None,
        "position": ch.position,
        "nsfw": bool(getattr(ch, "nsfw", False)),
        "slowmode": getattr(ch, "slowmode_delay", 0) or 0,
        "overwrites": overwrites,
    }


def _overwrites_from_snapshot(guild: discord.Guild, data: dict) -> dict:
    result = {}
    for tid, (kind, allow, deny) in data.items():
        tid = int(tid)
        if kind == "role":
            target = guild.get_role(tid) or discord.Object(tid, type=discord.Role)
        else:
            target = guild.get_member(tid) or discord.Object(tid, type=discord.Member)
        result[target] = discord.PermissionOverwrite.from_pair(discord.Permissions(allow), discord.Permissions(deny))
    return result


def _overwrites_equal(ch, data: dict) -> bool:
    current = {}
    for target, ow in ch.overwrites.items():
        allow, deny = ow.pair()
        current[str(target.id)] = (allow.value, deny.value)
    wanted = {k: (v[1], v[2]) for k, v in data.items()}
    return current == wanted


async def _has_content(ch) -> bool:
    """True if a channel has any message or thread (or if we cannot tell)."""
    try:
        if isinstance(ch, discord.ForumChannel):
            if ch.threads:
                return True
            async for _ in ch.archived_threads(limit=1):
                return True
            return False
        if isinstance(ch, discord.CategoryChannel):
            return bool(ch.channels)
        if isinstance(ch, discord.TextChannel) and ch.threads:
            return True
        if hasattr(ch, "history"):
            async for _ in ch.history(limit=1):
                return True
        return False
    except discord.HTTPException:
        return True


class Checklist:
    """Live ephemeral checklist rendered through interaction response edits."""

    def __init__(self, interaction: discord.Interaction, title: str, steps: List[str]):
        self.interaction = interaction
        self.title = title
        self.steps = {s: "⬜" for s in steps}
        self.notes: Dict[str, str] = {}
        self.errors: List[str] = []
        self._edit_failed = False

    def render(self) -> str:
        lines = [f"**{self.title}**"]
        for step, icon in self.steps.items():
            note = self.notes.get(step)
            lines.append(f"{icon} {step}" + (f" — {note}" if note else ""))
        if self.errors:
            lines.append(f"\n⚠️ {len(self.errors)} error(s) so far; full list in the summary.")
        text = "\n".join(lines)
        return text[:1990]

    async def update(self, step: Optional[str] = None, icon: Optional[str] = None, note: Optional[str] = None):
        if step is not None:
            if icon is not None:
                self.steps[step] = icon
            if note is not None:
                self.notes[step] = note
        if self._edit_failed:
            return
        try:
            await self.interaction.edit_original_response(content=self.render())
        except discord.HTTPException as e:
            # Interaction tokens expire after 15 minutes; keep going and log to disk.
            self._edit_failed = True
            logger.warning("Checklist edit failed (%s); continuing, progress in %s", e, LAST_RUN_FILE)
        self.persist()

    def error(self, msg: str):
        logger.error("Migration: %s", msg)
        self.errors.append(msg)

    def persist(self):
        try:
            LAST_RUN_FILE.parent.mkdir(parents=True, exist_ok=True)
            body = self.render() + "\n\nErrors:\n" + ("\n".join(self.errors) or "none") + "\n"
            LAST_RUN_FILE.write_text(body, encoding="utf-8")
        except Exception:
            logger.exception("Could not write %s", LAST_RUN_FILE)

class Migration(commands.Cog):
    """Temporary Pointer -> Metis server migration."""

    migration_group = app_commands.Group(name="migration", description="Pointer → Metis server migration",
                                         guild_only=True, default_permissions=discord.Permissions(administrator=True))

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._run_lock = asyncio.Lock()

    # ------------------------------------------------------------------ state
    @staticmethod
    def _load_state() -> dict:
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            return {"armed": False}

    def _set_armed(self, armed: bool, by: Optional[int] = None):
        state = self._load_state()
        state.update(armed=armed, changed_by=by, changed_at=_now_ts())
        _write_json(STATE_FILE, state)

    @property
    def armed(self) -> bool:
        return bool(self._load_state().get("armed"))

    # ------------------------------------------------------------- checks
    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        guild = interaction.guild
        if guild is None or guild.id != PLAN["guild_id"]:
            await self._reply(interaction, "This migration only runs in the Pointer/Metis server.")
            return False
        if interaction.user.id != guild.owner_id and interaction.user.id not in _owner_ids():
            await self._reply(interaction, "Only the server owner (or MIGRATION_OWNER_IDS) can use this.")
            return False
        return True

    @staticmethod
    async def _reply(interaction: discord.Interaction, msg: str, **kwargs):
        try:
            if interaction.response.is_done():
                await interaction.followup.send(msg, ephemeral=True, **kwargs)
            else:
                await interaction.response.send_message(msg, ephemeral=True, **kwargs)
        except Exception:
            logger.exception("Could not reply to interaction")

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        if isinstance(error, app_commands.CheckFailure):
            return  # interaction_check already replied
        logger.error("Migration command error", exc_info=error)
        await self._reply(interaction, f"Error: `{type(error).__name__}` – see the bot log.")

    # -------------------------------------------------------------- commands
    @migration_group.command(name="status", description="Show migration state")
    async def status(self, interaction: discord.Interaction):
        state = self._load_state()
        snap = "yes" if LATEST_SNAPSHOT.exists() else "no"
        _, warnings = render_preview(interaction.guild)
        msg = (f"**Migration** – {'🟢 ARMED' if state.get('armed') else '⚪ disarmed'}\n"
               f"Current server name: **{interaction.guild.name}** → **{PLAN['name']}**\n"
               f"Snapshot on disk: {snap}\n"
               f"Last run: {state.get('last_run', 'never')}\n"
               f"Warnings: {len(warnings)}")
        if warnings:
            msg += "\n" + "\n".join(f"• {w}" for w in warnings[:10])
        await self._reply(interaction, msg[:1990])

    @migration_group.command(name="toggle", description="Arm or disarm apply/rollback")
    async def toggle(self, interaction: discord.Interaction):
        new = not self.armed
        self._set_armed(new, interaction.user.id)
        await self._reply(interaction, "🟢 Migration **armed**. `/migration apply confirm:METIS` is now possible."
                          if new else "⚪ Migration **disarmed**.")

    @migration_group.command(name="preview", description="Dry run: show what apply would change")
    async def preview(self, interaction: discord.Interaction):
        lines, warnings = render_preview(interaction.guild)
        body = "\n".join(lines)
        if warnings:
            body = "WARNINGS:\n" + "\n".join(f"- {w}" for w in warnings) + "\n\n" + body
        file = discord.File(io.BytesIO(body.encode("utf-8")), filename="migration_preview.txt")
        head = f"Dry run – nothing changed. {len(warnings)} warning(s)."
        if warnings:
            head += "\n" + "\n".join(f"• {w}" for w in warnings[:8])
        await self._reply(interaction, head[:1990], file=file)

    @migration_group.command(name="apply", description="Run the migration (requires armed + confirm=METIS)")
    @app_commands.describe(confirm='Type "METIS" to confirm')
    async def apply(self, interaction: discord.Interaction, confirm: str):
        if confirm != "METIS":
            await self._reply(interaction, 'Not confirmed. Type exactly `METIS`.')
            return
        if not self.armed:
            await self._reply(interaction, "Not armed. Run `/migration toggle` first.")
            return
        if self._run_lock.locked():
            await self._reply(interaction, "A migration run is already in progress.")
            return
        await interaction.response.send_message("Starting…", ephemeral=True)
        async with self._run_lock:
            cl = await self._apply(interaction)
        await self._finish(interaction, cl, "apply")
        if not cl.errors:
            self._set_armed(False, interaction.user.id)

    @migration_group.command(name="rollback", description="Restore from the latest snapshot (requires armed)")
    @app_commands.describe(confirm='Type "ROLLBACK" to confirm')
    async def rollback(self, interaction: discord.Interaction, confirm: str):
        if confirm != "ROLLBACK":
            await self._reply(interaction, 'Not confirmed. Type exactly `ROLLBACK`.')
            return
        if not self.armed:
            await self._reply(interaction, "Not armed. Run `/migration toggle` first.")
            return
        if not LATEST_SNAPSHOT.exists():
            await self._reply(interaction, "No snapshot found – nothing to roll back.")
            return
        if self._run_lock.locked():
            await self._reply(interaction, "A migration run is already in progress.")
            return
        await interaction.response.send_message("Starting rollback…", ephemeral=True)
        async with self._run_lock:
            cl = await self._rollback(interaction)
        await self._finish(interaction, cl, "rollback")

    async def _finish(self, interaction: discord.Interaction, cl: Checklist, what: str):
        state = self._load_state()
        state["last_run"] = f"{what} {_now_ts()} ({len(cl.errors)} errors)"
        _write_json(STATE_FILE, state)
        cl.persist()
        summary = (f"**{what.title()} finished** with {len(cl.errors)} error(s)."
                   + (" Auto-disarmed." if what == "apply" and not cl.errors else ""))
        kwargs = {}
        if cl.errors:
            summary += "\n" + "\n".join(f"• {e}" for e in cl.errors[:10])
            kwargs["file"] = discord.File(io.BytesIO("\n".join(cl.errors).encode()), filename=f"{what}_errors.txt")
        try:
            await interaction.followup.send(summary[:1990], ephemeral=True, **kwargs)
        except discord.HTTPException as e:
            logger.warning("Final summary could not be sent (%s); see %s", e, LAST_RUN_FILE)

    async def _apply(self, interaction: discord.Interaction) -> Checklist:
        guild = interaction.guild
        steps = ["Snapshot", "Rename / topics", "Positions & categories", "Server name",
                 "Delete leftovers (only if empty)"]
        cl = Checklist(interaction, "Metis migration", steps)
        await cl.update()
        http = guild._state.http
        cats, chans = ordered_layout()

        # 1. Snapshot ---------------------------------------------------------
        step = steps[0]
        await cl.update(step, "🔄")
        ts = _now_ts()
        touched = list(PLAN["categories"]) + list(PLAN["channels"]) \
            + list(PLAN["delete_channels"]) + list(PLAN["delete_categories"])
        snapshot = {"timestamp": ts, "guild_id": guild.id, "guild_name": guild.name,
                    "channels": {}, "deleted": []}
        for cid in touched:
            ch = guild.get_channel(cid)
            if ch is not None:
                snapshot["channels"][str(cid)] = _snapshot_channel(ch)
        # Re-run after a partial apply: keep the ORIGINAL pre-migration state and the list of
        # deleted items, otherwise rollback would restore a half-migrated layout.
        try:
            prior = json.loads(LATEST_SNAPSHOT.read_text(encoding="utf-8")) if LATEST_SNAPSHOT.exists() else None
        except Exception:
            prior = None
        if prior and prior.get("guild_id") == guild.id and not prior.get("rolled_back"):
            snapshot["base_timestamp"] = prior.get("base_timestamp") or prior.get("timestamp")
            snapshot["guild_name"] = prior.get("guild_name") or snapshot["guild_name"]
            snapshot["channels"].update(prior.get("channels") or {})
            snapshot["deleted"] = list(prior.get("deleted") or [])
        snap_path = DATA_DIR / f"migration_snapshot_{ts}.json"
        try:
            _write_json(snap_path, snapshot)
            _write_json(LATEST_SNAPSHOT, snapshot)
        except Exception as e:
            cl.error(f"Snapshot could not be written: {e}")
            await cl.update(step, "❌", "aborted – nothing changed")
            return cl

        def save_snapshot():
            try:
                _write_json(snap_path, snapshot)
                _write_json(LATEST_SNAPSHOT, snapshot)
            except Exception as exc:
                cl.error(f"Snapshot update failed: {exc}")

        await cl.update(step, "✅", f"{len(snapshot['channels'])} items → `{snap_path.name}`")

        # 2. One name+topic edit per channel ----------------------------------
        step = steps[1]
        await cl.update(step, "🔄")
        edited = 0
        items = [(cid, PLAN["categories"][cid]) for cid in cats] + \
                [(k, PLAN["channels"][k]) for k in chans]
        for i, (cid, spec) in enumerate(items, 1):
            ch = guild.get_channel(cid)
            if ch is None:
                cl.error(f"Edit {spec['name']}: channel {cid} not found")
                continue
            kwargs = {}
            if ch.name != spec["name"]:
                kwargs["name"] = spec["name"]
            if "topic" in spec and ch.type in _TOPIC_KINDS and getattr(ch, "topic", None) != spec["topic"]:
                kwargs["topic"] = spec["topic"]
            if kwargs:
                try:
                    await ch.edit(reason=REASON, **kwargs)
                    edited += 1
                except discord.HTTPException as e:
                    cl.error(f"Edit {spec['name']} ({cid}): {e}")
            if i % 6 == 0:
                await cl.update(step, note=f"{i}/{len(items)}")
        await cl.update(step, "✅", f"{edited} edited")

        # 3. One bulk position/parent update ----------------------------------
        step = steps[2]
        await cl.update(step, "🔄")
        payload = []
        for cid in cats:
            if guild.get_channel(cid) is not None:
                payload.append({"id": cid, "position": PLAN["categories"][cid]["position"]})
        for pos, key in enumerate(chans):
            if guild.get_channel(key) is None:
                continue
            payload.append({"id": key, "position": pos, "parent_id": PLAN["channels"][key]["category"],
                            "lock_permissions": False})
        try:
            await http.bulk_channel_update(guild.id, payload, reason=REASON)
            await cl.update(step, "✅", f"{len(payload)} entries")
        except discord.HTTPException as e:
            cl.error(f"Bulk position update: {e}")
            await cl.update(step, "❌")

        # 4. Server name -------------------------------------------------------
        step = steps[3]
        await cl.update(step, "🔄")
        if guild.name != PLAN["name"]:
            try:
                await guild.edit(name=PLAN["name"], reason=REASON)
                await cl.update(step, "✅", f"→ {PLAN['name']}")
            except discord.HTTPException as e:
                cl.error(f"Server rename: {e}")
                await cl.update(step, "❌")
        else:
            await cl.update(step, "✅", "already set")

        # 5. Delete leftovers, only if empty -------------------------------------
        step = steps[4]
        await cl.update(step, "🔄")
        deleted_chans, kept_chans, deleted_cats, kept_cats = 0, [], 0, 0
        try:
            # The gateway cache is stale after a raw bulk move: ask the API.
            fresh = await guild.fetch_channels()
        except discord.HTTPException as e:
            fresh = None
            cl.error(f"Could not re-fetch channels, nothing deleted: {e}")
        if fresh is not None:
            by_id = {c.id: c for c in fresh}
            for cid, d in PLAN["delete_channels"].items():
                ch = by_id.get(cid)
                if ch is None:
                    continue
                if await _has_content(ch):
                    kept_chans.append(cid)
                    cl.error(f"Kept {d['label']} ({cid}): it has messages/threads (or the check failed)")
                    continue
                try:
                    await ch.delete(reason=REASON)
                    snapshot["deleted"].append(cid)
                    save_snapshot()
                    deleted_chans += 1
                except discord.HTTPException as e:
                    kept_chans.append(cid)
                    cl.error(f"Delete {d['label']} ({cid}): {e}")
            if kept_chans:
                # Move non-empty leftovers to the end of the fallback category.
                fb = PLAN["fallback_category"]
                base = sum(1 for k in chans if PLAN["channels"][k]["category"] == fb)
                extra = [{"id": cid, "position": base + n, "parent_id": fb, "lock_permissions": False}
                         for n, cid in enumerate(kept_chans)]
                try:
                    await http.bulk_channel_update(guild.id, extra, reason=REASON)
                except discord.HTTPException as e:
                    cl.error(f"Moving kept channels: {e}")
            try:
                fresh = await guild.fetch_channels()
            except discord.HTTPException as e:
                fresh = None
                cl.error(f"Could not re-fetch channels, categories kept: {e}")
        if fresh is not None:
            for cid, d in PLAN["delete_categories"].items():
                cat = guild.get_channel(cid)
                if cat is None:
                    continue
                if not isinstance(cat, discord.CategoryChannel):
                    cl.error(f"{cid} is a {cat.type}, not a category – not deleted")
                    continue
                if any(getattr(c, "category_id", None) == cid for c in fresh):
                    kept_cats += 1
                    cl.error(f"Kept category {d['label']} ({cid}): still has channels")
                    continue
                try:
                    await cat.delete(reason=REASON)
                    snapshot["deleted"].append(cid)
                    save_snapshot()
                    deleted_cats += 1
                except discord.HTTPException as e:
                    kept_cats += 1
                    cl.error(f"Delete category {d['label']} ({cid}): {e}")
        clean = not kept_chans and not kept_cats and fresh is not None
        await cl.update(step, "✅" if clean else "⚠️",
                        f"{deleted_chans} channel(s), {deleted_cats} categor(ies) deleted; "
                        f"{len(kept_chans)} channel(s), {kept_cats} categor(ies) kept")
        return cl

    # -------------------------------------------------------------- rollback
    async def _rollback(self, interaction: discord.Interaction) -> Checklist:
        guild = interaction.guild
        steps = ["Load snapshot", "Recreate deleted items", "Names / topics / permissions",
                 "Positions & categories", "Server name"]
        cl = Checklist(interaction, "Metis migration rollback", steps)
        await cl.update()
        http = guild._state.http

        step = steps[0]
        try:
            snap = json.loads(LATEST_SNAPSHOT.read_text(encoding="utf-8"))
            if snap.get("guild_id") != guild.id:
                raise ValueError("snapshot belongs to another guild")
        except Exception as e:
            cl.error(f"Snapshot: {e}")
            await cl.update(step, "❌")
            return cl
        channels: Dict[str, dict] = snap.get("channels", {})
        deleted_ids = [int(x) for x in snap.get("deleted") or []]
        await cl.update(step, "✅", f"{snap.get('timestamp')} · {len(channels)} items")

        # Recreate deleted categories, then deleted channels ---------------------
        step = steps[1]
        await cl.update(step, "🔄")
        parent_map: Dict[int, int] = {}
        recreated = 0
        community = "COMMUNITY" in guild.features
        ordered = [i for i in deleted_ids if channels.get(str(i), {}).get("type") == str(discord.ChannelType.category)] \
            + [i for i in deleted_ids if channels.get(str(i), {}).get("type") != str(discord.ChannelType.category)]
        for old_id in ordered:
            data = channels.get(str(old_id))
            if data is None:
                cl.error(f"Recreate {old_id}: not in snapshot")
                continue
            if guild.get_channel(old_id) is not None:
                continue
            ow = _overwrites_from_snapshot(guild, data["overwrites"])
            ctype = data["type"]
            parent = data.get("parent_id")
            parent_id = parent_map.get(parent, parent) if parent else None
            category = guild.get_channel(parent_id) if parent_id else None
            try:
                if ctype == str(discord.ChannelType.category):
                    new = await guild.create_category(data["name"], overwrites=ow, reason=REASON)
                elif ctype == str(discord.ChannelType.forum):
                    if not community:
                        cl.error(f"Recreate {data['name']}: server has no COMMUNITY feature")
                        continue
                    new = await guild.create_forum(data["name"], topic=data.get("topic") or None,
                                                   category=category, overwrites=ow, reason=REASON)
                elif ctype == str(discord.ChannelType.voice):
                    new = await guild.create_voice_channel(data["name"], category=category,
                                                           overwrites=ow, reason=REASON)
                elif ctype == str(discord.ChannelType.stage_voice):
                    new = await guild.create_stage_channel(data["name"], category=category,
                                                           overwrites=ow, reason=REASON)
                else:  # text and news (announcement channels are recreated as text; news needs COMMUNITY)
                    new = await guild.create_text_channel(data["name"], topic=data.get("topic") or None,
                                                          category=category, overwrites=ow,
                                                          news=(ctype == str(discord.ChannelType.news) and community),
                                                          reason=REASON)
                parent_map[old_id] = new.id
                recreated += 1
            except (discord.HTTPException, TypeError) as e:
                cl.error(f"Recreate {data['name']} ({old_id}): {e}")
        await cl.update(step, "✅", f"{recreated} recreated")

        # Names / topics / overwrites (one edit per channel) -----------------------
        step = steps[2]
        await cl.update(step, "🔄")
        restored = 0
        for sid, data in channels.items():
            cid = int(sid)
            if cid in deleted_ids:
                continue
            ch = guild.get_channel(cid)
            if ch is None:
                cl.error(f"Restore {data['name']} ({cid}): channel not found")
                continue
            kwargs = {}
            if ch.name != data["name"]:
                kwargs["name"] = data["name"]
            if ch.type in _TOPIC_KINDS and getattr(ch, "topic", None) != data.get("topic"):
                kwargs["topic"] = data.get("topic") or ""
            if not _overwrites_equal(ch, data["overwrites"]):
                kwargs["overwrites"] = _overwrites_from_snapshot(guild, data["overwrites"])
            if not kwargs:
                continue
            try:
                await ch.edit(reason=REASON, **kwargs)
                restored += 1
            except discord.HTTPException as e:
                cl.error(f"Restore {data['name']} ({cid}): {e}")
        await cl.update(step, "✅", f"{restored} restored")

        # Positions ------------------------------------------------------------------
        step = steps[3]
        await cl.update(step, "🔄")
        payload = []
        for sid, data in channels.items():
            cid = parent_map.get(int(sid), int(sid))
            if guild.get_channel(cid) is None:
                continue
            entry = {"id": cid, "position": data["position"]}
            if data["type"] != str(discord.ChannelType.category):
                parent = data.get("parent_id")
                entry["parent_id"] = parent_map.get(parent, parent) if parent else None
                entry["lock_permissions"] = False
            payload.append(entry)
        try:
            await http.bulk_channel_update(guild.id, payload, reason=REASON)
            await cl.update(step, "✅", f"{len(payload)} entries")
        except discord.HTTPException as e:
            cl.error(f"Bulk position restore: {e}")
            await cl.update(step, "❌")

        # Server name -------------------------------------------------------------------
        step = steps[4]
        await cl.update(step, "🔄")
        old_name = snap.get("guild_name")
        if old_name and guild.name != old_name:
            try:
                await guild.edit(name=old_name, reason=REASON)
                await cl.update(step, "✅", f"→ {old_name}")
            except discord.HTTPException as e:
                cl.error(f"Server rename: {e}")
                await cl.update(step, "❌")
        else:
            await cl.update(step, "✅", "unchanged")
        # A later apply must take a fresh snapshot instead of merging into this one.
        snap["rolled_back"] = _now_ts()
        try:
            _write_json(LATEST_SNAPSHOT, snap)
        except Exception as e:
            cl.error(f"Could not mark snapshot as rolled back: {e}")
        return cl


async def setup(bot: commands.Bot):
    problems = validate_plan()
    if problems:
        raise RuntimeError("Migration PLAN invalid: " + "; ".join(problems))
    await bot.add_cog(Migration(bot))
