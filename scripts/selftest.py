#!/usr/bin/env python3
"""Offline self-test for the invites, welcome and migration cogs.

Loads each cog into a dummy commands.Bot (no login, no network), exercises the
pure logic and validates the migration PLAN. Runs in a temporary directory so
no real data/*.db or data/migration_*.json is touched.

    .venv/bin/python scripts/selftest.py
"""
import asyncio
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESULTS = []


def check(label, ok, detail=""):
    RESULTS.append(ok)
    print(f"[{'PASS' if ok else 'FAIL'}] {label}" + (f" – {detail}" if detail else ""))


def use_bot_dir(name):
    """Make cogs.* / utils.* resolve to bots/<name>; drop modules of the other bot."""
    for mod in list(sys.modules):
        if mod in ("cogs", "utils") or mod.startswith(("cogs.", "utils.")):
            del sys.modules[mod]
    bot_dir = str(ROOT / "bots" / name)
    for other in ("community", "moderation"):
        p = str(ROOT / "bots" / other)
        while p in sys.path:
            sys.path.remove(p)
    sys.path.insert(0, bot_dir)


def make_bot():
    import discord
    from discord.ext import commands
    intents = discord.Intents.default()
    intents.members = True
    intents.invites = True
    return commands.Bot(command_prefix="!", intents=intents)


async def test_community(tmp):
    use_bot_dir("community")
    os.chdir(tmp)
    os.environ.update(WELCOME_CHANNEL_ID="1", SERVER_DISPLAY_NAME="Metis",
                      INVITE_FAKE_DAYS="7")
    bot = make_bot()
    try:
        await bot.load_extension("cogs.invites")
        check("load cogs.invites", "Invites" in bot.cogs)
        await bot.load_extension("cogs.welcome")
        check("load cogs.welcome", "Welcome" in bot.cogs)
        names = sorted(c.qualified_name for c in bot.tree.walk_commands())
        check("community app commands registered", {"invites", "testwelcome", "testboost"} <= set(names),
              ", ".join(names))

        inv = bot.get_cog("Invites")
        r = inv._resolve(1, {"a": (1, 10), "b": (5, 20)}, {"a": (2, 10), "b": (5, 20)}, None, None)
        check("resolve: single increased code", r == (10, "a", "invite"), str(r))
        r = inv._resolve(1, {"a": (1, 10), "b": (0, 20)}, {"a": (1, 10)}, None, None)
        check("resolve: single vanished code (max-uses)", r == (20, "b", "invite"), str(r))
        r = inv._resolve(1, {"a": (1, 10)}, {"a": (1, 10)}, 3, 4)
        check("resolve: vanity", r[2] == "vanity", str(r))
        r = inv._resolve(1, {"a": (1, 10), "b": (1, 20)}, {"a": (2, 10), "b": (2, 20)}, None, None)
        check("resolve: ambiguous -> unknown", r[2] == "unknown", str(r))

        db = inv.db
        db.add_join(1, 100, 10, "a", "invite", False)
        db.add_join(1, 101, 10, "a", "invite", True)
        db.add_join(1, 102, 10, "a", "invite", False)
        db.mark_left(1, 102)
        db.add_bonus(1, 10, 3)
        s = db.stats(1, 10)
        check("db stats", (s["regular"], s["left"], s["fake"], s["bonus"], s["total"]) == (1, 1, 1, 3, 4), str(s))
        lb = db.leaderboard(1)
        check("db leaderboard", bool(lb) and lb[0][0] == 10, str([tuple(x) for x in lb]))
        check("db file in temp dir", (Path(tmp) / "data" / "invites.db").exists())

        class FakeGuild:
            id = 1

        class FakeMember:
            guild = FakeGuild()
            id = 555

        inv._store_result((1, 555), {"inviter_id": 10, "source": "invite", "code": "a", "fake": False})
        res = await inv.wait_for_join_result(FakeMember(), timeout=0.2)
        check("wait_for_join_result returns stored result", res and res["inviter_id"] == 10)
        FakeMember.id = 556
        res = await inv.wait_for_join_result(FakeMember(), timeout=0.2)
        check("wait_for_join_result times out -> None", res is None)

        from utils.cards import render_welcome_card, render_boost_card
        png = await asyncio.to_thread(render_welcome_card, None, "Selftest", 42, "Inviter")
        check("render welcome card (no avatar)", png[:8] == b"\x89PNG\r\n\x1a\n", f"{len(png)} bytes")
        data, ext = await asyncio.to_thread(render_boost_card, None, "Selftest", 3, 1, booster_number=3,
                                            animated=True, frames=4, gif_width=400)
        check("render animated boost card", ext == "gif" and data[:3] == b"GIF", f"{len(data)} bytes")
    finally:
        for name in list(bot.extensions):
            await bot.unload_extension(name)
        await bot.close()


async def test_moderation(tmp):
    use_bot_dir("moderation")
    os.chdir(tmp)
    os.environ["MIGRATION_OWNER_IDS"] = "1, 2;3"
    bot = make_bot()
    try:
        await bot.load_extension("cogs.migration")
        check("load cogs.migration", "Migration" in bot.cogs)
        import cogs.migration as m
        problems = m.validate_plan()
        check("PLAN validates", not problems, "; ".join(problems))
        ids = list(m.PLAN["categories"]) + list(m.PLAN["channels"])
        check("PLAN has no duplicate IDs", len(ids) == len(set(ids)), f"{len(ids)} entries")
        check("every channel targets a planned category",
              all(c["category"] in m.PLAN["categories"] for c in m.PLAN["channels"].values()))
        check("server-hub untouched", 1569528390547935239 not in ids and 1569528390547935239 in m.UNTOUCHED_IDS)
        check("PLAN refuses other guilds (guild id)", m.PLAN["guild_id"] == 1355251705649958922)
        check("5 categories / 27 channels", (len(m.PLAN["categories"]), len(m.PLAN["channels"])) == (5, 27),
              f"{len(m.PLAN['categories'])}/{len(m.PLAN['channels'])}")
        check("no new channels (rename-only)", not any(isinstance(k, str) for k in m.PLAN["channels"]))
        names_all = [str(c.get("name", "")) for c in m.PLAN["channels"].values()] + \
                    [str(n if isinstance(n, str) else n.get("name", "")) for n in m.PLAN["categories"].values()]
        check("no archive category/channel", not any("archive" in n.lower() for n in names_all))
        check("deletions only for 2 channels + 2 categories",
              set(m.PLAN["delete_channels"]) == {1409973661422583849, 1355258423003844658}
              and set(m.PLAN["delete_categories"]) == {1355256745450274938, 1355258297300549753},
              f"{m.PLAN['delete_channels']} {m.PLAN['delete_categories']}")
        cats, chans = m.ordered_layout()
        check("layout order starts with START HERE / github voice",
              cats[0] == 1355251706316722286 and chans[0] == 1363618691127840899)
        check("owner IDs parse", m._owner_ids() == {1, 2, 3})
        check("data dir is bots/moderation/data", m.DATA_DIR == ROOT / "bots" / "moderation" / "data")
        names = sorted(c.qualified_name for c in bot.tree.walk_commands())
        check("migration subcommands",
              {"migration status", "migration toggle", "migration preview", "migration apply",
               "migration rollback"} <= set(names), ", ".join(names))
    finally:
        for name in list(bot.extensions):
            await bot.unload_extension(name)
        await bot.close()


async def main():
    tmp = tempfile.mkdtemp(prefix="metis-selftest-")
    cwd = os.getcwd()
    try:
        await test_community(tmp)
        await test_moderation(tmp)
    finally:
        os.chdir(cwd)
        shutil.rmtree(tmp, ignore_errors=True)
    failed = RESULTS.count(False)
    print(f"\n{len(RESULTS) - failed}/{len(RESULTS)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
