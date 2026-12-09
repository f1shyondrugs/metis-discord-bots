"""TEMPORARY: one-shot Pointer -> Metis restructure of the community server.

This cog renames, moves and re-topics the existing channels of guild
1355251705649958922 into the Metis layout, creates a few new forums, locks the
old Pointer channels into a read-only archive and renames the server to "Metis".
It never deletes a channel that contains messages (only the then-empty Events
category is deleted, and it is snapshotted so rollback can recreate it).

Safety:
  * Only loaded when MIGRATION_ENABLED=true (bots/moderation/main.py).
  * Only the guild owner or users in MIGRATION_OWNER_IDS may use /migration.
  * /migration toggle must arm it first; apply needs confirm="METIS",
    rollback needs confirm="ROLLBACK". It disarms itself after a clean apply.
  * A full snapshot is written to data/migration_snapshot_<ts>.json and
    data/migration_snapshot_latest.json before anything changes.

Remove it when done: set MIGRATION_ENABLED=false in bots/moderation/.env and
restart the moderation bot (the /migration commands disappear on the next sync).
Channel renames are rate limited by Discord to 2 per channel per 10 minutes,
so this cog makes exactly one name/topic edit per channel.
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
EVENTS_CATEGORY_ID = 1355258297300549753
ARCHIVE_CATEGORY_ID = 1355256745450274938
UNTOUCHED_IDS = {1569528390547935239}  # server-hub
ARCHIVE_DENY = ("send_messages", "send_messages_in_threads", "create_public_threads",
                "create_private_threads", "add_reactions")

# --------------------------------------------------------------------------- PLAN
# Categories keyed by ID; channels keyed by ID (existing) or "new:<key>" (created).
# "position" of a channel is its order inside its category.
PLAN = {
    "guild_id": GUILD_ID,
    "name": "Metis",
    "categories": {
        1355251706316722286: {"name": "👋 START HERE", "position": 0},
        1355254810303266991: {"name": "🤖 METIS", "position": 1},
        1355257843493634068: {"name": "🌍 COMMUNITY", "position": 2},
        1361466816513183985: {"name": "🎫 OPEN TICKETS", "position": 3},
        1355255635826049134: {"name": "🛠 STAFF", "position": 4},
        ARCHIVE_CATEGORY_ID: {"name": "📦 POINTER ARCHIVE", "position": 5},
    },
    "channels": {
        # START HERE
        1363618691127840899: {"kind": "voice", "name": "🔗 github.com/f1shyondrugs/metis",
                              "category": 1355251706316722286, "position": 0},
        1355253254405099671: {"kind": "text", "name": "📖-rules", "category": 1355251706316722286, "position": 1},
        1355256119508865106: {"kind": "text", "name": "📢-announcements", "category": 1355251706316722286,
                              "position": 2, "topic": "News, releases and events around Metis"},
        1399138423339487284: {"kind": "text", "name": "🔔-changelog", "category": 1355251706316722286,
                              "position": 3, "topic": "Automatic release & commit feed of Metis"},
        1361776606200336555: {"kind": "text", "name": "🎁-giveaways", "category": 1355251706316722286,
                              "position": 4},
        # METIS
        1355257698488156350: {"kind": "forum", "name": "❓-help", "category": 1355254810303266991, "position": 0,
                              "topic": "Setup or usage question? Include Metis version, OS, model/provider, "
                                       "the error and what you tried."},
        "new:bug-reports": {"kind": "forum", "name": "🐞-bug-reports", "category": 1355254810303266991,
                            "position": 1,
                            "topic": "1. What happened 2. Steps to reproduce 3. Metis version, OS, "
                                     "provider/model 4. Logs or screenshots"},
        1355256430558576641: {"kind": "text", "name": "💡-ideas", "category": 1355254810303266991, "position": 2,
                              "topic": "Feature ideas for Metis – explain the problem it solves. Search first."},
        "new:skills-and-mcp": {"kind": "forum", "name": "🧩-skills-and-mcp", "category": 1355254810303266991,
                               "position": 3,
                               "topic": "Share skills, MCP servers, automations and workflows you built for Metis."},
        1399207269647782011: {"kind": "text", "name": "🧠-models", "category": 1355254810303266991, "position": 4,
                              "topic": "Models, providers, local LLMs and benchmarks."},
        1409973661422583849: {"kind": "text", "name": "🚀-showcase", "category": 1355254810303266991,
                              "position": 5, "topic": "Show what you built with Metis."},
        1361465350423707698: {"kind": "text", "name": "🎫-support-ticket", "category": 1355254810303266991,
                              "position": 6},
        # COMMUNITY
        1355254327572435184: {"kind": "text", "name": "💭-general", "category": 1355257843493634068, "position": 0},
        1355256996915314769: {"kind": "text", "name": "💻-dev-talk", "category": 1355257843493634068,
                              "position": 1, "topic": "Coding, tooling and dev chat."},
        1355258623949017309: {"kind": "text", "name": "🎭-off-topic", "category": 1355257843493634068,
                              "position": 2},
        1355257976910516366: {"kind": "text", "name": "😂-memes", "category": 1355257843493634068, "position": 3},
        1361479442194763776: {"kind": "text", "name": "🤖-bot-commands", "category": 1355257843493634068,
                              "position": 4},
        1355258086255759673: {"kind": "voice", "name": "🔊 Lounge", "category": 1355257843493634068, "position": 5},
        1355258532039102545: {"kind": "stage", "name": "🎙 Office Hours", "category": 1355257843493634068,
                              "position": 6},
        # STAFF
        1355255729216422140: {"kind": "text", "name": "🔒-staff-notes", "category": 1355255635826049134,
                              "position": 0},
        1356317489763717245: {"kind": "text", "name": "💬-team-chat", "category": 1355255635826049134,
                              "position": 1},
        1361467352075473098: {"kind": "text", "name": "🧾-logs", "category": 1355255635826049134, "position": 2},
        1361468095952195604: {"kind": "text", "name": "🧾-ticket-transcripts", "category": 1355255635826049134,
                              "position": 3},
        1355888708968255548: {"kind": "text", "name": "🤖-bot-testing", "category": 1355255635826049134,
                              "position": 4},
        1356317506544996485: {"kind": "text", "name": "🗑️-trash", "category": 1355255635826049134, "position": 5},
        # POINTER ARCHIVE (permissions synced to the category)
        1355256026189926470: {"kind": "text", "name": "📦-pointer-bug-reports", "category": ARCHIVE_CATEGORY_ID,
                              "position": 0},
        1355256615573655572: {"kind": "text", "name": "📦-pointer-themes", "category": ARCHIVE_CATEGORY_ID,
                              "position": 1},
        1355254647996284949: {"kind": "text", "name": "📦-pointer-polls", "category": ARCHIVE_CATEGORY_ID,
                              "position": 2},
        1355294905098043482: {"kind": "text", "name": "📦-pointer-sneak-peeks", "category": ARCHIVE_CATEGORY_ID,
                              "position": 3},
        1399524911026016316: {"kind": "text", "name": "📦-pointer-self-promo", "category": ARCHIVE_CATEGORY_ID,
                              "position": 4},
        1355258423003844658: {"kind": "text", "name": "📦-pointer-events", "category": ARCHIVE_CATEGORY_ID,
                              "position": 5},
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
    all_ids = cat_ids + chan_ids
    if len(all_ids) != len(set(all_ids)):
        problems.append("duplicate IDs in PLAN")
    if sorted(c["position"] for c in PLAN["categories"].values()) != list(range(len(cat_ids))):
        problems.append("category positions are not 0..n-1")
    for key, spec in PLAN["channels"].items():
        if spec["category"] not in PLAN["categories"]:
            problems.append(f"{key}: target category {spec['category']} not in PLAN")
        if spec["kind"] not in _KIND_TYPES or spec["kind"] == "category":
            problems.append(f"{key}: bad kind {spec['kind']}")
        if "topic" in spec and spec["kind"] not in ("text", "forum"):
            problems.append(f"{key}: topic on a {spec['kind']} channel")
        if isinstance(key, str) and not key.startswith("new:"):
            problems.append(f"{key}: string keys must start with 'new:'")
    for cat in PLAN["categories"]:
        positions = sorted(v["position"] for v in PLAN["channels"].values() if v["category"] == cat)
        if positions != list(range(len(positions))):
            problems.append(f"category {cat}: channel positions are not 0..n-1")
    for uid in UNTOUCHED_IDS | {EVENTS_CATEGORY_ID}:
        if uid in all_ids:
            problems.append(f"{uid} must not be in PLAN")
    if ARCHIVE_CATEGORY_ID not in PLAN["categories"]:
        problems.append("archive category missing")
    return problems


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

    # ------------------------------------------------------------- analysis
    def _analyse(self, guild: discord.Guild) -> Tuple[List[str], List[str]]:
        """Dry-run lines and warnings."""
        lines: List[str] = []
        warnings: List[str] = []
        me = guild.me
        if me is not None:
            perms = me.guild_permissions
            for p in ("manage_channels", "manage_guild", "manage_roles"):
                if not getattr(perms, p):
                    warnings.append(f"Bot lacks the '{p}' permission.")
        if "COMMUNITY" not in guild.features:
            warnings.append("Server is not a Community server: new forums will be created as text channels.")
        lines.append(f"Server name: {guild.name!r} -> {PLAN['name']!r}")
        lines.append("")
        cats, chans = ordered_layout()
        for cat_id in cats:
            spec = PLAN["categories"][cat_id]
            cat = guild.get_channel(cat_id)
            if cat is None:
                warnings.append(f"Category {cat_id} ({spec['name']}) not found.")
                lines.append(f"[cat] {cat_id}: MISSING -> {spec['name']!r} @ {spec['position']}")
                continue
            if not isinstance(cat, discord.CategoryChannel):
                warnings.append(f"{cat_id} is a {cat.type}, expected a category.")
            lines.append(f"[cat] {cat.name!r} -> {spec['name']!r} @ {spec['position']}"
                         + ("  (archive: @everyone read-only)" if cat_id == ARCHIVE_CATEGORY_ID else ""))
            for key in [k for k in chans if PLAN["channels"][k]["category"] == cat_id]:
                cs = PLAN["channels"][key]
                if isinstance(key, str):
                    existing = discord.utils.get(cat.channels, name=cs["name"])
                    action = "REUSE existing" if existing else "CREATE"
                    lines.append(f"    + {action} {cs['kind']} {cs['name']!r} @ {cs['position']}")
                    continue
                ch = guild.get_channel(key)
                if ch is None:
                    warnings.append(f"Channel {key} ({cs['name']}) not found – will be skipped.")
                    lines.append(f"    ! {key}: MISSING")
                    continue
                if ch.type not in _KIND_TYPES[cs["kind"]]:
                    warnings.append(f"{key} {ch.name!r} is {ch.type}, PLAN expects {cs['kind']}.")
                old_parent = ch.category.name if ch.category else "(none)"
                change = []
                if ch.name != cs["name"]:
                    change.append(f"name {ch.name!r} -> {cs['name']!r}")
                if "topic" in cs and getattr(ch, "topic", None) != cs["topic"]:
                    change.append("topic")
                if ch.category_id != cat_id:
                    change.append(f"move from {old_parent!r}")
                lines.append(f"    - {cs['name']!r} @ {cs['position']}: " + (", ".join(change) or "position only"))
        lines.append("")
        events = guild.get_channel(EVENTS_CATEGORY_ID)
        if events is not None:
            leftovers = [c for c in events.channels if c.id not in PLAN["channels"]]
            if leftovers:
                warnings.append("Events category keeps unplanned channels and will NOT be deleted: "
                                + ", ".join(f"{c.name} ({c.id})" for c in leftovers))
                lines.append("[cat] Events: kept (not empty after migration)")
            else:
                lines.append("[cat] Events: deleted after the move (snapshotted for rollback)")
        else:
            lines.append("[cat] Events: not found (nothing to delete)")
        planned = set(PLAN["categories"]) | {k for k in PLAN["channels"] if isinstance(k, int)}
        others = [c for c in guild.channels if c.id not in planned and c.id != EVENTS_CATEGORY_ID]
        if others:
            lines.append("")
            lines.append("Untouched (not in PLAN):")
            for c in sorted(others, key=lambda c: (c.position, c.id)):
                lines.append(f"    = {c.name!r} ({c.id}, {c.type})")
        return lines, warnings

    # -------------------------------------------------------------- commands
    @migration_group.command(name="status", description="Show migration state")
    async def status(self, interaction: discord.Interaction):
        state = self._load_state()
        snap = "yes" if LATEST_SNAPSHOT.exists() else "no"
        _, warnings = self._analyse(interaction.guild)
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
        lines, warnings = self._analyse(interaction.guild)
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

    # ----------------------------------------------------------------- apply
    async def _apply(self, interaction: discord.Interaction) -> Checklist:
        guild = interaction.guild
        steps = ["Snapshot", "Create new channels", "Rename / topics", "Positions & categories",
                 "Archive permissions", "Server name", "Remove empty Events category"]
        cl = Checklist(interaction, "Metis migration", steps)
        await cl.update()
        http = guild._state.http
        cats, chans = ordered_layout()

        # 1. Snapshot ---------------------------------------------------------
        step = steps[0]
        await cl.update(step, "🔄")
        ts = _now_ts()
        touched = list(PLAN["categories"]) + [k for k in PLAN["channels"] if isinstance(k, int)] + [EVENTS_CATEGORY_ID]
        snapshot = {"timestamp": ts, "guild_id": guild.id, "guild_name": guild.name,
                    "channels": {}, "created": {}, "events_deleted": False}
        for cid in touched:
            ch = guild.get_channel(cid)
            if ch is not None:
                snapshot["channels"][str(cid)] = _snapshot_channel(ch)
        # Re-run after a partial apply: keep the ORIGINAL pre-migration state and the list of
        # channels we created, otherwise rollback would restore a half-migrated layout.
        try:
            prior = json.loads(LATEST_SNAPSHOT.read_text(encoding="utf-8")) if LATEST_SNAPSHOT.exists() else None
        except Exception:
            prior = None
        if prior and prior.get("guild_id") == guild.id and not prior.get("rolled_back"):
            snapshot["base_timestamp"] = prior.get("base_timestamp") or prior.get("timestamp")
            snapshot["guild_name"] = prior.get("guild_name") or snapshot["guild_name"]
            snapshot["channels"].update(prior.get("channels") or {})
            snapshot["created"].update(prior.get("created") or {})
            snapshot["events_deleted"] = bool(prior.get("events_deleted"))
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

        # 2. Create new channels ----------------------------------------------
        step = steps[1]
        await cl.update(step, "🔄")
        created_ids: Dict[str, int] = {}
        community = "COMMUNITY" in guild.features
        for key in [k for k in chans if isinstance(k, str)]:
            spec = PLAN["channels"][key]
            category = guild.get_channel(spec["category"])
            if not isinstance(category, discord.CategoryChannel):
                cl.error(f"{spec['name']}: target category {spec['category']} missing – not created")
                continue
            existing = discord.utils.get(category.channels, name=spec["name"])
            if existing is not None:
                created_ids[key] = existing.id  # idempotent re-run; not marked as created
                continue
            try:
                if spec["kind"] == "forum" and community:
                    ch = await guild.create_forum(spec["name"], topic=spec.get("topic"), category=category,
                                                  reason=REASON)
                else:
                    if spec["kind"] == "forum":
                        cl.error(f"{spec['name']}: no COMMUNITY feature, created as text channel")
                    ch = await guild.create_text_channel(spec["name"], topic=spec.get("topic"), category=category,
                                                         reason=REASON)
                created_ids[key] = ch.id
                snapshot["created"][key] = ch.id
                save_snapshot()
            except discord.HTTPException as e:
                cl.error(f"Create {spec['name']}: {e}")
        await cl.update(step, "✅" if len(created_ids) == sum(isinstance(k, str) for k in chans) else "⚠️",
                        f"{len(snapshot['created'])} created")

        # 3. One name/topic edit per channel ----------------------------------
        step = steps[2]
        await cl.update(step, "🔄")
        edited = 0
        items = [(cid, PLAN["categories"][cid]) for cid in cats] + \
                [(k, PLAN["channels"][k]) for k in chans if isinstance(k, int)]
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
            if not kwargs:
                continue
            try:
                await ch.edit(reason=REASON, **kwargs)
                edited += 1
            except discord.HTTPException as e:
                cl.error(f"Edit {spec['name']} ({cid}): {e}")
            if i % 6 == 0:
                await cl.update(step, note=f"{i}/{len(items)}")
        await cl.update(step, "✅", f"{edited} edited")

        # 4. One bulk position/parent update ----------------------------------
        step = steps[3]
        await cl.update(step, "🔄")
        payload = []
        for cid in cats:
            if guild.get_channel(cid) is not None:
                payload.append({"id": cid, "position": PLAN["categories"][cid]["position"]})
        for pos, key in enumerate(chans):
            cid = created_ids.get(key) if isinstance(key, str) else key
            if cid is None or guild.get_channel(cid) is None:
                continue
            payload.append({"id": cid, "position": pos, "parent_id": PLAN["channels"][key]["category"],
                            "lock_permissions": False})
        try:
            await http.bulk_channel_update(guild.id, payload, reason=REASON)
            await cl.update(step, "✅", f"{len(payload)} entries")
        except discord.HTTPException as e:
            cl.error(f"Bulk position update: {e}")
            await cl.update(step, "❌")

        # 5. Archive permissions + sync ---------------------------------------
        step = steps[4]
        await cl.update(step, "🔄")
        archive = guild.get_channel(ARCHIVE_CATEGORY_ID)
        if isinstance(archive, discord.CategoryChannel):
            try:
                ow = archive.overwrites_for(guild.default_role)
                for perm in ARCHIVE_DENY:
                    setattr(ow, perm, False)
                await archive.set_permissions(guild.default_role, overwrite=ow, reason=REASON)
                sync_payload = []
                for pos, key in enumerate(chans):
                    if isinstance(key, int) and PLAN["channels"][key]["category"] == ARCHIVE_CATEGORY_ID \
                            and guild.get_channel(key) is not None:
                        sync_payload.append({"id": key, "position": pos, "parent_id": ARCHIVE_CATEGORY_ID,
                                             "lock_permissions": True})
                if sync_payload:
                    await http.bulk_channel_update(guild.id, sync_payload, reason=REASON)
                await cl.update(step, "✅", f"{len(sync_payload)} synced")
            except discord.HTTPException as e:
                cl.error(f"Archive permissions: {e}")
                await cl.update(step, "❌")
        else:
            cl.error("Archive category not found")
            await cl.update(step, "❌")

        # 6. Server name -------------------------------------------------------
        step = steps[5]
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

        # 7. Events category ---------------------------------------------------
        step = steps[6]
        await cl.update(step, "🔄")
        events = guild.get_channel(EVENTS_CATEGORY_ID)
        children = None
        if isinstance(events, discord.CategoryChannel):
            # Don't trust the gateway cache right after a raw bulk move: ask the API.
            try:
                fresh = await guild.fetch_channels()
                children = [c for c in fresh if getattr(c, "category_id", None) == EVENTS_CATEGORY_ID]
            except discord.HTTPException as e:
                cl.error(f"Could not re-fetch channels, Events kept: {e}")
        if events is None:
            await cl.update(step, "✅", "not present")
        elif not isinstance(events, discord.CategoryChannel):
            cl.error(f"{EVENTS_CATEGORY_ID} is a {events.type}, not a category – not deleted")
            await cl.update(step, "❌")
        elif children is None or children or events.channels:
            n = len(children) if children is not None else "?"
            await cl.update(step, "⚠️", f"kept – still contains {n} channel(s)")
        else:
            try:
                await events.delete(reason=REASON)
                snapshot["events_deleted"] = True
                save_snapshot()
                await cl.update(step, "✅", "deleted")
            except discord.HTTPException as e:
                cl.error(f"Delete Events: {e}")
                await cl.update(step, "❌")
        return cl

    # -------------------------------------------------------------- rollback
    async def _rollback(self, interaction: discord.Interaction) -> Checklist:
        guild = interaction.guild
        steps = ["Load snapshot", "Recreate Events category", "Names / topics / permissions",
                 "Positions & categories", "Remove created channels", "Server name"]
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
        await cl.update(step, "✅", f"{snap.get('timestamp')} · {len(channels)} items")

        # Recreate Events --------------------------------------------------------
        step = steps[1]
        await cl.update(step, "🔄")
        parent_map: Dict[int, int] = {}
        ev = channels.get(str(EVENTS_CATEGORY_ID))
        if ev is None:
            await cl.update(step, "✅", "not in snapshot")
        elif guild.get_channel(EVENTS_CATEGORY_ID) is not None:
            await cl.update(step, "✅", "still exists")
        else:
            try:
                new_cat = await guild.create_category(
                    ev["name"], overwrites=_overwrites_from_snapshot(guild, ev["overwrites"]), reason=REASON)
                parent_map[EVENTS_CATEGORY_ID] = new_cat.id
                await cl.update(step, "✅", f"new id {new_cat.id}")
            except discord.HTTPException as e:
                cl.error(f"Recreate Events: {e}")
                await cl.update(step, "❌")

        # Names / topics / overwrites (one edit per channel) -----------------------
        step = steps[2]
        await cl.update(step, "🔄")
        restored = 0
        for sid, data in channels.items():
            cid = int(sid)
            if cid == EVENTS_CATEGORY_ID:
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

        # Created channels -------------------------------------------------------------
        step = steps[4]
        await cl.update(step, "🔄")
        removed, kept = 0, 0
        for key, cid in (snap.get("created") or {}).items():
            ch = guild.get_channel(int(cid))
            if ch is None:
                continue
            if await _has_content(ch):
                kept += 1
                cl.error(f"Kept {ch.name} ({cid}): it has messages/threads")
                continue
            try:
                await ch.delete(reason=REASON)
                removed += 1
            except discord.HTTPException as e:
                cl.error(f"Delete {ch.name} ({cid}): {e}")
        await cl.update(step, "✅" if not kept else "⚠️", f"{removed} removed, {kept} kept")

        # Server name -------------------------------------------------------------------
        step = steps[5]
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
