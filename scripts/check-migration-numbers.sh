#!/usr/bin/env bash
# Compatibility wrapper. The canonical checker lives with the finish skill.

set -euo pipefail

PACKAGE_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
exec python3 "$PACKAGE_ROOT/skills/finish/scripts/check-migration-numbers.py" "$@"
