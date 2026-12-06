---
{
  "paths": [
    "cinema/external_danmaku.py",
    "tests/test_external_danmaku.py",
    "tests/fake_danmu_api.py",
    "scripts/external_danmaku_smoke.py"
  ],
  "fingerprint": "sha256:89e9f95dce5b3e53f248436279dc8921a941d3c2890ae8239a1c2f5a9df43482"
}
---

# 上传影片的外部弹幕

## 当前行为

watch 从 `WATCH_DANMU_API_URL` 读取自托管 danmu_api 的内网基地址（含口令路径，如 `http://danmu:9321/<TOKEN>`）；为空时外部弹幕整体未启用：`/api/library` 的 `external_danmaku` 为 `false`，`/api/external-danmaku/{name}` 只返回 `{"enabled": false}`，不向 danmu_api 发任何请求，放映室不出现“外部弹幕”开关。

启用时，每次片库列表请求都把还没有匹配记录（未尝试）的上传影片交给后台逐个匹配，不拖慢列表请求。匹配名称取放映记录的片名清洗结果（去掉随机前缀和扩展名），再把 `第N集`、`第N话`、`EN`／`EPN` 和 `第二季` 之类的季名改写成 `剧名 SxxEyy`；已含 `SxxEyy` 的名称原样发送。danmu_api 返回匹配、匹配结果带平台 http 链接，并且名称里有明确集号或返回的是电影时，记为“已匹配”，其余记为“未匹配”。danmu_api 不可达、超时、非 200、响应超过大小上限或回答不合约时不写任何状态，本轮余下影片也停止，下次列表请求重试。

匹配记录以片库文件名为键，与弹幕缓存一起放在成员弹幕所用的 `danmaku.sqlite3`（表 `external_matches`、`external_comments`），只保存平台链接和作品／集标题，不保存 danmu_api 的集 ID 或作品 ID。`/api/external-danmaku/{name}` 需要登录，返回 `status`（`untried`／`matched`／`unmatched`）和 `comments`；已匹配的片还带 `title`。弹幕一律按链接经 `comment?url=` 取得，全站同一时间只取一部；位置码 `4` 为底部、`5` 为顶部，`7`、`8` 丢弃，其余按滚动；颜色转为 `#rrggbb`；按时间排序后超过 30000 条时在全片均匀抽样。取到的非空结果按链接缓存，0 条不缓存、下次再取。取弹幕失败返回 502 和 `X-Cinema-Error: external_danmaku_unavailable`。删除影片时删除它的匹配记录；缓存只在没有其他匹配引用同一链接时删除。

放映室为本地影片同时读取成员弹幕和外部弹幕，由同一个弹幕引擎叠加绘制：外部弹幕按滚动、顶部、底部显示并保留原颜色，成员弹幕仍为白色滚动。启用时显示“外部弹幕”（English: External）开关，只控制外部弹幕，状态只保存在本机 `watchExternalDanmakuVisible`；“显示弹幕”开关继续控制全部弹幕。外部弹幕读取失败时静默跳过，不影响成员弹幕和播放。

## 限制与剩余

- 只覆盖上传影片的自动匹配和显示；手动搜索、选择、更换、清除、房间广播与“未匹配”标注属于 #42，网络片源属于 #43。
- “单集作品”只按返回类型含“电影”识别；danmu_api 的匹配接口不返回集数，非电影的单集作品记为未匹配。
- 选片时仍在匹配中的影片本次不显示外部弹幕，重新选片后读取。
- 外部弹幕层与成员弹幕共用上半屏的弹幕层，“底部”弹幕显示在该层底部，不覆盖字幕区。
- S1 `tests/test_external_danmaku.py` 用本地假 danmu_api（按 #37 实测格式）覆盖匹配、不可用重试、超限、读取、映射、抽样、串行、0 条不缓存、删除和未启用；S2 `python -m scripts.external_danmaku_smoke` 用本机 Chrome 和同一假服务验证叠加、颜色与位置、开关、中英文案和未启用隐藏。都没有接真实 danmu_api 容器或真实平台，也没有在浏览器中测量 30000 条弹幕的绘制性能。
