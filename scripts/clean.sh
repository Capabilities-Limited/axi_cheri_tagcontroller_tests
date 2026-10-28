#!/usr/bin/env bash
# Remove every build, with the DUT checkouts and their Bender dependencies.
set -euo pipefail

ROOT="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
rm -rf "$ROOT/build"
