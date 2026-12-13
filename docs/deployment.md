# 部署与日常维护

## 前置条件

- Docker Engine / Docker Desktop 与 Compose v2；需要支持 `up --wait`。
- 安装器不通过 curl管道执行远程脚本，不自动 sudo安装Docker，不改宿主防火墙、SSH、代理或系统sysctl。
- 检查 `docker context show`：命令作用于你选中的 Docker 引擎。我们不会偷偷切换 context。
- 默认从源码构建 Python3.13+FFmpeg；入口服务（见下）的镜像从 ghcr.io 拉取，只有 amd64 与 arm64。核心镜像支持上游 Python/FFmpeg 提供的平台；解析镜像选择固定校验和的 Node linux-x64/arm64。实测平台以发布验证记录为准，不把双架构源码分支当作双架构实测。

## 本机／公网

`./install.sh` 只发布127.0.0.1:8080。命名数据卷由镜像预建目录初始化成UID10001所有，不需要对宿主目录递归chown。

公网执行 `./install.sh --domain cinema.example.com`：启用Caddy，签发证书并用 Basic Auth保护整个站点（包括媒体和WebSocket握手）。`.env` 的 `WATCH_PASSWORD` 是内部签名/解析器密钥，不是房间密码；`SITE_PASSWORD` 是网关访问口令。二者首次生成后不被重复安装重置。安装器不把它们写进日志。

DNS、80/443端口和证书签发依赖真实网络。显示Ready表示Compose健康检查完成，不保证DNS已经传播或证书签发完成。可查看 `docker compose logs --tail=100 https`。Basic Auth不要用于明文公网HTTP。

## 入口服务（Rust）

`./install.sh` 默认在 watch 前面运行入口服务 `gateway`（源码在 [`gateway/`](../gateway/)）。它自己提供页面与静态资源（`/`、`/help/`、`/assets/`、`/scenes/`、`/room-art/`、`/admin` 页面）、`/media/` 影片和网络中转（`/api/network/{id}/play`：取流、HLS 清单改写、分片共享缓存、并发上限）；缓存头、ETag、Range／206、`watch_session` 校验和错误响应都与 watch 一致。网络片源和每日中转额度仍只在 watch：入口服务每次中转先请 watch 准入（内部接口 `/internal/relay/…`，凭 `WATCH_PASSWORD` 派生的密钥），再按 1 MiB 向它租用额度，所以额度只算一份。其余请求——API、WebSocket、上传、站点设置登录（`admin_session`）——原样转发给 watch，上传按流转发、不在入口服务缓存。浏览器看到的行为不变；和 watch 一样，入口服务本身不压缩（压缩由 Caddy 或你自己的代理负责）。

- **镜像**：`ghcr.io/liu-qingyuan/together-cinema-gateway`，由 GitHub Actions 构建 amd64 与 arm64。每次运行 `./install.sh` 都拉取 `latest`（最新正式版），服务器上不编译 Rust；watch、converter、extractor 仍在本机构建。要固定版本，在 `.env` 写 `GATEWAY_IMAGE=ghcr.io/liu-qingyuan/together-cinema-gateway:X.Y.Z`。
- **页面文件**：来自当前目录的 `web/`（只读挂载），与本机构建的 watch 镜像同源；影片目录只读挂载数据卷。
- **开关**：由 `.env` 的 `COMPOSE_FILE` 决定。`compose.yml:compose.gateway.yml` 表示经入口服务（新装和升级的默认值）；`./install.sh --no-gateway` 把它写成 `compose.yml`，watch 重新直接发布端口，入口服务容器被移除；`./install.sh --gateway` 再打开。切换不动数据卷和其他设置，用于对比和回退。
- **公网 HTTPS**：内置 Caddy 转发到 `gateway:8080`，关掉入口服务时转发到 `watch:8080`。
- **检查**：`docker compose ps` 中 `gateway` 为 healthy（它的健康检查经自己访问 watch 的 `/healthz`）；`python -m tests.test_http_contract --base-url http://127.0.0.1:8080 --plain-app` 两种部署都应通过。

已有反向代理时可保留本机监听，由自己的HTTPS代理转发8080，并自行配置访问保护、WebSocket和流式传输。应用与原站中转不能等同于通用开放代理。

缓存与压缩：应用自己给带版本号的 `/assets/*` 发一年 `immutable`，`/room-art/*`、`/scenes/*` 发一小时，页面、API、上传封面与影片发 `no-store`；内置 Caddy 用 `encode zstd gzip` 压缩文本响应（影片和图片本身已压缩，不受影响）。自己的代理不要再给 `/assets`、`/room-art` 叠加 `Cache-Control`／`no-store`，并对文本类型开压缩。nginx 示例（放进站点现有的 `server { }`，HTML 在 `gzip on` 后默认压缩）：

```nginx
gzip on;
gzip_vary on;
gzip_comp_level 5;
gzip_min_length 512;
gzip_types text/css text/javascript application/javascript application/json image/svg+xml text/plain;
# 删除 /assets/、/room-art/ 等 location 里的 add_header Cache-Control "private, no-store" 和 expires；
# 让应用自己的 Cache-Control 原样透传。
```

改后用 `python -m tests.test_http_contract --base-url https://<域名> --basic-auth cinema:<口令>` 检查（不加 `--plain-app`），缓存与压缩用例应全部通过。

## 站点设置（/admin）

`./install.sh` 结束时显示站点设置地址 `Site settings: <站点地址>/admin`；站点还没有管理员时，同时显示一次性设置码 `Setup code (one-time, enter it at /admin): ...`。设置码也写在应用日志里：`docker compose logs watch`。安装器读不到设置码时（例如容器还没就绪）会提示改用这条命令查看。

打开 `/admin` 进入设置向导：输入设置码 → 设置管理员密码（至少 8 位）→ 字幕搜索（可跳过）→ 语音（可跳过）→ 完成，进入站点设置。设置码用过即失效。站点只有一位管理员，和房间码是两套机制（见 [ADR 0005](adr/0005-site-admin-separate-from-room-code.md)）；房间和展厅里不放 `/admin` 的入口。公网站点的 `/admin` 同样在 Basic Auth 之后。

忘记密码：在登录页点“忘记密码”，到服务器运行 `docker compose logs watch` 找到新的设置码，在页面输入它并设置新密码。新密码设好之前，旧密码仍然有效；设好之后旧密码和旧的管理员会话失效。

管理员状态、设置码和网页保存的设置值存在数据卷的 `/data/site-settings.json`，随 `media` 卷一起保留；`./uninstall.sh --purge-data --yes` 会一并删除。

| 在网页上改（站点设置） | 仍在服务器上改（`./install.sh` 和 `.env`） |
| --- | --- |
| 字幕搜索：OpenSubtitles 的 API key、用户名、密码 | 域名与 HTTPS、`SITE_PASSWORD` |
| 语音：TURN 地址和 secret | 网络解析（`--network`）、外部弹幕（`--danmaku`） |
| 磁盘预留（GiB；`.env` 的 `RESERVE_BYTES` 是默认值） | 转换资源上限（`./install.sh --converter`，写入 `CONVERTER_MEMORY`、`CONVERTER_CPUS`）、多连接上传端口 |

网页上的设置保存后立即生效，不用重启。`.env` 里的值是默认值，网页保存的值覆盖它；每一项都标明当前值来自 `.env` 还是网页，“恢复为 .env 默认”删除网页保存的值。密钥（API key、密码、TURN secret）只显示“已设置”，接口不返回明文，留空表示保持原值。磁盘预留可填小数（0～1024 GiB）；转换容器没有管理员会话，每个任务开始时读同一个 `site-settings.json`，所以也不用重启。右栏这些设置在站点设置的“部署状态”里只读显示，并给出修改用的命令。

## 可选网络解析

`./install.sh --network` 将network加入`.env`的`COMPOSE_PROFILES`。禁用时编辑该字段删除network，然后 `docker compose --profile network stop extractor`，再运行安装器；停止不删除数据。初次下载浏览器镜像可能很慢，核心本地视频不需要它。

Linux须允许Docker内非特权用户命名空间；我们不关闭Chromium沙箱，不使用privileged，不自动改宿主内核安全策略。遇到不支持的宿主环境应拒绝解析，上传/本地播放仍可用。

既有约束：解析一次一个任务，35秒；浏览器单次响应2MiB、总响应预算16MiB、120请求、4并发；提取后关闭上下文并清理子进程。512MiB是解析器整个容器上限，不是永久占用量。主机可用内存不足384MiB时拒绝启动浏览器（容器自身仍以512MiB为上限且不用swap）。网页脚本设置的请求头原样转发（Cookie、Authorization、Host 等凭据与传输头除外），脚本请求的跳转由解析器逐跳校验公网地址后跟随，最多4次；登录、验证码、DRM无绕过支持。

共享分片缓存16MiB是payload/预留预算，不是整个进程RSS；单分片上限2MiB，45秒过期。过大分片直接流式转发；未播放候选源120秒到期。结束、切换、房间无人满60秒等释放来源。源站仍可能因签名、Header、地区、编码限制而不可播放。

## 可选外部弹幕（danmu_api）

`./install.sh --danmaku` 启用 `danmaku` profile，运行第三方服务 [danmu_api](https://github.com/huangxd-/danmu_api)：镜像为 `logvar/danmu-api:1.22.2`，按 digest 固定，本项目不修改它的代码。安装器会把 `danmaku` 加入 `.env` 的 `COMPOSE_PROFILES`。只在 `.env` 中没有 `DANMU_TOKEN` 或该项为空时生成一个随机访问口令，已有值不覆盖。请用安装器启用，不要只手动加 profile：`DANMU_TOKEN` 为空时，danmu_api 会退回公开的默认口令。随后写入 `WATCH_DANMU_API_URL=http://danmu:9321/<DANMU_TOKEN>`。`.env` 已存在时也会补写这两项。不加 `--danmaku` 时不写这两项，watch 中的地址为空，外部弹幕显示为未启用。

- **只在内网访问**：danmu_api 不映射宿主端口，只有同一 Compose 网络里的 watch 通过上述地址访问。访问口令放在路径里，没有口令或口令错误时返回401。
- **发送的数据**：为了识别影片，watch 会把影片的文件名或网页标题发给 danmu_api。danmu_api 会用这些名称查询豆瓣、360影视，再到腾讯、爱奇艺、优酷、B站、芒果等平台取弹幕，所以服务器需要能访问这些站点。来源固定为 `SOURCE_ORDER=douban,360`，只选匹配结果带平台链接的来源；选择依据见 issue #41 的实测记录。
- **固定配置**：`RATE_LIMIT_MAX_REQUESTS=0`（只服务本站，关闭按IP限流）、`LIKE_SWITCH=false`（不在弹幕文字后追加点赞数）、`GROUP_MINUTE=0`（不合并相同文字的弹幕）。
- **资源占用**：空闲约40MiB。腾讯视频单集有约5万条弹幕，取一集的峰值约300MiB。因此容器内存上限是384MiB，`memswap_limit` 取相同值，不靠swap撑住；watch 取弹幕的请求全局串行。1GB内存的主机启用前，要先核算各容器内存上限的总和。
- **停用**：从 `COMPOSE_PROFILES` 中删除 `danmaku`，清空 `WATCH_DANMU_API_URL`，然后执行 `docker compose --profile danmaku stop danmu`，再运行 `./install.sh`。

## 可选字幕搜索（OpenSubtitles.com）

“字幕匹配”可以搜索并下载 OpenSubtitles.com 的字幕。需要在 [consumers](https://www.opensubtitles.com/consumers) 申请 API key，并注册一个免费账号。

推荐在站点设置（`/admin`）的“字幕搜索”里填写 API key、用户名和密码：点“测试”会用表单里的值登录（留空的项用当前生效值），显示今日剩余下载次数或失败原因，不下载、不保存；点“保存”立即生效。

也可以在 `.env` 中填写默认值，然后运行 `./install.sh` 生效；网页保存的值会覆盖它们：

```dotenv
OPENSUBTITLES_API_KEY=...
OPENSUBTITLES_USERNAME=...
OPENSUBTITLES_PASSWORD=...
```

三项生效值都不为空时才开启搜索；任何一项为空时只隐藏搜索，上传字幕照常可用，也不会向 OpenSubtitles 发请求。

- **发送的数据**：搜索时，本地影片发送文件哈希（文件大小加首尾各 64 KiB 计算）和清洗后的片名，网络片源发送整理后的网页标题；请求带 `User-Agent: TogetherCinema v1`。成员点选结果后才登录账号并下载。
- **额度**：每次下载占用账号当天的一次额度，以 OpenSubtitles 返回的剩余次数为准（官方说明免费账号每天 20 个），界面会显示。同一条结果已在字幕列表中时不再下载。额度用完时界面提示改用上传。

## 语音（外部TURN）

语音采用WebRTC，公网麦克风需要HTTPS。推荐在站点设置（`/admin`）的“语音（TURN）”里填写TURN地址（多个用逗号分隔）和secret，保存后立即生效；页面只检查地址格式，不测试连接。也可以在 `.env` 中填写默认值，然后运行 `./install.sh` 更新应用环境；网页保存的值会覆盖它们：

```dotenv
WATCH_TURN_URLS=turn:turn.example.com:3478?transport=udp
WATCH_TURN_SECRET=YOUR_TURN_SHARED_SECRET
```

该secret必须与外部TURN服务的 `static-auth-secret` 一致。默认未配置TURN，前端会提示语音未启用；不宣称默认能穿透任意运营商网络。本项目不自动安装TURN或开放大量UDP端口，避免不清楚公网IP/NAT时做错误设置。文本聊天不依赖TURN。

## 数据／转换／空间

命名卷`media`存储影片、字幕、转换任务与弹幕历史；房间与在线聊天状态主要在内存。默认预留2GiB不是被占用文件，而是拒绝写满的阈值；在站点设置的“磁盘预留”里修改，上传、封面和转换立即按新值检查。转换还需要源文件+输出并存的空间，处理失败的源文件可以从任务中清理。

容器日志也占磁盘：`compose.yml`里每个服务都用同一个`x-logging`设置（json-file，单个文件最多5 MB，保留2个），所以每个容器的日志最多约10 MB。上限在创建容器时生效，修改后要`docker compose up -d`重建容器；自己维护的compose文件新增服务时也要加`logging: *logging`。

转换worker的资源上限是`.env`中的`CONVERTER_MEMORY`（容器内存上限）和`CONVERTER_CPUS`（可用CPU核数）。它们是Docker的`mem_limit`/`cpus`，在创建converter容器时固定，应用改不了，所以站点设置里只读显示。默认值在安装时按机器的内存和CPU推荐：内存取主机的1/4，限在384m～1g、按64m取整；CPU取主机核数的1/4，限在0.25～2（1 GiB内存、1核的机器为384m / 0.25；读不到`docker info`时也用384m / 0.25）。安装器只在缺少这两项时补写推荐值，已有值不覆盖。

调大CPU可加快转换。最简单的修改方式：运行 `./install.sh --converter`，按回车保留显示的当前值，或输入新值，输入`default`则用本机推荐值。内存写成`512m`、`1g`、`1.5g`这类Docker大小（至少128m，不超过主机内存），CPU写正数（不超过主机核数）。脚本里可以不交互：`./install.sh --converter-memory 1g --converter-cpus 1`。它把值写入`.env`，只重建converter（`docker compose up -d --no-deps --force-recreate converter`），不重新构建；值没变时不动Docker；有转换在排队或进行时拒绝并不做任何修改，等转换结束后重试。

服务器不重新编码视频。每个上传在完成时按文件内容（不看扩展名）检查视频轨，8bit H.264（4:2:0），以及不限分辨率和位深的H.265、AV1、VP8、VP9（10bit H.264浏览器很少能解，按需要重新编码拒绝）：MP4/M4V/WebM原片直接入库（`.webm`须只含WebM编码，否则按MKV换封装）；MKV、AVI及改了扩展名的文件只换成MP4封装，音轨不是AAC-LC立体声时只转音轨，编码与分辨率不变。MPEG-4 Part 2等需要重新编码的视频、需要换封装的HDR视频和无法读取的文件在上传结束时直接拒绝（422），不进入转换队列，提示在本机转成H.264 MP4后重新上传。兼容视频不会无损变小；终端能否解码H.265、AV1、VP9仍取决于设备。大文件四路分片上传不是跨刷新断点续传，上传中请保持页面打开。

## 升级／卸载

1. 等大家观看结束，查看新版本变化。
2. `git pull --ff-only && ./install.sh`，只更新当前源码，不强制reset用户修改；同时拉取最新的入口服务镜像。从没有入口服务的版本升级时会默认打开它，想保持原样就用 `./install.sh --no-gateway`。
3. `docker compose ps` / `docker compose logs --tail=100 watch`检查。

从没有站点设置的版本升级后，首页和房间照常可用；安装器结束时显示 `/admin` 地址和设置码，可随时完成设置向导。`.env` 里已有的字幕搜索和语音配置作为默认值显示。

`./uninstall.sh`只停本项目容器，保留数据和`.env`；`./uninstall.sh --purge-data --yes`会永久删除本项目全部命名卷，包括影片和HTTPS证书。无自动备份、镜像导出、全局prune，也不会触碰其他Docker项目。宿主想回收构建镜像时应按项目/ID自行确认，不提供一键清空整台Docker主机的脚本。

### Optional automatic multi-connection uploads

On a long-latency route, several HTTP/1.1 connections can outperform multiple
chunks multiplexed on one HTTP/2 connection. This does not increase the ISP's
bandwidth limit. To enable this **for uploads only**, install
[the Nginx example](../deploy/upload-http1.nginx.example) for your own domain,
certificate and loopback backend. Expose its dedicated TLS port (8443), validate
and reload Nginx, then set `UPLOAD_HTTP1_PORT=8443` and recreate the watch
service **when no upload is active**. This requires direct HTTPS connectivity
to the same hostname on both ports, a secure session cookie and strict origin
matching. Never point it at another service. Without a configured port the
normal single-origin uploader remains unchanged.

普通浏览器选中大文件后会探测高速入口，成功才显示「多连接上传」。选片、登录和
播放仍走原站；高速端口不可用时，同一上传会话退回普通入口，不重传已确认分片。
刷新网页仍不能断点续传。取消配置并重建 watch 即可停用，之后可移除独立监听。
