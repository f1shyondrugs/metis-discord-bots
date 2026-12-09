"""Invite tracking for the Metis community bot.

Keeps a per-guild cache of invite uses (plus vanity uses) and diffs it on every
join to work out which invite was used. Results are stored in data/invites.db.

Other cogs (welcome) can read the result of a join without racing it:

    cog = bot.get_cog("Invites")
    result = await cog.wait_for_join_result(member, timeout=3)
    # -> {"inviter_id": int|None, "source": str, "code": str|None, "fake": bool} or None
"""
from __future__ import annotations

import asyncio
import datetime as dt
import logging
import os
import sqlite3
import threading
from collections import OrderedDict
from typing import Dict, Optional, Tuple

import discord
from discord import app_commands
from discord.ext import commands

logger = logging.getLogger("metis_bot.invites")

COLOR = 0xD4D4D4
FOOTER = "Metis"
DB_PATH = os.path.join("data", "invites.db")
_RESULT_CACHE_MAX = 500


def _int_env(name: str) -> Optional[int]:
    value = (os.getenv(name) or "").strip()
    try:
        return int(value)
    except ValueError:
        return None


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _embed(title: str, description: str = "") -> discord.Embed:
    e = discord.Embed(title=title, description=description, color=COLOR, timestamp=_now())
    e.set_footer(text=FOOTER)
    return e


class InviteDB:
    """Tiny synchronous SQLite wrapper; call through asyncio.to_thread."""

    def __init__(self, path: str = DB_PATH):
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self._lock = threading.Lock()
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        with self._lock, self.conn:
            self.conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS joins (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    member_id INTEGER NOT NULL,
                    inviter_id INTEGER NULL,
                    code TEXT NULL,
                    source TEXT NOT NULL DEFAULT 'unknown',
                    joined_at TEXT NOT NULL,
                    left_at TEXT NULL,
                    fake INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS idx_joins_guild_member ON joins (guild_id, member_id);
                CREATE INDEX IF NOT EXISTS idx_joins_guild_inviter ON joins (guild_id, inviter_id);
                CREATE TABLE IF NOT EXISTS invite_bonus (
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    bonus INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (guild_id, user_id)
                );
                """
            )

    def add_join(self, guild_id, member_id, inviter_id, code, source, fake) -> None:
        with self._lock, self.conn:
            self.conn.execute(
                "INSERT INTO joins (guild_id, member_id, inviter_id, code, source, joined_at, fake) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (guild_id, member_id, inviter_id, code, source, _now().isoformat(), int(bool(fake))),
            )

    def mark_left(self, guild_id, member_id) -> Optional[sqlite3.Row]:
        with self._lock, self.conn:
            row = self.conn.execute(
                "SELECT * FROM joins WHERE guild_id=? AND member_id=? ORDER BY id DESC LIMIT 1",
                (guild_id, member_id),
            ).fetchone()
            if row is not None and row["left_at"] is None:
                self.conn.execute("UPDATE joins SET left_at=? WHERE id=?", (_now().isoformat(), row["id"]))
            return row

    def latest(self, guild_id, member_id) -> Optional[sqlite3.Row]:
        with self._lock:
            return self.conn.execute(
                "SELECT * FROM joins WHERE guild_id=? AND member_id=? ORDER BY id DESC LIMIT 1",
                (guild_id, member_id),
            ).fetchone()

    def stats(self, guild_id, user_id) -> Dict[str, int]:
        with self._lock:
            r = self.conn.execute(
                """
                SELECT
                  COALESCE(SUM(CASE WHEN left_at IS NULL AND fake=0 THEN 1 ELSE 0 END), 0) AS regular,
                  COALESCE(SUM(CASE WHEN left_at IS NOT NULL THEN 1 ELSE 0 END), 0) AS left_count,
                  COALESCE(SUM(CASE WHEN left_at IS NULL AND fake=1 THEN 1 ELSE 0 END), 0) AS fake,
                  COUNT(*) AS total
                FROM joins WHERE guild_id=? AND inviter_id=?
                """,
                (guild_id, user_id),
            ).fetchone()
            b = self.conn.execute(
                "SELECT bonus FROM invite_bonus WHERE guild_id=? AND user_id=?", (guild_id, user_id)
            ).fetchone()
        bonus = int(b["bonus"]) if b else 0
        regular = int(r["regular"])
        return {
            "regular": regular,
            "left": int(r["left_count"]),
            "fake": int(r["fake"]),
            "joins": int(r["total"]),
            "bonus": bonus,
            "total": regular + bonus,
        }

    def leaderboard(self, guild_id, limit=10):
        with self._lock:
            rows = self.conn.execute(
                "SELECT inviter_id AS uid, SUM(CASE WHEN left_at IS NULL AND fake=0 THEN 1 ELSE 0 END) AS regular "
                "FROM joins WHERE guild_id=? AND inviter_id IS NOT NULL GROUP BY inviter_id",
                (guild_id,),
            ).fetchall()
            bonus_rows = self.conn.execute(
                "SELECT user_id AS uid, bonus FROM invite_bonus WHERE guild_id=?", (guild_id,)
            ).fetchall()
        scores: Dict[int, list] = {}
        for r in rows:
            scores.setdefault(int(r["uid"]), [0, 0])[0] = int(r["regular"] or 0)
        for r in bonus_rows:
            scores.setdefault(int(r["uid"]), [0, 0])[1] = int(r["bonus"] or 0)
        ranked = sorted(
            ((uid, reg + bon, reg, bon) for uid, (reg, bon) in scores.items()),
            key=lambda x: (-x[1], -x[2], x[0]),
        )
        return [x for x in ranked if x[1] != 0 or x[2] != 0][:limit]

    def add_bonus(self, guild_id, user_id, amount) -> int:
        with self._lock, self.conn:
            self.conn.execute(
                "INSERT INTO invite_bonus (guild_id, user_id, bonus) VALUES (?, ?, ?) "
                "ON CONFLICT(guild_id, user_id) DO UPDATE SET bonus = bonus + excluded.bonus",
                (guild_id, user_id, amount),
            )
            row = self.conn.execute(
                "SELECT bonus FROM invite_bonus WHERE guild_id=? AND user_id=?", (guild_id, user_id)
            ).fetchone()
        return int(row["bonus"]) if row else 0

    def close(self):
        try:
            self.conn.close()
        except Exception:
            pass


class Invites(commands.Cog):
    """Tracks which invite every member joined through."""

    invites_group = app_commands.Group(name="invites", description="Invite tracking", guild_only=True)

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.db = InviteDB()
        self.fake_days = _int_env("INVITE_FAKE_DAYS") or 7
        self.log_channel_id = _int_env("INVITE_LOG_CHANNEL_ID")
        # guild_id -> {code: (uses, inviter_id)}
        self.cache: Dict[int, Dict[str, Tuple[int, Optional[int]]]] = {}
        self.vanity_uses: Dict[int, Optional[int]] = {}
        self._forbidden_warned: set = set()
        self._guild_locks: Dict[int, asyncio.Lock] = {}
        self.last_result: "OrderedDict[Tuple[int, int], dict]" = OrderedDict()
        self._events: Dict[Tuple[int, int], asyncio.Event] = {}

    def cog_unload(self):
        self.db.close()

    # ------------------------------------------------------------------ cache
    def _lock_for(self, guild_id: int) -> asyncio.Lock:
        lock = self._guild_locks.get(guild_id)
        if lock is None:
            lock = self._guild_locks[guild_id] = asyncio.Lock()
        return lock

    async def _fetch_state(self, guild: discord.Guild):
        """Returns (invite_map, vanity_uses) or (None, None) when not permitted."""
        invites: Optional[Dict[str, Tuple[int, Optional[int]]]] = None
        vanity: Optional[int] = None
        try:
            fetched = await guild.invites()
            invites = {i.code: (i.uses or 0, i.inviter.id if i.inviter else None) for i in fetched}
        except discord.Forbidden:
            if guild.id not in self._forbidden_warned:
                self._forbidden_warned.add(guild.id)
                logger.warning(
                    "Missing 'Manage Server' permission in %s (%s) - invite tracking disabled there",
                    guild.name, guild.id,
                )
        except discord.HTTPException as e:
            logger.warning("Could not fetch invites for %s: %s", guild.id, e)
        if "VANITY_URL" in guild.features:
            try:
                v = await guild.vanity_invite()
                vanity = (v.uses or 0) if v else None
            except (discord.Forbidden, discord.HTTPException):
                vanity = None
        return invites, vanity

    async def _refresh_guild(self, guild: discord.Guild):
        async with self._lock_for(guild.id):
            invites, vanity = await self._fetch_state(guild)
            if invites is not None:
                self.cache[guild.id] = invites
            self.vanity_uses[guild.id] = vanity

    @commands.Cog.listener()
    async def on_ready(self):
        try:
            for guild in self.bot.guilds:
                await self._refresh_guild(guild)
            logger.info("Invite cache ready for %d guild(s)", len(self.cache))
        except Exception:
            logger.exception("Invite cache warm-up failed")

    @commands.Cog.listener()
    async def on_guild_join(self, guild: discord.Guild):
        try:
            await self._refresh_guild(guild)
        except Exception:
            logger.exception("Invite cache refresh on guild join failed")

    @commands.Cog.listener()
    async def on_invite_create(self, invite: discord.Invite):
        try:
            if invite.guild is None:
                return
            self.cache.setdefault(invite.guild.id, {})[invite.code] = (
                invite.uses or 0,
                invite.inviter.id if invite.inviter else None,
            )
        except Exception:
            logger.exception("on_invite_create failed")

    @commands.Cog.listener()
    async def on_invite_delete(self, invite: discord.Invite):
        try:
            if invite.guild is None:
                return
            # Keep a deleted invite briefly if it might be the one just consumed by a join
            # (max-uses invites are deleted right as they are used). The join diff then
            # sees it "disappear". Removing it here would lose that signal, so we delay.
            gid, code = invite.guild.id, invite.code

            async def _drop():
                await asyncio.sleep(10)
                self.cache.get(gid, {}).pop(code, None)

            asyncio.create_task(_drop())
        except Exception:
            logger.exception("on_invite_delete failed")

    # --------------------------------------------------------------- joins
    def _event(self, key) -> asyncio.Event:
        ev = self._events.get(key)
        if ev is None:
            ev = self._events[key] = asyncio.Event()
        return ev

    def _store_result(self, key, result: dict):
        self.last_result[key] = result
        self.last_result.move_to_end(key)
        while len(self.last_result) > _RESULT_CACHE_MAX:
            old, _ = self.last_result.popitem(last=False)
            self._events.pop(old, None)
        self._event(key).set()

    async def wait_for_join_result(self, member: discord.Member, timeout: float = 3) -> Optional[dict]:
        """Wait (up to timeout s) for the join diff of this member; None if not available."""
        key = (member.guild.id, member.id)
        if key in self.last_result and self._event(key).is_set():
            return self.last_result[key]
        try:
            await asyncio.wait_for(self._event(key).wait(), timeout=timeout)
        except asyncio.TimeoutError:
            return None
        return self.last_result.get(key)

    async def get_inviter(self, guild_id: int, member_id: int) -> Tuple[Optional[int], str]:
        row = await asyncio.to_thread(self.db.latest, guild_id, member_id)
        if row is None:
            return None, "unknown"
        return (int(row["inviter_id"]) if row["inviter_id"] else None), row["source"]

    def _resolve(self, guild_id, old: Dict[str, Tuple[int, Optional[int]]], new: Dict[str, Tuple[int, Optional[int]]],
                 old_vanity, new_vanity):
        increased = [code for code, (uses, _) in new.items() if uses > old.get(code, (0, None))[0]]
        if len(increased) == 1:
            code = increased[0]
            return new[code][1], code, "invite"
        if not increased:
            gone = [code for code in old if code not in new]
            if len(gone) == 1:
                code = gone[0]
                return old[code][1], code, "invite"
        if old_vanity is not None and new_vanity is not None and new_vanity > old_vanity:
            return None, None, "vanity"
        return None, None, "unknown"

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        key = (member.guild.id, member.id)
        result = {"inviter_id": None, "source": "unknown", "code": None, "fake": False}
        try:
            guild = member.guild
            age_days = (_now() - member.created_at).total_seconds() / 86400
            result["fake"] = age_days < self.fake_days
            if member.bot:
                result["source"] = "oauth"
                async with self._lock_for(guild.id):
                    invites, vanity = await self._fetch_state(guild)
                    if invites is not None:
                        self.cache[guild.id] = invites
                    self.vanity_uses[guild.id] = vanity
            else:
                async with self._lock_for(guild.id):
                    old = dict(self.cache.get(guild.id, {}))
                    old_vanity = self.vanity_uses.get(guild.id)
                    invites, vanity = await self._fetch_state(guild)
                    if invites is not None:
                        inviter_id, code, source = self._resolve(guild.id, old, invites, old_vanity, vanity)
                        self.cache[guild.id] = invites
                    else:
                        inviter_id, code, source = None, None, (
                            "vanity" if old_vanity is not None and vanity is not None and vanity > old_vanity
                            else "unknown")
                    self.vanity_uses[guild.id] = vanity
                result.update(inviter_id=inviter_id, code=code, source=source)
            await asyncio.to_thread(
                self.db.add_join, guild.id, member.id, result["inviter_id"], result["code"],
                result["source"], result["fake"],
            )
        except Exception:
            logger.exception("Invite tracking failed for member %s", member.id)
        finally:
            self._store_result(key, result)
        try:
            await self._log_join(member, result)
        except Exception:
            logger.exception("Invite join log failed")

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member):
        try:
            row = await asyncio.to_thread(self.db.mark_left, member.guild.id, member.id)
            await self._log_leave(member, row)
        except Exception:
            logger.exception("Invite leave handling failed for member %s", member.id)

    # ----------------------------------------------------------------- logs
    def _log_channel(self, guild: discord.Guild):
        if not self.log_channel_id:
            return None
        ch = guild.get_channel(self.log_channel_id) or self.bot.get_channel(self.log_channel_id)
        return ch if isinstance(ch, discord.abc.Messageable) else None

    async def _log_join(self, member: discord.Member, result: dict):
        ch = self._log_channel(member.guild)
        if ch is None:
            return
        e = _embed("Member joined", f"{member.mention} (`{member}` · `{member.id}`)")
        if result["inviter_id"]:
            e.add_field(name="Invited by", value=f"<@{result['inviter_id']}>", inline=True)
        e.add_field(name="Source", value=result["source"] + (f" · `{result['code']}`" if result["code"] else ""),
                    inline=True)
        e.add_field(name="Account created", value=discord.utils.format_dt(member.created_at, "R"), inline=True)
        if result["fake"]:
            e.add_field(name="⚠ Flag", value=f"Account younger than {self.fake_days} days (counted as fake)",
                        inline=False)
        e.set_thumbnail(url=member.display_avatar.url)
        await ch.send(embed=e, allowed_mentions=discord.AllowedMentions.none())

    async def _log_leave(self, member: discord.Member, row):
        ch = self._log_channel(member.guild)
        if ch is None:
            return
        e = _embed("Member left", f"{member.mention} (`{member}` · `{member.id}`)")
        if row is not None:
            inviter = f"<@{row['inviter_id']}>" if row["inviter_id"] else row["source"]
            e.add_field(name="Originally invited by", value=inviter, inline=True)
            try:
                joined = dt.datetime.fromisoformat(row["joined_at"])
                e.add_field(name="Joined", value=discord.utils.format_dt(joined, "R"), inline=True)
            except Exception:
                pass
        e.set_thumbnail(url=member.display_avatar.url)
        await ch.send(embed=e, allowed_mentions=discord.AllowedMentions.none())

    # ------------------------------------------------------------- commands
    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        if isinstance(error, app_commands.MissingPermissions):
            msg = "You need the **Manage Server** permission for this."
        else:
            logger.error("Invites command error", exc_info=error)
            msg = "Something went wrong. The error was logged."
        try:
            if interaction.response.is_done():
                await interaction.followup.send(msg, ephemeral=True)
            else:
                await interaction.response.send_message(msg, ephemeral=True)
        except Exception:
            pass

    @invites_group.command(name="stats", description="Show invite stats for you or another user")
    @app_commands.describe(user="Whose invites to show (default: you)")
    async def stats(self, interaction: discord.Interaction, user: Optional[discord.User] = None):
        user = user or interaction.user
        s = await asyncio.to_thread(self.db.stats, interaction.guild_id, user.id)
        e = _embed(f"Invites · {getattr(user, 'display_name', user.name)}",
                   f"**{s['total']}** invites")
        e.add_field(
            name="Breakdown",
            value=(f"✅ Regular: **{s['regular']}**\n"
                   f"🚪 Left: **{s['left']}**\n"
                   f"⚠ Fake: **{s['fake']}**\n"
                   f"🎁 Bonus: **{s['bonus']}**"),
            inline=False,
        )
        e.set_thumbnail(url=user.display_avatar.url)
        await interaction.response.send_message(embed=e)

    @invites_group.command(name="leaderboard", description="Top 10 inviters")
    async def leaderboard(self, interaction: discord.Interaction):
        rows = await asyncio.to_thread(self.db.leaderboard, interaction.guild_id, 10)
        if not rows:
            await interaction.response.send_message(embed=_embed("Invite leaderboard", "No invites tracked yet."))
            return
        medals = {1: "🥇", 2: "🥈", 3: "🥉"}
        lines = []
        for i, (uid, total, regular, bonus) in enumerate(rows, 1):
            extra = f" ({regular} regular + {bonus} bonus)" if bonus else ""
            lines.append(f"{medals.get(i, f'`#{i}`')} <@{uid}> · **{total}**{extra}")
        await interaction.response.send_message(
            embed=_embed("Invite leaderboard", "\n".join(lines)),
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @invites_group.command(name="who", description="Who invited this member?")
    @app_commands.describe(member="The member to look up")
    async def who(self, interaction: discord.Interaction, member: discord.Member):
        row = await asyncio.to_thread(self.db.latest, interaction.guild_id, member.id)
        if row is None:
            desc = f"No join recorded for {member.mention} (joined before tracking started)."
        elif row["inviter_id"]:
            desc = f"{member.mention} was invited by <@{row['inviter_id']}>" + (
                f" with `{row['code']}`." if row["code"] else ".")
        elif row["source"] == "vanity":
            desc = f"{member.mention} joined through the vanity URL."
        elif row["source"] == "oauth":
            desc = f"{member.mention} was added via OAuth."
        else:
            desc = f"Couldn't determine how {member.mention} joined."
        e = _embed("Invite lookup", desc)
        if row is not None:
            try:
                e.add_field(name="Joined",
                            value=discord.utils.format_dt(dt.datetime.fromisoformat(row["joined_at"]), "R"))
            except Exception:
                pass
            if row["fake"]:
                e.add_field(name="Flag", value="Counted as fake (young account)")
        await interaction.response.send_message(embed=e, allowed_mentions=discord.AllowedMentions.none())

    @invites_group.command(name="bonus", description="Add (or remove with a negative number) bonus invites")
    @app_commands.describe(user="Who gets the bonus", amount="Bonus invites to add (negative to remove)")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def bonus(self, interaction: discord.Interaction, user: discord.User,
                    amount: app_commands.Range[int, -100000, 100000]):
        new = await asyncio.to_thread(self.db.add_bonus, interaction.guild_id, user.id, amount)
        await interaction.response.send_message(
            embed=_embed("Bonus invites updated",
                         f"{'Added' if amount >= 0 else 'Removed'} **{abs(amount)}** bonus invites "
                         f"{'to' if amount >= 0 else 'from'} {user.mention}. Bonus is now **{new}**."),
            allowed_mentions=discord.AllowedMentions.none(),
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(Invites(bot))
