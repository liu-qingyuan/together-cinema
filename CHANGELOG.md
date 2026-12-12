# Changelog

## 0.3.0 — subtitles, online library and site settings

- Library: the room library has Local and Online sides. Each room keeps one online video source that persists and plays again after a reload; online video defaults to direct playback.
- Danmaku: member comments show the sender's room nickname and stay on the top rows in their own frame; for online video they are kept by page address and shared by every room. Optional external danmaku through a self-hosted danmu_api (`./install.sh --danmaku`) matches uploads and online sources automatically, with manual search, append and clear; member comments stay above it.
- Subtitles: a shared subtitle list per film or online page. Upload SRT/ASS/SSA/VTT, search and download from OpenSubtitles, use subtitles embedded in MP4/M4V/WebM uploads or offered by the video site, and shift the timing on your own device.
- Site settings: `/admin` claims an administrator with the one-time setup code printed by `./install.sh`, then sets subtitle search (OpenSubtitles), voice (TURN) and the disk reserve on the page, and shows the deployment status. `./install.sh --converter` sets the conversion worker's memory and CPU limits.
- Playback: a host who drops out keeps the role for 60 seconds, and an emptied room keeps its online source for 60 seconds. Space toggles play/pause. iPhone fullscreen uses the system player, with a webpage-fullscreen switch for danmaku. Browsers that take over page video (Quark, UC) no longer get the opening clip instead of the film. A notice replaces the black screen when a film cannot be decoded.
- Uploads: the server never re-encodes video. MKV, AVI and renamed files are remuxed when their video can be kept; files that need re-encoding are refused with a hint to convert them locally. The library shows each film's format and whether this device may not play it; uploads show a useful remaining time and retry failed chunks.
- Language: each member can switch the screening room between Chinese and English without affecting synchronized playback. Bilingual viewer and Docker guides are on the project site.
- Upgrading: rooms are entered by room code only; the old password login and single-request upload are removed (`WATCH_PASSWORD` remains the signing key). After upgrading, open `/admin` with the setup code from `./install.sh` or `docker compose logs watch`.
- Known limitations: not verified on a physical iPhone or in Safari; Android Quark rendering is still unverified; OpenSubtitles downloads are limited by the account's daily quota.

## 0.2.0 — room scenery and screening journal

- Full-screen scenery opening, personal day/night appearance, and a retracting hover-only navigation underline.
- Room-scoped screening journal with bounded history; local visual preferences do not change synchronized playback.
- Eight credited room scenes; the release check accepts only the exact reviewed opening clip.
- Clean up room membership even when the initial welcome cannot be delivered.
- Known limitation: Android Quark half-frame rendering is not verified fixed.

## Initial source distribution

- Standalone Compose build; one-command installer and explicit data-preserving uninstall.
- Local-only default; optional protected HTTPS and optional dynamic extractor.
- Self-contained original SVG backgrounds and retained vendor notices.
- Existing watch-party, library, subtitle, keyboard, chat and optional TURN voice behavior carried forward.
- Android Quark overlay report remains unresolved; no production deployment changed by this export.
