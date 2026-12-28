# IPTV Stream Manager

IPTV Stream Manager is a lightweight IPTV proxy and playlist manager based on Python and aiohttp.

It generates a personal IPTV playlist compatible with M3U players such as SS IPTV, IPTV Smarters, Kodi and other compatible clients.

The project provides a ready-to-use configuration with selected channels, metadata, logos and HLS stream proxy support.

## Features

- Automatic M3U playlist generation
- Rai channels support
- Mediaset channels support
- Dynamic stream support
- HLS proxy and manifest rewriting
- Channel metadata support:
  - channel name
  - tvg-id
  - logo
  - group information
- Docker Compose deployment
- Health monitoring endpoint

## Quick Start

The prebuilt image is published on GitHub Container Registry, so no local build is required.

1. Install Docker and Docker Compose.
2. Clone this repository:

```bash
git clone https://github.com/ciux23/iptv-stream-manager.git
```

3. Enter the project directory:

```bash
cd iptv-stream-manager
```

4. Start the service:

```bash
docker compose up -d
```

This pulls `ghcr.io/ciux23/iptv-stream-manager:latest` and starts the container — no build step needed.

## Building from Source

If you prefer to build the image yourself instead of using the prebuilt one:

```bash
docker compose -f compose.dev.yaml up -d --build
```

`compose.dev.yaml` builds the image locally using the included `Dockerfile`.

## Usage

After starting the container, the IPTV playlist is available at:

```text
http://YOUR_SERVER_IP:8090/playlist.m3u
```

Example:

```text
http://192.168.0.100:8090/playlist.m3u
```

A second playlist is available for players that honour `#EXTVLCOPT`
(such as IPTVnator and VLC), useful when watching remotely so Rai
segments are downloaded directly from the Rai CDN instead of through
the proxy connection:

```text
http://YOUR_SERVER_IP:8090/playlist-direct.m3u
```

Keep using the normal playlist on players that ignore `#EXTVLCOPT`
(such as SS IPTV on TVs), otherwise Rai channels will fail with 403.

## Health Check

Verify the service status:

```text
http://YOUR_SERVER_IP:8090/health
```

Example response:

```text
ok
```

## Configuration

Main configuration file:

```text
config.yaml
```

It contains:

- allowed network domains
- channel configuration
- stream sources
- service parameters


## Project Structure

```text
iptv-stream-manager/

├── app.py
├── Dockerfile
├── compose.yaml
├── compose.dev.yaml
├── config.yaml
├── start.sh
├── LICENSE
└── README.md
```

## Compatible IPTV Players

The generated M3U playlist can be used with IPTV clients supporting standard M3U playlists, including:

- SS IPTV (Tested on Lg WebOs TV)
- IPTV Smarters (Tested on IPTVnator on MacOs 26.6)
- Kodi (Tested on Amazon Firestick 3td Gen)
- Other compatible IPTV applications
- 

## Disclaimer

This project is provided for personal and educational purposes.

The software only manages and proxies IPTV streams provided by external sources.

The user is responsible for ensuring that all streams and content accessed through this software are used in compliance with applicable laws and the terms of service of the original providers.

The authors are not responsible for the availability, legality or content of third-party streams.
