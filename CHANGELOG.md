# Changelog

## 0.3.0 — 字幕、网络片库与站点设置 / subtitles, online library and site settings

### 中文

- 片库：放映室片库分为“本地”和“网络”两栏。每个房间保留一个网络视频源，刷新后仍在并会继续播放；网络视频默认直接播放。
- 弹幕：成员弹幕显示发送者的房间昵称，固定在顶部几行、自成一层；网络视频的弹幕按页面地址保存，所有房间共享。可选的外部弹幕通过自部署的 danmu_api（`./install.sh --danmaku`）为上传影片和网络视频源自动匹配，也可手动搜索、追加和清空；成员弹幕始终显示在其上方。
- 字幕：每部影片或每个网络页面共用一份字幕列表。可上传 SRT/ASS/SSA/VTT，从 OpenSubtitles 搜索下载，使用 MP4/M4V/WebM 上传文件内嵌的字幕或视频网站提供的字幕，并在自己的设备上调整时间轴。
- 站点设置：在 `/admin` 用 `./install.sh` 打印的一次性设置码认领管理员，然后在页面上设置字幕搜索（OpenSubtitles）、语音（TURN）和磁盘预留空间，并查看部署状态。`./install.sh --converter` 设置转换进程的内存和 CPU 上限。
- 播放：房主掉线后保留身份 60 秒，房间清空后保留网络视频源 60 秒。空格键切换播放/暂停。iPhone 全屏使用系统播放器，并提供网页全屏开关以显示弹幕。接管网页视频的浏览器（夸克、UC）不再把开场片段当作影片播放。影片无法解码时显示提示，而不是黑屏。
- 上传：服务器从不重新编码视频。MKV、AVI 和改过扩展名的文件，在视频可保留时会重新封装；需要重新编码的文件会被拒绝，并提示在本地转换。片库显示每部影片的格式，以及本设备是否可能无法播放；上传时显示可参考的剩余时间，并重试失败的分片。
- 语言：每位成员都可以把放映室切换为中文或英文，不影响同步播放。中英双语的观众指南和 Docker 部署指南在项目网站上。
- 升级：只能凭房间码进入房间；旧的密码登录和单次请求上传已移除（`WATCH_PASSWORD` 仍作为签名密钥）。升级后，用 `./install.sh` 或 `docker compose logs watch` 中的设置码打开 `/admin`。
- 已知限制：未在 iPhone 真机或 Safari 上验证；安卓夸克上的渲染仍未验证；OpenSubtitles 下载受账号每日配额限制。

### English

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
