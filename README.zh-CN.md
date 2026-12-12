# Together Cinema · 一起看

[English](README.md) · [简体中文](README.zh-CN.md)

**[项目介绍网站](https://liu-qingyuan.github.io/together-cinema/zh-CN/)** · **[自己部署](https://liu-qingyuan.github.io/together-cinema/deploy/zh-CN.html)** · [观众指南](https://liu-qingyuan.github.io/together-cinema/help/zh-CN.html)

[![MIT 许可证](https://img.shields.io/github/license/liu-qingyuan/together-cinema)](LICENSE)
[![最新版本](https://img.shields.io/github/v/release/liu-qingyuan/together-cinema)](https://github.com/liu-qingyuan/together-cinema/releases/latest)
[![主分支测试与容器冒烟测试](https://github.com/liu-qingyuan/together-cinema/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/liu-qingyuan/together-cinema/actions/workflows/ci.yml?query=branch%3Amain)
[![Docker Compose 部署](https://img.shields.io/badge/Docker-Compose-2496ED)](https://liu-qingyuan.github.io/together-cinema/deploy/zh-CN.html)
[![功能建议与问题反馈](https://img.shields.io/badge/feedback-GitHub_Issues-475569)](https://github.com/liu-qingyuan/together-cinema/issues/new/choose)
[![订阅版本更新](https://img.shields.io/badge/RSS-releases-e78024)](https://github.com/liu-qingyuan/together-cinema/releases.atom)
[![订阅主分支提交](https://img.shields.io/badge/RSS-commits-e78024)](https://github.com/liu-qingyuan/together-cinema/commits/main.atom)

**不同的地方，同一场电影。** 自己部署的一起看：同步播放、共享片库、弹幕、字幕、聊天和语音。

[![桌面是日间、手机是夜间：两位示例成员在同一房间，影片同步停在第 13 秒](docs/showcase/hero.webp)](docs/showcase/README.md)

[看 20 秒演示](docs/showcase/tour.webp) · [桌面原图](docs/showcase/desktop.webp) · [手机原图](docs/showcase/mobile.webp)

## 截图

| 输入房间码入房 | 片库：本地与网络 |
| --- | --- |
| <a href="docs/showcase/entry.webp"><img src="docs/showcase/entry.webp" width="420" alt="雪山银河展厅与入房表单"></a> | <a href="docs/site/shots/zh-CN-library.webp"><img src="docs/site/shots/zh-CN-library.webp" width="420" alt="片库顶部的本地与网络切换，本地一边是两部演示影片和添加视频"></a> |
| **朋友的弹幕在外部弹幕上层** | **字幕偏移，只影响自己** |
| <a href="docs/showcase/zh-CN-danmaku-playing.webp"><img src="docs/showcase/zh-CN-danmaku-playing.webp" width="420" alt="带彩虹框的成员弹幕，昵称为小鹿、阿杰、Momo，下方是彩色外部弹幕"></a> | <a href="docs/showcase/zh-CN-subtitles-offset.webp"><img src="docs/showcase/zh-CN-subtitles-offset.webp" width="420" alt="字幕偏移菜单停在 +0.5 秒，背景是生成的测试画面和一行中文字幕"></a> |
| **弹幕匹配** | **字幕匹配与 OpenSubtitles** |
| <a href="docs/showcase/zh-CN-danmaku-matching.webp"><img src="docs/showcase/zh-CN-danmaku-matching.webp" width="280" alt="弹幕匹配：已匹配哔哩哔哩和腾讯视频，下面是集数列表"></a> | <a href="docs/showcase/zh-CN-subtitles-matching.webp"><img src="docs/showcase/zh-CN-subtitles-matching.webp" width="280" alt="字幕匹配：一条上传字幕、一条 OpenSubtitles 下载和今日剩余下载次数 19"></a> |
| **贴网址看网络视频** | **房间语音** |
| <a href="docs/showcase/zh-CN-online-video.webp"><img src="docs/showcase/zh-CN-online-video.webp" width="280" alt="片库的网络一边：贴好的网址、两个候选和本房间的网络片源"></a> | <a href="docs/showcase/zh-CN-voice.webp"><img src="docs/showcase/zh-CN-voice.webp" width="280" alt="聊天下方的房间语音，每位成员一行声波，还有收听滑块"></a> |
| **/admin 设置向导** | **站点设置** |
| <a href="docs/showcase/zh-CN-admin-wizard.webp"><img src="docs/showcase/zh-CN-admin-wizard.webp" width="420" alt="设置向导：设置码和管理员密码"></a> | <a href="docs/showcase/zh-CN-admin-settings.webp"><img src="docs/showcase/zh-CN-admin-settings.webp" width="280" alt="站点设置：字幕搜索、语音、磁盘预留和部署状态"></a> |
| **换一幅自己的风景** | **放映手记** |
| <a href="docs/showcase/scenes.webp"><img src="docs/showcase/scenes.webp" width="420" alt="私人风景选集中的樱花小径"></a> | <a href="docs/showcase/journal.webp"><img src="docs/showcase/journal.webp" width="420" alt="带日期的黑白胶片手记，此处为内置示例"></a> |

每项功能怎么用 → **[项目介绍网站](https://liu-qingyuan.github.io/together-cinema/zh-CN/)** · [截图导览与素材署名](docs/showcase/README.md)。截图来自本地演示环境，影片是生成的，昵称是示例；手机尺寸由 Chrome 视口模拟。

<a id="快速开始"></a><a id="加入邀请"></a><a id="视频解析"></a>

## 从这里开始

- **我来搭建。** 按[部署教程](https://liu-qingyuan.github.io/together-cinema/deploy/zh-CN.html)安装，再用安装器显示的设置码打开 `/admin` 完成设置。
- **朋友邀请我看。** 打开邀请链接就能入房，不用 Docker 或插件。详见[观众指南](https://liu-qingyuan.github.io/together-cinema/help/zh-CN.html)。

房间码不隔离片库：公网请用受保护的 HTTPS，只邀请信任的人，只分享有权限的内容。

## Star 增长趋势

<a href="https://star-history.com/#liu-qingyuan/together-cinema&Date">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/svg?repos=liu-qingyuan/together-cinema&type=Date&theme=dark" />
    <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/svg?repos=liu-qingyuan/together-cinema&type=Date" />
    <img alt="一起看的 Star 增长趋势图" src="https://api.star-history.com/svg?repos=liu-qingyuan/together-cinema&type=Date" />
  </picture>
</a>

## 致谢

[Artplayer](https://github.com/zhw2590582/ArtPlayer) · [hls.js](https://github.com/video-dev/hls.js) · [danmaku](https://github.com/weizhenye/Danmaku) · [libpgs](https://github.com/Arcus92/libpgs-js) · [aiohttp](https://github.com/aio-libs/aiohttp) · [Playwright](https://github.com/microsoft/playwright-python) · [yt-dlp](https://github.com/yt-dlp/yt-dlp) · [FFmpeg](https://ffmpeg.org/) · [Caddy](https://caddyserver.com/) · [danmu_api](https://github.com/huangxd-/danmu_api) · 房间壁纸来自[署名中列出的作者](THIRD_PARTY_NOTICES.md#personal-room-wallpapers)。许可证与本地修改见[第三方许可声明](THIRD_PARTY_NOTICES.md)。

[参与贡献](CONTRIBUTING.md) · [系统架构](docs/architecture/current.md) · [兼容性说明](docs/compatibility.md) · [安全边界](SECURITY.md) · [版本发布](https://github.com/liu-qingyuan/together-cinema/releases)

原创代码以 [MIT](LICENSE) 发布；第三方素材与库保留[各自的许可证](THIRD_PARTY_NOTICES.md)。
