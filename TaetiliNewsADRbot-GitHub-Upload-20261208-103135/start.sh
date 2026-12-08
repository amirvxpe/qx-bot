#!/usr/bin/env bash
# Run from your trusted SSH terminal: bash start.sh
# No sudo, no credentials in arguments, and never run this bootstrap from systemd.
set -euo pipefail
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
export PYTHONUNBUFFERED=1 PYTHONUTF8=1 PTB_TIMEDELTA=1

if ! command -v python3 >/dev/null 2>&1; then
  printf 'Python 3.12+ is required. On Ubuntu 24.04 install python3 and python3-venv first.\n' >&2
  exit 1
fi
if ! python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3,12) else 1)'; then
  printf 'Python 3.12+ is required. Use Ubuntu 24.04+ or install a supported Python version.\n' >&2
  exit 1
fi
if [[ -e .venv && ! -x .venv/bin/python ]]; then
  printf 'Existing .venv is not a Linux venv. Do not copy the Windows .venv; move it aside and retry.\n' >&2
  exit 1
fi
if [[ ! -x .venv/bin/python ]]; then
  python3 -m venv .venv || {
    printf 'Cannot create venv. Install python3-venv with your package manager, then retry.\n' >&2
    exit 1
  }
fi
# Reinstall only on first launch / requirements change; no package installs on normal restart.
marker=.venv/.taetili-requirements.sha256
current="$(.venv/bin/python -c 'import hashlib; from pathlib import Path; print(hashlib.sha256(Path("requirements.txt").read_bytes()).hexdigest())')"
previous=''
if [[ -f "$marker" ]]; then previous="$(<"$marker")"; fi
if [[ "$current" != "$previous" ]]; then
  .venv/bin/python -m pip install --disable-pip-version-check -r requirements.txt
  printf '%s\n' "$current" > "$marker"
fi
exec .venv/bin/python -m bot "$@"