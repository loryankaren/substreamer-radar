# SubstreamerRadar (Fork)

![SubstreamerRadar](docs/assets/for-repo.jpg)

A fork of [Substreamer](https://github.com/ghenry22/substreamer) with an added **Radar** feature: a new client tab plus a standalone backend service that serves track feeds and can import tracks into your music library.

## What Radar adds

**Radar** provides:
- **track feeds** with navigator modes: `new`, `charts`, `moods`, `genres`;
- **search** against the configured Radar service, with paging;
- **preview playback**:
  - if `previewUrl` is a direct audio URL → plays in the in-app player;
  - otherwise → opens externally;
- **Download/Import**: a button that triggers the Radar server to download audio, tag it, move it into the library, then best-effort trigger a Navidrome scan.

The design goal is that developers can implement **their own Radar server** for any source as long as they follow the API contract, and the client will work without changes.

## License & fork

- This repository is licensed under **GNU GPL v3.0** (see `LICENSE`).
- Upstream project: [ghenry22/substreamer](https://github.com/ghenry22/substreamer).
- For GitHub to show a proper fork relationship, create the repo via GitHub’s Fork UI.

## Support / Donate

If you find **SubstreamerRadar** useful and want to support ongoing development, you can donate here:

- Boosty: https://boosty.to/loryankaren/donate

> Note: This is a community fork of `ghenry22/substreamer`. If you want to support the upstream project, please consider sponsoring the upstream author as well.

## Layout

- `client/` — mobile client (Expo/React Native).
- `server/` — Radar backend (FastAPI).
- `docs/assets/for-repo.jpg` — repository page image.

## How it works (diagram)

```mermaid
flowchart TD
  Client[Client_SubstreamerRadar] -->|RadarAPI| RadarServer[RadarServer]
  RadarServer -->|Search_Feed| OpenSources[OpenSources]
  RadarServer -->|Download_Tag_Move| MusicLibrary[MusicLibrary]
  RadarServer -->|StartScan_SubsonicAPI| Navidrome[Navidrome]
```

- The **client** stores `Radar API Base URL` in settings and calls the server.
- The **Radar server** builds feeds, caches items (SQLite), returns pages, and performs imports.
- The **reference implementation** uses open sources: `internet-archive` (default) + optional `jamendo`.

## Repository styling

You can reuse upstream styling (README structure, badges, screenshots/assets, wording) from [ghenry22/substreamer](https://github.com/ghenry22/substreamer) to keep the fork polished.

Notes:
- If you copy images/assets, keep them under `docs/assets/` and use relative links.
- Keep upstream license/copyright notices (GPLv3).
- For third‑party logos/brands (App Store/Google Play, etc.), follow the brand owners’ terms.

## Radar API contract (summary)

The client expects:
- `GET  /api/radar?mode=...&limit=20&offset=0&feedId=...&mood=...&genre=...`
- `POST /api/radar/refresh?...`
- `GET  /api/radar/search?q=...&mode=...&limit=20&offset=0&feedId=...&mood=...&genre=...`
- `POST /api/tracks/{id}/download`
  - *(optional)* `GET /api/jobs/{jobId}` — if you implement async imports

Paging response:

```json
{
  "tracks": [],
  "feedId": "string",
  "nextOffset": 20,
  "hasMore": true
}
```

Minimum `Track` fields:
- `id`, `source`, `sourceId`, `title`, `artist`
- `previewUrl`, `downloadUrl`, `downloadable`
- `state` (`not-downloaded`, `imported`, `failed`)

See `server/SERVICE_IMPLEMENTATION.md` and `client/CLIENT_IMPLEMENTATION.md` for the full contract.

### Download response (compatibility note)

The client supports two patterns:
- **sync**: `POST /api/tracks/{id}/download` returns the final result immediately.
- **async**: the server returns a `jobId`, and the client polls `GET /api/jobs/{jobId}`.

Recommended sync payload:

```json
{
  "status": "ok|already_imported|duplicate|not_downloadable|not_found|error",
  "message": "string",
  "path": "/music/Artist/Album/Track.mp3"
}
```

### Example requests

Feed (“new”):

```bash
curl "http://localhost:8092/api/radar?mode=new&limit=20&offset=0"
```

Search:

```bash
curl "http://localhost:8092/api/radar/search?q=daft%20punk&mode=charts&limit=20&offset=0"
```

Import:

```bash
curl -X POST "http://localhost:8092/api/tracks/<trackId>/download"
```

## Reference Radar implementation

Server characteristics:
- open sources: `internet-archive` (default), `jamendo` (optional);
- stable paging contract for the client;
- universal download: direct URL or a `yt-dlp` fallback extractor;
- library import + best-effort Navidrome scan.

### Stable paging (no duplicates)

The server generates a `feedId` and stores a fixed list of `track_id` in SQLite (`feed_sessions`) with a TTL. This ensures:
- stable scrolling;
- no duplicates between pages;
- repeatable results when requesting the next page using the same `feedId`.

### Sources (important)

- **Internet Archive**: items may not have a direct `downloadUrl` upfront — the server can resolve an MP3 by `sourceId` during download.
- **Jamendo** (optional): requires `JAMENDO_CLIENT_ID` and is governed by Jamendo’s Terms (see below).

## Implementing your own Radar server

Minimum requirements for client compatibility:
1. Implement `GET /api/radar`, `GET /api/radar/search`, `POST /api/radar/refresh`.
2. Return tracks in the `Track` shape above. `source` is a free-form string identifier.
3. Implement `POST /api/tracks/{id}/download`:
   - if possible, return a direct `downloadUrl` and set `downloadable=true`;
   - if a direct URL is not available, you may provide `previewUrl` and resolve it server-side during download.
4. Use stable IDs (recommended): `id = "{source}:{sourceId}"`.

## Server quickstart

```bash
cd server
docker compose -f docker-compose.example.yml up -d --build
```

Key env vars:
- `NAVIDROME_URL`, `NAVIDROME_USER`, `NAVIDROME_PASSWORD`
- `INBOX_DIR`, `MUSIC_DIR`, `DB_PATH`
- `JAMENDO_CLIENT_ID` (optional)

### Local data

Recommended mounts:
- `./data:/data` — SQLite, cache, inbox
- `./music:/music` — library (`Artist/Album/Track.ext`)

## Client quickstart

```bash
cd client
npm install
npm run start
```

Set `Radar API Base URL` in the client settings.

## Troubleshooting

- **Feed does not load**: verify `Radar API Base URL` and that `/api/radar` is reachable from your device/emulator.
- **Download returns `not_downloadable`**: the track’s `downloadUrl` could not be resolved.
- **Navidrome does not scan**: verify `NAVIDROME_*` env vars and container user permissions.

## Third‑party notes

- `yt-dlp` is used as an external utility for media resolution/downloading.
- Jamendo is governed by the [API Terms of Use](https://devportal.jamendo.com/api_terms_of_use) (including usage restrictions and attribution requirements).
