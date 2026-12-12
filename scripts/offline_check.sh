#!/usr/bin/env bash
# The hard disqualifier, as a script: the service must build and run
# from a clean container with no outbound network.
set -euo pipefail
cd "$(dirname "$0")/../workspace"
docker build -t factory-service .
docker run --rm --network none factory-service
echo "offline check passed"
