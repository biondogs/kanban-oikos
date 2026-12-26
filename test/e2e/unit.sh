#!/usr/bin/env bash
# The unit tests, in the image, with the Python environment that Hermes made for itself. Run by run.sh dev.
set -euo pipefail
hermes=$HOME/.hermes
packages=$(ls -d "$hermes"/installs/*/environments/*/venv/lib/python3.*/site-packages | head -1)
python=$(ls "$hermes"/tools/python-*/bin/python3 | head -1)
cp -r /repo /tmp/repo
cd /tmp/repo
PYTHONPATH="$hermes/hermes-agent:$packages" exec "$python" -m unittest discover -s tests
