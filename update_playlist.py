#!/usr/bin/env python3
"""
update_playlist.py
Legge il file di log di cloudflared, attende se necessario, estrae l'URL,
scarica la playlist locale usando librerie Python native (no curl), 
la aggiorna e la pusha su GitHub.
"""
import os
import re
import time
import subprocess
import sys
import urllib.request
import urllib.error

# ==========================================
# CONFIGURAZIONE
# ==========================================
LOG_FILE_PATH = "/app/tunnel/cloudflared.log"
LOCAL_PROXY_URL = "http://127.0.0.1:8080/playlist.m3u"
FORCED_TUNNEL_URL = ""  # Lascia vuoto per auto-rilevamento, o incolla l'URL se necessario
OUTPUT_FILE = "/app/playlist_output/it-iptv-playlist.m3u"
REPO_DIR = "/app/playlist_output"
# ==========================================

def get_tunnel_url():
    if FORCED_TUNNEL_URL:
        print(f"✅ Utilizzo URL forzato manualmente: {FORCED_TUNNEL_URL}")
        return FORCED_TUNNEL_URL.strip()

    print("🔍 Lettura del file di log di Cloudflared...")
    
    # TENTATIVI DI LETTURA (per evitare la condizione di corsa all'avvio)
    for attempt in range(1, 6):
        if os.path.exists(LOG_FILE_PATH):
            try:
                with open(LOG_FILE_PATH, "r", encoding="utf-8") as f:
                    logs = f.read()
                
                # Regex per catturare l'URL trycloudflare.com
                match = re.search(r'https://[a-zA-Z0-9-]+\.trycloudflare\.com', logs)
                if match:
                    return match.group(0)
            except Exception as e:
                print(f"⚠️ Errore lettura file (tentativo {attempt}): {e}")
        
        print(f"⚠️ URL non ancora presente nel log. Attendo 3 secondi... (Tentativo {attempt}/5)")
        time.sleep(3)

    return None

def main():
    tunnel_url = get_tunnel_url()
    
    if not tunnel_url:
        print("\n❌ IMPOSSIBILE DETERMINARE L'URL DEL TUNNEL dopo 5 tentativi.")
        print("SOLUZIONE: Imposta FORCED_TUNNEL_URL in questo script con l'URL attuale e riprova.")
        sys.exit(1)
        
    print(f"✅ Tunnel identificato: {tunnel_url}")

    print(f"📥 Scarico la playlist dal proxy locale: {LOCAL_PROXY_URL}")
    try:
        # Usiamo urllib (libreria nativa Python) invece di curl, 
        # perché curl non è installato nel container Python.
        with urllib.request.urlopen(LOCAL_PROXY_URL) as response:
            playlist_content = response.read().decode('utf-8')
    except urllib.error.URLError as e:
        print(f"❌ Errore nel scaricare la playlist: {e}")
        sys.exit(1)
    except Exception as e:
        print(f"❌ Errore imprevisto nel download: {e}")
        sys.exit(1)

    print("🔄 Sostituisco l'IP locale con l'URL del Tunnel...")
    playlist_content = playlist_content.replace("http://192.168.8.34:8090", tunnel_url)
    playlist_content = playlist_content.replace("http://127.0.0.1:8080", tunnel_url)
    playlist_content = playlist_content.replace("http://localhost:8080", tunnel_url)

    os.makedirs(os.path.dirname(OUTPUT_FILE), exist_ok=True)
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        f.write(playlist_content)
    print(f"✅ Playlist salvata in {OUTPUT_FILE}")

    print("🚀 Commit e push su GitHub...")
    os.chdir(REPO_DIR)
    subprocess.run(["git", "add", os.path.basename(OUTPUT_FILE)], check=True)
    
    diff_result = subprocess.run(["git", "diff", "--cached", "--quiet"], capture_output=True)
    if diff_result.returncode == 0:
        print("ℹ️ Nessuna modifica alla playlist, skip.")
    else:
        subprocess.run(["git", "commit", "-m", "aggiornamento automatico playlist (specchio esatto del proxy locale)"], check=True)
        subprocess.run(["git", "push"], check=True)
        print("✅ Push su GitHub completato con successo!")

if __name__ == "__main__":
    main()