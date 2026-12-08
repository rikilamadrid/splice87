#!/usr/bin/env python3
"""Opt-in wrapper for tests/test_handoff_e2e.py with a REAL melt (SPLICE87_E2E_REAL_MELT=/path/to/melt).

Honours the e2e interruption hooks (MELT_STANDIN_MARK: write this process's pid, MELT_STANDIN_SLEEP: wait before
rendering), then execs the real melt named by MELT_REAL, unchanged. `--version` goes straight through. Not used unless the
test is asked to use real melt; the default e2e uses tests/fixtures/melt_standin.py."""
import os
import sys
import time

real = os.environ.get("MELT_REAL")
if not real or not os.access(real, os.X_OK):
    sys.exit("melt_real_wrapper: MELT_REAL must name the real melt executable")
if "--version" not in sys.argv and os.environ.get("MELT_STANDIN_MARK"):
    with open(os.environ["MELT_STANDIN_MARK"], "w") as mark:
        mark.write(str(os.getpid()))
    time.sleep(float(os.environ.get("MELT_STANDIN_SLEEP", "0")))
os.execv(real, [real] + sys.argv[1:])
