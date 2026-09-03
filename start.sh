#!/bin/bash

set -e

echo "==================================================="
echo "[INIT] Avvio dei servizi IPTV Manager..."
echo "==================================================="

# Crea directory per HLS TS proxy
mkdir -p /tmp/hls

# 1. Avvio di app.py
echo "[START] Avvio app.py (Proxy/Base Playlist)..."

python /app/app.py &

APP_PID=$!

# 2. Attesa che app.py sia realmente disponibile
echo "[WAIT] Attesa disponibilità app.py..."

until python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=2)" >/dev/null 2>&1; do
    sleep 1
done

echo "[WAIT] app.py pronto."

# 3. Avvio di update_playlist.py
echo "[START] Avvio update_playlist.py (Job Cronico di Risoluzione)..."

python /app/update_playlist.py &

UPDATE_PID=$!

echo "==================================================="
echo "Servizi avviati. App PID: $APP_PID, Update PID: $UPDATE_PID"
echo "==================================================="

# Cattura segnali di interruzione
trap 'echo -e "\n[TERMINATION] Ricevuto segnale di interruzione. Terminazione dei processi..."; kill $APP_PID $UPDATE_PID 2>/dev/null || true' SIGTERM SIGINT

# Attendere i processi
wait $APP_PID
wait $UPDATE_PID