---
{
  "paths": [
    "cinema/external_danmaku.py",
    "tests/test_external_danmaku.py",
    "tests/test_external_danmaku_network.py",
    "tests/fake_danmu_api.py",
    "scripts/external_danmaku_smoke.py"
  ],
  "fingerprint": "sha256:af6059265c98dfa1a021d8d67dd094d2e1c77d9eb808142dbc0cc21c4b4e0195"
}
---

# 上传影片与网络片源的外部弹幕

## 当前行为

watch 从 `WATCH_DANMU_API_URL` 读取自托管 danmu_api 的内网基地址（含口令路径，如 `http://danmu:9321/<TOKEN>`）；为空时外部弹幕整体未启用：`/api/library` 的 `external_danmaku` 为 `false`、各片不带 `external_status`，`/api/external-danmaku/{name}`、`…/{name}/matches` 和 `/api/external-danmaku-search` 只返回 `{"enabled": false}`（写接口和选作品返回 404），不向 danmu_api 发任何请求，放映室不出现“外部弹幕”开关，片库工具不出现“弹幕匹配”段。

启用时，每次片库列表请求都把还没有匹配状态（未尝试）的上传影片交给后台逐个匹配，不拖慢列表请求。匹配名称取放映记录的片名清洗结果（去掉随机前缀和扩展名），再把 `第N集`、`第N话`、`EN`／`EPN` 和 `第二季` 之类的季名改写成 `剧名 SxxEyy`；已含 `SxxEyy` 的名称原样发送。danmu_api 返回匹配、匹配结果带已识别平台的 http 链接，并且名称里有明确集号或返回的是电影时，记为“已匹配”，其余记为“未匹配”。danmu_api 不可达、超时、非 200、响应超过大小上限或回答不合约时不写任何状态，本轮余下影片也停止，下次列表请求重试。成员已经手动设置过的片，仍在进行的自动匹配不会覆盖。

匹配按记录键保存：上传影片的键是片库文件名，网络片源的键是规范化后的原网页地址（见下）。`danmaku.sqlite3` 的 `external_status` 存每个键的状态（`matched`／`unmatched`；无记录即 `untried`），`external_sources` 存每个键每个来源的一条匹配（平台链接、作品／集标题），`external_comments` 按链接缓存弹幕；不保存 danmu_api 的集 ID 或作品 ID。来源由平台链接的域名推出（`qq.com` → `tencent`、`iqiyi.com` → `iqiyi`、`bilibili.com`／`b23.tv` → `bilibili`，以及 `mgtv`、`youku`、`migu`、`sohu`、`le`），其他链接一律不接受、不转发给 danmu_api。第一版的单条表 `external_matches` 在启动时于同一事务内迁入新表后删除，已有缓存保留。

网络片源在房主把房间切到它（`control` 选中 `net:<id>`）、且它的网页还没有匹配状态时进入同一个后台队列。server 把 `net:<id>` 换成“规范化页面地址 + 原始标题”：规范化只把 scheme 和 host 转小写、去掉 `#` 片段，path 和 query 原样保留（B 站用 `?p=` 区分分集）；`net:` 编号每次解析都随机，同一网页再次解析得到新编号时仍是同一个键，沿用已有匹配，不再自动匹配。片源被回收时不删除它的匹配记录。网页 host 在五个已识别平台的精确列表里（`www.bilibili.com`、`m.bilibili.com`、`bilibili.com`、`b23.tv`、`v.qq.com`、`m.v.qq.com`、`www.iqiyi.com`、`m.iqiyi.com`、`v.youku.com`、`m.youku.com`、`www.mgtv.com`、`m.mgtv.com`）时，不调用匹配接口，直接把该页面地址记为对应平台（`bilibili`／`tencent`／`iqiyi`／`youku`／`mgtv`）的匹配，弹幕经 `comment?url=` 按该地址取。其他网页只用网页标题：外部弹幕模块去掉解析时附加的“ · 片源N”，取 `_`、`|`／`｜`、` - ` 前的第一段（去掉站名），去掉“高清在线观看”之类的结尾、开头的 `【…】` 标签和视频扩展名，再像上传影片一样改写成 `剧名 SxxEyy`，按同一严格判定写入。解析器的占位标题“网页视频 N”和空标题（显示为“网络影片”）不发请求，直接记为“未匹配”。这些网页的链接本身从不发给 danmu_api。

`/api/library` 在启用时给每部片加 `external_status`；片库列表对 `unmatched` 的片显示“未匹配弹幕”（English: No comment match）。

片库工具的“弹幕匹配”段（English: Comment matching）作用于本房间正在放映的上传影片或网络片源（网络片源显示其标题，关键词取整理后的网页标题，占位标题为空）：显示现有匹配（来源 · 作品 · 集）和状态，关键词默认填入整理后的名称（去掉季、集号、年份、分辨率等技术字段）。搜索经 `GET /api/external-danmaku-search?keyword=`（1～100 字）返回候选作品（ID、标题、来源、类型、集数）；选作品经 `GET /api/external-danmaku-search/{anime_id}` 只列出带已识别平台 http 链接的集。作品 ID 只在 danmu_api 当前进程内有效，它重启后返回 404，watch 返回 404 和 `X-Cinema-Error: external_danmaku_search_expired`，页面提示重新搜索。`{name}` 可以是片库文件名或仍在登记中的 `net:<id>`（由 server 换成记录键；未知或已回收的 `net:<id>` 返回 404）。选一集经 `POST /api/external-danmaku/{name}/matches`（`{url, anime, episode}`）设置该来源的匹配：同一来源替换，其他来源追加；`DELETE /api/external-danmaku/{name}/matches/{source}` 清除一个来源，清除最后一个后状态为 `unmatched`，不再自动匹配。非平台链接返回 400 和 `external_danmaku_link_invalid`。这些接口需要登录，写接口受同源校验；任何成员都能改，改动对所有房间生效。

匹配段只在页面显示层整理名称：现有匹配、搜索结果、集数列表和状态提示中的作品名与集名去掉 danmu_api 附带的 `【…】` 标签及紧随其后的 `from <来源>`，保留年份等其余文字；来源代号显示为平台名（中／英）：`tencent` 腾讯视频／Tencent Video、`iqiyi` 爱奇艺／iQIYI、`youku` 优酷／Youku、`bilibili` 哔哩哔哩／Bilibili、`mgtv` 芒果TV／Mango TV、`migu` 咪咕视频／Migu Video、`sohu` 搜狐视频／Sohu Video、`le` 乐视视频／LeTV，以及搜索来源 `360`、`douban` 豆瓣／Douban；其他来源按原样显示。设置匹配时提交给服务器的、以及服务器保存和返回的仍是 danmu_api 的原始作品名、集名和来源代号。匹配段的搜索框和搜索按钮沿用“网络视频”段的输入框与主按钮样式，段首图标有自己的日间／夜间底色块。

匹配改动，以及后台自动匹配写入“已匹配”时，watch 只向当前放映该记录键的房间（上传影片按文件名；网络片源按房间当前 `net:<id>` 对应的页面地址）发送 WebSocket 消息 `{"type": "external_danmaku", "file": <该房间当前的文件名或 net:id>}`；收到的页面只重新读取外部弹幕并重绘，同时刷新匹配段和片库列表，不必重新选片。其他房间收不到。

`/api/external-danmaku/{name}` 需要登录，返回 `status`、`matches`（`[{source, anime, episode}]`，按来源排序）和 `comments`。弹幕一律按链接经 `comment?url=` 取得，全站同一时间只取一部；位置码 `4` 为底部、`5` 为顶部，`7`、`8` 丢弃，其余按滚动；颜色转为 `#rrggbb`。取到的非空结果按链接缓存，0 条不缓存、下次再取。多个来源按来源名顺序合并：后一来源中与前面来源“时间四舍五入到 0.1 秒、内容相同”的弹幕丢弃（同一来源内部不去重），合并结果按时间排序，超过 30000 条时在全片均匀抽样。任一来源取弹幕失败返回 502 和 `X-Cinema-Error: external_danmaku_unavailable`；搜索时 danmu_api 不可用同样返回 502。删除影片时删除它的状态和全部匹配；缓存只在没有其他匹配引用同一链接时删除，清除匹配时同样清理无引用缓存。

放映室为本地影片和网络片源同时读取成员弹幕和外部弹幕，由同一个弹幕引擎叠加绘制：外部弹幕按滚动、顶部、底部显示并保留原颜色，成员弹幕仍为白色滚动。启用时显示“外部弹幕”（English: External）开关，只控制外部弹幕，状态只保存在本机 `watchExternalDanmakuVisible`；“显示弹幕”开关继续控制全部弹幕。两个开关使用同一种圆形勾选样式（日间与夜间各一套），弹幕栏在任何宽度下都把两个开关、输入框和发送按钮排在同一行，开关文字不折行，窄屏只收紧间距。外部弹幕读取失败时静默跳过，不影响成员弹幕和播放。

播放器设置菜单的“弹幕”项（English: Timed comments）对成员弹幕和外部弹幕同时生效，只保存在本机，刷新后保留：“显示弹幕”“显示外部弹幕”两个开关与弹幕栏的两个勾选框读写同一份 `watchDanmakuVisible`／`watchExternalDanmakuVisible`，任一边改动另一边立即跟随，“显示外部弹幕”只在启用外部弹幕时出现；字号 小／中／大（18／22／28px，`watchDanmakuSize`，改动后重绘当前弹幕）；显示区域 1/4 屏／半屏／3/4 屏／全屏（弹幕层高 25%／52%／75%／100%，`watchDanmakuArea`，引擎随层高重新计算尺寸）；不透明度 100%／75%／50%／25%（作用于整个弹幕层，`watchDanmakuOpacity`）；滚动速度 慢／中／快（引擎速度 90／130／180，`watchDanmakuSpeed`）。默认“中、半屏、100%、中”即原来的 22px、52% 层高、不透明和速度 130。弹幕重叠规则不变。菜单项点击不触发播放区的暂停／长按加速手势。

## 限制与剩余

- 网络片源的标题整理是启发式规则：站名不在 `_`、`|`、` - ` 之后、或标题本身不含剧名时会记为未匹配，由成员手动选择。咪咕、搜狐、乐视等页面不在五个平台的精确列表里，只按标题匹配。网络片源只在房主选中时触发自动匹配，自动匹配为未匹配后不会重试。
- 网络片源的页面标题只保存在进程内存里；watch 重启后，未尝试的网页在下次被选中时才会再次匹配。网络片源的成员弹幕仍按会变的 `net:` 编号保存（另行处理）。
- “单集作品”只按返回类型含“电影”识别；danmu_api 的匹配接口不返回集数，非电影的单集作品自动匹配时记为未匹配，可手动选择。
- 后台自动匹配只在写入“已匹配”时广播；自动记为“未匹配”时，“未匹配弹幕”标注在下次刷新片库列表时出现。广播只发给放映该片的房间，其他房间的标注在它们下次刷新片库时更新。
- 外部弹幕与成员弹幕共用同一弹幕层（默认上半屏），“底部”弹幕显示在该层底部；显示区域选“全屏”时底部弹幕可能与字幕重叠。
- S1 `tests/test_external_danmaku.py` 用本地假 danmu_api（按 #37 实测格式，含 `search/anime`、`bangumi/:id` 与重启后 404）覆盖匹配、不可用重试、超限、读取、映射、抽样、串行、0 条不缓存、删除、未启用、搜索与失效、设置／更换／追加／清除、自动结果不覆盖手动选择、房间广播（含自动匹配）、多来源合并去重与上限、未匹配标注数据和旧表迁移；S2 `python -m scripts.external_danmaku_smoke` 用本机 Chrome 和同一假服务验证叠加、颜色与位置、开关、手动搜索选集后本人与同房间另一成员立即显示、未匹配标注、英文界面清除匹配、中英文案和未启用隐藏；并在桌面 1440×900 与手机 390×844、日间与夜间四种组合下（`in_every_look` 循环，供后续界面检查复用）检查两个弹幕开关计算样式相同、输入框与发送按钮同一行、“外部弹幕”标签只占一行、匹配搜索框与网络视频输入框计算样式相同、匹配段可见文字不含 `【`、`from tencent`、`tencent`，服务器仍保存原始名称；`--artifacts` 另存每种组合的弹幕栏和片库工具截图共 8 张。S2 起播前等页面切片后的静默窗口结束（否则这次播放不发给房间、会被房间的暂停状态盖回），手机上用播放器左下角按钮起播；它还在同样四种组合下检查播放器设置菜单的“弹幕”项：默认值等于原有显示（22px、层高 52%、不透明度 1、速度 130）、显示区域选项文案、菜单开关与弹幕栏勾选框双向同步并写入同一偏好、改字号／区域／不透明度／速度后绘制字号 28px、层高 100%、不透明度 0.5、引擎速度 180 且引擎高度等于层高、播放未被菜单点击暂停、刷新后设置仍在；英文界面检查菜单文案，未启用时菜单没有外部弹幕开关；`--artifacts` 另存每种组合打开“弹幕”菜单的截图 4 张。`tests/test_external_danmaku_network.py` 覆盖网络片源：页面地址规范化、已识别平台按链接匹配且不调用匹配接口、其他网页按整理后的标题匹配、假服务收到的请求中从未出现这些网页的链接或 host、占位标题不发请求、重新解析得到新 `net:` 编号后沿用匹配且回收不删记录、选中网络片源的房间收到广播并读到外部弹幕、按 `net:` 编号手动设置和清除。S2 smoke 未扩展到网络片源。都没有接真实 danmu_api 容器或真实平台，也没有在浏览器中测量 30000 条弹幕的绘制性能或模拟搜索后 danmu_api 重启的页面提示。
