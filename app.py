import asyncio
import base64
import json
import re
import time
import yaml
import xml.etree.ElementTree as ET
from datetime import datetime
from zoneinfo import ZoneInfo
from urllib.parse import urljoin, urlparse

from aiohttp import ClientSession, ClientTimeout, web


# --- COSTANTI GLOBALI IMMUTABILI ---
RAI_USER_AGENT = "rainet/4.0.5"
RAI_APPLETV_UA = "raiplayappletv"
RAI_HBBTV_UA = "HbbTV/1.6.1"
# UA neutro per tutto ciò che non è specificamente Rai (Sky, dinamici,
# diretti). Evita che RAI_USER_AGENT si propaghi per default a richieste
# che con Rai non c'entrano nulla.
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)
TIMEOUT = ClientTimeout(total=25)
URI_ATTRIBUTE = re.compile(r'URI="([^"]+)"')

# Endpoint CloudFront/Xumo usato dai canali Rakuten "stitched" (ad
# inserimento pubblicitario server-side). L'hash dopo /v1/master/ è
# fisso per canale; l'UUID di sessione nel manifest restituito cambia
# ad ogni chiamata e va richiesto fresco ogni volta (come il relinker
# Rai), non salvato staticamente in config.yaml.
RAKUTEN_STITCHED_BASE = (
    "https://d39g1vxj2ef6in.cloudfront.net/v1/master/"
    "3fec3e5cac39a52b2132f9c66c83dae043dc17d4/prod-rakuten-stitched/master.m3u8"
)

# Endpoint generico Rakuten per creare una sessione di streaming e
# ottenere l'URL del manifest (POST, body JSON con content_id). Usato
# da canali come "Serie Crime" che, a differenza dei canali stitched
# Xumo sopra, richiedono una vera registrazione di sessione lato
# server (streaming_id) prima che il manifest sia raggiungibile.
# L'URL restituito ha vita breve: va richiesto e usato immediatamente
# nella stessa richiesta, mai salvato o riutilizzato.
RAKUTEN_AVOD_STREAMINGS_URL = (
    "https://gizmo.rakuten.tv/v3/avod/streamings"
    "?classification_id=36&device_identifier=web"
    "&device_stream_audio_quality=2.0&device_stream_hdr_type=NONE"
    "&device_stream_video_quality=FHD&disable_dash_legacy_packages=false"
    "&locale=it&market_code=it"
)
# ------------------------------------


# --- VARIABILI GLOBALI DI CONFIGURAZIONE ---
CHANNELS = {}
DIRECT_CHANNELS = {}
DYNAMIC_CHANNELS = {}
RAKUTEN_STITCHED_CHANNELS = {}
RAKUTEN_AVOD_CHANNELS = {}
ALLOWED_HOST_SUFFIXES = []
CHANNEL_ORDER = []
PROXY_PUBLIC_URL = None

# Cache degli URL dei canali dinamici
DYNAMIC_CACHE = {}
DYNAMIC_LOCKS = {}

# Rinnova il token prima della sua scadenza effettiva
DYNAMIC_CACHE_MARGIN = 30
# ---------------------------------------------


def load_config(file_path="/app/config.yaml"):
    """Carica la configurazione dai file YAML."""
    global CHANNELS, DIRECT_CHANNELS
    global DYNAMIC_CHANNELS, RAKUTEN_STITCHED_CHANNELS, RAKUTEN_AVOD_CHANNELS
    global ALLOWED_HOST_SUFFIXES
    global CHANNEL_ORDER, PROXY_PUBLIC_URL

    try:
        with open(file_path, "r") as f:
            config = yaml.safe_load(f)

        # Domini consentiti
        ALLOWED_HOST_SUFFIXES = config.get(
            "network_config", {}
        ).get("allowed_host_suffixes", [])
        # Host dei canali Pluto: jmp2.uk risolve nello stitcher Pluto,
        # i segmenti e le chiavi AES stanno su *.plutotv.net.
        # Nel config di produzione su omv mancano (il bind mount non
        # si aggiorna col pull), quindi stanno nel codice.
        for suffix in ("jmp2.uk", ".pluto.tv", ".plutotv.net"):
            if suffix not in ALLOWED_HOST_SUFFIXES:
                ALLOWED_HOST_SUFFIXES.append(suffix)

        # Ordine canali e URL pubblico
        CHANNEL_ORDER = config.get("channel_order", [])
        PROXY_PUBLIC_URL = config.get("proxy_config", {}).get("public_url")

        # Mappa Rai Channels
        CHANNELS = {}
        for slug, cfg in config.get("rai_channels", {}).items():
            CHANNELS[slug] = {
                "name": cfg["name"],
                "content_id": str(cfg["content_id"]),
                "meta": {
                    "tvg_id": cfg.get("tvg_id", ""),
                    "logo": cfg.get("logo", ""),
                    "group": cfg.get("group", "Italia"),
                }
            }

        # Mappa Direct Channels
        DIRECT_CHANNELS = {}
        for slug, cfg in config.get("direct_channels", {}).items():
            DIRECT_CHANNELS[slug] = {
                "name": cfg["name"],
                "url": cfg["url"],
                "meta": {
                    "tvg_id": cfg.get("tvg_id", ""),
                    "logo": cfg.get("logo", ""),
                    "group": cfg.get("group", "Italia"),
                }
            }

        # Mappa Dynamic Channels
        DYNAMIC_CHANNELS = {}
        for slug, cfg in config.get("dynamic_channels", {}).items():
            DYNAMIC_CHANNELS[slug] = {
                "name": cfg["name"],
                "asset_id": str(cfg["asset_id"]),
                "meta": {
                    "tvg_id": cfg.get("tvg_id", ""),
                    "logo": cfg.get("logo", ""),
                    "group": cfg.get("group", "Italia"),
                }
            }

        # Mappa Rakuten Stitched Channels (Xumo via CloudFront, SSAI:
        # l'URL del manifest va rigenerato ad ogni richiesta, non è
        # un link fisso come i canali Rakuten già in direct_channels)
        RAKUTEN_STITCHED_CHANNELS = {}
        for slug, cfg in config.get("rakuten_stitched_channels", {}).items():
            RAKUTEN_STITCHED_CHANNELS[slug] = {
                "name": cfg["name"],
                "rtv_channel_name": cfg["rtv_channel_name"],
                "xumo_channel_id": str(cfg["xumo_channel_id"]),
                "xumo_content_id": str(cfg["xumo_content_id"]),
                "meta": {
                    "tvg_id": cfg.get("tvg_id", ""),
                    "logo": cfg.get("logo", ""),
                    "group": cfg.get("group", "Rakuten TV"),
                }
            }

        # Mappa Rakuten AVOD Channels (sessione via POST /v3/avod/streamings,
        # come "Serie Crime"): il content_id è lo slug Rakuten ufficiale
        RAKUTEN_AVOD_CHANNELS = {}
        for slug, cfg in config.get("rakuten_avod_channels", {}).items():
            RAKUTEN_AVOD_CHANNELS[slug] = {
                "name": cfg["name"],
                "content_id": cfg["content_id"],
                "audio_language": cfg.get("audio_language", "ITA"),
                "meta": {
                    "tvg_id": cfg.get("tvg_id", ""),
                    "logo": cfg.get("logo", ""),
                    "group": cfg.get("group", "Rakuten TV"),
                }
            }

        print("✅ Configurazione caricata con successo.")
        print(f"   Rai: {len(CHANNELS)} | Diretti: {len(DIRECT_CHANNELS)} | Dinamici: {len(DYNAMIC_CHANNELS)} | Rakuten stitched: {len(RAKUTEN_STITCHED_CHANNELS)} | Rakuten avod: {len(RAKUTEN_AVOD_CHANNELS)} | Ordine: {len(CHANNEL_ORDER)}")

    except FileNotFoundError:
        print(
            "❌ ERRORE CRITICO: File di configurazione "
            "'config.yaml' non trovato in /app. "
            "Controlla il bind mount."
        )
        exit(1)

    except yaml.YAMLError as e:
        print(f"❌ ERRORE CRITICO: Errore di parsing di YAML: {e}")
        exit(1)


# Esegui il caricamento della configurazione subito all'avvio
load_config()


def public_base(request):
    if PROXY_PUBLIC_URL:
        return PROXY_PUBLIC_URL
    return f"{request.scheme}://{request.host}"


def encode_url(value):
    return base64.urlsafe_b64encode(value.encode()).decode().rstrip("=")


def decode_url(value):
    return base64.urlsafe_b64decode(
        value + "=" * (-len(value) % 4)
    ).decode()


def is_allowed(url):
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()

    return (
        parsed.scheme == "https"
        and any(
            host.endswith(suffix)
            for suffix in ALLOWED_HOST_SUFFIXES
        )
    )


def guess_extension(url):
    """
    Determina l'estensione da esporre nel path proxato in base
    all'URL sorgente, per superare il controllo allowed_segment_extensions
    di FFmpeg (Jellyfin), che valuta solo l'estensione dell'URL che
    riceve, non il Content-Type della risposta.
    """
    path = urlparse(url).path.lower()

    if path.endswith(".m3u8"):
        return ".m3u8"
    if path.endswith(".ts"):
        return ".ts"
    if path.endswith(".m4s"):
        return ".m4s"
    if path.endswith(".mp4"):
        return ".mp4"
    if path.endswith(".aac"):
        return ".aac"

    # Fallback: molti segmenti Rai/Sky hanno query string dopo il vero
    # nome file (es. .../streamPlaylist.m3u8?token=...), urlparse
    # gestisce già solo il path quindi qui è già pulito; se non
    # riconosciuto, assumiamo .ts perché è il caso più comune per i
    # segmenti media.
    return ".ts"


def proxied_url(request, url, source=None):
    suffix = f"?src={source}" if source else ""
    ext = guess_extension(url)
    return f"{public_base(request)}/fetch/{encode_url(url)}{ext}{suffix}"


def rewrite_manifest(request, manifest, source_url, source=None, direct=False):
    """
    Riscrive gli URL di un manifest HLS.

    Modalità normale: ogni URL diventa /fetch/... sul proxy, quindi
    anche i segmenti video passano dal proxy (e dalla sua linea).

    Modalità direct: gli URL relativi diventano assoluti verso
    l'origine e il player scarica varianti e segmenti direttamente
    dal CDN, saltando il proxy. Usata per i canali Rai nella
    playlist-direct: Akamai accetta richieste da qualsiasi IP, ma
    solo con User-Agent rainet (impostato via #EXTVLCOPT in
    playlist, verificato il 2026-12-28).
    """
    def map_url(url):
        absolute = urljoin(source_url, url)
        if direct:
            return absolute
        return proxied_url(request, absolute, source)

    def rewrite_attribute(match):
        return f'URI="{map_url(match.group(1))}"'

    lines = []

    for line in manifest.splitlines():
        if line.startswith("#"):
            lines.append(
                URI_ATTRIBUTE.sub(rewrite_attribute, line)
            )
        elif line.strip():
            lines.append(map_url(line.strip()))
        else:
            lines.append(line)

    return "\n".join(lines) + "\n"


async def fetch(session, url, headers=None):
    if not is_allowed(url):
        raise web.HTTPForbidden(text="Host non consentito")

    try:
        if headers:
            response = await session.get(
                url,
                allow_redirects=True,
                headers=headers
            )
        else:
            response = await session.get(
                url,
                allow_redirects=True
            )
        # 206 è una risposta legittima quando inoltriamo una Range
        # request: raise_for_status() la accetta comunque perché è
        # nel range 2xx, quindi nessuna modifica necessaria qui.
        response.raise_for_status()
        return response

    except asyncio.TimeoutError as exc:
        raise web.HTTPGatewayTimeout(
            text="Timeout del flusso"
        ) from exc

    except Exception as exc:
        raise web.HTTPBadGateway(
            text=f"Flusso non disponibile: {exc}"
        ) from exc


async def get_rai_stream_url(session, content_id):
    """
    Recupera l'URL HLS di un canale Rai dal relinker.
    [TEST] Prova output=7 (rainet/4.0.5) prima, poi fallback a output=62.
    """
    # --------------------------------------------------
    # STRATEGIA 1: output=7 + rainet/4.0.5 (redirect)
    # --------------------------------------------------
    url7 = (
        "https://mediapolis.rai.it/relinker/relinkerServlet.htm"
        f"?cont={content_id}&output=7&forceUserAgent={RAI_USER_AGENT}"
    )
    try:
        resp = await session.get(url7, allow_redirects=True)
        final_url = str(resp.url)
        resp.release()

        if "video_no_available" not in final_url:
            print(f"✅ Rai {content_id} via output=7: {final_url[:80]}...")
            return final_url

    except Exception as e:
        print(f"⚠️ Rai {content_id} output=7 failed: {e}")

    # --------------------------------------------------
    # STRATEGIA 2: output=62 + raiplayappletv (JSON)
    # --------------------------------------------------
    url62 = (
        "https://mediapolis.rai.it/relinker/relinkerServlet.htm"
        f"?cont={content_id}&output=62&forceUserAgent={RAI_APPLETV_UA}"
    )
    try:
        resp = await session.get(
            url62,
            headers={"User-Agent": RAI_HBBTV_UA},
            allow_redirects=True
        )
        body = await resp.text()
        resp.release()

        data = json.loads(body)

        video_url = None
        if "video" in data and data["video"]:
            video_url = data["video"][0]
        elif "playlist" in data:
            for item in data["playlist"]:
                if item.get("type") == "main" and item.get("url"):
                    video_url = item["url"]
                    break

        if video_url and "video_no_available" not in video_url and video_url.startswith("http"):
            print(f"✅ Rai {content_id} via output=62: {video_url[:80]}...")
            return video_url

    except Exception as e:
        print(f"⚠️ Rai {content_id} output=62 failed: {e}")

    return None


async def get_rakuten_stitched_url(session, rtv_channel_name, xumo_channel_id, xumo_content_id):
    """
    Recupera un URL master.m3u8 fresco per un canale Rakuten "stitched"
    (Xumo via CloudFront), come FilmRise Sci-Fi. Il manifest master
    contiene un nuovo UUID di sessione ad ogni chiamata: va richiesto
    al momento, non salvato come URL statico.
    """
    params = (
        f"?ads.rtv_channel_name={rtv_channel_name}"
        f"&ads.rakuten_market=it"
        f"&ads.xumo_channelId={xumo_channel_id}"
        f"&ads.xumo_contentId={xumo_content_id}"
        f"&ads.rakuten_content_type=live_channels"
    )
    url = RAKUTEN_STITCHED_BASE + params

    try:
        resp = await session.get(url, allow_redirects=True)
        body = await resp.text()
        resp.release()

        if body.strip().startswith("#EXTM3U"):
            print(f"✅ Rakuten stitched {rtv_channel_name}: manifest ok")
            return str(resp.url), body

    except Exception as e:
        print(f"⚠️ Rakuten stitched {rtv_channel_name} failed: {e}")

    return None, None


async def get_rakuten_avod_url(session, content_id, audio_language="ITA"):
    """
    Crea una sessione di streaming Rakuten via POST /v3/avod/streamings
    e restituisce l'URL del manifest fresco. A differenza dei canali
    "stitched" (Xumo), questi richiedono una vera registrazione di
    sessione lato server (streaming_id) — l'URL restituito ha vita
    breve: va usato immediatamente, mai salvato o riutilizzato.
    """
    body = {
        "audio_language": audio_language,
        "audio_quality": "2.0",
        "classification_id": 36,
        "content_id": content_id,
        "content_type": "live_channels",
        "device_serial": "not implemented",
        "player": "web:HLS-NONE:NONE",
        "strict_video_quality": False,
        "subtitle_language": "MIS",
        "video_type": "stream",
    }

    try:
        resp = await session.post(
            RAKUTEN_AVOD_STREAMINGS_URL,
            json=body,
            headers={
                "Origin": "https://rakuten.tv",
                "Referer": "https://rakuten.tv/",
            },
        )
        payload = await resp.json()
        resp.release()

        stream_infos = (payload.get("data") or {}).get("stream_infos") or []
        if stream_infos and stream_infos[0].get("url"):
            manifest_url = stream_infos[0]["url"]
            print(f"✅ Rakuten avod {content_id}: sessione creata")

            manifest_resp = await session.get(manifest_url, allow_redirects=True)
            manifest_body = await manifest_resp.text()
            final_url = str(manifest_resp.url)
            manifest_resp.release()

            if manifest_body.strip().startswith("#EXTM3U"):
                return final_url, manifest_body

    except Exception as e:
        print(f"⚠️ Rakuten avod {content_id} failed: {e}")

    return None, None


async def get_dynamic_stream(request, channel):
    """
    Recupera l'URL HLS di un canale dinamico tramite l'API del provider.

    L'URL viene memorizzato in cache fino a 30 secondi prima
    della scadenza del token.
    """

    if channel not in DYNAMIC_CHANNELS:
        raise web.HTTPNotFound(
            text="Canale dinamico sconosciuto"
        )

    asset_id = DYNAMIC_CHANNELS[channel]["asset_id"]

    # Un lock separato per ogni canale evita richieste duplicate
    # all'API quando arrivano piu richieste contemporaneamente.
    lock = DYNAMIC_LOCKS.setdefault(
        channel,
        asyncio.Lock()
    )

    async with lock:

        now = time.time()

        # --------------------------------------------------
        # CONTROLLO CACHE
        # --------------------------------------------------

        cached = DYNAMIC_CACHE.get(channel)

        if cached:
            stream_url, expires_at = cached

            if now < expires_at - DYNAMIC_CACHE_MARGIN:
                return stream_url

        # --------------------------------------------------
        # RICHIESTA NUOVO URL
        # --------------------------------------------------

        api_url = (
            # apid.sky.it dismesso da Sky ("apid is
            # decomissioning", verificato il 2026-12-28): il
            # player ufficiale usa video.sky.it/api/v1, stessa
            # risposta con streaming_url.
            "https://video.sky.it/api/v1/getLivestream"
            f"?id={asset_id}&isMobile=false"
        )

        try:
            async with request.app["session"].get(
                api_url
            ) as response:

                response.raise_for_status()
                data = await response.json()

        except asyncio.TimeoutError as exc:
            raise web.HTTPGatewayTimeout(
                text=f"Timeout API per il canale {channel}"
            ) from exc

        except Exception as exc:
            raise web.HTTPBadGateway(
                text=(
                    f"Impossibile ottenere lo stream "
                    f"di {channel}: {exc}"
                )
            ) from exc

        # --------------------------------------------------
        # ESTRAZIONE STREAMING URL
        # --------------------------------------------------

        stream_url = data.get("streaming_url")

        if not stream_url:
            raise web.HTTPBadGateway(
                text=(
                    f"L'API non ha restituito uno "
                    f"streaming_url per {channel}"
                )
            )

        # --------------------------------------------------
        # CONTROLLO SICUREZZA URL
        # --------------------------------------------------

        if not is_allowed(stream_url):
            raise web.HTTPForbidden(
                text=(
                    f"Host dello stream non consentito "
                    f"per {channel}"
                )
            )

        # --------------------------------------------------
        # DETERMINAZIONE SCADENZA TOKEN
        # --------------------------------------------------

        expires_at = now + 240

        match = re.search(
            r"(?:^|[?~])exp=(\d+)",
            stream_url
        )

        if match:
            expires_at = int(match.group(1))

        # --------------------------------------------------
        # SALVATAGGIO CACHE
        # --------------------------------------------------

        DYNAMIC_CACHE[channel] = (
            stream_url,
            expires_at
        )

        return stream_url


async def stream(request):
    channel = request.match_info["channel"]

    # ======================================================
    # CANALE RAI
    # ======================================================

    if channel in CHANNELS:

        content_id = CHANNELS[channel]["content_id"]

        hls_url = await get_rai_stream_url(
            request.app["session"],
            content_id
        )

        if not hls_url:
            raise web.HTTPBadGateway(
                text="Stream Rai non disponibile (relinker bloccato o manutenzione)"
            )

        response = await fetch(
            request.app["session"],
            hls_url,
            headers={"User-Agent": RAI_USER_AGENT}
        )

    # ======================================================
    # CANALE DINAMICO
    # ======================================================

    elif channel in DYNAMIC_CHANNELS:

        url = await get_dynamic_stream(
            request,
            channel
        )

        response = await fetch(
            request.app["session"],
            url
        )

    # ======================================================
    # CANALE DIRETTO
    # ======================================================

    elif channel in DIRECT_CHANNELS:

        url = DIRECT_CHANNELS[channel]["url"]

        response = await fetch(
            request.app["session"],
            url
        )

    # ======================================================
    # CANALE RAKUTEN STITCHED (Xumo/CloudFront, SSAI)
    # ======================================================

    elif channel in RAKUTEN_STITCHED_CHANNELS:

        info = RAKUTEN_STITCHED_CHANNELS[channel]

        final_url, body = await get_rakuten_stitched_url(
            request.app["session"],
            info["rtv_channel_name"],
            info["xumo_channel_id"],
            info["xumo_content_id"]
        )

        if not body:
            raise web.HTTPBadGateway(
                text="Stream Rakuten non disponibile"
            )

        return web.Response(
            text=rewrite_manifest(
                request,
                body,
                final_url,
                source=None,
                # ?direct=1: URL assoluti, segmenti scaricati dal
                # player diretto dal CDN Rakuten/Xumo. Verificato
                # il 2026-12-28: non legati all'IP che crea la
                # sessione, a differenza dei Rai netrw.
                direct=request.query.get("direct") == "1"
            ),
            content_type="application/vnd.apple.mpegurl",
            headers={
                "Cache-Control": "no-store"
            },
        )

    # ======================================================
    # CANALE RAKUTEN AVOD (sessione via POST /v3/avod/streamings)
    # ======================================================

    elif channel in RAKUTEN_AVOD_CHANNELS:

        info = RAKUTEN_AVOD_CHANNELS[channel]

        final_url, body = await get_rakuten_avod_url(
            request.app["session"],
            info["content_id"],
            info["audio_language"]
        )

        if not body:
            raise web.HTTPBadGateway(
                text="Stream Rakuten non disponibile"
            )

        return web.Response(
            text=rewrite_manifest(
                request,
                body,
                final_url,
                source=None,
                # ?direct=1: URL assoluti, segmenti scaricati dal
                # player diretto dal CDN Rakuten/Xumo. Verificato
                # il 2026-12-28: non legati all'IP che crea la
                # sessione, a differenza dei Rai netrw.
                direct=request.query.get("direct") == "1"
            ),
            content_type="application/vnd.apple.mpegurl",
            headers={
                "Cache-Control": "no-store"
            },
        )

    # ======================================================
    # CANALE SCONOSCIUTO
    # ======================================================

    else:
        raise web.HTTPNotFound(
            text="Canale sconosciuto"
        )

    # ======================================================
    # RECUPERO MANIFEST E VERIFICA VALIDITA
    # ======================================================

    try:
        body_bytes = await response.read()
        body = body_bytes.decode("utf-8", errors="replace")

        # Verifica che sia un manifest HLS valido
        if not body.strip().startswith("#EXTM3U"):
            print(f"❌ Canale {channel}: risposta non è M3U8. Inizia con: {body[:100]!r}")
            raise web.HTTPBadGateway(
                text="Il server ha restituito un flusso non valido (non M3U8)"
            )

        manifest_source = "rai" if channel in CHANNELS else None

        # ?direct=1 (canali dinamici Sky): manifest con URL
        # assoluti verso il CDN, segmenti scaricati dal player
        # senza passare dal proxy.
        direct = (
            request.query.get("direct") == "1"
            and channel in DYNAMIC_CHANNELS
        )

        return web.Response(
            text=rewrite_manifest(
                request,
                body,
                str(response.url),
                source=manifest_source,
                direct=direct
            ),
            content_type="application/vnd.apple.mpegurl",
            headers={
                "Cache-Control": "no-store"
            },
        )

    finally:
        response.release()


async def proxy_fetch(request):
    try:
        raw = request.match_info["encoded_url"]

        # L'estensione (.m3u8/.ts/ecc.) è stata appesa da proxied_url()
        # solo per superare il controllo allowed_segment_extensions di
        # FFmpeg: va tolta prima di decodificare il base64 sottostante.
        for known_ext in (".m3u8", ".ts", ".m4s", ".mp4", ".aac"):
            if raw.endswith(known_ext):
                raw = raw[: -len(known_ext)]
                break

        url = decode_url(raw)

    except Exception as exc:
        raise web.HTTPBadRequest(
            text="URL non valido"
        ) from exc

    source = request.query.get("src")
    fetch_headers = {"User-Agent": RAI_USER_AGENT} if source == "rai" else {}

    # Propaga la Range request del client (es. probing FFmpeg di
    # Jellyfin) verso l'origine, così l'origine può rispondere 206
    # invece che sempre 200 con il body intero.
    range_header = request.headers.get("Range")
    if range_header:
        fetch_headers["Range"] = range_header

    response = await fetch(
        request.app["session"],
        url,
        headers=fetch_headers or None
    )

    try:
        content_type = response.headers.get(
            "Content-Type",
            "application/octet-stream"
        )

        body = await response.read()

        # Pluto Serie Sci-Fi serve i segmenti .ts con Content-Type
        # mpegurl: fidarsi dell'header faceva decodificare binario
        # come testo (500). Decide il contenuto: manifest solo se
        # inizia davvero con #EXTM3U.
        if body.lstrip().startswith(b"#EXTM3U"):

            return web.Response(
                text=rewrite_manifest(
                    request,
                    body.decode("utf-8", "replace"),
                    str(response.url),
                    source=source
                ),
                content_type=(
                    "application/vnd.apple.mpegurl"
                ),
                headers={
                    "Cache-Control": "no-store"
                },
            )

        out_headers = {
            "Content-Type": content_type,
            "Cache-Control": "no-store",
            "Accept-Ranges": "bytes"
        }

        # Se l'origine ha risposto 206 (o comunque ci ha dato
        # Content-Range), inoltriamo lo stesso status/header al
        # client così il probing Range di Jellyfin vede una risposta
        # coerente invece di un 200 "muto" col body completo.
        content_range = response.headers.get("Content-Range")
        if response.status == 206 and content_range:
            out_headers["Content-Range"] = content_range
            return web.Response(
                status=206,
                body=body,
                headers=out_headers,
            )

        return web.Response(
            body=body,
            headers=out_headers,
        )

    finally:
        response.release()


async def playlist(request, direct=False):
    lines = ['#EXTM3U url-tvg="https://raw.githubusercontent.com/ciux23/rakuten-it-epg/master/epg_finale.xml"']

    base = public_base(request)

    # ======================================================
    # COSTRUZIONE LISTA ORDINATA DI TUTTI I CANALI
    # ======================================================
    all_slugs = []
    seen = set()

    # 1. Prima quelli in channel_order (se esistono)
    for slug in CHANNEL_ORDER:
        if slug in CHANNELS or slug in DYNAMIC_CHANNELS or slug in DIRECT_CHANNELS:
            if slug not in seen:
                all_slugs.append(slug)
                seen.add(slug)

    # 2. Poi i Rai non in channel_order
    for slug in CHANNELS:
        if slug not in seen:
            all_slugs.append(slug)
            seen.add(slug)

    # 3. Poi i Dinamici non in channel_order
    for slug in DYNAMIC_CHANNELS:
        if slug not in seen:
            all_slugs.append(slug)
            seen.add(slug)

    # 4. Poi i Diretti non in channel_order (Rakuten, Pluto, ecc.)
    for slug in DIRECT_CHANNELS:
        if slug not in seen:
            all_slugs.append(slug)
            seen.add(slug)

    # 5. Poi i Rakuten Stitched (FilmRise Sci-Fi, ecc.)
    for slug in RAKUTEN_STITCHED_CHANNELS:
        if slug not in seen:
            all_slugs.append(slug)
            seen.add(slug)

    # 6. Infine i Rakuten AVOD (Serie Crime, ecc.)
    for slug in RAKUTEN_AVOD_CHANNELS:
        if slug not in seen:
            all_slugs.append(slug)
            seen.add(slug)

    # ======================================================
    # GENERAZIONE RIGHE PLAYLIST
    # ======================================================
    for idx, slug in enumerate(all_slugs, start=1):
        info = None
        channel_type = None

        if slug in CHANNELS:
            info = CHANNELS[slug]
            channel_type = "rai"
        elif slug in DYNAMIC_CHANNELS:
            info = DYNAMIC_CHANNELS[slug]
            channel_type = "dynamic"
        elif slug in DIRECT_CHANNELS:
            info = DIRECT_CHANNELS[slug]
            channel_type = "direct"
        elif slug in RAKUTEN_STITCHED_CHANNELS:
            info = RAKUTEN_STITCHED_CHANNELS[slug]
            channel_type = "rakuten_stitched"
        elif slug in RAKUTEN_AVOD_CHANNELS:
            info = RAKUTEN_AVOD_CHANNELS[slug]
            channel_type = "rakuten_avod"
        else:
            continue

        name = info["name"]
        meta = dict(info.get("meta", {}))

        extinf = (
            f'#EXTINF:-1 '
            f'tvg-id="{meta.get("tvg_id", "")}" '
            f'tvg-name="{name}" '
            f'tvg-logo="{meta.get("logo", "")}" '
            f'tvg-chno="{idx}" '
            f'group-title="{meta.get("group", "Italia")}",'
            f'{name}'
        )
        lines.append(extinf)

        # ======================================================
        # RAI  ->  via proxy /stream/{slug}: Rai blocca (403) le
        # richieste dirette dal client con User-Agent non da browser;
        # instradando via proxy controlliamo noi lo User-Agent HTTP
        # reale della richiesta e bypassiamo il blocco.
        # ======================================================
        if channel_type == "rai":
            if direct:
                # Playlist direct (player che rispettano EXTVLCOPT,
                # es. IPTVnator/VLC): l'URL è il relinker Rai stesso.
                # Deve risolverlo il player, dal suo IP: il token
                # netrw/Akamai è legato all'IP che chiama il
                # relinker, quindi se lo risolve il proxy i segmenti
                # danno 403 da qualsiasi altro IP (verificato il
                # 2026-12-28). Con UA rainet via EXTVLCOPT il player
                # segue il redirect e scarica i segmenti diretto,
                # senza farli passare dal proxy.
                lines.append(
                    f"#EXTVLCOPT:http-user-agent={RAI_USER_AGENT}"
                )
                lines.append(
                    "https://mediapolis.rai.it/relinker/"
                    "relinkerServlet.htm"
                    f"?cont={info['content_id']}&output=7"
                    f"&forceUserAgent={RAI_USER_AGENT}"
                )
            else:
                lines.append(f"{base}/stream/{slug}")

        # ======================================================
        # SKY / DINAMICI  ->  SEMPRE via proxy /stream/{slug}
        # ======================================================
        elif channel_type == "dynamic":
            if direct:
                lines.append(
                    f"#EXTVLCOPT:http-user-agent={DEFAULT_USER_AGENT}"
                )
                lines.append(f"{base}/stream/{slug}?direct=1")
            else:
                lines.append(f"{base}/stream/{slug}")

        # ======================================================
        # DIRETTI (Mediaset, Aurora, MSVDN, Pluto, Rakuten, ecc.)
        # ======================================================
        elif channel_type == "direct":
            lines.append(info["url"])

        # ======================================================
        # RAKUTEN STITCHED (FilmRise Sci-Fi, ecc.)  ->  SEMPRE via
        # proxy /stream/{slug}: l'URL ha un UUID di sessione che va
        # rigenerato ad ogni richiesta, non può essere statico
        # ======================================================
        elif channel_type == "rakuten_stitched":
            if direct:
                lines.append(
                    f"#EXTVLCOPT:http-user-agent={DEFAULT_USER_AGENT}"
                )
                lines.append(f"{base}/stream/{slug}?direct=1")
            else:
                lines.append(f"{base}/stream/{slug}")

        # ======================================================
        # RAKUTEN AVOD (Serie Crime, ecc.)  ->  SEMPRE via proxy
        # /stream/{slug}: l'URL richiede una sessione fresca ad ogni
        # richiesta (streaming_id), non può essere statico
        # ======================================================
        elif channel_type == "rakuten_avod":
            if direct:
                # Il proxy crea la sessione AVOD (POST), ma il
                # manifest restituito ha URL assoluti: i segmenti
                # li scarica il player diretto dal CDN Rakuten.
                lines.append(
                    f"#EXTVLCOPT:http-user-agent={DEFAULT_USER_AGENT}"
                )
                lines.append(f"{base}/stream/{slug}?direct=1")
            else:
                lines.append(f"{base}/stream/{slug}")

    return web.Response(
        text="\n".join(lines) + "\n",
        content_type="audio/x-mpegurl"
    )


async def playlist_direct(request):
    """
    Playlist per player che rispettano #EXTVLCOPT (IPTVnator, VLC):
    i canali Rai scaricano i segmenti direttamente dal CDN Rai
    invece che attraverso il proxy. Il resto è identico alla
    playlist normale, che resta quella da usare su player che
    ignorano EXTVLCOPT (es. SS IPTV su TV).
    """
    return await playlist(request, direct=True)


EPG_URL = (
    "https://raw.githubusercontent.com/ciux23/rakuten-it-epg"
    "/master/epg_finale.xml"
)
EPG_CACHE = {"fetched_at": 0, "data": {}}
EPG_CACHE_TTL = 1800


def ordered_channels():
    """Slug in ordine playlist (channel_order, poi il resto)."""
    slugs, seen = [], set()
    groups = [
        [s for s in CHANNEL_ORDER
         if s in CHANNELS or s in DYNAMIC_CHANNELS
         or s in DIRECT_CHANNELS],
        list(CHANNELS), list(DYNAMIC_CHANNELS),
        list(DIRECT_CHANNELS), list(RAKUTEN_STITCHED_CHANNELS),
        list(RAKUTEN_AVOD_CHANNELS),
    ]
    for group in groups:
        for slug in group:
            if slug not in seen:
                slugs.append(slug)
                seen.add(slug)
    return slugs


def channel_info(slug):
    for table, kind in [
        (CHANNELS, "rai"), (DYNAMIC_CHANNELS, "dynamic"),
        (DIRECT_CHANNELS, "direct"),
        (RAKUTEN_STITCHED_CHANNELS, "rakuten_stitched"),
        (RAKUTEN_AVOD_CHANNELS, "rakuten_avod"),
    ]:
        if slug in table:
            return table[slug], kind
    return None, None


async def api_channels(request):
    """Lista canali JSON per l'app webOS: niente parsing M3U in TV,
    la lista si aggiorna da sola quando cambia il config su omv."""
    base = public_base(request)
    channels = []
    for idx, slug in enumerate(ordered_channels(), start=1):
        info, kind = channel_info(slug)
        if info is None:
            continue
        meta = info.get("meta", {})
        channels.append({
            "num": idx,
            "slug": slug,
            "name": info["name"],
            "type": kind,
            "tvg_id": meta.get("tvg_id", ""),
            "logo": f"{base}/logo/{slug}" if meta.get("logo") else "",
            "group": meta.get("group", "Italia"),
            # Sempre via proxy: in locale i segmenti fanno
            # internet -> omv -> TV una volta sola, e hls.js
            # gestisce audio separato e sessioni Rakuten/Sky.
            "url": f"{base}/stream/{slug}",
        })
    return web.json_response({"channels": channels})


async def api_epg(request):
    """Programma in onda e successivo per tvg_id, dal repo
    rakuten-it-epg, con cache di 30 minuti. Gli orari nel file
    sono ora locale italiana ma etichettati +0200 anche in
    inverno (verificato il 2026-12-31 su Rai 1): si interpreta
    l'ora di parete come Europe/Rome, ignorando l'offset."""
    now = time.time()
    if now - EPG_CACHE["fetched_at"] > EPG_CACHE_TTL:
        try:
            async with request.app["session"].get(EPG_URL) as resp:
                body = await resp.read()
            root = ET.fromstring(body)
            rome = ZoneInfo("Europe/Rome")
            programmes = {}
            for prog in root.iter("programme"):
                try:
                    start = datetime.strptime(
                        prog.get("start")[:14], "%Y%m%d%H%M%S"
                    ).replace(tzinfo=rome).timestamp()
                    stop = datetime.strptime(
                        prog.get("stop")[:14], "%Y%m%d%H%M%S"
                    ).replace(tzinfo=rome).timestamp()
                except (TypeError, ValueError):
                    continue
                if stop < now - 3600 or start > now + 86400:
                    continue
                programmes.setdefault(
                    prog.get("channel"), []
                ).append({
                    "start": int(start * 1000),
                    "stop": int(stop * 1000),
                    "title": prog.findtext("title") or "",
                })
            for items in programmes.values():
                items.sort(key=lambda p: p["start"])
            EPG_CACHE["data"] = programmes
            EPG_CACHE["fetched_at"] = now
        except Exception as e:
            print(f"EPG non aggiornata: {e}")
    return web.json_response({"epg": EPG_CACHE["data"]})


LOGO_CACHE = {}


async def logo(request):
    """Logo canale servito da omv: la TV (Chromium 53) non carica
    i loghi remoti su imgur/wikimedia, in locale li prende."""
    slug = request.match_info["slug"]
    if slug in LOGO_CACHE:
        body, content_type = LOGO_CACHE[slug]
        return web.Response(body=body, content_type=content_type)
    info, _kind = channel_info(slug)
    url = (info or {}).get("meta", {}).get("logo", "")
    if not url:
        raise web.HTTPNotFound(text="Nessun logo")
    try:
        async with request.app["session"].get(url) as resp:
            resp.raise_for_status()
            body = await resp.read()
            content_type = resp.headers.get(
                "Content-Type", "image/png"
            ).split(";")[0]
    except Exception as e:
        raise web.HTTPBadGateway(text=f"Logo non disponibile: {e}")
    LOGO_CACHE[slug] = (body, content_type)
    return web.Response(body=body, content_type=content_type)


async def health(request):
    return web.Response(
        text="ok\n"
    )


async def startup(app):
    app["session"] = ClientSession(
        timeout=TIMEOUT,
        headers={
            "User-Agent": DEFAULT_USER_AGENT
        }
    )


async def cleanup(app):
    await app["session"].close()


@web.middleware
async def cors_middleware(request, handler):
    # L'app webOS (origine file://) carica manifest e segmenti via
    # XHR con hls.js: senza CORS il browser della TV li blocca.
    # Il proxy e' raggiungibile solo da LAN/Tailscale.
    if request.method == "OPTIONS":
        response = web.Response()
    else:
        response = await handler(request)
    response.headers["Access-Control-Allow-Origin"] = "*"
    response.headers["Access-Control-Allow-Methods"] = "GET, OPTIONS"
    response.headers["Access-Control-Allow-Headers"] = "*"
    return response


app = web.Application(middlewares=[cors_middleware])

app.on_startup.append(startup)
app.on_cleanup.append(cleanup)

app.router.add_get(
    "/health",
    health
)

app.router.add_get(
    "/api/channels.json",
    api_channels
)

app.router.add_get(
    "/api/epg.json",
    api_epg
)

app.router.add_get(
    "/logo/{slug}",
    logo
)

app.router.add_get(
    "/playlist.m3u",
    playlist
)

app.router.add_get(
    "/playlist-direct.m3u",
    playlist_direct
)

app.router.add_get(
    "/stream/{channel}",
    stream
)

app.router.add_get(
    "/fetch/{encoded_url}",
    proxy_fetch
)

web.run_app(
    app,
    host="0.0.0.0",
    port=8080
)