> 历史快照，保留当时的结论、版本和章节编号。当前状态见[交付记录](../../RELEASE.md)，旧章节见[历史对照](../legacy/HISTORY.md)。

# Fiyu Core v0.3.10 · 发布交接（2026-12-03）

基线 v0.3.9，目标 AstrBot 4.29.3 / 4.29.4。保留 SQLite schema 7、原数据、原配置与 Provider 绑定；没有新增必填项或配置开关。

## 本次修改

| 项目 | 实现 |
| --- | --- |
| CHAT-05 | 标准 At/AtAll 与 QQ 官方原始结构化 mentions 合并。仅@别人仍进入普通抽样/全群关注期，名字不能使其升级为明确请求；同时真实@bot 仍正常回复。平台缺失指向标为 unknown。语义意图不赋予媒体、转达等新权限；第三方指向不自行开启关注期。DEBUG 的 `DECISION addressing` 和 `model_decision` 可核查指向、意图与入口。 |
| CHAT-06 | 在现有读空气 JSON 增加 `intent=requested/joining/correction`，不增加模型调用。已知第三方即便模型误称 requested 也降回普通参与。话题类别与回答程度分开，主动接话默认短而有价值、纠错只补新增部分；明确求助完整回答。符合现有闲聊静默开关时，普通接话查证后可以不发送。 |
| CHAT-07 | 读空气与主模型的聊天提示添加 `gap_seconds`（可见归档消息之间的间隔），仍保留时间戳、原上下文条数和字符预算；长/短间隔均只作为相关性参考，旧话题明确延续照常，不能根据间隔硬切或强制夜间话术。 |
| DOTA-07 | `get_hero_stats`、`rank_hero_stats`、`compare_hero_stats` 及当期趋势在前台使用 OpenDota heroStats 在线优先、验证后写日快照，同轮多次读取复用；继续走持久配额与30秒网络缓存。失败回退最近校验快照，标明 `query_source=snapshot_fallback`，指定历史日期和Valve专用口径保持原来源。本地分路独立，已知补丁名称可从验证过的已有映射复用。 |
| UI-22/23/24 | 真实静态流程与列表分区滚动高亮以分区标题为基准，合并滚动事件、离开解绑；无独立提交的弹窗整个底栏隐藏，保留右上×、草稿和已有编辑校验。流程节点更名「聊天记录与附件索引」，后台分支显示原图异步保存。 |
| DEV-01 | `tests/build_webui_preview.py`、`tests/preview_bridge.js` 生成独立 HTML（另交付），复用正式页面和合成接口，CSP 禁止联网，不连接实际 QQ、模型、数据库或真实配置；仅模拟常用展示/编辑，未实现的管理操作清楚报错。测试代码不进入生产页面加载链。 |

## 升级

停止插件、备份完整插件数据目录，使用 `Fiyu-Core-v0.3.10.zip` 覆盖代码后重启。保留原 persona、scope、用户绑定、记忆、聊天档案、表情包、采样库、配置、时区、界面偏好与已有配额账本。回退应恢复升级前同版完整数据/配置快照。独立预览 HTML 不安装到插件目录，也不替换正式 WebUI。

## 验证与限制

本轮全量 Python 380 项：374 通过、6 项缺真实 SDK 环境跳过；新增专项12项。三组离线 WebUI fixture 及独立预览生成/模拟接口测试通过。Python 编译和 JavaScript 语法检查通过。

测试用例见 [TESTING.md](../legacy/TESTING.md) 顶部 C31～C34、D23～D24、U25～U26。自动化运行方式：

```sh
# 插件目录的上一级
python -m unittest discover -s astrbot_plugin_fiyu_core/tests -p 'test_*.py' -q
node astrbot_plugin_fiyu_core/tests/test_v039_dashboard.cjs
node astrbot_plugin_fiyu_core/tests/test_v036_dashboard.cjs
node astrbot_plugin_fiyu_core/tests/test_identity_dashboard.cjs
node astrbot_plugin_fiyu_core/tests/test_preview.cjs
```

具备正常 Chromium/Playwright 权限的开发机可额外执行 `node astrbot_plugin_fiyu_core/tests/test_preview_browser.cjs`，可通过 `FIYU_CHROMIUM` 指定已经安装的 Chromium 路径。此测试直接打开生成的本地 HTML，无本地 HTTP 服务。当前受限执行环境没有运行它，不计为通过。

已有用户上传的 AstrBot 4.29.4 核心、dist 和 Chrome for Testing 可复用，但 SDK 导入仍因 `deprecated` 等 Python 依赖缺失阻塞；Chromium 存在，先前实际启动被环境的 Socket 权限限制阻止。无需用户在公司电脑装 WSL，不修改 AstrBot、不绕过限制。浏览器像素布局与真实QQ、模型效果和 OpenDota 服务端响应仍需用户实机验证；离线模拟的判断/HTTP/DOM 不能当成真实联调通过。
