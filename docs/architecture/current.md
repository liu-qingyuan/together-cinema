# 现行架构：同步控制与媒体流

[简体中文](current.md) · [English](current.en.md) · [返回首页](../../README.zh-CN.md)

这里描述当前源码，不是迁移计划。**一起看同步的是所选片源与播放状态，不是屏幕共享，也不通过 WebSocket 传输影片。** 维护者按职责找源码与测试请看[当前代码地图](../code-map.md)；部署参数与访问保护见[部署指南](../deployment.md)和[安全边界](../../SECURITY.md)。

## 谁与谁通信

```mermaid
flowchart TB
  viewers["观众：各自使用浏览器"]
  cinema["Together Cinema：自托管系统<br/>房间同步、共享片库与可选中转"]
  origin["外部媒体原站<br/>有权访问和共同播放的公开网页或媒体"]
  viewers -->|HTTP / WebSocket：入房、同步与取流| cinema
  viewers -->|HTTPS：直连模式各自请求媒体| origin
  cinema -->|HTTPS：解析地址；中转模式取流| origin
```

## 运行单元与数据归属

```mermaid
flowchart TB
  subgraph device["每位观众的设备"]
    browser["浏览器 · HTML / JavaScript<br/>独立播放器与本机外观"]
    preferences["本机偏好<br/>浏览器存储 / 页面样式，不广播"]
    browser -->|应用个人设置| preferences
  end
  subgraph host["自托管部署"]
    gateway["gateway · Rust 入口服务（默认）<br/>页面、静态资源、/media 与网络中转，其余转发给 watch"]
    watch["watch · Python / aiohttp<br/>房间控制、HTTP 媒体与片源生命周期"]
    converter["converter · Python / FFmpeg<br/>独立进程处理待转换上传"]
    data[("持久数据 · media 数据卷<br/>片库、字幕、转换队列与记录")]
    extractor["可选 extractor · Python / Chromium<br/>network profile 动态网页探测"]
    watch -->|文件 I/O：写入上传与队列、读取片库| data
    converter -->|文件 I/O：读取队列与上传源文件、发布可播文件| data
    watch -->|内部 HTTP：请求动态候选| extractor
    gateway -->|只读：/media 影片| data
    gateway -->|HTTP / WebSocket：其余请求原样转发| watch
    gateway -->|内部 HTTP：中转准入与额度租用| watch
  end
  origin["外部媒体原站"]
  browser -->|HTTP / WebSocket：所有请求| gateway
  browser -.->|WebSocket /ws：提交房主操作| watch
  watch -.->|WebSocket /ws：广播房间快照| browser
  browser -->|HTTP：请求中转媒体| gateway
  browser -->|HTTPS：直连请求媒体| origin
  watch -->|HTTPS：解析地址| origin
  gateway -->|HTTPS：中转取流| origin
  extractor -->|HTTPS：探测动态网页| origin
```

虚线经入口服务原样转发；`./install.sh --no-gateway` 去掉入口服务后由 watch 直接回答浏览器，中转也由 watch 取流（见[部署指南](../deployment.md)）。图中省略了可选 HTTPS 网关（Caddy）与语音的 WebRTC / TURN 链路；它们不是影片中转或转换进程。实际启动单元和共享卷以 [Compose](../../compose.yml) 为准。

### 四条路径，不要混为一谈

| 路径 | 当前行为 | 源码入口 |
| --- | --- | --- |
| **同步控制** | 浏览器向 `/ws` 发送操作；服务端校验房主后广播片源、进度、暂停与倍速快照，各端自行播放并校准。聊天、弹幕也走房间消息，但影片字节不走这里。 | [`control()` / `apply()`](../../web/index.html)、[`Room` / `websocket()`](../../cinema/server.py) |
| **媒体流** | 本地影片由入口服务的 `/media/{name}` 提供（关掉入口服务时由 `watch` 提供）；网络片源先解析并选择候选，再按直连／中转模式取流（见下）。 | [`setPlaybackSource()`](../../web/index.html)、[`ExternalMedia`](../../cinema/external_media.py) |
| **后台转换** | watch 在上传完成时按内容读取每个文件并分类：需要只换封装或只转音轨的上传（MKV / AVI 及改了扩展名的同类文件）进入持久队列，独立 `converter` 调用 FFmpeg 复制视频；成功后发布到片库，浏览器查询任务状态。需要重新编码的视频、需换封装的 HDR 和无法读取的文件当场以 422 拒绝，不进队列。视频处理面板只显示影片名、状态和进度，不估算耗时。转换不占用房间同步流程，服务器从不重新编码视频。 | [`publish_upload()`](../../cinema/server.py)、[`enqueue()` / `work_once()` / `process_job()`](../../cinema/conversion.py) |
| **个人偏好** | 简中／英文界面语言、日夜外观、私人风景与字幕／弹幕显示等只影响本机；部分保存在浏览器存储，亮度、对比度与文字字幕字号仅在当前页面生效。它们不会改变朋友的画面。 | [`locale.js`](../../web/assets/locale.js)、[`appearance.js`](../../web/assets/appearance.js)、[`room-atlas-v2.js`](../../web/assets/room-atlas-v2.js)、[页面设置](../../web/index.html) |

## 直连还是中转

两种模式仍由服务器处理选片与房间同步，**都不改变房主控制规则**。

- **直连**：每位观众的浏览器向原站请求媒体，不由放映室服务器转发整段视频。所有成员都必须能访问原站，并满足浏览器的跨域与编码要求。直连不等于所有请求都绕过应用：解析与片源登记仍在服务端；HLS 的入口播放列表经应用改写，媒体链接指向原站。
- **服务器中转**：浏览器向放映室的 `/api/network/{id}/play` 请求媒体，入口服务向原站取流后分别发送给观众（关掉入口服务时由 `watch` 取流）；片源和 24 小时额度只在 `watch`，入口服务每次中转先请 `watch` 准入、再向它租用额度，额度不会两边各算一份。它适合服务器能取流、但某成员不能直连原站的情况；不能保证解决所有跨域、编码或原站限制。
- 合适的 HLS 分片可在服务器内存中限额共享缓存，**减少重复原站请求，不减少每位观众的服务器出口流量**。中转受并发、缓存和流量额度约束，不会把网络影片永久入库。
- 动态网页探测需启用可选 `network` profile；静态公开媒体并不总需要它。不绕过登录、付费、验证码或 DRM，也不保证任意网址都可播放。

## 共享与持久化边界

- 房间共享片源与播放状态；状态主要在 `watch` 内存中，不保证跨重启保留。放映记录和弹幕另有持久化。
- 片库与展厅封面是**全站共享**，不是各房间的私有文件夹。房间码不是密码；入房成员能访问和管理共享片库。私人风景则属于本机偏好，不能与共享封面混淆。
- `watch` 与 `converter` 共用媒体数据卷；`converter` 不联网、不知道房间，只发布新上传的影片，不改动片库已有影片。后台转换与网络中转是不同链路，中转不调用转换队列。

## 文档与发行入口

- [最新正式发行](https://github.com/liu-qingyuan/together-cinema/releases/latest)：版本与变更由 GitHub Releases 维护；这里不另记一个“最新版本号”。源码发布不等于提供预构建应用镜像。
- [当前代码地图](../code-map.md)：维护者的职责、入口与测试导航，不在本页复制测试清单。
- [历史部署迁移设计](../history/architecture.md)与[首个可分发版本规格](../history/SPEC.md)：保留当时的 Current / Target，不代表今天的前后状态。
