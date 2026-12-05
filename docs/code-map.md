# 当前代码地图

这是一份源码导航，不是部署迁移方案。首次了解系统请看[现行架构：同步控制与媒体流](architecture/current.md)（[English](architecture/current.en.md)）。第一方后端集中在 `cinema/` Python 包；网页和静态资源集中在 `web/`（`index.html`、`assets/`、可选动效的 `comfort-motion/` 构建输入）。根目录保留安装、Compose 和镜像构建入口；没有新增部署进程。测试和测试素材集中在 `tests/`，不再按测试层级细分。目录整理的历史基线见下方记录；当前播放规则由下列运行入口拥有。

## 怎么运行与验证

- 使用／部署：从仓库根运行 `./install.sh`，细节见[部署指南](deployment.md)。[Compose](../compose.yml) 的 `watch` 从源码构建应用镜像，入口为 `python -m cinema.server`（[`server.py`](../cinema/server.py) 的 `create_app()`）；`converter` 复用该镜像，独立运行 `python -m cinema.conversion`（[`conversion.py`](../cinema/conversion.py)）。可选 `network` profile 以 `python -m cinema.extractor` 启动解析器，`https` profile 启动访问网关。网页由后端的 `WEB_DIR` 定位，不依赖进程 cwd；`/`、`/assets/`、`/scenes/`、`/room-art/` 与 `/data` 挂载不变。
- 贡献／回归：Python 3.13（与 CI 一致）、系统 `ffmpeg`／`ffprobe`，安装 `requirements.txt`。从仓库根运行：

  ```sh
  python3 -m venv .venv
  . .venv/bin/activate
  pip install -r requirements.txt
  python -m unittest discover -v
  ```

  完整执行还需要 Docker 的 Compose v2 CLI；两项 Compose 结构检查只解析配置，不需要 Docker daemon，无 CLI 时原有测试会跳过。安装器测试使用临时目录与假 Docker CLI；真实构建／启动是单独的验收。测试使用临时数据目录，不连接个人部署。
- 聚焦某项职责，例如：`python -m unittest -v tests.test_rooms tests.test_interactive`。`tests/__init__.py` 保证根目录原命令可递归发现测试；无需设置 `PYTHONPATH` 或在测试中修改 `sys.path`。

## 谁拥有规则，从哪验证

| 职责 | 入口与规则归属 | 对应测试 |
| --- | --- | --- |
| 播放与房间同步 | [`web/index.html`](../web/index.html) 的 `control()` 发送操作，`connect()` 接收消息，`apply()` 应用快照；[`server.py`](../cinema/server.py) 的 `Room.update()` 校验房主操作，`snapshot()` 计算进度，`set_rate()`／`set_boost()` 管理基础倍速与临时加速。`invalidate_source()` 统一处理当前片源失效：清片、暂停、进度保持为零，退出临时加速并恢复已选基础倍速；其他片源或重复通知不改变播放。本地删除与网络回收只报告失效，仍各自拥有清理和广播。`create_app()` 内 `websocket()` 是 `/ws` 入口，负责成员、房主交接和广播；语音信令字段由 `clean_signal()` 过滤。 | [`test_server.py`](../tests/test_server.py) 的 `RoomTests` 与 WebSocket 同步／交接；[`test_rooms.py`](../tests/test_rooms.py) 的房间隔离、倍速与清理；[`test_interactive.py`](../tests/test_interactive.py) 的加速、弹幕存储和交互协议；[`test_source_unavailable.py`](../tests/test_source_unavailable.py) 经双成员 WebSocket 验证两条失效路径、迟到／重复通知及跨房间隔离。 |
| 共享片库 | [`library.py`](../cinema/library.py) 的 `Library` 拥有片库读取：`files()` 列出已发布影片，`entries()` 给出 `/api/library` 条目及其 `format`（经播放兼容策略在自有单线程中串行探测，按文件名、大小、修改时间缓存在内存，读取失败为 `null`；`lifecycle` 在启动时预热并在关闭时停止探测线程），`replace_original()` 是“用通用版本替换原片”的唯一操作：原片大小与修改时间须与入队时一致，`.mp4` 同名原子替换，`.webm`／`.m4v` 改为同名 `.mp4`（不覆盖已有影片），并经弹幕存储 `DanmakuStore.rename()` 与字幕存储 `rename_subtitles()` 迁移；房间当前片与记忆片由 `Room.rename_source()` 更新。[`server.py`](../cinema/server.py) 的 `library()` 返回这些条目，`stream()` 提供媒体，`publish_upload()` 按播放兼容策略的分类决定直接入库还是排队，`delete_video()` 删除影片及关联字幕／弹幕，两者都经 `library_changed()` 刷新各房间片库。[`parallel_upload.py`](../cinema/parallel_upload.py) 的 `ParallelUploads` 拥有分片校验、组装、容量与到期清理；上传、转换、封面写入共用 [`storage.py`](../cinema/storage.py) 的 `has_room()` 判断磁盘余量；前端入口是 `index.html` 的 `library()`（条目小字为“大小 · 格式标签”，`devicePlays()` 用 `MediaCapabilities` 在本机判断并标注“本设备可能无法播放”，不上报）和上传处理。片库全站共享，房间码不是媒体权限隔离。 | [`test_server.py`](../tests/test_server.py) 的上传、Range、删除和安全路径；[`test_universal.py`](../tests/test_universal.py) 经 HTTP、WebSocket 与转换子进程验证替换原片、改名迁移字幕／弹幕／房间当前片，以及失败、取消、原片删除或变化时原片不变；[`test_parallel_upload.py`](../tests/test_parallel_upload.py) 的分片与清理（其他测试经 [`upload_client.py`](../tests/upload_client.py) 走同一分片合同，进房只用房间码，见 [ADR 0001](adr/0001-room-code-and-chunked-upload-only.md)）；[`test_room_entry.py`](../tests/test_room_entry.py) 的入房授权与片库访问；[`test_library_format.py`](../tests/test_library_format.py) 经 HTTP 验证条目 `format`（H.264／HEVC／VP9、读取失败为 `null`、文件变化重新探测）；可选 `python -m scripts.library_format_smoke` 用本机 Chrome 验证标签与本机标记。 |
| 转码与字幕 | [`conversion.py`](../cinema/conversion.py) 的 `enqueue()`／`work_once()` 管任务队列，`conversion_command()` 只把兼容策略给出的计划拼成 FFmpeg 命令，`process_job()` 运行 FFmpeg、按计划校验输出并发布完成品。任务分 `upload` 与 `universal`（`enqueue_universal()`，由 `server.py` 的 `universal_conversion()` 即 `POST /api/library/{name}/universal` 提交，`404`／`409`／`422`）：后者只读 `media/` 原片，输出隐藏临时文件经校验后停在 `verified`，之后只由 watch 的提交循环调用 `commit_verified()` 写任务记录（替换、丢弃或取消）；`queued`／`running`／`verified` 共用 3 个名额并防重复提交。任务记录保存 `media_duration`、`started_at`、`finished_at` 与 ffmpeg 当前 `speed`；`estimate()` 只从这些记录算出各档位历史倍速（`/api/conversions` 的 `speeds`）和每个任务的 `eta_seconds`／`queue_position`／`starts_in_seconds`，缺数据为 `null`，前端视频处理面板（`index.html` 的 `conversions()`）只展示。[`subtitles.py`](../cinema/subtitles.py) 提取和列出字幕、定位原始轨道；`server.py` 的转换路由提供查询／取消。未完成输出不进入片库。 | [`test_universal.py`](../tests/test_universal.py) 覆盖转为通用版本的提交错误、档位与提交循环；[`test_conversion_estimates.py`](../tests/test_conversion_estimates.py) 经 HTTP 与转换子进程验证历史倍速、运行中与排队估算及 `null`，可选 `python -m scripts.conversion_eta_smoke` 用本机 Chrome 验证面板；[`test_mkv.py`](../tests/test_mkv.py)、[`test_avi.py`](../tests/test_avi.py) 从根目录实际启动 `cinema.conversion` 转换子进程并检查输出；[`test_subtitles.py`](../tests/test_subtitles.py)、[`test_original_pgs.py`](../tests/test_original_pgs.py) 验证文字／图片字幕提取及私有 HTTP 读取。PGS 样本随测试保存在 [`fixtures/test.sup`](../tests/fixtures/test.sup)。 |
| 播放兼容策略 | [`playback_policy.py`](../cinema/playback_policy.py) 独占“通用版本”的定义（见 [ADR 0002](adr/0002-universal-version-replaces-original.md)）：`read()` 是唯一的受限 ffprobe 入口，`classify()` 按上传（`Upload`）或转为通用版本（`Universal`，带画质档位 `QUALITIES`）给出保留／只换封装／只转音轨／转码计划或拒绝原因（HDR 不自动处理；`Universal` 的视频只有已在档位分辨率与 30fps 内才复制，计划总带档位上限），`verify()` 按计划校验输出（计划有上限时检查宽高与帧率），`describe()` 给出格式标签与浏览器媒体类型。调用方不自行判断编码。 | [`test_playback_policy.py`](../tests/test_playback_policy.py) 用合成样片检查描述、通用版本分类与校验；[`test_mkv.py`](../tests/test_mkv.py) 的 HEVC 只换封装与 HDR 拒绝、[`test_mp4_upload.py`](../tests/test_mp4_upload.py) 的 MP4／M4V／WebM 分类经 HTTP 与转换子进程验证。 |
| 网络片源 | `server.py` 的 `network_resolve()` 等 `/api/network/` 路由连接房间与 [`external_media.py`](../cinema/external_media.py) 的 `ExternalMedia`；后者拥有 URL 安全校验、来源存活／回收、中转和 `SharedFragments` 缓存。可选 [`extractor.py`](../cinema/extractor.py) 通过 `python -m cinema.browser_resolver` 调用 [`browser_resolver.py`](../cinema/browser_resolver.py) 探测动态网页；前端通过 `setPlaybackSource()` 选择本地／网络播放方式。 | [`test_external_media.py`](../tests/test_external_media.py) 的来源、安全与 HTTP 生命周期；[`test_dynamic_media.py`](../tests/test_dynamic_media.py) 的动态解析／网关／子进程；[`test_shared_fragments.py`](../tests/test_shared_fragments.py) 的共享缓存、并发、预算与清理。 |
| 本机界面语言 | [`locale.js`](../web/assets/locale.js) 拥有语言解析、本机偏好、文本绑定与日期格式，[`locale-messages.js`](../web/assets/locale-messages.js) 保存简中／英文词条。页面、导航、手记与风景只调用呈现接缝；切语言不进入房间协议或播放器生命周期。后端错误保留旧正文并附稳定标识。 | [`test_locale.py`](../tests/test_locale.py) 经默认回归检查字典／插值／引用及 HTTP／WS 错误兼容；`node --test tests/locale.test.cjs` 检查选择／回退；`python -m scripts.locale_smoke` 用临时短片、字幕与两独立上下文验证播放中切换，证据见 [`locale.json`](evidence/locale.json)。 |
| 放映记录 | `server.py` 的 `websocket()` 在房主开始播放时调用 [`watch_history.py`](../cinema/watch_history.py) 的 `WatchHistory.record()`；`film_title()` 取得片名，`list()` 按房间读取有界持久记录。[`web/assets/memory-reel.js`](../web/assets/memory-reel.js) 的 `renderMemory` 展示真实片单，无记录时展示明确标注的示例；不从上传时间补历史。 | [`test_watch_history.py`](../tests/test_watch_history.py) 的 `ScreeningLedger` 验证持久化与数量上限，`ScreeningEvents` 经 WebSocket 验证开场、续播、再次观看与房间隔离。 |

其余测试：[`test_covers.py`](../tests/test_covers.py) 验证展厅封面读写、失败清理与播放隔离；[`test_distribution.py`](../tests/test_distribution.py) 验证静态资源与安全头；[`test_install.py`](../tests/test_install.py) 验证真实安装器／卸载入口及 Compose 配置；[`test_release_live.py`](../tests/test_release_live.py) 验证生产发布的验收顺序与定向回收。浏览器验收脚本独立放在 [`scripts/`](../scripts/)，所需额外依赖与运行方式见[贡献指南](../CONTRIBUTING.md)，不混入默认 unittest。[`runtime_layout_smoke.py`](../scripts/runtime_layout_smoke.py) 在隔离安装上生成待转换 MKV、等待真实转换，再播放 MP4 并检查原字幕；`--keep-upload` 可种入临时旧卷，更新后 `--existing` 验证同片。只用于本机临时部署，运行证据及未覆盖范围见[目录迁移验证](evidence/runtime-layout.json)。

## 历史基线

[#8](https://github.com/liu-qingyuan/together-cinema/issues/8)（2026-11-24）目录整理前后的测试身份清单见[机器可读基线](evidence/test-layout.json)，[#13](https://github.com/liu-qingyuan/together-cinema/issues/13) 记录目录迁移的隔离安装与旧卷升级证据；二者都是当时快照，不代表当前测试总数或线上验收。[Docker 构建排除](../.dockerignore) 只放行镜像实际复制的文件；改动功能记录关联代码后执行 `./.feature-docs/run check --staged`。

## 文档分工

- 当前运行全景：[现行架构](architecture/current.md)（[English](architecture/current.en.md)），区分同步控制、媒体流、后台转换与本机偏好；本地图继续负责源码和测试导航。
- 当前使用方式：[部署指南](deployment.md)、[安全边界](../SECURITY.md)、[兼容性限制](compatibility.md)、[发布流程](releasing.md)。源码版本和变更统一以 [GitHub Releases](https://github.com/liu-qingyuan/together-cinema/releases) 为准；安装器从源码本地构建，不提供预构建应用镜像。
- 当前已实现能力：[feature 记录](features/gallery.md) 与[弹幕记录](features/danmaku.md)，不是每轮补丁日志。
- 历史设计：[首个可分发版本规格](history/SPEC.md)、[私人部署到可分发项目的迁移设计](history/architecture.md)。其中 “Current”／“Target” 是设计当时的前后状态。
- 历史验证：[Alpha 发布验收](history/validation.md)、[共享封面验收](history/cover-acceptance.md)、[展厅画面与真机待办](history/gallery-visual-acceptance.md)。保留当时的测试数和画面，不能代替当前回归或未完成的真机验证。
