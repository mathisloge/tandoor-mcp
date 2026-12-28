#!/bin/sh
# Starts a throwaway Tandoor (compose.test.yml), runs the live tests against it, and removes it again.
set -eu
cd "$(dirname "$0")"
project=tandoor-mcp-test
compose() { ${COMPOSE:-docker compose} -p "$project" -f compose.test.yml "$@"; }
trap 'compose down -v >/dev/null 2>&1' EXIT
compose up -d --wait --wait-timeout 300 || { compose logs --tail 80; exit 1; }
TEST_TANDOOR_TOKEN=$(docker exec -i "$project-tandoor-1" venv/bin/python manage.py shell \
  < tests/integration/create_token.py | grep -o 'tda_[a-z0-9]*')
TEST_TANDOOR_URL=http://tandoor TEST_NETWORK="${project}_default"
export TEST_TANDOOR_TOKEN TEST_TANDOOR_URL TEST_NETWORK
if ! ./run-tests.sh -m integration "$@"; then
  compose logs --tail 80 tandoor
  exit 1
fi
