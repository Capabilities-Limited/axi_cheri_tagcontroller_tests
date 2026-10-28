#!/usr/bin/env bash
# Run one CI leg from a clean tree: DUT parameters from the TAGCTRL_* variables. Extra arguments
# go to run.py, so `--dut <branch|tag|full sha>` picks the DUT revision (default: main).
# Needs the dev shell's tools (`nix develop`, or `nix run .#ci`).
#
# Results go to build/logs/results.xml (JUnit XML).
set -euo pipefail

ROOT="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
cd "$ROOT"

# TAGCTRL_<NAME>=<value> becomes --set <NAME>=<value>. Unset variables keep the harness default.
SET_ARGS=()
for name in INIT_START INIT_LOCKED ALLOW_RESUME ALLOW_FLUSH_WHEN_LOCKED ROOT_FLIT_BITS LEAF_FLIT_BITS GROUPING_FACTOR; do
  value="$(printenv "TAGCTRL_$name" || true)"
  [[ -n "$value" ]] && SET_ARGS+=(--set "$name=$value")
done

./scripts/clean.sh
uv sync --frozen
status=0
uv run python scripts/run.py --run-name ci "${SET_ARGS[@]}" "$@" || status=$?

# Copy the results to a fixed path, whatever the build directory is called.
mkdir -p build/logs
src="$(find build -path build/logs -prune -o -path '*/runs/ci/results.xml' -print | head -n1)"
[[ -n "$src" ]] && cp "$src" build/logs/results.xml
exit "$status"
