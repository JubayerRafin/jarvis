# Sourced by the git hooks: picks a working Python interpreter.
HOOK_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SCAN="$HOOK_ROOT/scripts/attribution_scan.py"
for candidate in "$HOOK_ROOT/.venv/bin/python" "$HOOK_ROOT/.venv/Scripts/python.exe" python3 python; do
    if "$candidate" -c "" >/dev/null 2>&1; then
        PYTHON="$candidate"
        break
    fi
done
if [ -z "${PYTHON:-}" ]; then
    echo "attribution scan: no Python interpreter found; refusing to continue" >&2
    exit 1
fi
