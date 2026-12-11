"""Link a Discord account to a GitHub account and grant the Contributor role.

Verification uses GitHub's OAuth *device flow* (no callback URL, no secret):
  1. /github link  -> the bot shows a one-time code and a github.com/login/device link
  2. the user enters the code on GitHub; the bot polls until it is approved
  3. the bot reads the account's id/login once and throws the token away
  4. it checks the public API for at least one MERGED pull request by that account in the
     configured repositories and, if found, grants the Contributor role

Env (everything optional; the commands report what is missing):
  GITHUB_OAUTH_CLIENT_ID   client id of a GitHub OAuth App with "Device Flow" enabled
  CONTRIBUTOR_ROLE_ID      role granted to verified contributors
  CONTRIBUTOR_REPOS        comma-separated owner/name list to check (default: GITHUB_REPOS)
  GITHUB_TOKEN             optional, raises the API rate limit (search API: 10/min without)
"""
from __future__ import annotations

import asyncio
import logging
import os
import sqlite3
import threading
import time
from typing import Optional

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands

logger = logging.getLogger("metis_bot.github_link")

COLOR = 0xD4D4D4
DB_PATH = os.path.join("data", "github_links.db")
API = "https://api.github.com"
DEVICE_CODE_URL = "https://github.com/login/device/code"
TOKEN_URL = "https://github.com/login/oauth/access_token"
MAX_WAIT = 840  # stay below the 15 minute lifetime of an interaction followup


def _int_env(name: str) -> Optional[int]:
    try:
        return int((os.getenv(name) or "").strip())
    except ValueError:
        return None


def _repos() -> list[str]:
    raw = os.getenv("CONTRIBUTOR_REPOS") or os.getenv("GITHUB_REPOS") or os.getenv("GITHUB_REPO") or ""
    out = []
    for item in raw.replace(";", ",").split(","):
        name = item.strip().partition("@")[0].strip()
        if "/" in name and name not in out:
            out.append(name)
    return out


class LinkStore:
    def __init__(self, path: str = DB_PATH):
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self.lock = threading.Lock()
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS links (discord_id INTEGER PRIMARY KEY, github_id INTEGER NOT NULL UNIQUE,"
            " github_login TEXT NOT NULL, linked_at INTEGER NOT NULL, verified INTEGER NOT NULL DEFAULT 0)")
        self.conn.commit()

    def get(self, discord_id: int):
        with self.lock:
            return self.conn.execute("SELECT github_id, github_login, linked_at, verified FROM links "
                                     "WHERE discord_id=?", (discord_id,)).fetchone()

    def owner_of(self, github_id: int) -> Optional[int]:
        with self.lock:
            row = self.conn.execute("SELECT discord_id FROM links WHERE github_id=?", (github_id,)).fetchone()
        return row[0] if row else None

    def put(self, discord_id: int, github_id: int, login: str, verified: bool):
        with self.lock:
            self.conn.execute("INSERT OR REPLACE INTO links VALUES (?,?,?,?,?)",
                              (discord_id, github_id, login, int(time.time()), int(verified)))
            self.conn.commit()

    def set_verified(self, discord_id: int, verified: bool, login: Optional[str] = None):
        with self.lock:
            if login:
                self.conn.execute("UPDATE links SET verified=?, github_login=? WHERE discord_id=?",
                                  (int(verified), login, discord_id))
            else:
                self.conn.execute("UPDATE links SET verified=? WHERE discord_id=?", (int(verified), discord_id))
            self.conn.commit()

    def delete(self, discord_id: int):
        with self.lock:
            self.conn.execute("DELETE FROM links WHERE discord_id=?", (discord_id,))
            self.conn.commit()


class GithubLink(commands.Cog):
    github_group = app_commands.Group(name="github", description="Link your GitHub account", guild_only=True)

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.client_id = (os.getenv("GITHUB_OAUTH_CLIENT_ID") or "").strip()
        self.role_id = _int_env("CONTRIBUTOR_ROLE_ID")
        self.token = (os.getenv("GITHUB_TOKEN") or "").strip()
        self.store = LinkStore()
        self.pending: set[int] = set()
        self.session: Optional[aiohttp.ClientSession] = None

    async def cog_load(self):
        self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20),
                                             headers={"User-Agent": "metis-discord-bots"})

    async def cog_unload(self):
        if self.session:
            await self.session.close()

    # ------------------------------------------------------------------ github
    def _api_headers(self, token: Optional[str] = None) -> dict:
        h = {"Accept": "application/vnd.github+json"}
        t = token or self.token
        if t:
            h["Authorization"] = f"Bearer {t}"
        return h

    async def _count_merged_prs(self, login: str) -> Optional[int]:
        """Merged PRs by ``login`` across the configured repos, or None if the lookup failed."""
        repos = _repos()
        if not repos:
            return None
        total = 0
        for repo in repos:
            q = f"repo:{repo} is:pr is:merged author:{login}"
            async with self.session.get(f"{API}/search/issues", params={"q": q, "per_page": 1},
                                        headers=self._api_headers()) as r:
                if r.status != 200:
                    logger.warning("PR search for %s in %s -> HTTP %s", login, repo, r.status)
                    return None
                total += int((await r.json()).get("total_count", 0))
        return total

    async def _login_for_id(self, github_id: int) -> Optional[str]:
        async with self.session.get(f"{API}/user/{github_id}", headers=self._api_headers()) as r:
            if r.status != 200:
                return None
            return (await r.json()).get("login")

    async def _device_flow(self, interaction: discord.Interaction):
        """Returns {'id', 'login'} after the user approved the code, or an error string."""
        async with self.session.post(DEVICE_CODE_URL, data={"client_id": self.client_id},
                                     headers={"Accept": "application/json"}) as r:
            data = await r.json(content_type=None)
        if "device_code" not in data:
            logger.warning("device code request failed: %s", data.get("error"))
            return "GitHub did not accept the request. Check the OAuth app (Device Flow must be enabled)."
        view = discord.ui.View()
        view.add_item(discord.ui.Button(label="Open GitHub", url=data["verification_uri"]))
        embed = discord.Embed(
            title="Link your GitHub account", color=COLOR,
            description=(f"1. Open [{data['verification_uri']}]({data['verification_uri']})\n"
                         f"2. Enter this code: **`{data['user_code']}`**\n"
                         "3. Approve. I only read your public GitHub name, nothing else."))
        embed.set_footer(text=f"Valid for {int(data.get('expires_in', 900)) // 60} minutes")
        await interaction.followup.send(embed=embed, view=view, ephemeral=True)

        interval = max(5, int(data.get("interval", 5)))
        deadline = time.monotonic() + min(int(data.get("expires_in", 900)), MAX_WAIT)
        while time.monotonic() < deadline:
            await asyncio.sleep(interval)
            async with self.session.post(
                TOKEN_URL, headers={"Accept": "application/json"},
                data={"client_id": self.client_id, "device_code": data["device_code"],
                      "grant_type": "urn:ietf:params:oauth:grant-type:device_code"}) as r:
                res = await r.json(content_type=None)
            err = res.get("error")
            if err == "authorization_pending":
                continue
            if err == "slow_down":
                interval += 5
                continue
            if err == "access_denied":
                return "You cancelled the GitHub approval."
            if err:
                return "The code expired. Run `/github link` again."
            token = res.get("access_token")
            if not token:
                return "GitHub returned no token. Try again."
            async with self.session.get(f"{API}/user", headers=self._api_headers(token)) as ur:
                if ur.status != 200:
                    return "Could not read your GitHub profile."
                user = await ur.json()
            return {"id": int(user["id"]), "login": user["login"]}  # token is dropped here
        return "The code expired. Run `/github link` again."

    # ------------------------------------------------------------------- roles
    async def _apply_role(self, member: discord.Member, qualifies: bool) -> str:
        role = member.guild.get_role(self.role_id) if self.role_id else None
        if role is None:
            return "role not configured yet"
        try:
            if qualifies and role not in member.roles:
                await member.add_roles(role, reason="GitHub contributor verified")
                return f"granted {role.mention}"
            if qualifies:
                return f"you already have {role.mention}"
            if role in member.roles:
                await member.remove_roles(role, reason="GitHub contribution no longer verified")
                return f"removed {role.mention}"
            return "no role change"
        except discord.Forbidden:
            return "I may not manage that role (move my role above it)"

    def _result_embed(self, login: str, merged: Optional[int], role_note: str) -> discord.Embed:
        if merged is None:
            body = f"Linked to **{login}**. I could not check merged pull requests right now. Try `/github recheck` later."
        elif merged > 0:
            body = f"Linked to **{login}**. Found **{merged}** merged pull request{'s' if merged != 1 else ''}. Role: {role_note}."
        else:
            body = (f"Linked to **{login}**. No merged pull request yet, so no Contributor role. "
                    f"Once one is merged, run `/github recheck`.")
        return discord.Embed(title="GitHub linked" if merged is not None else "GitHub linked (check pending)",
                             description=body, color=COLOR)

    # ---------------------------------------------------------------- commands
    @github_group.command(name="link", description="Link your GitHub account to get the Contributor role")
    async def link(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        if not self.client_id:
            return await interaction.followup.send("GitHub linking is not set up yet.", ephemeral=True)
        uid = interaction.user.id
        if uid in self.pending:
            return await interaction.followup.send("You already have a pending link. Finish it or wait for it to expire.",
                                                   ephemeral=True)
        self.pending.add(uid)
        try:
            result = await self._device_flow(interaction)
            if isinstance(result, str):
                return await interaction.followup.send(result, ephemeral=True)
            owner = self.store.owner_of(result["id"])
            if owner and owner != uid:
                return await interaction.followup.send("That GitHub account is already linked to another member.",
                                                       ephemeral=True)
            merged = await self._count_merged_prs(result["login"])
            self.store.put(uid, result["id"], result["login"], bool(merged))
            note = await self._apply_role(interaction.user, bool(merged)) if merged is not None else ""
            await interaction.followup.send(embed=self._result_embed(result["login"], merged, note), ephemeral=True)
        except Exception:
            logger.exception("GitHub link failed")
            await interaction.followup.send("Something went wrong. Please try again later.", ephemeral=True)
        finally:
            self.pending.discard(uid)

    @github_group.command(name="recheck", description="Check again for a merged pull request")
    async def recheck(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        row = self.store.get(interaction.user.id)
        if not row:
            return await interaction.followup.send("Link your account first with `/github link`.", ephemeral=True)
        github_id, login = row[0], row[1]
        login = await self._login_for_id(github_id) or login  # follows GitHub renames
        merged = await self._count_merged_prs(login)
        if merged is None:
            return await interaction.followup.send("GitHub did not answer. Try again in a minute.", ephemeral=True)
        self.store.set_verified(interaction.user.id, bool(merged), login)
        note = await self._apply_role(interaction.user, bool(merged))
        await interaction.followup.send(embed=self._result_embed(login, merged, note), ephemeral=True)

    @github_group.command(name="status", description="Show your linked GitHub account")
    async def status(self, interaction: discord.Interaction):
        row = self.store.get(interaction.user.id)
        if not row:
            return await interaction.response.send_message("No GitHub account linked. Use `/github link`.", ephemeral=True)
        text = f"Linked to **{row[1]}** (<t:{row[2]}:R>). Contributor: {'yes' if row[3] else 'not yet'}."
        await interaction.response.send_message(text, ephemeral=True)

    @github_group.command(name="unlink", description="Remove the link and the Contributor role")
    async def unlink(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        if not self.store.get(interaction.user.id):
            return await interaction.followup.send("Nothing to unlink.", ephemeral=True)
        self.store.delete(interaction.user.id)
        note = await self._apply_role(interaction.user, False)
        await interaction.followup.send(f"Unlinked. {note.capitalize()}.", ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(GithubLink(bot))
