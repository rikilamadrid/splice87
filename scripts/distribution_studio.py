#!/usr/bin/env python3
"""Distribution Studio: set up, check, schedule, publish and measure a brand on YouTube and Instagram.

One shared engine, isolated brands. Every command names its brand; there is no default. A new brand starts with publishing
off, and only the founder can turn it on, in a Terminal. Guide: references/distribution-studio.md

    python3 scripts/distribution_studio.py next BRAND      # what is done, what comes next and who does it
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from distribution.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
