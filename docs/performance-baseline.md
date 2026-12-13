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
