"""Entrypoint for the wangmuse calm-basket entry.

The sandbox run only needs the account binding proof, so this copies
PREDICTED.json into the output directory and exits. It never trades and
needs no network or secrets: bot.py does the live rebalancing on the
entrant's own machine during the race window.
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import sys


def main() -> int:
    bot_dir = Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot"))
    output_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    output_dir.mkdir(parents=True, exist_ok=True)
    src = bot_dir / "PREDICTED.json"
    dst = output_dir / "PREDICTED.json"
    if not src.is_file():
        print(f"binding proof missing: {src} does not exist", file=sys.stderr)
        return 1
    shutil.copyfile(src, dst)
    print(f"copied binding proof to {dst} ({dst.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
