#!/bin/bash
# Starts Rx Verbatim Review on this computer only.   Usage: bash run.sh [port]
set -euo pipefail
cd "$(dirname "$0")"
PORT="${1:-8000}"
if [ ! -x .venv/bin/python ]; then
    echo "First start: creating the Python environment (needs internet once, to download Django)."
    python3 -m venv .venv
    .venv/bin/python -m pip install --quiet --upgrade pip
    .venv/bin/python -m pip install --quiet -r requirements.txt
fi
.venv/bin/python manage.py migrate --noinput | tail -1
.venv/bin/python manage.py sync_output          # the folders on disk match the database (a no-op normally)
echo
echo "  Rx Verbatim Review is running. Open  http://127.0.0.1:${PORT}/  in the browser on this computer."
echo "  Stop it with Ctrl+C. Nothing is lost when it stops."
echo
# --insecure only means: let this local server hand out the stylesheet and script itself.
exec .venv/bin/python manage.py runserver "127.0.0.1:${PORT}" --noreload --insecure
