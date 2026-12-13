# 性能基线与 HTTP 契约（Spec #81）

优化前、优化后与 Rust 对比用同一套方法测量，结果以 JSON 入库。只用生成的测试媒体和合成弹幕，不打开个人部署或真实影片。

## 测量

```bash
python -m scripts.perf_baseline --output docs/evidence/perf-baseline.json
```

需要 ffmpeg、Playwright 与本机 Chrome。脚本起一个临时本地 Python 应用（无反向代理），放入 75 秒 720p 生成影片和房间 01 的 600 条合成弹幕，用 Chrome 模拟手机（390×844、3 倍像素）：

- `load`：DevTools “Fast 4G” 网络下首次与再次打开 `/?room=01`，记录线上传输字节（CDP `encodedDataLength`，含响应头）、请求数、DOMContentLoaded／load 与进房用时，以及逐个资源。
- `playback_cpu`：CPU 降速 4 倍、弹幕开启、播放 60 秒，记录主线程 CPU 时间（CDP `Performance.getMetrics` 的 `TaskDuration`，线程时间）及脚本、布局、样式分项。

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
- 只关闭成员弹幕的流动彩虹（`danmaku-rainbow`，无限循环的 `background-position` 动画，只能在主线程逐帧重绘）后约 2.5 秒降到 1.73 秒（约 −30%）；改为 `steps()` 降低帧率没有收益。这是 #52 的设计，`scripts/external_danmaku_smoke.py` 断言它在运行，改动需另行决定。
- 播放中滚动到画面以外（看聊天）时，改动前高光仍在转：每 10 秒样式重算耗时约 1.08 秒，改动后约 0.79 秒，主线程约 2.48 秒降到 2.1～2.3 秒。
