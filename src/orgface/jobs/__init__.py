# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Running ``slurp`` and ``orger`` jobs, as a graph, from cron.

* :mod:`.plan` -- the graph, from the ``[run]`` table of the config file.
* :mod:`.executor` -- run it in parallel, killing what takes too long.
* :mod:`.lock` -- so that only one run goes at a time.
* :mod:`.report` -- say what happened, and keep the record.
* :mod:`.runner` -- put those together.

Scheduling is left to cron.  Nothing here remembers anything between runs
except the record of the last one, and nothing is retried.
"""
