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

[Latest stable release](https://github.com/liu-qingyuan/together-cinema/releases/latest) · [Current architecture: control and media paths](docs/architecture/current.en.md)

**Different places. The same moment.** A self-hosted watch-party space: synchronized playback, a shared library, text chat, optional WebRTC voice, subtitles and personal scenery.

[20-second walkthrough](docs/showcase/tour.webp) · [Host your own cinema](https://liu-qingyuan.github.io/together-cinema/deploy/en.html) · [Join a friend's invitation (no Docker)](https://liu-qingyuan.github.io/together-cinema/help/en.html#start)

[![Two independent sessions in one demo room: a light desktop and a dark mobile viewport, paused at the same moment](docs/showcase/hero.webp)](docs/showcase/README.md)

One friend paused the film at 00:13; both screens stopped on the same frame. [Desktop view](docs/showcase/desktop.webp) · [Mobile view](docs/showcase/mobile.webp). These are real browser captures of a local demo with Chinese UI; the current app also offers English, selected locally in Viewing settings. A mobile viewport is not a physical-phone test.

| Enter a room | Choose a film beside the player |
| --- | --- |
| [![Room-code entry beneath a starry mountain sky](docs/showcase/entry.webp)](docs/showcase/entry.webp) | [![Library with the Local / Online switch: two demo films and Add a video on the Local side](docs/site/shots/en-library.webp)](docs/site/shots/en-library.webp) |
| **Browse the screening journal** | **Choose your personal scenery** |
| [![Filmstrip of built-in sample titles and dates](docs/showcase/journal.webp)](docs/showcase/journal.webp) | [![Cherry-blossom scene in the personal gallery](docs/showcase/scenes.webp)](docs/showcase/scenes.webp) |

[Upload progress and voice settings: see the screenshots](https://liu-qingyuan.github.io/together-cinema/#room-tools).

[Full screenshot tour and artwork credits (Chinese, with English scene headings) →](docs/showcase/README.md). Journal titles and dates in that empty-room capture are explicitly built-in examples, not real viewing history.

## Timed comments (danmaku)

- **Member comments** show the sender's room nickname and scroll in a rainbow frame drawn above external comments, so friends stand out from the crowd and are never covered.
- **External comments** come from an optional self-hosted [danmu_api](https://github.com/huangxd-/danmu_api). Uploaded films and online videos are matched automatically, and each match is listed by its platform, such as Tencent Video or Bilibili.
- **Comment matching**, below both sides of the Library, fixes a missed or wrong match: search for the work, then pick the episode.
- **Timed comments** in the player settings sets font size, display area, opacity and scroll speed for your screen only. The same settings menu has a **Webpage fullscreen** switch: fullscreen then fills the browser window, which keeps comments visible on iPhone.

| Member and external comments while playing | Comment matching (phone viewport) |
| --- | --- |
| <a href="docs/showcase/en-danmaku-playing.webp"><img src="docs/showcase/en-danmaku-playing.webp" width="520" alt="Rainbow-framed member comments with the nicknames Mia, Leo and Sam on the top rows, coloured external comments below, over a generated gradient film"></a><br>**Player settings → Timed comments**<br><a href="docs/showcase/en-danmaku-menu.webp"><img src="docs/showcase/en-danmaku-menu.webp" width="520" alt="Open Timed comments menu with both switches on and medium size, half screen, 100% opacity and medium speed"></a> | <a href="docs/showcase/en-danmaku-matching.webp"><img src="docs/showcase/en-danmaku-matching.webp" width="300" alt="Comment matching for Starlight Inn S01E03: Bilibili and Tencent Video matches, a search and the Bilibili episode list, night look"></a> |

English UI captured in a local demo: a generated gradient film, sample nicknames, and comments from a stand-in danmu_api, so the titles and platform matches are examples. The phone view is a Chrome viewport capture, not a physical-device test.

## Subtitles

- **Subtitle matching**, below both sides of the Library, lists the film's subtitles with their language and source. Upload an SRT, ASS, SSA or VTT file there and it joins the list for the whole room; each member chooses which subtitle to show.
- With OpenSubtitles set up in site settings, Subtitle matching also searches OpenSubtitles.com by the film's file hash and name and shows the **downloads left today**. Only the result you pick is downloaded, and never twice.
- **Subtitle offset** in the player settings shows subtitles 0.5 s earlier or later per step, on your screen only. It starts from zero again with each film or reload.

| Subtitle matching (phone viewport) | Player settings → Subtitle offset |
| --- | --- |
| <a href="docs/showcase/en-subtitles-matching.webp"><img src="docs/showcase/en-subtitles-matching.webp" width="300" alt="Night look Subtitle matching for Starlight Inn S01E03: an uploaded English subtitle and an OpenSubtitles download in the list, a search with two results and Downloads left today: 19"></a> | <a href="docs/showcase/en-subtitles-offset.webp"><img src="docs/showcase/en-subtitles-offset.webp" width="520" alt="Open Subtitle offset menu with Earlier by 0.5 s, Later by 0.5 s and Reset at +0.5 s, over a generated gradient film with an English subtitle line"></a> |

English UI captured in a local demo: a generated gradient film, a sample uploaded subtitle, and search results from a stand-in OpenSubtitles service, so the release names and the download count are examples. The phone view is a Chrome viewport capture, not a physical-device test.

## Online video

- Switch the Library to **Online**, paste a video webpage or HTTPS media link you may share, choose Direct or Server relay, then select **Find videos** and pick one of the choices. Nothing changes for the room until the host picks.
- The room keeps the video it plays as **This room's online video**. After a refresh or restart, **Play** finds it again; a new link replaces it. Member comments on an online video stay with its URL.
- Webpages that load media dynamically need the optional discovery service (`./install.sh --network`), and not every site can be resolved. See [direct vs. relay](https://liu-qingyuan.github.io/together-cinema/help/en.html#modes).

| The Online side of the Library |
| --- |
| <a href="docs/showcase/en-online-video.webp"><img src="docs/showcase/en-online-video.webp" width="300" alt="Online side of the Library: a video.example.org link, Direct mode, Find videos with two choices, and This room's online video with a Play button"></a> |

English UI captured in a local demo: the example.org link was never fetched; a stand-in resolved it to two choices that play a generated film, so the titles are examples.

## Voice

- **Room voice** sits below the chat. The microphone stays off until you select Join voice; **Microphone** mutes and unmutes, and **Leave voice** hangs up.
- Each member in voice has a live speaking wave, and a **Listen** slider changes how loud that member is for you only. **Audio and level settings** set your microphone gain and speaking sensitivity.
- Public voice needs HTTPS and a TURN server, entered in site settings (or `.env`). Text chat needs no TURN.

| Two members in room voice |
| --- |
| <a href="docs/showcase/en-voice.webp"><img src="docs/showcase/en-voice.webp" width="300" alt="Chat tab with two messages from Mia and Leo above Room voice: Microphone on, Leave voice, Voice connected, and a wave row for each member with a Listen slider for Leo"></a> |

English UI captured in a local demo: two browser sessions named Mia and Leo on one computer, with Chrome's fake microphone and a placeholder TURN address that was never contacted.

## Site settings and setup wizard

- `./install.sh` ends by printing the **/admin** address and, until someone claims the site, a one-time **setup code** (also in `docker compose logs watch`). The setup wizard at `/admin`: setup code → administrator password → subtitle search (optional) → voice (optional) → site settings.
- In site settings the administrator changes **subtitle search** (OpenSubtitles; **Test** signs in and shows the downloads left today), **voice** (TURN) and the **disk reserve** (free space uploads and conversions always leave, in GiB). Saving takes effect at once, also in the converter. A value saved on the page overrides `.env`; each field shows where its value comes from and can be restored to the `.env` default. Secrets only show as set.
- Domain and HTTPS, discovery, external danmaku and conversion limits stay with `./install.sh` and `.env`; **Deployment status** shows their state and the command to change them. The conversion limits are Docker limits fixed when the converter container is created, so the page cannot change them. By default they are recommended from the machine's memory and CPU at install time (384m / 0.25 on a 1 GiB / 1-core host). To change them, run `./install.sh --converter` and press Enter to keep a value, type a new one, or type `default` for the recommendation; scripts can pass `--converter-memory 1g --converter-cpus 1`. It writes `CONVERTER_MEMORY` / `CONVERTER_CPUS` in `.env` and recreates only the converter, and refuses while a conversion is queued or running.
- Forgot the password? Select **Forgot password** on the sign-in page, then find the new setup code with `docker compose logs watch`. The old password works until you set a new one.

| Setup wizard | Site settings after setup |
| --- | --- |
| <a href="docs/showcase/en-admin-wizard.webp"><img src="docs/showcase/en-admin-wizard.webp" width="520" alt="Setup wizard: Step 1 setup code filled in, Step 2 administrator password entered twice, and Finish setup"></a> | <a href="docs/showcase/en-admin-settings.webp"><img src="docs/showcase/en-admin-settings.webp" width="300" alt="Signed in as administrator: Subtitle search saved on this page with a successful test, Voice saved on this page, and Deployment status for HTTPS, network parsing, external danmaku, disk reserve and conversion limits"></a> |

English UI captured in a local demo: the setup code is from that demo, the test signs in to a stand-in OpenSubtitles service, and the TURN address is a loopback placeholder.

<a id="start"></a><a id="join-an-invitation"></a><a id="video-discovery"></a>

## Getting started

- **Hosting?** Follow the [Docker deployment guide](https://liu-qingyuan.github.io/together-cinema/deploy/en.html): install locally, enable HTTPS, verify playback, and upgrade while keeping your media. Images are built on your host. After installing, open `/admin` with the printed setup code to finish setup.
- **Invited?** Open your friend’s link; no Docker or extension is needed. The [viewer guide](https://liu-qingyuan.github.io/together-cinema/help/en.html) covers choosing a film, subtitles, sync, and [direct vs. relay](https://liu-qingyuan.github.io/together-cinema/help/en.html#modes).

Room codes do not isolate the library. Use protected HTTPS and invite only people you trust: admitted members can upload and delete films. Use only media you have permission to share.

## Star History

<a href="https://star-history.com/#liu-qingyuan/together-cinema&Date">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/svg?repos=liu-qingyuan/together-cinema&type=Date&theme=dark" />
    <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/svg?repos=liu-qingyuan/together-cinema&type=Date" />
    <img alt="Star History chart for Together Cinema" src="https://api.star-history.com/svg?repos=liu-qingyuan/together-cinema&type=Date" />
  </picture>
</a>

## Acknowledgements

Together Cinema is built on these open-source projects:

- **In the browser:** [Artplayer](https://github.com/zhw2590582/ArtPlayer) (player) · [hls.js](https://github.com/video-dev/hls.js) (HLS playback) · [danmaku](https://github.com/weizhenye/Danmaku) (danmaku engine, locally modified) · [libpgs](https://github.com/Arcus92/libpgs-js) (PGS subtitles)
- **On the server:** [aiohttp](https://github.com/aio-libs/aiohttp) · [Playwright](https://github.com/microsoft/playwright-python) and [yt-dlp](https://github.com/yt-dlp/yt-dlp) (video discovery) · [FFmpeg](https://ffmpeg.org/) (conversion) · [Caddy](https://caddyserver.com/) (HTTPS) · [danmu_api](https://github.com/huangxd-/danmu_api) (optional external danmaku, run unmodified as a separate container)
- **Room wallpapers:** photographs and artwork by the [credited authors](THIRD_PARTY_NOTICES.md#personal-room-wallpapers).

Licenses and local changes are listed in [Third-party notices](THIRD_PARTY_NOTICES.md).

[Contribute](CONTRIBUTING.md) · [Architecture](docs/architecture/current.en.md) · [Compatibility](docs/compatibility.md) · [Security](SECURITY.md) · [Releases](https://github.com/liu-qingyuan/together-cinema/releases)

Original code: [MIT](LICENSE). Third-party media and libraries retain [their own licenses](THIRD_PARTY_NOTICES.md).
