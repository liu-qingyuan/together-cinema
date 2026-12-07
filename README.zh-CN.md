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

[最新正式发行](https://github.com/liu-qingyuan/together-cinema/releases/latest) · [现行架构：同步控制与媒体流](docs/architecture/current.md)

**不同的地方，同一场电影。** 和朋友同步播放、边看边聊，把一起看过的片留成一本放映手记。

[看 20 秒演示](docs/showcase/tour.webp)　·　[自己部署](https://liu-qingyuan.github.io/together-cinema/deploy/zh-CN.html)　·　[加入朋友的邀请（无需 Docker）](https://liu-qingyuan.github.io/together-cinema/help/zh-CN.html#start)

[![桌面是日间、手机是夜间：两位示例成员在同一房间，影片同步停在第 13 秒](docs/showcase/hero.webp)](docs/showcase/README.md)

**同一进度，不同习惯。** 上图是两个真实浏览器会话：房主在桌面暂停《云间来信》，手机视口也停在同一幕。[桌面原图](docs/showcase/desktop.webp) · [手机原图](docs/showcase/mobile.webp)。这些是中文界面的实际截图，手机尺寸为桌面浏览器视口模拟，不是真机认证；当前界面也可在观影设置中切换英文。

| 入房：输入房间码，和朋友会合 | 选片：片库就在播放器旁边 |
| --- | --- |
| [![雪山银河展厅与入房表单](docs/showcase/entry.webp)](docs/showcase/entry.webp) | [![片库顶部的「本地 | 网络」切换，本地一边是两部演示影片和「添加视频」](docs/site/shots/zh-CN-library.webp)](docs/site/shots/zh-CN-library.webp) |
| **陪伴：沿着胶片翻看放映记录** | **风景：换一幅只属于自己的背景** |
| [![带日期的黑白胶片手记，此处为内置示例](docs/showcase/journal.webp)](docs/showcase/journal.webp) | [![私人风景选集中的樱花小径](docs/showcase/scenes.webp)](docs/showcase/scenes.webp) |

[看实拍：上传剩余时间与房间语音设置](https://liu-qingyuan.github.io/together-cinema/zh-CN/#room-tools)。

[继续看：开场大图、房间成员、夜间字幕设置与素材署名 →](docs/showcase/README.md)

## 弹幕

- **成员弹幕**带上发送者的房间昵称，套着彩虹框，显示在外部弹幕上层，朋友说的话一眼就能认出来，也不会被盖住。
- **外部弹幕**来自可选的自托管 [danmu_api](https://github.com/huangxd-/danmu_api)。上传的影片和网络片源会自动匹配，每条匹配都注明平台，比如腾讯视频、哔哩哔哩。
- 自动匹配没找到或找错时，在片库两边下方的**弹幕匹配**里搜索作品、选择集数即可。
- 播放器设置里的**弹幕**菜单可以调字号、显示区域、不透明度和滚动速度，只影响自己的画面。同一个设置菜单里还有**网页全屏**开关：打开后全屏会铺满浏览器窗口，iPhone 上全屏也能看到弹幕。

| 播放中：成员弹幕与外部弹幕同屏 | 弹幕匹配（手机视口） |
| --- | --- |
| <a href="docs/showcase/zh-CN-danmaku-playing.webp"><img src="docs/showcase/zh-CN-danmaku-playing.webp" width="520" alt="顶部几行是带彩虹框的成员弹幕，昵称为小鹿、阿杰、Momo，下方是彩色外部弹幕，背景为生成的渐变测试画面"></a><br>**播放器设置 → 弹幕**<br><a href="docs/showcase/zh-CN-danmaku-menu.webp"><img src="docs/showcase/zh-CN-danmaku-menu.webp" width="520" alt="打开的弹幕菜单：两个开关都开着，字号中、半屏、不透明度 100%、滚动速度中"></a> | <a href="docs/showcase/zh-CN-danmaku-matching.webp"><img src="docs/showcase/zh-CN-danmaku-matching.webp" width="300" alt="夜间的弹幕匹配段：《星河旅店 第3集》已匹配哔哩哔哩和腾讯视频，下面是搜索框和哔哩哔哩的集数列表"></a> |

以上是中文界面在本地演示环境里的实际截图：影片是生成的渐变画面，昵称是示例，外部弹幕来自本地模拟的 danmu_api，片名和平台匹配都是示例。手机尺寸由 Chrome 视口模拟，不是真机测试。

<a id="快速开始"></a><a id="加入邀请"></a><a id="视频解析"></a>

## 从这里开始

- **我来搭建。** 按[部署教程](https://liu-qingyuan.github.io/together-cinema/deploy/zh-CN.html)在本机启动、配置公网 HTTPS、验证播放，并在保留片库的前提下升级。应用镜像在你自己的主机上构建。
- **朋友邀请我看。** 打开邀请链接就能入房，不用 Docker 或插件。[观众指南](https://liu-qingyuan.github.io/together-cinema/help/zh-CN.html)介绍选片、字幕、同步，以及[直连和中转怎么选](https://liu-qingyuan.github.io/together-cinema/help/zh-CN.html#modes)。

房间码不隔离片库。公网请使用受保护的 HTTPS，只邀请信任的人：获准进入的人可以上传、删除全站影片。请只分享有权限的内容。

## Star 增长趋势

<a href="https://star-history.com/#liu-qingyuan/together-cinema&Date">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/svg?repos=liu-qingyuan/together-cinema&type=Date&theme=dark" />
    <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/svg?repos=liu-qingyuan/together-cinema&type=Date" />
    <img alt="一起看的 Star 增长趋势图" src="https://api.star-history.com/svg?repos=liu-qingyuan/together-cinema&type=Date" />
  </picture>
</a>

## 致谢

一起看建立在这些开源项目之上：

- **网页端：** [Artplayer](https://github.com/zhw2590582/ArtPlayer)（播放器）· [hls.js](https://github.com/video-dev/hls.js)（HLS 播放）· [danmaku](https://github.com/weizhenye/Danmaku)（弹幕引擎，有本地修改）· [libpgs](https://github.com/Arcus92/libpgs-js)（PGS 图形字幕）
- **服务端：** [aiohttp](https://github.com/aio-libs/aiohttp) · [Playwright](https://github.com/microsoft/playwright-python) 和 [yt-dlp](https://github.com/yt-dlp/yt-dlp)（视频解析）· [FFmpeg](https://ffmpeg.org/)（转换）· [Caddy](https://caddyserver.com/)（HTTPS）· [danmu_api](https://github.com/huangxd-/danmu_api)（可选的外部弹幕，以独立容器原样运行）
- **房间壁纸：** 来自[署名中列出的作者](THIRD_PARTY_NOTICES.md#personal-room-wallpapers)的摄影与插画。

各项许可证和本地修改见[第三方许可声明](THIRD_PARTY_NOTICES.md)。

[参与贡献](CONTRIBUTING.md) · [系统架构](docs/architecture/current.md) · [兼容性说明](docs/compatibility.md) · [安全边界](SECURITY.md) · [版本发布](https://github.com/liu-qingyuan/together-cinema/releases)

原创代码以 [MIT](LICENSE) 发布；第三方素材与库保留[各自的许可证](THIRD_PARTY_NOTICES.md)。
