#!/bin/bash
# bake in my usual local install method
# HPI and orger are my forks: they carry the inspirehep and indico modules until those are upstream.
uv tool install -e '.[orgfs,semantic,service,github,inspirehep,indico]' \
   --with 'HPI@git+https://github.com/brettviren/HPI' \
   --with 'orger@git+https://github.com/brettviren/orger' \
   --upgrade --force
