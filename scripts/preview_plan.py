#!/usr/bin/env python3
"""Print the offline migration preview generated from PLAN (no Discord connection)."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "bots" / "moderation"))
sys.path.insert(0, str(ROOT))

from cogs.migration import render_preview  # noqa: E402

print("\n".join(render_preview(None)[0]))
