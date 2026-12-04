# 进房只用房间码，上传只走分片，不保留旧客户端入口

网页与后端由同一部署一起发布，没有第三方客户端；旧页面刷新即拿到新页面。因此不为旧客户端保留兼容入口：`POST /api/login` 只接受 `room`，影片只经 `/api/uploads` 分片上传，启动时不再读取 `room-checkpoint.json`，`/scenes/v1-*.svg` 不再跳转。2026-12 删除前，生产 Nginx 两周日志里没有单次上传请求，数据目录也没有 checkpoint 文件。

`WATCH_PASSWORD` 仍是会话签名与解析器令牌的密钥，不是用户输入的口令；访问保护由部署的 HTTPS 网关负责（见 `SECURITY.md`），房间码不是凭据。

## Consequences

- 改动登录或上传协议时，同时改网页、测试辅助 `tests/upload_client.py` 和 `scripts/` 下的 smoke；不要另开并行的旧格式入口。
- 生产发布工具的 canary 运行与之同版本的 `scripts/smoke.py`；服务器上的 `ops/release-tools` 须随协议变化一起更新，否则 canary 会按旧协议失败（失败时不切换线上）。
