# Definisce l'immagine base Python
FROM python:3.13-slim

WORKDIR /app

# Installazione delle dipendenze Python
RUN pip install --no-cache-dir aiohttp==3.12.15 pyyaml==6.0.2

# 1. Creazione dell'utente non privilegiato
RUN useradd --create-home --shell /usr/sbin/nologin appuser

# 2. Copia dei file
COPY . /app/

# 3. Permessi del file di avvio
RUN chmod +x /app/start.sh

# 4. Cambia la proprietà globale di TUTTI i file del progetto ad appuser
RUN chown -R appuser:appuser /app

# 5. Passa all'utente non privilegiato per l'esecuzione finale
USER appuser

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://localhost:8080/health', timeout=3).status == 200 else 1)"

CMD ["/app/start.sh"]
