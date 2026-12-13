# 性能基线与 HTTP 契约（Spec #81）

优化前、优化后与 Rust 对比用同一套方法测量，结果以 JSON 入库。只用生成的测试媒体和合成弹幕，不打开个人部署或真实影片。

## 测量

```bash
python -m scripts.perf_baseline --output docs/evidence/perf-baseline.json
```

需要 ffmpeg、Playwright 与本机 Chrome。脚本起一个临时本地 Python 应用（无反向代理），放入 75 秒 720p 生成影片和房间 01 的 600 条合成弹幕，用 Chrome 模拟手机（390×844、3 倍像素）：

- `load`：DevTools “Fast 4G” 网络下首次与再次打开 `/?room=01`，记录线上传输字节（CDP `encodedDataLength`，含响应头）、请求数、DOMContentLoaded／load 与进房用时，以及逐个资源。
- `playback_cpu`：CPU 降速 4 倍、弹幕开启、播放 60 秒，记录主线程 CPU 时间（CDP `Performance.getMetrics` 的 `TaskDuration`，线程时间）及脚本、布局、样式分项。

加 `--caddy <caddy 可执行文件>` 时，同一应用前面套仓库的 `deploy/Caddyfile`（压缩与 Basic Auth，版本与 `compose.yml` 一致为好），量的是自部署用户实际拿到的字节；Basic Auth 头从首个请求起就带上，相当于浏览器已登录过网关。

加 `--gateway <gateway 可执行文件>` 时，Rust 入口服务（`gateway/`）会放在应用前面；如果同时加了 `--caddy`，顺序是 Caddy → gateway → 应用。优化后的复测、Python 与 Rust 的服务端对比和最终建议见 [`performance-report.md`](performance-report.md)。

### #84 前后（首屏瘦身与压缩）

| 文件 | 目标 | 首次访问 | 再次访问 |
| --- | --- | --- | --- |
| [`perf-baseline.json`](evidence/perf-baseline.json) | 优化前，裸应用 | 746,158 B | 262,721 B |
| [`perf-after-84.json`](evidence/perf-after-84.json) | #84 后，裸应用 | 718,325 B（−4%） | 198,687 B（−24%） |
| [`perf-after-84-caddy.json`](evidence/perf-after-84-caddy.json) | #84 后，经 `deploy/Caddyfile` | 410,291 B（−45%） | 91,675 B（−65%） |

测的是进房页 `/?room=01`，所以播放器仍在首次访问里；展厅不再下载播放器、只下当前语言词条由 `scripts/gallery_smoke.py` 断言。裸应用下降来自语言分包（脚本 −28 KB）和 144 px 缩略图（再次访问图片 106 KB → 42 KB）；经 Caddy 再加上文本压缩。再次访问剩下的主要是每次必取的 `no-store` 页面（压缩后约 47 KB）。三次的播放 CPU 在 12.5～16.3 秒间波动，#84 未改播放路径，视为本机负载噪声。

空间部分只用标准库，可把脚本单独拷到 Docker 主机运行：

```bash
python3 scripts/perf_baseline.py --no-browser --space \
  --image <app 镜像> --image <extractor 镜像> --image <danmu_api 镜像> --data-dir <数据目录>
```

输出磁盘占用、各镜像 `docker history` 分层、`docker system df` 和数据目录下各项大小。[`perf-baseline.json`](evidence/perf-baseline.json) 的 `space` 节暂为 2026-12-12 生产手工测量值（本机 Docker 未运行），复测时用上面命令的输出替换。extractor 去掉 Playwright（#86）前后的本机对比见 [`extractor-image.json`](evidence/extractor-image.json)。

主镜像中 apt 安装的 ffmpeg 约占 420 MB（arm64 实测），amd64 估计约 456 MB。几种固定版本的静态或共享构建在生产 amd64 上都省不到 300 MB，所以不换（#87）。数据、测量方法和候选构建见 [`ffmpeg-image-size.json`](evidence/ffmpeg-image-size.json)。

## HTTP 契约

```bash
python -m unittest tests.test_http_contract          # 临时本地 Python 应用，含本地中转上游
python -m tests.test_http_contract --base-url https://<测试部署> --basic-auth cinema:<密码> \
  [--relay-url <公开 MP4>] [--relay-rejected-url <拒绝 Range 请求的公开 MP4>] [--plain-app]
```

覆盖静态文件缓存头与压缩、`/media` 的 Range／206／416／鉴权、网络中转的成功与失败语义、未登录 401。对远程目标只登录测试房间 `CONTRACT`，读取片库第一部影片（或 `--media`）；未给中转网址时跳过需要上游的中转用例。压缩用例在本地运行或 `--plain-app` 时标为预期失败：aiohttp 不压缩静态文件，由 #84 的 Caddy `encode` 补上；目标前已有压缩代理时不要加 `--plain-app`。

## 手机耗电（#85）之后

[`perf-after-85.json`](evidence/perf-after-85.json) 是 #85 改动后同一命令的输出（`commit` 字段是测量时的 HEAD `846f972`，#85 改动当时在工作区尚未提交）。同一台 Mac 上与未改动的代码交替各跑两次，播放 60 秒的主线程 CPU 时间：

| 运行 | 改动前（秒） | 改动后（秒） | 样式重算次数（前／后） |
|---|---|---|---|
| 1 | 14.83 | 14.87 | 47,444／47,407 |
| 2 | 14.52 | 14.58 | 47,453／47,401 |

基线文件里的 12.49 秒是另一时刻的测量；同一份代码两次测量相差可达 20%，比较只看交替运行。这个场景下改动前后没有可测差别：手机上影片画面可见时，导航高光在改动前就已暂停（导航让出画面时 `data-video-clear` 已暂停动画）；去掉的每 2 秒转换轮询和成员列表重建在 60 秒里只有约 30 次小量 DOM 更新。

主线程时间的来源（同一场景、每段 10 秒、用临时样式逐项关闭）：

- 隐藏弹幕层后主线程时间从约 2.6 秒降到 0.41 秒，弹幕占约 84%。样式重算次数几乎不变（约 790 次／秒，弹幕引擎每帧改写每条弹幕的 `transform`），但每次重算变轻。
- 只关闭成员弹幕的流动彩虹（`danmaku-rainbow`，无限循环的 `background-position` 动画，只能在主线程逐帧重绘）后约 2.5 秒降到 1.73 秒（约 −30%）；改为 `steps()` 降低帧率没有收益。按用户决定已改为静止彩虹，见下一节。
- 播放中滚动到画面以外（看聊天）时，改动前高光仍在转：每 10 秒样式重算耗时约 1.08 秒，改动后约 0.79 秒，主线程约 2.48 秒降到 2.1～2.3 秒。

### 静止彩虹与画面外暂停弹幕（#85 第二步）

用户决定后：成员弹幕的彩虹改为静止渐变（颜色不变，不再有动画）；弹幕层不在屏幕上时弹幕引擎停止绘制，回到屏幕时按影片当前时间画出每条弹幕（`IntersectionObserver`，引擎新增 `sleep()`／`wake()`）。同一台 Mac、同一 Chrome（158），与 `603b812` 交替运行，播放 60 秒的主线程 CPU 时间（秒）：

| 场景 | 运行 | 改动前 | 改动后 | 样式重算耗时（前／后） |
|---|---|---|---|---|
| 画面可见（默认命令） | 1 | 14.39 | 8.57 | 4.86／2.04 |
| | 2 | 16.05 | 8.86 | 5.50／2.12 |
| | 3 | 14.87 | 8.85 | 5.16／2.09 |
| 滚到页脚（`--away`） | 1 | 13.77 | 1.90 | 4.68／0.20 |
| | 2 | 14.07 | 1.67 | 4.73／0.17 |

画面可见时下降约 40%（静止彩虹省下逐帧重绘；样式重算次数不变，约 47,400 次，每次更轻）；播放器滚出屏幕时下降约 87%，弹幕层不再有帧。改动后的两份输出是 [`perf-after-85-danmaku.json`](evidence/perf-after-85-danmaku.json) 和 [`perf-after-85-danmaku-away.json`](evidence/perf-after-85-danmaku-away.json)（`commit` 字段记为起点 `603b812`，测量时改动尚在工作区）。`--away` 在开始计量前把页面滚到页脚；改动前的代码用同一份脚本测量。

## Lightpanda 评估（#91）

结论：**不替换 Chromium**。Spec 要求每个网址的成功率都不低于 Chromium 才替换；Lightpanda 在 bhtv001 和 hls.js 演示页上都是 0/2，Chromium 是 2/2。按规定也不同时保留两个浏览器。数据见 [`lightpanda-eval.json`](evidence/lightpanda-eval.json)。

```bash
docker run --rm --init --read-only --tmpfs /tmp:size=96m,uid=10001,gid=10001,mode=0700 \
  --cap-drop ALL --security-opt no-new-privileges:true --security-opt seccomp=./browser-seccomp.json \
  --memory 512m --memory-swap 512m --cpus 0.5 --pids-limit 192 --entrypoint python \
  -v $PWD:/src:ro -w /src -v <输出目录>:/out -v <lightpanda 二进制>:/opt/lightpanda:ro <extractor 镜像> \
  -m scripts.lightpanda_eval --lightpanda /opt/lightpanda --output /out/result.json <网址>...
```

脚本原样使用 `cinema/browser_resolver.py` 的 `BrowserResolver`（同样的 Fetch 拦截、预算和 28 秒等待），Lightpanda 只替换 `launch()`，改为 `lightpanda serve` 加 iframe/media/worker/stylesheet 子资源（默认不加载 iframe）。2026-12-13 在 Mac 的 Docker Desktop（linux/arm64）中用 #86 之后的 extractor 镜像和生产限制运行，Lightpanda 1.0.8（arm64 deb，sha256 已核对），每个网址每种浏览器 2 次。内存是浏览器进程树的峰值 PSS（Chromium 多进程共享内存页，RSS 相加会多算一倍左右）。

| 网址 | Chromium 成功 | 找到片源用时 | 峰值 PSS | Lightpanda 成功 | 找到片源用时 | 峰值 PSS |
|---|---|---|---|---|---|---|
| bhtv001 `vodplay/363-1-1` | 2/2 | 5.3 / 6.2 s | 237 MiB | 0/2 | — | 44 MiB |
| B 站 `BV1GJ411x7h7` | 0/2 | — | 197 MiB | 0/2 | — | 23 MiB |
| YouTube `dQw4w9WgXcQ` | 0/2 | — | 217 MiB | 0/2 | — | 21 MiB |
| hls.js 演示页 | 2/2 | 11.0 / 6.4 s | 246 MiB | 0/2 | — | 37 MiB |
| w3schools HTML5 video | 1/2 | 4.9 s | 252 MiB | 2/2 | 4.5 / 4.7 s | 47 MiB |
| Vimeo 播放器 `76979871` | 0/2 | — | 215 MiB | 0/2 | — | 52 MiB |

- bhtv001：Lightpanda 会执行 `player.js` 和 `iframe.js`，但不加载 `MacPlayer.Show()` 用 innerHTML 插入的播放器 iframe，所以 xx.kanrenao.cn 的 crypto-js 播放页根本没有打开。同一镜像中的本地复现：Lightpanda 1.0.8 只加载 HTML 中原有的 `<iframe>`，用 innerHTML 或 `createElement` 插入的都不加载。
- hls.js 演示页：Lightpanda 加载了 hls.js，但从不请求 m3u8（没有 MediaSource 和媒体管线）。只有 `<video>`/`<source>` 里写明的地址会变成请求，所以只有 w3schools 这种静态页面能成功。
- B 站：两种浏览器都在文档请求后停住。B 站对 `Accept-Encoding: identity` 仍回 gzip，解析器把正文和 `Content-Encoding` 原样转交给浏览器；可能是这个原因，未验证，和浏览器无关。YouTube 在 Chromium 下触发单个响应 2 MiB 上限，Vimeo 和 w3schools 第 1 次触发 POST 16 KiB 上限，都是现有解析器预算的行为（YouTube 平时走 yt-dlp）。
- CDP：Fetch 拦截（`enable`/`requestPaused`/`fulfillRequest`/`failRequest`）可用，所有请求都经过解析器。没有 `Browser.close`，解析器要等 5 秒再强制结束，所以 Lightpanda 失败一次总耗时 33 s。接受 `Target.setAutoAttach`，但从不附加 iframe 或 worker 目标。
- 空间：arm64 上 Chromium 一层 501 MB；Lightpanda 是一个只依赖 libc/libm 的 75 MB 二进制（amd64 为 78 MB），预计能省约 426 MB。峰值内存每次解析能少约 180–200 MiB。
- 许可证：官方仓库 `LICENSE` 是 AGPL-3.0（本仓库是 MIT）。如果随镜像分发，需要在 `THIRD_PARTY_NOTICES` 中附上声明并提供源码；修改后再分发还要满足网络使用条款。Lightpanda 默认发送遥测，评估时设置了 `LIGHTPANDA_DISABLE_TELEMETRY=true`。

以后 Lightpanda 支持脚本插入的 iframe 和 MediaSource 时，可以用同一脚本复测。
