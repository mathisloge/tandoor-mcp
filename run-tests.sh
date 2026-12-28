#!/bin/sh
# Runs pytest in a container, so only Docker is needed. Unit tests by default; arguments go to pytest.
# run-integration.sh sets TEST_* and TEST_NETWORK for the live tests.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
# shellcheck disable=SC2086
exec docker run --rm ${TEST_NETWORK:+--network $TEST_NETWORK} \
  -v "$here":/app -w /app \
  -v tandoor_mcp_uv_cache:/root/.cache/uv \
  -e UV_PROJECT_ENVIRONMENT=/tmp/venv -e UV_LINK_MODE=copy -e PYTHONDONTWRITEBYTECODE=1 \
  -e TEST_TANDOOR_URL -e TEST_TANDOOR_TOKEN \
  ghcr.io/astral-sh/uv:0.14-python3.14-trixie-slim \
  uv run --frozen pytest -p no:cacheprovider "$@"
