# Definisce l'immagine base Python
FROM python:3.13-slim

# AGGIUNTO: Git, OpenSSH e FFmpeg
RUN apt-get update && apt-get install -y --no-install-recommends \
    git \
    openssh-client \
    ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Installazione delle dipendenze Python
RUN pip install --no-cache-dir aiohttp==3.12.15 pyyaml==6.0.2 curl-cffi requests

# 1. Creazione dell'utente non privilegiato
RUN useradd --create-home --shell /usr/sbin/nologin appuser

# 2. Copia dei file
COPY . /app/

# 3. Creazione directory per HLS TS proxy
RUN mkdir -p /tmp/hls && chown -R appuser:appuser /tmp/hls

# 4. Permessi del file di avvio
RUN chmod +x /app/start.sh

# 5. Configurazione Git
RUN git config --global safe.directory '*'

# 6. Cambia la proprietà globale di TUTTI i file del progetto ad appuser
RUN chown -R appuser:appuser /app

# 7. Passa all'utente non privilegiato per l'esecuzione finale
USER appuser

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://localhost:8080/health', timeout=3).status == 200 else 1)"

CMD ["/app/start.sh"]