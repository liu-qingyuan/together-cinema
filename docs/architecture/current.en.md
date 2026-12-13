# Current architecture: control and media paths

[简体中文](current.md) · [English](current.en.md) · [Back to README](../../README.md)

This describes the current source, not a migration plan. **Together Cinema shares the selected source and playback state, not a screen recording. Video bytes do not travel over WebSocket.** The [current code map](../code-map.md) (Chinese) locates responsibilities and tests; the [deployment guide](../deployment.md) and [security boundary](../../SECURITY.md) cover operation and access protection.

## System context

```mermaid
flowchart TB
  viewers["Viewers: each uses their own browser"]
  cinema["Together Cinema: self-hosted system<br/>Room sync, shared library and optional relay"]
  origin["External media origin<br/>Public pages or media authorized for shared viewing"]
  viewers -->|HTTP / WebSocket: join, sync and request media| cinema
  viewers -->|HTTPS: request media individually in direct mode| origin
  cinema -->|HTTPS: resolve sources; fetch media in relay mode| origin
```

## Runtime units and data ownership

```mermaid
flowchart TB
  subgraph device["Each viewer's device"]
    browser["Browser · HTML / JavaScript<br/>Independent player and personal appearance"]
    preferences["Local preferences<br/>Browser storage / page styles; never broadcast"]
    browser -->|Apply personal settings| preferences
  end
  subgraph host["Self-hosted deployment"]
    gateway["gateway · Rust entry service (default)<br/>Pages, assets, /media and the relay; passes the rest to watch"]
    watch["watch · Python / aiohttp<br/>Room control, HTTP media and source lifecycle"]
    converter["converter · Python / FFmpeg<br/>Separate process for queued uploads"]
    data[("Persistent data · media volume<br/>Library, subtitles, conversion queue and records")]
    extractor["Optional extractor · Python / Chromium<br/>network profile; dynamic-page discovery"]
    watch -->|File I/O: write uploads and jobs; read library| data
    converter -->|File I/O: read jobs and uploaded sources; publish playable files| data
    watch -->|Internal HTTP: request dynamic candidates| extractor
    gateway -->|Read-only: films for /media| data
    gateway -->|HTTP / WebSocket: everything else, unchanged| watch
    gateway -->|Internal HTTP: relay admission and quota leases| watch
  end
  origin["External media origin"]
  browser -->|HTTP / WebSocket: every request| gateway
  browser -.->|WebSocket /ws: submit host operations| watch
  watch -.->|WebSocket /ws: broadcast room snapshots| browser
  browser -->|HTTP: request relayed media| gateway
  browser -->|HTTPS: request direct media| origin
  watch -->|HTTPS: resolve sources| origin
  gateway -->|HTTPS: fetch relayed media| origin
  extractor -->|HTTPS: discover dynamic media| origin
```

Dotted lines pass through the entry service, which forwards them unchanged; `./install.sh --no-gateway` removes it and watch answers the browser directly, relay included ([deployment guide](../deployment.md)). The optional HTTPS gateway (Caddy) and WebRTC / TURN voice paths are omitted. Neither is a video relay or conversion worker. [Compose](../../compose.yml) defines the actual services and shared volumes.

### Four separate paths

| Path | Current behavior | Source entry points |
| --- | --- | --- |
| **Sync control** | Browsers send operations to `/ws`. The server checks the host and broadcasts source, position, pause and playback-rate snapshots. Each browser plays and corrects its own timeline. Chat and danmaku also use room messages, but video bytes do not. | [`control()` / `apply()`](../../web/index.html), [`Room` / `websocket()`](../../cinema/server.py) |
| **Media** | The entry service serves local library files at `/media/{name}` (`watch` does when the entry service is off). Network sources are resolved and explicitly selected, then fetched in direct or relay mode (below). | [`setPlaybackSource()`](../../web/index.html), [`ExternalMedia`](../../cinema/external_media.py) |
| **Background conversion** | When an upload finishes, watch reads and classifies every file by its content. Uploads that only need remuxing or audio conversion (MKV / AVI, including renamed files of those kinds) enter a persistent queue; the separate `converter` runs FFmpeg, copying the video, and publishes successful output to the library; the browser queries job status. Video that would need re-encoding, HDR that would need remuxing and unreadable files are rejected on the spot with 422 and never queued. The video processing panel shows only the film name, status and progress, with no time estimates. Conversion is not part of room sync, and the server never re-encodes video. | [`publish_upload()`](../../cinema/server.py), [`enqueue()` / `work_once()` / `process_job()`](../../cinema/conversion.py) |
| **Personal preferences** | Chinese/English interface language, day/night appearance, personal scenery and subtitle/danmaku visibility affect only the local browser. Some choices persist in browser storage; brightness, contrast and text-subtitle size apply only to the current page. They do not change a friend's display. | [`locale.js`](../../web/assets/locale.js), [`appearance.js`](../../web/assets/appearance.js), [`room-atlas-v2.js`](../../web/assets/room-atlas-v2.js), [page settings](../../web/index.html) |

## Direct or relay?

The server still manages source selection and room sync in both modes. **The host's control rules do not change.**

- **Direct:** every viewer's browser requests media from the origin rather than having the cinema server forward the video. All viewers need origin access and compatible CORS/codec support. Not every request bypasses the app: resolution and source registration remain server-side; the entry HLS playlist is rewritten by the app, with media links pointing to the origin.
- **Server relay:** browsers request `/api/network/{id}/play` from the cinema server. The entry service fetches from the origin and sends media separately to each viewer (`watch` does when the entry service is off). Sources and the 24-hour quota live only in `watch`: the entry service has each relay request admitted by `watch` and leases quota from it, so the quota is never counted twice. This can help when the server can reach the origin but a viewer cannot; it is not a universal fix for CORS, codec or origin restrictions.
- Eligible HLS fragments share a bounded in-memory cache. This **reduces duplicate origin requests, not server egress per viewer**. Relay concurrency, cache and traffic quotas still apply. Network films are not permanently imported into the library.
- Dynamic-page discovery requires the optional `network` profile; static public media does not always need it. No login, paywall, CAPTCHA or DRM bypass is provided, and not every URL is playable.

## Shared and persistent state

- Rooms share the source and playback state, mainly held in `watch` memory and not guaranteed to survive a restart. Screening history and danmaku are persisted separately.
- The library and gallery cover are **deployment-wide**, not private folders per room. A room code is not a password; admitted members can access and manage the shared library. Personal scenery is a local preference, not the shared gallery cover.
- `watch` and `converter` share the media volume. `converter` has no network and knows no rooms; it only publishes newly uploaded films and never changes films already in the library. Background conversion and network relay are separate paths; relay does not invoke the conversion queue.

## Documentation and releases

- [Latest stable release](https://github.com/liu-qingyuan/together-cinema/releases/latest): GitHub Releases owns versions and changes; no second “latest version” number is maintained here. A source release is not a prebuilt application image.
- [Current code map](../code-map.md) (Chinese): responsibilities, entry points and tests for maintainers; this page does not duplicate the test inventory.
- [Historical deployment migration design](../history/architecture.md) and [first distributable version spec](../history/SPEC.md): their Current / Target labels refer to the design-time snapshot, not today's before/after state.
