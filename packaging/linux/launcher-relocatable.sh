#!/bin/sh
# Relocatable launcher used by the Linux tarball.
# Layout: <root>/bin/llama-panel, <root>/lib/llama-panel/llama_panel
HERE=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
PYTHONPATH="$HERE/lib/llama-panel${PYTHONPATH:+:$PYTHONPATH}" exec python3 -m llama_panel "$@"
