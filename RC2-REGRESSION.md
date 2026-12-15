# Fiyu Core v0.3.14 RC2 回归报告

2026-12-15 · 仅离线验收，待实机。插件版本 v0.3.14，Schema 7。源分支 release/v0.3.14-rc2 从 041295b 建立，包含 RC1 的 772871e 和 8 个验收文档提交。[完整交付记录](https://github.com/C2000Y/astrbot_plugin_fiyu_core/blob/b3bd0f77f28876f457db32e4858329fe273c25d2/docs/RELEASE.md)保留第三轮 QQ 样本及性能基线。

## VIS-06 单图详细复查

**P1 · T-05 · RC1 验收失败，RC2 待实机。** 第三轮 Qwen 3.7 Flash 在 1435、1438 单图复查时分别返回 8、6 条 captions。网关已取得响应并统计用量，解析器按图片数拒绝数组，工具执行完成，但新增描述为零。与 VIS-05 写缓存失败无关。

- [测试](https://github.com/C2000Y/astrbot_plugin_fiyu_core/blob/b3bd0f77f28876f457db32e4858329fe273c25d2/tests/test_vis06.py) `773dbc1` 先用合成内容重现两种数量。旧实现抛出 invalid_response，聚焦复查把图片列为 missing。13 项首测记录 4 次断言失败、4 次异常（含两个轮次子用例）。[修复](https://github.com/C2000Y/astrbot_plugin_fiyu_core/blob/b3bd0f77f28876f457db32e4858329fe273c25d2/core/vision.py) `33effa2` 后两例均得到一条有序描述，工具返回原图号，历史可回查，聚焦结果不覆盖普通缓存。
- [解析边界](https://github.com/C2000Y/astrbot_plugin_fiyu_core/blob/b3bd0f77f28876f457db32e4858329fe273c25d2/docs/ARCHITECTURE.md#4-身份记忆与多模态)只放行单图 captions 对象中的多条有效文本。网页正文与聊天共用解析器。保留裸数组错数拒绝、错误类型、空描述和多图位置约束。Prompt 已要求数组长度等于图数，示例仍用两条。本轮保留请求与计量基线，不改复查触发条件、不跳过已有证据的复查、不增加重试。
- 实机对照单图聚焦、普通缓存和两图顺序，检查 single_merged、output_count、missing、授权、历史、用量、首条等待和供应商账单。未命中多段返回时仍待验。工具状态 ok 不能代替有效描述。

## RC2 离线回归

在 Linux、Python 3.12.14、SQLite 3.53.1、2 核配额下执行。[复现入口](https://github.com/C2000Y/astrbot_plugin_fiyu_core/blob/b3bd0f77f28876f457db32e4858329fe273c25d2/docs/TESTING.md#rc1-冻结验收复现)的 base 取 `33effa2`，专项见 [VIS-06](https://github.com/C2000Y/astrbot_plugin_fiyu_core/blob/b3bd0f77f28876f457db32e4858329fe273c25d2/docs/TESTING.md#vis-06-单图多段描述)。仅使用临时数据、模拟 Provider、模拟传输和本地回环服务，未调用付费模型、未接生产库、未外发。

| 测试 | 结果 |
|---|---|
| 修复前 `041295b` | AstrBot 4.29.4，独占 overlayfs，683/683，114.488 秒 |
| 修复后源码 | AstrBot 4.29.4，独占 overlayfs 696/696，114.954 秒。独立 tmpfs 696/696，104.661 秒 |
| RC2 ZIP | 4.29.3、4.29.4 分别用 _PluginUpdater 校验并解包，逐文件核对、外置 tests、确认导入路径。各 696/696，138.234、137.564 秒。以上五次 discover 均退出 0，无跳过 |
| 视觉与媒体 | VIS-06 新增 13 项全过。视觉、OCR、历史及网页专项共 55 项。VIS-05、CHAT-14 联跑 22 × 20。TEST-01 单进程 80、四进程 320、十八进程同批 108，结果和非空事件均通过 |
| WebUI | Node 24.22.3、jsdom 26.1.0、Playwright 1.62.1、Chromium 156.0.8078.79。预览构建和 8/8 脚本通过 |
| 确定性回放 | 源码和解包树分别执行[下表](https://github.com/C2000Y/astrbot_plugin_fiyu_core/blob/b3bd0f77f28876f457db32e4858329fe273c25d2/docs/RELEASE.md#确定性回放)全部八组。逐字节相同，行数、摘要均与 RC1 一致。没有过滤差异或放宽断言 |
| 兼容与回退 | v0.3.13 → RC2、RC1 → RC2 均通过新库启停三次、合成数据升级、追加、旧包回读、备份逐文件比对与恢复、SQLite 检查。同版本对照仅在临时脚本副本调整旧包预期版本。Schema 1～6 升 7、回退及二次升级通过 |

**执行异常。** 首次 SDK 解包后，外部验包脚本误把 shutil.copy2 返回的字符串当 Path，校验文件前退出。修正路径读取后从原解包目录继续。两组测试只各执行一次。并发启动两组测试的外层命令返回 1，未定位原因。两次独立进程各自保存的原始退出码均为 0，日志结尾均为 696 项 OK。未以重试覆盖原始记录。

**发布限制。** 仍需独立 Windows 实例停机备份及成套恢复、真实 QQ 复查与授权边界、供应商用量对账、长时间运行和跨日验证。未覆盖强杀断电或真实生产负载。T-01～09 的已有结论和未验范围见[跨版本实机验收](https://github.com/C2000Y/astrbot_plugin_fiyu_core/blob/b3bd0f77f28876f457db32e4858329fe273c25d2/docs/RELEASE.md#跨版本实机验收)。v0.3.15 优化和 B 站视频方向保留在[待办](https://github.com/C2000Y/astrbot_plugin_fiyu_core/blob/b3bd0f77f28876f457db32e4858329fe273c25d2/docs/BACKLOG.md#后续优化方向2026-12-15)，未在 RC2 实施。

## 行为回放校验值

每棵树单独统计。RC2 源码、RC2 安装包与 RC1 历史结果一致。

| 项目 | 行数 | SHA-256 |
|---|---:|---|
| Store ×20 | 200 | `51b366262f5f5ff14896418bea8df2a53a84dad30c8d7298f819a134f07bff04` |
| Schema 1～6 | 6 | `431b4aa176cc6bf177832ecc8c3e1dce56aee9b8e52277d203fd8dd2a2ad7683` |
| Dota ×5 | 70 | `55fef86df021861f68658ede7e68b9962cc7cc0d605a71d4bb5ebd6fc481a509` |
| R2 决策 | 2048 | `244c9b791612cd2e8a554a4634219def0e0c8ffe4bf0ec1f1f107624776ecff7` |
| R3 请求（23 次） | 19 | `78196ab07791a8d9b53feec7abb04ecfeb134f32cfe03f65644d4d5a7cf03781` |
| R4-B 轮次 ×20 | 280 | `d22e730d24572accaaf337ed5c4fb8237b0c54860502a788fd6acf733255ad42` |
| R4-C 发送 ×20 | 500 | `85523646de33a45ae29f3901da9c04a23e55d3fb4ef827699471ad44e37cfeb9` |
| 媒体生命周期 ×20 | 740 | `360805fcd8480553e382f6e2a2d78b80411233eae9803d6dff2ca00519d12414` |

## 安装包与回退

[RC2 完整安装包](https://github.com/C2000Y/astrbot_plugin_fiyu_core/raw/1ca6c2e207f568ad2263aa05f3c4c2443035c629/Fiyu-Core-v0.3.14-RC2.zip) · [SHA-256 文件](https://github.com/C2000Y/astrbot_plugin_fiyu_core/blob/1ca6c2e207f568ad2263aa05f3c4c2443035c629/Fiyu-Core-v0.3.14-RC2.zip.sha256)。561277 字节，摘要 `d41e1e42418fd28ceb7331e26b6ce64eea1b4fc181155601f89eefcad8c64a36`。与 `33effa2` 的 89 个部署文件逐字节一致，较 RC1 只改 core/vision.py。两包版本号相同，以包摘要区分。回退 RC1 使用已核对的 [UI-27 同包归档](https://github.com/C2000Y/astrbot_plugin_fiyu_core/raw/7fd6cab7770c4bf5c57bb1d8b132b57f56187d93/Fiyu-Core-v0.3.14-UI-27.zip) 和升级前成套备份，恢复后 VIS-06 仍会复现。

RC1 包摘要为 `7e16ff6a88141deed4fd1a568e6a066b75235d3f3af0348d218bb3e3ab4dedbc`。恢复时使用与旧插件配对的完整停机快照。换包前另存升级后数据。
