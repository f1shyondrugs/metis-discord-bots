#!/usr/bin/env python3
"""Render Metis welcome/boost card previews into previews/ (no Discord needed).

Usage: /opt/metis-discord-bots/.venv/bin/python scripts/render_previews.py
"""
from __future__ import annotations

import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bots" / "community"))

from utils import cards  # noqa: E402

OUT = ROOT / "previews"
AVATAR_URL = "https://github.com/f1shyondrugs.png?size=512"


def fetch_avatar():
    try:
        req = urllib.request.Request(AVATAR_URL, headers={"User-Agent": "metis-preview"})
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.read()
    except Exception as e:  # pragma: no cover - network dependent
        print(f"avatar download failed ({e}); using fallback disc")
        return None


def timed(label, fn):
    t0 = time.perf_counter()
    res = fn()
    return res, time.perf_counter() - t0


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    avatar = fetch_avatar()
    jobs = [
        ("welcome.png", lambda: cards.render_welcome_card(avatar, "Das_F1sHy312", 128, inviter_name="lotb_noah")),
        ("welcome_longname.png", lambda: cards.render_welcome_card(
            avatar, "ThisIsAVeryLongDisplayNameForTesting_123", 4096)),
        ("welcome_fancy.png", lambda: cards.render_welcome_card(None, "𝓯𝓪𝓷𝓬𝔂 ✨ ναός", 7)),
        ("boost.png", lambda: cards.render_boost_card(avatar, "Das_F1sHy312", 7, 2, booster_number=3,
                                                      since="Dec 2026")[0]),
        ("boost_locked.png", lambda: cards.render_boost_card(avatar, "Das_F1sHy312", 7, 2, booster_number=3,
                                                             since="Dec 2026", locked=True)[0]),
        ("boost_locked.gif", lambda: cards.render_boost_card(avatar, "Das_F1sHy312", 7, 2, booster_number=3,
                                                             since="Dec 2026", locked=True, animated=True)[0]),
        ("boost.gif", lambda: cards.render_boost_card(avatar, "Das_F1sHy312", 7, 2, booster_number=3,
                                                      since="Dec 2026", animated=True)[0]),
    ]
    for name, fn in jobs:
        data, dt = timed(name, fn)
        (OUT / name).write_bytes(data)
        print(f"{name:24s} {len(data) / 1024:9.1f} KiB  {dt:6.2f} s")


if __name__ == "__main__":
    main()
