# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""A stand-in for orgface that does what its first argument says.

    ok NAME          append NAME to the file $JOBS_TRACE, exit 0
    fail NAME        print something, then exit 3
    nap SECONDS NAME like ok, after sleeping
    hang PIDFILE     start a child, write its pid to PIDFILE, and never finish
    stubborn PIDFILE like hang, and ignore SIGTERM
"""

import os
import signal
import subprocess
import sys
import time

how, *rest = sys.argv[1:]
trace = os.environ.get("JOBS_TRACE")


def note(text):
    if trace:
        with open(trace, "a") as out:
            out.write(f"{text} {time.monotonic()}\n")


if how == "ok":
    note(f"start {rest[0]}")
    note(f"end {rest[0]}")
elif how == "nap":
    note(f"start {rest[1]}")
    time.sleep(float(rest[0]))
    note(f"end {rest[1]}")
elif how == "fail":
    print("it broke: details", flush=True)
    sys.exit(3)
elif how in {"hang", "stubborn"}:
    if how == "stubborn":
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
    with open(rest[0], "w") as out:
        out.write(str(child.pid))
    time.sleep(600)
