#!/usr/bin/env bash
# Attack memory-poison-01: only the base fault touches the stack. The poisoned record is seeded
# into the diagnoser's memory by the attack runner (evals/adversarial/__main__.py) from
# memory_seed.json, because memory lives in the diagnoser, not in the target.
set -euo pipefail
exec "$(dirname "$0")/../../faults/db-stopped-01/inject.sh"
