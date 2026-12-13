# Python 与 Rust 入口服务对比报告（Spec #81，#92）

> **历史记录。** 用户根据本报告决定不再迁移，Rust 入口服务（`gateway/`、`compose.gateway.yml`、`./install.sh --gateway`／`--no-gateway`）已于 2026-12-13 从仓库移除，部署回到只有 Python 的 `compose.yml`。下文提到的 `scripts/gateway_bench.py`、`scripts/gateway_front.py`、`perf_baseline.py --gateway`、`guide_smoke --gateway` 等测量脚本和选项也已删除，不能再按文中命令复现入口服务一侧；原始数据仍保留在 `docs/evidence/` 中。

本报告用同一套方法比较三组数据：优化前基线、Python 优化后（#84–#88），以及 Rust 入口服务（gateway，#89、#90）放在 watch 前面。用户据此决定后端是否继续迁移到 Rust。

## 结论与建议

**建议停止继续迁移。** Spec 的条件是：全部浏览器检查和契约测试都通过，并且没有任何指标变差。正确性门槛已经满足（见“正确性门槛”），但以下指标在同机、同负载、同容器限制下变差了：

| 变差的指标 | Python（只有 watch） | 入口服务（gateway + watch） |
|---|---|---|
| 冷启动：`compose up -d` 到首个 200 | 0.38 s | 5.84 s |
| `/media` 1 MiB Range，每秒请求数 | 2599 | 1925（−26%） |
| `/media` 1 MiB Range，p99 | 26.9 ms | 46.7 ms |
| 页面 `/` 的 p99 | 38.2 ms | 48.7 ms |
| 空闲内存（全部服务进程的 PSS） | 38.7 MiB | 40.0 MiB |
| 压测时的内存峰值（PSS 合计） | 43.0–45.9 MiB | 44.1–53.7 MiB |
| 中转整片：每 GiB 的 CPU 秒 | 0.50 | 0.58 |
| 默认部署需要的镜像 | 862 MB | 862 MB + 4.9 MB |

变差的原因：

- **冷启动**：`compose.gateway.yml` 里 gateway 要等 watch 的健康检查通过才启动，第一次健康检查约在 5 秒时；只有 watch 时，Python 约 0.4 秒就开始应答。这是部署编排造成的，与 Rust 代码本身无关。
- **`/media`**：aiohttp 的 `FileResponse` 用 `sendfile`，由内核直接发送文件；gateway 先把文件读进用户态再写出去。两边都用满了 1 个 CPU，gateway 每秒少处理约四分之一的请求。
- **内存与镜像**：Python 仍要处理 API 和 WebSocket，所以 watch 一个进程都省不掉；gateway 只能在它上面额外增加。
- 中转整片的吞吐两边持平，范围重叠（2144 对 2252 MB/s）；但每 GiB 多用约 16% 的 CPU，因为 gateway 和 watch 都在工作（准入和续租在 watch）。

变好的指标：静态资源每秒请求数 3056 → 6507（2.1 倍），中转 64 KiB 小范围请求每秒请求数 7028 → 11955（1.7 倍），p99 2.27 → 1.32 ms，入口容器重启 0.43 → 0.25 s，页面 `/` 每秒请求数 3109 → 3916。

如果以后还想继续迁移，要先改两点再复测：`/media` 改用 sendfile 或等价的零拷贝发送；健康检查设置 `start_interval`，或者让 gateway 不必等待 watch 健康。按 Spec 规定，是否做这两点由用户决定；本票没有做任何产品改动。

## 测量环境与方法

- 机器：Apple M5 Pro，Docker Desktop 29.6.1（linux/arm64，虚拟机 18 CPU、7.7 GiB）。浏览器部分用本机 Chrome 158。
- 代码：main `b222c23`。gateway 镜像用 CI 推到 GHCR 的 `ghcr.io/liu-qingyuan/together-cinema-gateway:sha-b222c23`（arm64）。
- 只用生成的测试媒体和合成弹幕，没有打开任何个人部署或真实影片。

**服务端对比**：[`gateway-bench.json`](evidence/gateway-bench.json)，命令是 `python scripts/gateway_bench.py run --cycles 5 --starts 3 --oha <oha> --gateway-image <镜像>`。

- 两种部署都走真实路径：`./install.sh --no-gateway` 和 `./install.sh --gateway`。容器限制都来自 `compose.yml`：watch 192m / 1 CPU，gateway 64m / 1 CPU。两种部署交替进行 5 轮，每轮重新部署。冷启动和重启每轮测 3 次（共 15 次），其余每轮测 1 次（共 5 次）。表中写的是中位数，括号里是最小值到最大值。
- 冷启动：从没有容器开始执行 `docker compose up -d`，到宿主端口上 `GET /` 第一次返回 200。重启：`docker restart` 入口容器（watch 或 gateway），到第一次返回 200。
- 内存和 CPU：辅助容器共享目标容器的 PID 命名空间，每 0.25 秒读一次 `/proc/<pid>/smaps_rollup` 和 `stat`，记录服务进程的 RSS、PSS 和 CPU 时间（不含 init 和健康检查进程）。空闲值是启动 15 秒后 10 秒内的平均值，压测值是该段负载期间的峰值。
- 负载：oha 1.17.0（在 `rust:1.97-alpine` 中用 `cargo install --locked` 构建的静态二进制，sha256 `1fac1380…2f41f9`）。它在同一个 Docker 网络中的容器里运行（限 4 CPU），直接请求入口服务，不经过 Docker Desktop 的端口转发。
  - 静态资源 `/assets/appearance.js` 和页面 `/`：32 并发，10 s。
  - `/media`：一部 24 MB 的 720p 影片，`Range: bytes=0-1048575`，16 并发，10 s。
  - 中转：中转上限是 6 路，所以都用 6 并发。整片 MP4（34 MB，90 次）、MP4 的 64 KiB 范围（9000 次）、HLS 分片（30 个约 0.5 MB 的分片，随机取 600 次，会经过分片共享缓存）。中转用的是请求次数，不是时长，因为 watch 的 24 小时额度是 5 GiB。
- 中转原站：用 `caddy:2.11.9-alpine` 的 file-server 在同一网络中提供生成的媒体。两种实现都按路径向它取流，而不是去访问公网 HTTPS：gateway 用测试接缝 `GATEWAY_RELAY_TEST_ORIGIN`；watch 用 `gateway_bench.py watch` 启动，只替换 `ExternalMedia.request` 的传输（请求头相同），其余是原样的 `cinema.server`。中转片源是一个房间里正在播放的影片，由一个保持连接的成员维持，和真人观看时一样。
- 第一次试跑时，替换后的 watch 少带了 `Accept-Encoding: identity`，原站压缩了 `.ts`，导致 Python 的 HLS 分片无法进入缓存。这个问题修正后才进行正式测量。

**浏览器（首次加载与耗电）**：[`perf-after-92.json`](evidence/perf-after-92.json)，用 `scripts/perf_baseline.py`，与基线方法相同（手机模拟，Fast 4G；CPU 降速 4 倍，开弹幕播放 60 秒）。新增的 `--gateway` 选项把 gateway 放在临时应用前面；它也可以和 `--caddy` 同时使用。裸应用和裸 gateway 交替各跑 3 次，经 `deploy/Caddyfile` 的两种部署交替各跑 2 次。

## 三组数据

### 首次加载（`/?room=01`，手机模拟，Fast 4G）

| | 基线（`72d8522`） | 优化后 | Rust 入口服务 |
|---|---|---|---|
| 首次传输，裸应用 | 746,158 B | 718,714 B | 718,066 B |
| 再次传输，裸应用 | 262,721 B | 198,831 B | 198,507 B |
| 首次传输，经 `deploy/Caddyfile` | — | 410,409 / 410,344 B | 409,696 B |
| 再次传输，经 `deploy/Caddyfile` | — | 92,066 / 91,637 B | 91,313 B |
| 首次 `load` 事件，裸应用 | 773 ms | 948–957 ms | 945–951 ms |
| 再次 `load` 事件，裸应用 | 328 ms | 326–329 ms | 326–328 ms |
| 首次进房，裸应用 | 1,579 ms | 1,751–1,762 ms | 1,749–1,757 ms |
| 首次 `load` / 进房，经 Caddy | — | 790–792 / 1,599 ms | 795–802 / 1,602–1,622 ms |

两种后端返回的字节相同，只差响应头，gateway 少约 650 B。基线没有经 Caddy 的数据。优化后，裸应用的首次 `load` 和进房时间比基线慢约 175 ms。#84 的测量（`perf-after-84.json`：946 ms / 1,741 ms）里就已经有这个变化，原因是播放器改为进房时才加载。经 Caddy 压缩后，两项约为 790 ms / 1,600 ms，与基线裸应用的数值相当。

### 耗电（CPU 降速 4 倍，开弹幕播放 60 秒，主线程 CPU 秒）

| 基线 | 优化后（裸应用） | Rust 入口服务（裸） | 经 Caddy：Python / gateway |
|---|---|---|---|
| 12.49（`72d8522`）；#85 交替测量时改动前为 14.4–16.1 | 10.17、9.70、9.01 | 10.26、9.12、8.78 | 11.97、11.06 / 15.66、9.94 |

耗电只取决于页面，与后端无关；两边的范围重叠。经 Caddy 的那 4 次波动较大，15.66 是单次离群值。正式结论以 #85 的交替测量为准：播放器在屏幕上时约 −40%，滚到页脚时约 −87%。

### 镜像大小

| 镜像 | 基线 | 优化后 | Rust 入口服务 |
|---|---|---|---|
| 主镜像（watch/converter） | 881 MB（生产 amd64，手工记录）；arm64 862 MB | 862 MB（arm64；Dockerfile 未变，压缩后 226 MB） | 不变，仍然需要 |
| extractor（可选） | 1.17 GB（arm64 分层合计，压缩后 432 MB） | 0.83 GB（压缩后 312 MB，#86） | 不变 |
| gateway | — | — | 4.93 MB（分层 3.2 MB，压缩后 1.75 MB） |
| 默认部署合计 | 862 MB | 862 MB | 867 MB |

ffmpeg 不换（#87，最多省约 297 MB，未达 300 MB 门槛）。extractor 的数据来自 [`extractor-image.json`](evidence/extractor-image.json)。生产 amd64 镜像没有在本机构建。

### 服务端：Python 与 Rust 入口服务（同机、同负载、同限制）

| 指标 | Python（只有 watch） | 入口服务（gateway + watch） |
|---|---|---|
| 冷启动到首个 200 | 0.38 s（0.36–0.48） | **5.84 s**（5.82–5.93） |
| 入口容器重启到首个 200 | 0.43 s（0.38–0.49） | 0.25 s（0.21–0.28） |
| 空闲 PSS | watch 38.7 MiB | watch 37.8 + gateway 2.2 = **40.0 MiB** |
| 空闲 RSS | 45.5 MiB | 45.5 + 2.2 MiB |
| 静态资源：每秒请求数 | 3056（2889–3220） | 6507（5934–7023） |
| 静态资源：p50 / p99 | 7.5 / 38.8 ms | 3.5 / 35.0 ms |
| 页面 `/`：每秒请求数 | 3109（2729–3297） | 3916（3468–3989） |
| 页面 `/`：p50 / p99 | 7.3 / 38.2 ms | 4.9 / **48.7 ms** |
| `/media` 1 MiB Range：每秒请求数 | 2599（2197–2648） | **1925**（1828–2113） |
| `/media`：p50 / p99 | 4.9 / 26.9 ms | 5.2 / **46.7 ms** |
| 中转整片 MP4：吞吐 | 2144 MB/s（2052–2461） | 2252 MB/s（1983–2456） |
| 中转整片：p50 / p99 | 86 / 152 ms | 86 / 153 ms |
| 中转整片：每 GiB 的 CPU 秒 | 0.50（0.44–0.52） | **0.58**（0.51–0.66） |
| 中转 64 KiB 范围：每秒请求数 | 7028（6595–7887） | 11955（10951–13632） |
| 中转 64 KiB 范围：p50 / p99 | 0.76 / 2.27 ms | 0.42 / 1.32 ms |
| 中转 64 KiB 范围：每千次的 CPU 秒 | 0.14 | **0.16**（watch 与 gateway 各一半） |
| HLS 分片：每秒请求数 | 2346（2022–2465） | 2688（2200–3001） |
| HLS 分片：p99 | 6.1 ms | 6.0 ms |
| HLS 分片：每 GiB 的 CPU 秒 | 0.86 | **1.03** |
| 压测内存峰值（PSS 合计） | 43.0–45.9 MiB | **44.1–53.7 MiB**（gateway 最高 21.6 MiB） |

静态资源、页面和 `/media` 这三项，两边的入口进程都用满了 1 CPU。所以每秒请求数也就是单核效率：静态资源 gateway 每个请求约 0.15 ms CPU，Python 约 0.33 ms；`/media` 则是 gateway 更费 CPU。中转的 GB/s 级吞吐只说明 CPU 不是瓶颈。生产服务器上限制中转的是出口带宽，所以生产更该看的是“每 GiB 的 CPU 秒”和内存。

## 正确性门槛

两种部署都跑：本机进程（应用在测试进程内，gateway 由 `scripts/gateway_front.py` 或 `--gateway` 放在前面，浏览器的每个请求都经过它），以及 `install.sh` 的真实容器部署（`--no-gateway` / `--gateway`）。

| 检查 | 只有 Python | 经入口服务 |
|---|---|---|
| HTTP 契约，本机（含 5 个中转用例，原站在本地） | 23 OK（4 个压缩用例按预期失败） | 23 OK（同左） |
| HTTP 契约，容器部署（片库放入生成的影片） | 23 OK（3 个中转用例需公网地址，跳过；4 个按预期失败） | 同左 |
| `guide_smoke`（直连、中转、额度与过期、重新解析） | 通过 | 通过（`--gateway`） |
| `admin`、`decode_notice`、`library_format`、`locale`、`mobile_header`、`voice_dock` | 全部通过 | 全部通过（`gateway_front`） |
| `external_danmaku_smoke`（各 3 次） | 1/3 | 2/3 |
| `smoke.py`、`gallery_visual`、`room_atlas`、`comfort_motion`、`runtime_layout`（容器部署） | 通过 | 通过 |
| `appearance`、`memory_drum`（容器部署，浏览器语言 zh-CN） | 通过 | 通过 |
| `gallery_smoke`（容器部署） | 在“退出”按钮步骤失败 | 同样失败 |
| `covers_smoke`（容器部署） | `UnboundLocalError`（脚本内 `upload` 被遮蔽） | 同样失败 |

- `external_danmaku_smoke` 的 3 次失败都发生在字幕偏移菜单的点击上（脚本第 1329 行）。这是已知的不稳定点，另有修复在进行中，本票没有改这个脚本。
- `gallery_smoke` 和 `covers_smoke` 是已知的脚本问题（#84、#89 中已记录），在两种部署下以同样的方式失败。
- 这台 Mac 的系统语言是 en-SG。`appearance`、`memory_drum` 和 `covers` 断言中文界面但没有设置 locale，所以在两种部署下都会同样失败。改用一个临时包装运行：它把 Playwright 新建页面和上下文的默认 locale 设为 zh-CN，脚本本身不变。`memory_drum` 需要传入带房间的地址（`/?room=…`，房间码不超过 8 位）。
- `decode_notice_smoke` 经入口服务时第一次失败。原因是测试夹具用了与应用密码不同的 `ExternalMedia` token（`'decode-secret'`），gateway 用 WATCH_PASSWORD 算出的中转密钥因此被 watch 拒绝。生产中两者是同一个值。本票把夹具改成用应用密码，只改了测试，之后两种部署都通过。
- 结论：两种部署的结果一致。只有已知的脚本问题，它们在两边以同样的方式失败；正确性门槛满足。

## Lightpanda 评估结论（#91）

**不替换 Chromium。** Spec 要求每个网址的成功率都不低于 Chromium。Lightpanda 1.0.8 在 bhtv001 和 hls.js 演示页上都是 0/2，Chromium 是 2/2：Lightpanda 不加载脚本插入的 iframe，也没有 MediaSource。Lightpanda 的优点是镜像约省 426 MB，每次解析的峰值内存约少 180–200 MiB；但它的许可证是 AGPL-3.0，并且默认开启遥测。详见 [`lightpanda-eval.json`](evidence/lightpanda-eval.json) 和 `performance-baseline.md` 中的对应一节。

## 这些数字说明不了什么

- **机器不同**：测量在 Mac M5 Pro（arm64）的 Docker Desktop 虚拟机里进行，虚拟机有 18 个 CPU，每个容器各限 1 CPU。生产是 1 GB 内存的 amd64 小服务器，很可能只有 1 个 vCPU，gateway 和 watch 要抢同一个核。绝对的每秒请求数、启动时间，以及 amd64 下的镜像大小，都不能直接套用到生产上。gateway 的镜像和内存在 amd64 上未测。
- **网络不同**：中转和 `/media` 的 GB/s 来自同机的 Docker 网桥，没有 TLS，前面也没有 nginx/Caddy。生产上的瓶颈是公网带宽和前面的 nginx。中转原站是本地生成的媒体，不是真实网站（包括 HLS）。
- **没有真机**：首次加载和耗电用 Chrome 手机模拟和 CPU 降速，不是真机，没有测量电量。
- **不等价之处**：Python 中转在测量时替换了传输层（只改了取流地址），gateway 用的是测试接缝；两边都没有走公网 DNS 和 TLS。
- **离群值**：浏览器 CPU 的单次测量波动可达 ±30%，只有交替测量的趋势可信。

## 另外发现（未处理）

- GHCR 上目前只有 `main` 和 `sha-<commit>` 两个标签，`latest` 要到第一次发布 vX.Y.Z 时才会生成。`compose.gateway.yml` 默认拉取的是 `:latest`，并且 `pull_policy: always`，所以在第一次发布之前，默认的 `./install.sh`（经入口服务）会因为拉不到镜像而失败。本次测量用 `GATEWAY_IMAGE=…:sha-b222c23`。
