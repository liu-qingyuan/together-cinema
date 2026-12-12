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

**同一进度，不同习惯。** 上图是两个真实浏览器会话：房主在桌面暂停《云间来信》，手机视口也停在同一幕。[桌面原图](docs/showcase/desktop.webp) · [手机原图](docs/showcase/mobile.webp)。这些是本地演示环境里中文界面的实际截图，手机尺寸为桌面浏览器视口模拟，不是真机认证；当前界面也可在观影设置中切换英文。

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

## 字幕

- 片库两边下方的**字幕匹配**列出这部片的字幕，并注明语言和来源。在这里上传 SRT、ASS、SSA 或 VTT 文件，就会加入整个房间的字幕列表；显示哪条字幕由每个人自己选。
- 站主在站点设置里配好 OpenSubtitles 后，字幕匹配还能按影片的文件哈希和片名搜索 OpenSubtitles.com，并显示**今日剩余下载次数**。点选哪条才下载哪条，同一条不会重复下载。
- 播放器设置里的**字幕偏移**每次把字幕提前或推后 0.5 秒，只影响自己的画面；换片或刷新后从 0 开始。

| 字幕匹配（手机视口） | 播放器设置 → 字幕偏移 |
| --- | --- |
| <a href="docs/showcase/zh-CN-subtitles-matching.webp"><img src="docs/showcase/zh-CN-subtitles-matching.webp" width="300" alt="夜间的字幕匹配段：《星河旅店 第3集》的列表里有一条上传的中文字幕和一条 OpenSubtitles 下载，下面是两条搜索结果和「今日剩余下载次数：19」"></a> | <a href="docs/showcase/zh-CN-subtitles-offset.webp"><img src="docs/showcase/zh-CN-subtitles-offset.webp" width="520" alt="打开的字幕偏移菜单：提前 0.5 秒、推后 0.5 秒、归零，当前 +0.5 秒，背景是生成的渐变测试画面和一行中文字幕"></a> |

以上是中文界面在本地演示环境里的实际截图：影片是生成的渐变画面，上传的字幕是示例，搜索结果来自本地模拟的 OpenSubtitles，字幕名称和下载次数都是示例。手机尺寸由 Chrome 视口模拟，不是真机测试。

## 网络视频

- 把片库切到**网络**，粘贴有权分享的视频网页或 HTTPS 媒体地址，选直连或服务器中转，点**解析视频**，再从候选里选一条。房主选定之前，房间正在看的影片不变。
- 房间会把播放的这一条记为**本房间的网络片源**。刷新或重启后点**播放**重新解析；换网址即替换。网络视频的成员弹幕按网址保存。
- 动态网页要开启可选的解析服务（`./install.sh --network`），并非所有网站都能解析。[直连和中转怎么选](https://liu-qingyuan.github.io/together-cinema/help/zh-CN.html#modes)。

| 片库的「网络」一边 |
| --- |
| <a href="docs/showcase/zh-CN-online-video.webp"><img src="docs/showcase/zh-CN-online-video.webp" width="300" alt="片库的网络一边：填好 video.example.org 网址、直连模式、解析出两个候选，下方是本房间的网络片源和「播放」按钮"></a> |

以上是中文界面在本地演示环境里的实际截图：example.org 网址没有被真正访问，由本地模拟的解析结果给出两个候选，播放的是生成的测试画面，片名都是示例。

## 语音

- **房间语音**在聊天下方。点「加入语音」之前麦克风不会开启；「麦克风」按钮开关麦克风，「离开」挂断。
- 语音中的每位成员都有实时声波；「收听」滑块只调自己听到的该成员音量。**声音与声波设置**里可调麦克风增益和说话指示灵敏度。
- 公网语音需要 HTTPS 和 TURN 服务器，在站点设置里填写（也可以写在 `.env`）。只用文字聊天不需要 TURN。

| 两位成员加入房间语音 |
| --- |
| <a href="docs/showcase/zh-CN-voice.webp"><img src="docs/showcase/zh-CN-voice.webp" width="300" alt="聊天页里小鹿和阿杰各发了一条消息，下面的房间语音显示「麦克风已开启」「离开」「语音已连通」，每位成员一行声波，阿杰那行有收听滑块"></a> |

以上是中文界面在本地演示环境里的实际截图：小鹿和阿杰是同一台电脑上的两个浏览器会话，使用 Chrome 的模拟麦克风，TURN 地址是本机占位地址，没有连接任何 TURN 服务器。

## 站点设置与设置向导

- `./install.sh` 结束时显示 **/admin** 地址；站点还没有管理员时，同时显示一次性的**设置码**（`docker compose logs watch` 里也有）。在 `/admin` 按设置向导走：设置码 → 管理员密码 → 字幕搜索（可跳过）→ 语音（可跳过）→ 进入站点设置。
- 管理员在站点设置里修改**字幕搜索**（OpenSubtitles，点「测试」会登录并显示今日剩余下载次数）、**语音**（TURN）和**磁盘预留**（上传和转换始终留出的可用空间，单位 GiB），保存后立即生效，转换容器也一样。网页保存的值覆盖 `.env`；每一项都标明当前值来自哪里，可以「恢复为 .env 默认」。密钥只显示「已设置」。
- 域名与 HTTPS、网络解析、外部弹幕、转换资源上限仍由 `./install.sh` 和 `.env` 负责；**部署状态**里显示它们的当前状态和修改命令。转换资源上限是 Docker 在创建转换容器时固定的，网页改不了。默认值在安装时按机器的内存和 CPU 推荐（1 GiB 内存、1 核的机器为 384m / 0.25）。要修改，运行 `./install.sh --converter`，直接回车保留当前值，或输入新值，输入 `default` 则用推荐值；脚本里可用 `--converter-memory 1g --converter-cpus 1`。它把值写入 `.env` 的 `CONVERTER_MEMORY` / `CONVERTER_CPUS`，只重建转换容器；有转换在排队或进行时会拒绝。
- 忘记密码：在登录页点「忘记密码」，再到服务器运行 `docker compose logs watch` 找到新的设置码。设好新密码之前，旧密码仍然有效。

| 设置向导 | 设置完成后的站点设置 |
| --- | --- |
| <a href="docs/showcase/zh-CN-admin-wizard.webp"><img src="docs/showcase/zh-CN-admin-wizard.webp" width="520" alt="设置向导：第 1 步已填入设置码，第 2 步两次输入管理员密码，下方是「完成设置」"></a> | <a href="docs/showcase/zh-CN-admin-settings.webp"><img src="docs/showcase/zh-CN-admin-settings.webp" width="300" alt="管理员已登录：字幕搜索的值由网页保存且测试登录成功，语音由网页保存，下面是 HTTPS、网络解析、外部弹幕、磁盘预留、转换资源上限的部署状态"></a> |

以上是中文界面在本地演示环境里的实际截图：设置码来自这次演示，测试登录的是本地模拟的 OpenSubtitles，TURN 地址是本机占位地址。

<a id="快速开始"></a><a id="加入邀请"></a><a id="视频解析"></a>

## 从这里开始

- **我来搭建。** 按[部署教程](https://liu-qingyuan.github.io/together-cinema/deploy/zh-CN.html)在本机启动、配置公网 HTTPS、验证播放，并在保留片库的前提下升级。应用镜像在你自己的主机上构建。装好后用安装器显示的设置码打开 `/admin` 完成设置。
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
