#!/usr/bin/env bash
cd "$(dirname "$0")"
. .venv/bin/activate
mkdir -p cases
python -m analyser serve --workspace cases "$@"
