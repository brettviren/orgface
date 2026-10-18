#!/bin/bash
# Install from the local sources of orgface, HPI and orger, all editable.
# Use this while developing the three together; install.sh uses the forks on GitHub.
set -e
cd "$(dirname "$0")"
uv tool install -e '.[orgfs,semantic,service,github,inspirehep,indico]' \
   --with-editable "${HPI_SRC:-$HOME/dev/HPI}" \
   --with-editable "${ORGER_SRC:-$HOME/dev/orger}" \
   --upgrade --force
