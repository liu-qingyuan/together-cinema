# Together Cinema

[English](README.md) · [简体中文](README.zh-CN.md)

**[Project website](https://liu-qingyuan.github.io/together-cinema/)** · **[Host your own](https://liu-qingyuan.github.io/together-cinema/deploy/en.html)** · [Viewer guide](https://liu-qingyuan.github.io/together-cinema/help/en.html)

[![MIT license](https://img.shields.io/github/license/liu-qingyuan/together-cinema)](LICENSE)
[![Latest release](https://img.shields.io/github/v/release/liu-qingyuan/together-cinema)](https://github.com/liu-qingyuan/together-cinema/releases/latest)
[![Main branch tests and container smoke](https://github.com/liu-qingyuan/together-cinema/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/liu-qingyuan/together-cinema/actions/workflows/ci.yml?query=branch%3Amain)
[![Deploy with Docker Compose](https://img.shields.io/badge/Docker-Compose-2496ED)](https://liu-qingyuan.github.io/together-cinema/deploy/en.html)
[![Feature requests and bug reports](https://img.shields.io/badge/feedback-GitHub_Issues-475569)](https://github.com/liu-qingyuan/together-cinema/issues/new/choose)
[![Release feed](https://img.shields.io/badge/RSS-releases-e78024)](https://github.com/liu-qingyuan/together-cinema/releases.atom)
[![Main branch commit feed](https://img.shields.io/badge/RSS-commits-e78024)](https://github.com/liu-qingyuan/together-cinema/commits/main.atom)

**Different places. The same moment.** A self-hosted watch party: synchronized playback, a shared library, timed comments, subtitles, chat and voice.

[![Two sessions in one demo room: a light desktop and a dark mobile viewport, paused at the same moment](docs/showcase/hero.webp)](docs/showcase/README.md)

[20-second walkthrough](docs/showcase/tour.webp) · [Desktop view](docs/showcase/desktop.webp) · [Mobile view](docs/showcase/mobile.webp)

## Screenshots

| Enter a room | Library: Local and Online |
| --- | --- |
| <a href="docs/showcase/entry.webp"><img src="docs/showcase/entry.webp" width="420" alt="Room-code entry beneath a starry mountain sky"></a> | <a href="docs/site/shots/en-library.webp"><img src="docs/site/shots/en-library.webp" width="420" alt="Library with the Local and Online switch: two demo films and Add a video"></a> |
| **Friends' comments above external ones** | **Subtitle offset, per screen** |
| <a href="docs/showcase/en-danmaku-playing.webp"><img src="docs/showcase/en-danmaku-playing.webp" width="420" alt="Rainbow-framed member comments from Mia, Leo and Sam above coloured external comments"></a> | <a href="docs/showcase/en-subtitles-offset.webp"><img src="docs/showcase/en-subtitles-offset.webp" width="420" alt="Subtitle offset menu at +0.5 s over a generated film with an English subtitle line"></a> |
| **Comment matching** | **Subtitle matching and OpenSubtitles** |
| <a href="docs/showcase/en-danmaku-matching.webp"><img src="docs/showcase/en-danmaku-matching.webp" width="280" alt="Comment matching with Bilibili and Tencent Video matches and an episode list"></a> | <a href="docs/showcase/en-subtitles-matching.webp"><img src="docs/showcase/en-subtitles-matching.webp" width="280" alt="Subtitle matching with an upload, an OpenSubtitles download and Downloads left today: 19"></a> |
| **Online video from a pasted link** | **Room voice** |
| <a href="docs/showcase/en-online-video.webp"><img src="docs/showcase/en-online-video.webp" width="280" alt="Online side of the Library: a pasted link, two candidates and This room's online video"></a> | <a href="docs/showcase/en-voice.webp"><img src="docs/showcase/en-voice.webp" width="280" alt="Chat above Room voice with a speaking wave for each member and a Listen slider"></a> |
| **Setup wizard at /admin** | **Site settings** |
| <a href="docs/showcase/en-admin-wizard.webp"><img src="docs/showcase/en-admin-wizard.webp" width="420" alt="Setup wizard with the setup code and an administrator password"></a> | <a href="docs/showcase/en-admin-settings.webp"><img src="docs/showcase/en-admin-settings.webp" width="280" alt="Site settings: subtitle search, voice, disk reserve and deployment status"></a> |
| **Your own scenery** | **Screening journal** |
| <a href="docs/showcase/scenes.webp"><img src="docs/showcase/scenes.webp" width="420" alt="Cherry-blossom scene in the personal gallery"></a> | <a href="docs/showcase/journal.webp"><img src="docs/showcase/journal.webp" width="420" alt="Filmstrip of built-in sample titles and dates"></a> |

What each feature does → **[project website](https://liu-qingyuan.github.io/together-cinema/)** · [Screenshot tour and credits](docs/showcase/README.md). Captured from a local demo with generated films and sample names; phone views are Chrome viewports.

<a id="start"></a><a id="join-an-invitation"></a><a id="video-discovery"></a>

## Getting started

- **Hosting?** Follow the [Docker deployment guide](https://liu-qingyuan.github.io/together-cinema/deploy/en.html), then open `/admin` with the printed setup code to finish setup.
- **Invited?** Open your friend’s link; no Docker or extension needed. See the [viewer guide](https://liu-qingyuan.github.io/together-cinema/help/en.html).

Room codes do not isolate the library: invite only people you trust, over protected HTTPS, and share only media you may share.

## Star History

<a href="https://star-history.com/#liu-qingyuan/together-cinema&Date">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/svg?repos=liu-qingyuan/together-cinema&type=Date&theme=dark" />
    <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/svg?repos=liu-qingyuan/together-cinema&type=Date" />
    <img alt="Star History chart for Together Cinema" src="https://api.star-history.com/svg?repos=liu-qingyuan/together-cinema&type=Date" />
  </picture>
</a>

## Acknowledgements

[Artplayer](https://github.com/zhw2590582/ArtPlayer) · [hls.js](https://github.com/video-dev/hls.js) · [danmaku](https://github.com/weizhenye/Danmaku) · [libpgs](https://github.com/Arcus92/libpgs-js) · [aiohttp](https://github.com/aio-libs/aiohttp) · [Playwright](https://github.com/microsoft/playwright-python) · [yt-dlp](https://github.com/yt-dlp/yt-dlp) · [FFmpeg](https://ffmpeg.org/) · [Caddy](https://caddyserver.com/) · [danmu_api](https://github.com/huangxd-/danmu_api) · room wallpapers by their [credited authors](THIRD_PARTY_NOTICES.md#personal-room-wallpapers). Licenses and local changes: [Third-party notices](THIRD_PARTY_NOTICES.md).

[Contribute](CONTRIBUTING.md) · [Architecture](docs/architecture/current.en.md) · [Compatibility](docs/compatibility.md) · [Security](SECURITY.md) · [Releases](https://github.com/liu-qingyuan/together-cinema/releases)

Original code: [MIT](LICENSE). Third-party media and libraries retain [their own licenses](THIRD_PARTY_NOTICES.md).
