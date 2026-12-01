#!/bin/bash
# Double-click this file to start the review app. Close this window - or press
# Ctrl-C - to stop it. The server also quits by itself after 20 minutes with no
# activity, so forgetting about it costs nothing.
#
# IDLE_MINUTES=0 ./Order\ Intake.command   keeps it running indefinitely
# NO_OPEN=1 ./Order\ Intake.command        does not open the browser

cd "$(dirname "$0")" || exit 1
PORT="${PORT:-8077}"

# Find a python with the dependencies installed.
for CANDIDATE in "$HOME/.venvs/order-intake/bin/python" ".venv/bin/python"; do
  if [ -x "$CANDIDATE" ] && "$CANDIDATE" -c "import fastapi" 2>/dev/null; then
    PY="$CANDIDATE"; break
  fi
done
if [ -z "$PY" ]; then
  echo "Nessun ambiente trovato. Esegui prima:"
  echo "  python3 -m venv .venv && .venv/bin/pip install -r requirements.txt"
  echo; read -r -p "Premi invio per chiudere..."; exit 1
fi

# Never leave two servers fighting over the port.
EXISTING=$(lsof -ti:"$PORT" 2>/dev/null)
if [ -n "$EXISTING" ]; then
  echo "Chiudo un server già attivo sulla porta $PORT..."
  echo "$EXISTING" | xargs kill 2>/dev/null
  for _ in $(seq 1 40); do lsof -ti:"$PORT" >/dev/null 2>&1 || break; done
fi

echo "Avvio Order Intake su http://127.0.0.1:$PORT"
echo "Per fermarlo: chiudi questa finestra, oppure premi Ctrl-C."
echo

"$PY" -m uvicorn app:app --port "$PORT" &
SERVER=$!

# Kill the server whichever way this script ends, including closing the window.
cleanup() { kill "$SERVER" 2>/dev/null; wait "$SERVER" 2>/dev/null; }
trap cleanup EXIT INT TERM HUP

for _ in $(seq 1 100); do
  curl -s -o /dev/null "http://127.0.0.1:$PORT/api/documents" && break
  kill -0 "$SERVER" 2>/dev/null || break
done

[ -z "$NO_OPEN" ] && open "http://127.0.0.1:$PORT"
wait "$SERVER"
