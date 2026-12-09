"""Welcome + boost cards for the Metis community server.

Port of the old LOTB welcome cog onto utils.cards. Env (all optional):
  WELCOME_CHANNEL_ID   channel for welcome cards
  BOOST_CHANNEL_ID     channel for boost cards (falls back to WELCOME_CHANNEL_ID)
  BOOST_ROLE_ID        role that marks boosters (falls back to the guild's premium subscriber role)
  BOOST_ANIMATED       "true" (default) renders an animated GIF boost card
  SERVER_DISPLAY_NAME  name printed on cards (default "Metis")
  BOOSTER_ROLE_ID      extra role granted to new boosters
  RULES_CHANNEL_ID / HELP_CHANNEL_ID  mentioned in the welcome message
"""
from __future__ import annotations

import asyncio
import io
import logging
import os
import time
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

from utils.cards import clean_name, render_boost_card, render_welcome_card

logger = logging.getLogger("metis_bot.welcome")

MAX_UPLOAD = 8 * 1024 * 1024
BOOST_DEDUPE_SECONDS = 60


def _int_env(name: str) -> Optional[int]:
    try:
        return int((os.getenv(name) or "").strip())
    except ValueError:
        return None


def _bool_env(name: str, default: bool) -> bool:
    value = (os.getenv(name) or "").strip().lower()
    if not value:
        return default
    return value in ("1", "true", "yes", "on")


async def _avatar_bytes(user) -> Optional[bytes]:
    try:
        return await user.display_avatar.replace(size=512, static_format="png").read()
    except Exception as e:  # network / CDN failure -> card uses a letter fallback
        logger.warning("Avatar download failed for %s: %s", getattr(user, "id", "?"), e)
        return None


class Welcome(commands.Cog):
    """Welcome cards on join, boost cards on boost."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.welcome_channel_id = _int_env("WELCOME_CHANNEL_ID")
        self.boost_channel_id = _int_env("BOOST_CHANNEL_ID") or self.welcome_channel_id
        self.boost_role_id = _int_env("BOOST_ROLE_ID")
        self.booster_role_id = _int_env("BOOSTER_ROLE_ID")
        self.rules_channel_id = _int_env("RULES_CHANNEL_ID")
        self.help_channel_id = _int_env("HELP_CHANNEL_ID")
        self.animated = _bool_env("BOOST_ANIMATED", True)
        self.server_name = (os.getenv("SERVER_DISPLAY_NAME") or "Metis").strip() or "Metis"
        self._recent_boosts: dict = {}

    # ---------------------------------------------------------------- helpers
    def _channel(self, guild: discord.Guild, channel_id: Optional[int]):
        if not channel_id:
            return None
        ch = guild.get_channel(channel_id) or self.bot.get_channel(channel_id)
        return ch if isinstance(ch, discord.abc.Messageable) else None

    def _upload_limit(self, guild: Optional[discord.Guild]) -> int:
        limit = getattr(guild, "filesize_limit", MAX_UPLOAD) or MAX_UPLOAD
        return min(MAX_UPLOAD, limit)

    def _welcome_text(self, member: discord.abc.User) -> str:
        text = f"👋 Welcome to **{self.server_name}**, {member.mention}!"
        hints = []
        if self.rules_channel_id:
            hints.append(f"Start in <#{self.rules_channel_id}>")
        if self.help_channel_id:
            hints.append(f"questions go to <#{self.help_channel_id}>")
        if hints:
            text += " " + ", ".join(hints) + "."
        return text

    def _boost_text(self, member: discord.abc.User) -> str:
        return f"💎 {member.mention} just boosted **{self.server_name}**! Welcome to the pantheon."

    def _boost_role(self, guild: discord.Guild) -> Optional[discord.Role]:
        if self.boost_role_id:
            role = guild.get_role(self.boost_role_id)
            if role:
                return role
        return guild.premium_subscriber_role

    @staticmethod
    def _booster_number(guild: discord.Guild, member: discord.Member) -> Optional[int]:
        subs = [m for m in guild.premium_subscribers if m.premium_since]
        subs.sort(key=lambda m: m.premium_since)
        for i, m in enumerate(subs, 1):
            if m.id == member.id:
                return i
        return len(subs) + 1 if member.premium_since is None else None

    @staticmethod
    def _since(member) -> str:
        ts = getattr(member, "premium_since", None) or discord.utils.utcnow()
        return ts.strftime("%b %Y")

    async def _welcome_file(self, member) -> discord.File:
        inviter_name = None
        invites = self.bot.get_cog("Invites")
        if invites is not None and isinstance(member, discord.Member):
            try:
                result = await invites.wait_for_join_result(member, timeout=3)
                if result and result.get("inviter_id"):
                    inviter = member.guild.get_member(result["inviter_id"])
                    if inviter is not None:
                        inviter_name = clean_name(inviter.display_name)
            except Exception:
                logger.exception("Could not read invite result")
        guild = getattr(member, "guild", None)
        member_number = (guild.member_count if guild and guild.member_count else 1)
        avatar = await _avatar_bytes(member)
        data = await asyncio.to_thread(
            render_welcome_card, avatar, member.display_name, member_number, inviter_name, self.server_name,
        )
        return discord.File(io.BytesIO(data), filename="welcome.png")

    async def _boost_file(self, member, *, animated: bool, locked: bool = False) -> discord.File:
        guild: discord.Guild = member.guild
        avatar = await _avatar_bytes(member)
        kwargs = dict(
            avatar_bytes=avatar,
            display_name=member.display_name,
            boost_count=guild.premium_subscription_count or 0,
            tier=guild.premium_tier or 0,
            booster_number=None if locked else self._booster_number(guild, member),
            since="" if locked else self._since(member),
            server_name=self.server_name,
            locked=locked,
        )
        limit = self._upload_limit(guild)
        if animated:
            try:
                data, ext = await asyncio.to_thread(render_boost_card, animated=True, **kwargs)
                if len(data) <= limit:
                    return discord.File(io.BytesIO(data), filename=f"boost.{ext}")
                logger.warning("Animated boost card too large (%d bytes), falling back to PNG", len(data))
            except Exception:
                logger.exception("Animated boost card failed, falling back to PNG")
        data, ext = await asyncio.to_thread(render_boost_card, animated=False, **kwargs)
        return discord.File(io.BytesIO(data), filename=f"boost.{ext}")

    # -------------------------------------------------------------- listeners
    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        if member.bot:
            return
        try:
            channel = self._channel(member.guild, self.welcome_channel_id)
            if channel is None:
                return
            file = await self._welcome_file(member)
            await channel.send(
                self._welcome_text(member), file=file,
                allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False),
            )
        except Exception:
            logger.exception("Welcome card failed for %s", member.id)

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member):
        try:
            started = before.premium_since is None and after.premium_since is not None
            role = self._boost_role(after.guild)
            if role is not None and not started:
                started = role not in before.roles and role in after.roles
            if started:
                await self.announce_boost(after)
        except Exception:
            logger.exception("Boost handling failed for %s", after.id)

    async def announce_boost(self, member: discord.Member) -> bool:
        key = (member.guild.id, member.id)
        now = time.monotonic()
        last = self._recent_boosts.get(key)
        if last is not None and now - last < BOOST_DEDUPE_SECONDS:
            return False
        self._recent_boosts[key] = now
        # prune old entries
        for k, t in list(self._recent_boosts.items()):
            if now - t > BOOST_DEDUPE_SECONDS:
                self._recent_boosts.pop(k, None)

        if self.booster_role_id:
            role = member.guild.get_role(self.booster_role_id)
            if role is not None and role not in member.roles:
                try:
                    await member.add_roles(role, reason="Server boost")
                except discord.HTTPException as e:
                    logger.warning("Could not grant booster role: %s", e)

        channel = self._channel(member.guild, self.boost_channel_id)
        if channel is None:
            return False
        file = await self._boost_file(member, animated=self.animated)
        await channel.send(
            self._boost_text(member), file=file,
            allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False),
        )
        return True

    # --------------------------------------------------------------- commands
    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        if isinstance(error, app_commands.MissingPermissions):
            msg = "Admins only."
        else:
            logger.error("Welcome command error", exc_info=error)
            msg = "Something went wrong. The error was logged."
        try:
            if interaction.response.is_done():
                await interaction.followup.send(msg, ephemeral=True)
            else:
                await interaction.response.send_message(msg, ephemeral=True)
        except Exception:
            pass

    @app_commands.command(name="testwelcome", description="Post a test welcome card (admin)")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    async def testwelcome(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        channel = self._channel(interaction.guild, self.welcome_channel_id)
        if channel is None:
            await interaction.followup.send("`WELCOME_CHANNEL_ID` is not set or not found.", ephemeral=True)
            return
        file = await self._welcome_file(interaction.user)
        await channel.send(self._welcome_text(interaction.user), file=file,
                           allowed_mentions=discord.AllowedMentions.none())
        await interaction.followup.send(f"Test welcome posted in {channel.mention}.", ephemeral=True)

    @app_commands.command(name="testboost", description="Post a test boost card (admin)")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.describe(animated="Render the animated GIF version (default: BOOST_ANIMATED)")
    async def testboost(self, interaction: discord.Interaction, animated: Optional[bool] = None):
        await interaction.response.defer(ephemeral=True, thinking=True)
        channel = self._channel(interaction.guild, self.boost_channel_id)
        if channel is None:
            await interaction.followup.send("`BOOST_CHANNEL_ID`/`WELCOME_CHANNEL_ID` is not set or not found.",
                                            ephemeral=True)
            return
        use_anim = self.animated if animated is None else animated
        file = await self._boost_file(interaction.user, animated=use_anim)
        await channel.send(self._boost_text(interaction.user), file=file,
                           allowed_mentions=discord.AllowedMentions.none())
        await interaction.followup.send(f"Test boost posted in {channel.mention}.", ephemeral=True)

    @app_commands.command(name="boostcard", description="Show your boost card")
    @app_commands.guild_only()
    async def boostcard(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        member = interaction.user
        if not isinstance(member, discord.Member):
            member = interaction.guild.get_member(member.id) or member
        boosting = getattr(member, "premium_since", None) is not None
        if boosting:
            file = await self._boost_file(member, animated=self.animated)
            await interaction.followup.send("💎 Thanks for boosting! Here's your card.", file=file, ephemeral=True)
        else:
            file = await self._boost_file(member, animated=False, locked=True)
            await interaction.followup.send(
                f"🔒 Your card is locked. Boost **{self.server_name}** to unlock it - "
                f"plus your own spot in the pantheon.",
                file=file, ephemeral=True,
            )


async def setup(bot: commands.Bot):
    await bot.add_cog(Welcome(bot))
