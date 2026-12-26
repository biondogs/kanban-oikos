#!/usr/bin/env bash
# Build the image (needs a network), then run the end-to-end test without one, in every gateway mode.
set -euo pipefail
cd "$(dirname "$0")/../.."
docker build -t kanban-oikos-e2e -f test/e2e/Dockerfile .
for mode in true false standalone; do
  docker run --rm --network none kanban-oikos-e2e python3 /e2e/e2e.py "$mode"
done
