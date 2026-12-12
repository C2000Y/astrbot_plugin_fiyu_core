> 历史快照，保留当时的结论、版本和章节编号。当前状态见[交付记录](../../RELEASE.md)，旧章节见[历史对照](../legacy/HISTORY.md)。

# Fiyu Core v0.3.6 — 发布说明与开发交接文档

2026-11-27 · 基线升级：`v0.3.5` → `v0.3.6` · 目标宿主 AstrBot 4.29.3 / 4.29.4（`>=4.29.3,<4.30`）

本版本在 v0.3.5 能力体系基础上，完整落地设计总览第 14 节的全部 12 项迭代需求（`VIS-01`、`TOOL-01`、`MED-01`、`MED-02`、`AV-01`、`TTS-01`、`CHAT-01`、`LOG-01`、`UI-01`、`UI-02`、`PERSON-01`、`STYLE-01`），并保持与既有配置、权限、预算及数据库数据的平滑升级兼容。

---

## 1. 本轮改动总览（按需求 ID 对照）

| ID | 优先级 | 核心变更 | 涉及文件 | 自动化验证 | 实机待验重点 |
| --- | --- | --- | --- | --- | --- |
| VIS-01 | 高 | 为近期图片赋予稳定编号 `img-<seq>-<ord>`；同一发言者后续不带“图”关键词的自然评论零额外视觉费用复用已有描述缓存，且直发图片优先不被遮挡 | `core/vision.py`、`core/engine.py` | 已通过（`test_v036.py`、`test_v027_vision.py`） | 完整模式发截图后无关键词评论接梗 |
| TOOL-01 | 高 | 新增只读、作用域受限的 `inspect_image` 工具与有界 `recent_assets` 索引；模型可仅凭语义按 `asset_id` 主动查看未识别图片、重做细节/OCR 观察，严格遵守授权与缓存复用 | `core/routing.py`、`core/capabilities.py`、`core/tools.py`、`core/attachments.py`、`core/engine.py` | 已通过（`test_v036.py`） | 经济模式先发图再语义追问细节 |
| MED-01 | 高 | 扩展短期等待任务（`expected_count`、`collected_ids`），支持手机逐张上传多图按到达顺序收集（最多 4 张）、逐张进度提示、说「发完了」提前触发、多人严格隔离；多图编号提示（`图1/图2`、动作参考/角色参考）按顺序绑定 | `core/attachments.py`、`core/media_actions.py`、`core/conversation_media.py`、`core/media_jobs.py`、`core/engine.py` | 已通过（`test_v036.py`、`test_v035.py`） | 手机端连续逐张发 2 张参考图传入 Wan |
| MED-02 | 高 | 统一自然语言任务规划；缺素材时通过 `plan_media` 保存等待并自然追问；普通分享不误触发生成；缺图编辑绝不静默降级为纯文生图 | `core/media_actions.py`、`core/attachments.py`、`core/engine.py` | 已通过（`test_v036.py`、`test_v035.py`） | 自然请求、缺图编辑、能力询问回归 |
| AV-01 | 高 | Omni 区分 `observe`（自然观察）与 `report`（显式分析报告）；普通音视频分享将客观观察转交主聊天模型自然回复，跳过机械任务应答；提示词约束单段视频不得凭空拆成两段 | `core/dashscope_media.py`、`core/conversation_media.py`、`core/media_jobs.py`、`core/engine.py` | 已通过（含本地真实 FFmpeg 生成视频测试） | 私聊/群聊发送烟花短视频自然接话与显式分析对照 |
| TTS-01 | 高 | 新增 `diagnose_audio`、`complete_stream_wav`（流式长度头 + 合法附加块）与 `normalize_tts_audio`（本地 FFprobe/FFmpeg 转码为标准 24kHz 16-bit PCM WAV）；原生路径包裹手动/托管 FFmpeg 路径；任何标准化或下载异常均绝不重发第二次付费合成，保留账单收据 | `core/dashscope_media.py`、`core/conversation_media.py` | 已通过（含本地真实 FFmpeg MP3→WAV 标准化实测） | 真实 CosyVoice 群聊与私聊语音播放与控制台账单核对 |
| CHAT-01 | 高 | 主聊天与 `InteractionResponder` 显式注入 `session_type`；私聊状态与提前应答守卫拦截「发群里/群友」等串台表达；普通媒体分享不发送机械开始气泡 | `core/interaction.py`、`core/personality.py`、`core/engine.py`、`core/media_jobs.py` | 已通过（`test_v036.py`、`test_v032.py`） | 私聊失败恢复与提前应答措辞 |
| LOG-01 | 高 | 日志白名单新增 `asset_ids`、`container`、`codec`、`association`、`link_state`、`mode` 及 `tool`、`synthesize`、`normalize`、`profile` 阶段；关键链路串联 `turn_id` / `job` / `input_count` / `output_count` | `core/telemetry.py`、`core/vision.py`、`core/media_jobs.py`、`core/dashscope_media.py`、`core/cognition.py`、`core/engine.py` | 已通过（`test_v036.py`） | 管理页按 `job`/`turn_id` 过滤联调日志 |
| PERSON-01 | 高 | 新增 OC 风格人物认知卡与自动增量整理模块 `core/cognition.py`；事实/兴趣/相处方式与主观印象分开、无证据留白；初印象保留；仅在有意义的认识变化时追加带时间与记忆引用的 `history` 历程；支持审核/自动模式、待审批准/拒绝与版本回滚；引用记忆变化/归档/取消共享时立即停止注入过期认知 | `core/cognition.py`（新增）、`core/config.py`、`core/identity.py`、`core/store.py`、`core/engine.py`、`main.py`、`views/dashboard/app.js` | 已通过（含 schema 5→6 迁移与备份测试） | 实机累计记忆自动整理、审核生效与归档立即失效 |
| STYLE-01 | 观察 | 过滤常见通用口语填充词（如「确实/哈哈/嗯嗯」等，除非群内显式定义）；同一规范化正文消息不重复累积多个独立验证批次 | `core/memory.py`、`core/store.py` | 已通过（`test_v036.py`） | 群聊长期运行表达候选质量观察 |
| UI-01 | 中 | 全界面统一 4 态异步组件（等待黄、执行中蓝、成功绿、失败红 + 明确文字）；按钮防重复点击；刷新失败保留已有数据并显示过期提示横幅；FFmpeg/FFprobe 独立状态且就绪后自动清除过时安装错误；单一活跃高 z-index 固定 `?` 帮助气泡（滚动/Esc 关闭） | `core/dependencies.py`、`views/dashboard/style.css`、`views/dashboard/app.js` | 已通过（`test_v036_dashboard.cjs`、`test_identity_dashboard.cjs`） | 窄屏与常规桌面浏览器交互与滚动检查 |
| UI-02 | 中 | 配置中心六大模块全部细分为带标题与简短职责说明的子区块（含「口头禅冷却」「人物认知卡自动整理」）；可视化页第二排改为当前模块子区块快捷导航；JSON 操作（复制/导入/导出/加载默认草稿）仅在 JSON 编辑页显示；「场景预设与会话覆盖」独立置顶入口 | `views/dashboard/style.css`、`views/dashboard/app.js` | 已通过（`test_v036_dashboard.cjs`、`test_identity_dashboard.cjs`） | 窄屏/桌面配置搜索、子区块跳转与草稿保存 |

---

## 2. 新增配置项与默认值

全部新增配置位于 `memory` 分组下（配置中心「记忆、习惯与表达学习 → 人物认知卡自动整理」），旧版配置自动按安全默认值补齐，不改写已有文件：

| 配置键 | 默认值 | 范围 / 枚举 | 职责说明 |
| --- | --- | --- | --- |
| `memory.profile_auto_enabled` | `false` | 布尔 | 后台自动增量整理开关；关闭时仍可在用户管理或总览手动整理 |
| `memory.profile_initial_threshold` | `5` | 1～50 | 首次自动生成初印象与认知卡所需的不同有效人物记忆条数 |
| `memory.profile_delta_threshold` | `3` | 1～30 | 自上次成功整理后新增或有实质修订的有效记忆触发阈值 |
| `memory.profile_min_interval_hours` | `24` | 1～720 | 同一统一身份同人格两次自动整理的最短间隔（小时） |
| `memory.profile_apply_mode` | `"review"` | `"review"` / `"auto"` | 默认生成待审核预览（不注入聊天，管理员批准后生效）；设为 `"auto"` 时经证据与授权校验后直接生效并保留上一版本供回滚 |
| `memory.profile_max_evidence` | `20` | 5～50 | 每次整理送入辅助模型的有效记忆证据条数上限 |

---

## 3. 数据库迁移与回退边界（Schema 5 → 6）

- **自动迁移**：首次打开 schema 5 数据库时，自动先在插件数据目录下创建一致性备份：
  `upgrade_backups/v0.3.5-<timestamp>/fiyu-before-v0.3.6.sqlite3`（备份失败立即中止升级）。
- **表结构扩展**：对 `identity_profiles` 执行非破坏性 `ALTER TABLE ADD COLUMN`（`card_json`、`first_impression`、`history_json`、`pending_json`、`processed_sources`、`last_auto_at`、`last_attempt_at`、`versions_json`），并升至 `PRAGMA user_version = 6`。
- **数据兼容**：v0.3.5 既有 `summary`、`source_ids`、`revision`、所有记忆、身份关联、群名、用量账本和审核记录原样保留。
- **回退方案**：正常停止 AstrBot 实例，先备份当前数据，再恢复 v0.3.5 代码与升级前备份快照（不可将旧库与新版 WAL/SHM 混用）。

---

## 4. 关键架构与调用链路速查（供后续维护交接）

1. **图片跨消息关联与主动查图（VIS-01 + TOOL-01）**
   - 接收图片时由 `RecentImage` 生成稳定 `asset_id = f"img-{seq}-{ordinal+1}"`，记录 `MEDIA image_received`。
   - 回复前 `_describe_vision` 先处理本批直发图片（`association="direct"`），再以 `allow_model=False` 零成本复用同一发言者近期缓存描述（`association="cached_recent"`），避免遮挡当前消息图片。
   - 会话近期可用图片/音视频由 `attachments.session_assets()` 构造有界索引写入 `request_data["recent_assets"]`；存在近期图片时 `routing.plan_tools()` 自动加载 `vision_read` 工具组（`inspect_image`），由 `Engine._inspect_images()` 在本会话、时效、屏蔽与预算边界内按需读图或复用缓存。
2. **手机逐张多图与参考图顺序（MED-01 + MED-02）**
   - `plan_media` 支持 `expected_count`（1～4）；当 `waiting_for="reference"` 且 `expected_count > 1` 时，后续同发送者的每次图片到达追加进 `WaitingTask.collected_ids`（忽略其他成员图片），未收齐时回复“收到第 N 张参考图啦，还差 M 张，继续发或者说「发完了」我就开始画”，收齐或收到「发完了」后按 `collected_ids` 精确顺序提交 Wan。
   - 单张/常规改图仍默认仅取最近一条图片消息的附件，防止误混更早旧图。
3. **普通音视频观察转主聊天（AV-01）**
   - `_prepare_turn_media` 在非显式报告请求下为自动 Omni 任务设置 `detail="observe"`，队列跳过机械 `started` 应答；完成后回调 `_reply_from_observation()`，将观察结果作为 `media_observations` 注入主聊天模型生成自然口语回复。
4. **CosyVoice 本地标准化（TTS-01）**
   - `DashScopeMedia.synthesize` 在下载或 SSE 拼装完成后调用 `normalize_tts_audio()`：先诊断真实容器与 WAV 块结构，若是流式头或含合法附加块则纯内存修复；若实际返回 MP3/OGG/非标准 WAV 且本地具备 FFprobe/FFmpeg，则在受限临时目录单次转码为 24kHz 16-bit PCM WAV。`ConversationMedia.speak` 在原生路径外层包裹 `use_converters(self.dependencies.directory())`，确保手动/托管目录同样生效。
5. **人物认知卡（PERSON-01）**
   - `CognitionService` 在 `_learn_loop` 与总览手动任务 `profile_organize` 中按候选人运行；`is_due()` 校验首次阈值、实质变更增量、最短间隔、失败退避与证据指纹去重。`store.profile_for_reply()` 实时校验所有引用记忆是否仍有效、未修订且在当前会话可见，任一引用失效立即停用注入。

---

## 5. 暂缓项与实机验收边界

- **暂缓事项**：永久角色参考图库、三视图管理、数字 QQ 号推断、无审核跨平台自动认人。
- **实机待验**：自动化回归已覆盖全部 12 项核心逻辑及本机真实 FFmpeg/FFprobe 音视频转码与标准化，但真实 QQ/微信适配器投递、实际 CosyVoice 线上返回与账单核对、真实 Wan 多图出图、真实网络下载安装 FFmpeg 及多浏览器宽度体验仍须在测试实例按 [TESTING.md](../legacy/TESTING.md) 逐项验收。
