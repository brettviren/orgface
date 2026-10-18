# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""The lock that lets only one run go at a time."""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

from orgface.jobs.lock import LockHeld, exclusive


def test_the_lock_is_refused_while_held_and_free_after(tmp_path):
    path = tmp_path / "state" / "lock"
    with exclusive(path):
        with pytest.raises(LockHeld) as held:
            with exclusive(path):
                pass
        assert held.value.pid == os.getpid()
    with exclusive(path):
        pass


def test_a_holder_that_dies_leaves_no_lock_behind(tmp_path):
    path = tmp_path / "lock"
    code = (
        "import sys, os; from pathlib import Path\n"
        "from orgface.jobs.lock import exclusive\n"
        "cm = exclusive(Path(sys.argv[1])); cm.__enter__()\n"
        "os._exit(0)\n"  # no cleanup at all, as when killed
    )
    subprocess.run([sys.executable, "-c", code, str(path)], check=True)
    assert path.exists()
    with exclusive(path):
        pass


def test_a_node_that_outlives_the_run_does_not_keep_the_lock(tmp_path):
    path = tmp_path / "lock"
    with exclusive(path):
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        with exclusive(path):
            pass
    finally:
        child.kill()
        child.wait()
