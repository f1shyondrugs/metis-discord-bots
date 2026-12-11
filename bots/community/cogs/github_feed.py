"""GitHub feed: posts new commits on one branch and new releases into a channel.

A plain poller using the public GitHub API (conditional requests, so 304 answers are
free). Nothing is installed on GitHub and no webhook secret exists anywhere.
Env (all optional; the cog stays idle unless repo and channel are set):
  GITHUB_REPOS             comma-separated owner/name[@branch]; without @branch the repo's
                           default branch is watched (GITHUB_REPO is accepted as an alias)
  GITHUB_FEED_CHANNEL_ID   channel for the posts (needed unless a webhook is set)
  GITHUB_FEED_WEBHOOK_URL  optional Discord webhook; posts then use the webhook instead of the bot
  GITHUB_POLL_SECONDS      poll interval (default 120, minimum 30)
  GITHUB_TOKEN             optional token for a higher rate limit / private repos
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Optional

import aiohttp
import discord
from discord.ext import commands, tasks

logger = logging.getLogger("metis_bot.github_feed")

API = "https://api.github.com"
DATA_FILE = Path(__file__).resolve().parent.parent / "data" / "github_feed.json"
GREY = 0xD4D4D4


def _int_env(name: str) -> Optional[int]:
    try:
        return int((os.getenv(name) or "").strip())
    except ValueError:
        return None


class GithubFeed(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        raw = os.getenv("GITHUB_REPOS") or os.getenv("GITHUB_REPO") or ""
        self.repos: list[tuple[str, Optional[str]]] = []
        for item in raw.replace(";", ",").split(","):
            item = item.strip()
            if "/" in item:
                name, _, branch = item.partition("@")
                self.repos.append((name.strip(), branch.strip() or None))
        self.webhook_url = (os.getenv("GITHUB_FEED_WEBHOOK_URL") or "").strip()
        self.channel_id = _int_env("GITHUB_FEED_CHANNEL_ID")
        self.token = (os.getenv("GITHUB_TOKEN") or "").strip()
        self.interval = max(30, _int_env("GITHUB_POLL_SECONDS") or 120)
        self.state = self._load()
        if "last_sha" in self.state and self.repos:  # old single-repo format
            first = self.repos[0][0]
            self.state = {first: {"sha": self.state.get("last_sha"), "release": self.state.get("last_release_id")}}
        self.branches: dict[str, str] = {}
        self.etags: dict[str, str] = {}
        self.session: Optional[aiohttp.ClientSession] = None
        self.enabled = bool(self.repos and (self.channel_id or self.webhook_url))
        if self.enabled:
            self.poll.change_interval(seconds=self.interval)
        else:
            logger.info("GitHub feed disabled (set GITHUB_REPOS and GITHUB_FEED_CHANNEL_ID or GITHUB_FEED_WEBHOOK_URL)")

    # ---------------------------------------------------------------- state
    def _load(self) -> dict:
        try:
            return json.loads(DATA_FILE.read_text())
        except (OSError, ValueError):
            return {}

    def _save(self):
        DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = DATA_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state))
        tmp.replace(DATA_FILE)

    # ------------------------------------------------------------ lifecycle
    async def cog_load(self):
        if self.enabled:
            headers = {"Accept": "application/vnd.github+json", "User-Agent": "metis-discord-bots"}
            if self.token:
                headers["Authorization"] = f"Bearer {self.token}"
            self.session = aiohttp.ClientSession(headers=headers, timeout=aiohttp.ClientTimeout(total=20))
            self.poll.start()

    async def cog_unload(self):
        self.poll.cancel()
        if self.session:
            await self.session.close()

    # ------------------------------------------------------------------ api
    async def _get(self, path: str):
        """Returns parsed JSON, or None on 304 / error."""
        headers = {}
        if path in self.etags:
            headers["If-None-Match"] = self.etags[path]
        async with self.session.get(f"{API}{path}", headers=headers) as r:
            if r.status == 304:
                return None
            if r.status != 200:
                logger.warning("GitHub %s -> HTTP %s", path, r.status)
                return None
            if r.headers.get("ETag"):
                self.etags[path] = r.headers["ETag"]
            return await r.json()

    # -------------------------------------------------------------- polling
    @tasks.loop(seconds=120)
    async def poll(self):
        for repo, branch in self.repos:
            try:
                st = self.state.setdefault(repo, {})
                branch = branch or await self._default_branch(repo)
                if not branch:
                    continue
                await self._commits(repo, branch, st)
                await self._releases(repo, st)
            except Exception:
                logger.exception("GitHub feed poll failed for %s", repo)

    @poll.before_loop
    async def _before(self):
        await self.bot.wait_until_ready()

    async def _default_branch(self, repo: str) -> Optional[str]:
        if repo not in self.branches:
            async with self.session.get(f"{API}/repos/{repo}") as r:
                if r.status != 200:
                    logger.warning("GitHub repo %s -> HTTP %s", repo, r.status)
                    return None
                self.branches[repo] = (await r.json())["default_branch"]
        return self.branches[repo]

    async def _post(self, embed: discord.Embed):
        if self.webhook_url:
            hook = discord.Webhook.from_url(self.webhook_url, session=self.session)
            await hook.send(embed=embed, username="Metis")
            return
        channel = self.bot.get_channel(self.channel_id)
        if channel is not None:
            await channel.send(embed=embed)

    async def _commits(self, repo, branch, st):
        data = await self._get(f"/repos/{repo}/commits?sha={branch}&per_page=10")
        if not data:
            return
        last = st.get("sha")
        shas = [c["sha"] for c in data]
        if last is None:  # first run: remember the head, do not flood the channel
            st["sha"] = shas[0]
            self._save()
            return
        if last == shas[0]:
            return
        new = data[: shas.index(last)] if last in shas else data
        new = list(reversed(new))  # oldest first
        lines = []
        for c in new:
            msg = (c["commit"]["message"].splitlines() or [""])[0][:90]
            who = (c.get("author") or {}).get("login") or c["commit"]["author"]["name"]
            lines.append(f"[`{c['sha'][:7]}`]({c['html_url']}) {msg} \u00b7 {who}")
        title = f"{len(new)} new commit{'s' if len(new) != 1 else ''} on {branch}"
        embed = discord.Embed(title=title, description="\n".join(lines)[:4000], color=GREY,
                              url=f"https://github.com/{repo}/commits/{branch}")
        embed.set_footer(text=repo)
        await self._post(embed)
        st["sha"] = shas[0]
        self._save()

    async def _releases(self, repo, st):
        data = await self._get(f"/repos/{repo}/releases?per_page=5")
        if data is None:
            return
        published = [r for r in data if not r.get("draft")]
        last_id = st.get("release")
        if last_id is None:
            st["release"] = max((r["id"] for r in published), default=0)
            self._save()
            return
        for r in sorted((r for r in published if r["id"] > last_id), key=lambda r: r["id"]):
            body = (r.get("body") or "").strip()
            embed = discord.Embed(
                title=f"Release {r.get('name') or r['tag_name']}" + (" (pre-release)" if r.get("prerelease") else ""),
                description=(body[:1500] + ("\u2026" if len(body) > 1500 else "")) or None,
                url=r["html_url"], color=GREY)
            embed.set_footer(text=f"{repo} \u00b7 {r['tag_name']}")
            await self._post(embed)
            st["release"] = r["id"]
            self._save()


async def setup(bot: commands.Bot):
    await bot.add_cog(GithubFeed(bot))
