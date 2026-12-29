#!/bin/sh
# Installed launcher. __LIBDIR__ is replaced by the Makefile / deb script.
PYTHONPATH="__LIBDIR__${PYTHONPATH:+:$PYTHONPATH}" exec python3 -m llama_panel "$@"
