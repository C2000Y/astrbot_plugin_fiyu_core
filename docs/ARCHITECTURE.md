# Fiyu Core 运行架构

本页描述 [metadata.yaml](../metadata.yaml) 对应实现。排查一次回复时先找到轮次和实际命中的分支，再跟进相应模块。配置默认值以 [SCHEMA](../core/config.py) 为准，运行时还要看会话覆盖和当前授权。

## 1. 宿主和生命周期

```mermaid
flowchart TD
    A["AstrBot 消息事件"] --> B["FiyuCore.receive"]
    B --> C["Engine.on_event"]
    C --> D["AstrHost 读取适配器字段"]
    D --> E["会话授权、入库和队列"]
    E --> S["session_state.py · 各 scope 的 SessionState"]
    S --> F["Engine 合批、寻址与读空气调度"]
    F --> AA["reply_policy.py · 限频、候选和关注窗口"]
    AA --> AB["decision.py · 信号、流量与判断结果类型"]
    F -->|校验模型输出| AB
    F --> G["回复与工具调度"]
    G --> H["公开查询、知识库与 Dota"]
    G --> I["记忆与认知"]
    G --> J["媒体任务与表情包"]
    G --> K["ModelGateway 预算与调用"]
    K --> L["AstrHost 对接 Provider"]
    G --> M["分段提交给适配器"]
    I --> N["Store 与主库"]
    E --> N
    O["Dashboard"] --> P["main.py 注册的视图接口"]
    P --> Q["配置、运维与记录查询"]
    Q --> N
    Q --> R["ConfigStore 与独立账本"]
    P -->|账户测试| T["BalanceService"]
    T -->|状态与提醒时间| N
    T -->|账户读取与通知| U["AstrHost"]
    V["Engine.start / stop"] -->|恢复余额| T
    V -->|创建与取消任务| W["维护、学习、外部检查和表情收录"]
    W --> X["MaintenanceService 的三个循环"]
    W --> Y["StickerService.loop"]
    X -->|维护| N
    X -->|学习与整理| I
    X -->|到期后调度| Z["Engine.start_action"]
    Z -->|余额检查| T
```

[FiyuCore.initialize](../main.py) 在初始化锁内取宿主分配的数据目录，用后台线程构造 [Engine](../core/engine.py)，启动服务后注册管理路由。重复初始化会检查运行状态。适配器差异集中于 [AstrHost](../host.py)。Dota 服务按需获取。并发初始化的防重入口在 FiyuCore.initialize。Engine.start 先启动媒体服务，置 running，再恢复余额，依次派发 maintenance、learning、external 和 sticker_collection。Engine.spawn 绑定插件时钟、登记任务并观察结束异常。Engine.stop 先清除运行标志，取消并等待所有受管任务，再清空任务集、会话和会话媒体缓存。动作去重、取消状态和历史记录仍由 Engine.start_action 维护。

### 后台周期与所有权

[MaintenanceService](../core/maintenance.py) 接收运行状态判断和每个循环所需的服务或回调。循环对本轮普通异常记日志，取消向外传播。下表为每轮处理后的休眠，实际间隔还包括执行耗时。

| 入口 | 休眠 | 顺序与约束 |
|---|---|---|
| maintenance_loop | 30 秒 | 首轮即检查，成功后 900 秒到期，异常后约 60 秒再试。与手动维护共用同一把锁，忙时立即返回。按 Store、历史素材、表情库、日志、会话的顺序清理，配置出错时表情库接收 None |
| learning_loop | 12 秒 | 仅 active。先尝试记忆学习，表达学习独立受 learning.enabled 控制。表达与向量分别超过 90 秒再调，自动认知整理还要求 profile_auto_enabled 且超过 180 秒 |
| external_loop | 45 秒 | 仅 active。依次检查自主研究、Dota 同步、知识、公开样本、余额和 Web 额度。保留研究开关与前台空闲条件，Dota 延迟获取，Web 刷新前再次检查空闲并经 Engine.spawn 派发 |

会话表和私聊频率表由 Engine 持有。维护锁内最后同步调用 Engine._recycle_sessions，淘汰过期附件和音视频，保留有排队消息、未完成 worker 或媒体任务的会话。其余会话空闲超过 3600 秒与主动密度窗口的较大值才移除。私聊频率表只保留最近一次记录距今不足 60 秒的队列。表情收录由 StickerService.loop 单独运行。

### 修改入口

以下文件均在 [core](../core/) 下，按问题选读。涉及后台任务时同时检查停机、取消和运行中撤权。

| 问题 | 首查 | 联动检查 |
|---|---|---|
| 消息没有到达、命令被接管 | 仓库根目录 host.py、main.py，engine.py 的 on_event | access.py、mentions.py、groups.py |
| 合批队列、轮次事件、会话状态 | [session_state.py](../core/session_state.py) 的 Pending、TurnControl、SessionState | engine.py 的 _accept_message、_worker、_interrupt、_recycle_sessions |
| 周期任务、清理和停机 | [maintenance.py](../core/maintenance.py) 的三个循环和 maintain | engine.py 的 start、spawn、start_action、stop，stickers.py 的 loop |
| 沉默、候选、普通间隔、关注与冷却 | [reply_policy.py](../core/reply_policy.py) 的 batch_filter、reply_limit、select_candidate、update_attention | decision.py、personality.py，engine.py 的 _handle_batch、_decide |
| 重复接话、打断和提交 | engine.py 的 _worker、_interrupt、_send、_record_media_submission | reply_policy.py 的 record_submission、interaction.py |
| 工具可见但未执行 | routing.py、reply.py、tools.py | tool_contracts.py、capabilities.py、当前会话权限 |
| 搜索、评论、费用 | web_query.py、web.py | web_config.py、web_content.py、diagnostics.py |
| 装备、胜率、比赛样本 | dota_query.py、dota.py、dota_public.py、dota_matches.py | dota_items.py、dota_details.py、dota_knowledge.py、opendota_quota.py |
| 档案、身份和记忆 | store.py、identity.py、chat_history.py | memory.py、embedding.py、cognition.py、persona_merge.py、habits.py |
| 图片与音视频 | attachments.py、vision.py、media_ingress.py、media_input.py | media_actions.py、media_jobs.py、media_policy.py、conversation_media.py、media.py、dashscope_media.py |
| 表情、研究、转达 | stickers.py、research.py、relay.py | research_sources.py、access.py、store.py |
| 余额检查、提醒和管理页测试 | [balance_service.py](../core/balance_service.py)、billing.py | main.py 的 api_billing_test、host.py、maintenance.py |
| 预算与诊断 | telemetry.py、budget.py | clock.py、usage_view.py、diagnostics.py |
| 配置回显与覆盖 | config.py、session_config.py、presets.py | main.py 视图接口、[app.js](../views/dashboard/app.js) |

## 2. 一条消息如何成为回复

```mermaid
flowchart TD
    A["运行中且模式非 off"] --> B["规范化事件、校验平台与会话"]
    B --> C{"命令或宿主关闭 AI？"}
    C -->|是| D["让行"]
    C -->|否| E["active 接管，过滤自身和屏蔽消息"]
    E --> F["识别私聊、真实 @、引用、点名与第三方"]
    F --> G["入库去重、登记附件和检查打断"]
    G --> H["Pending 进入 SessionState 队列，按会话短时合批并读取上下文"]
    H --> I{"拒绝或专用转达分支？"}
    I -->|是| J["按权限和限频单独处理"]
    I -->|否| K{"batch_filter 初检通过？"}
    K -->|否| P["本批不发送"]
    K -->|是| K1["Engine 视觉观察"]
    K1 --> L{"select_candidate 命中直接请求或补充重排？"}
    L -->|是| M["选择请求目标"]
    L -->|否| N{"关注、点名或普通抽样通过？"}
    N -->|否| P
    N -->|是| O["过滤可见目标，Engine 读空气并校验结果"]
    O -->|选中| M
    O -->|沉默或失败| P
    M --> Q{"active 且 batch_filter 按目标复检通过？"}
    Q -->|否| P
    Q -->|是| R{"专用媒体或固定回复？"}
    R -->|是| S["澄清、调度媒体或直接回应"]
    R -->|否| T["规则与可选辅助查询，主模型及工具"]
    T --> U["逐段检查打断并提交"]
    U -->|普通文本每段确认且非等待提示| GAP["更新本会话 last_ordinary_reply"]
    U -->|发送结束且有非等待提示提交| X["update_attention → 续聊计数落库 → record_submission"]
    U -->|完整且选中表情| V["复核并提交表情"]
    U -->|停止或补充| W["取消未发段，补充最多重排一次"]
```

- **入站。** receive 由宿主事件过滤器调用。on_event 先检查运行状态，随后调用 AstrHost.info。会话未纳管直接返回。active 在命令让行和 AI 开关判断后调用 consume，随后仍可能因自身消息、屏蔽、空内容或重复记录退出。observe 保留原链路，可产生判断开销，在回复前退出。
- **授权。** [access.py](../core/access.py) 区分 session_managed、allowed 与 trusted_features。群按允许列表中的群标识或 UMO 匹配，也可显式允许全部群。私聊要开启 private_enabled，并满足 private_open 或白名单。开放私聊访客不能由此获得可信功能。微信只允许私聊。身份绑定也不会扩大平台准入。
- **寻址。** 私聊和对机器人的直接请求优先。点名由 decision.name_mode 等设置决定是否强制指向；第三方 @ 不能仅靠出现机器人名字变为直接请求。未确认的引用需要匹配历史。reply_policy.solicited 还检查补充深度、读空气给出的意图与称呼位置。
- **合批。** 每个 scope 有独立的 SessionState。Pending 保存单条消息与其视觉和追踪信息，TurnControl 记录进行中的轮次和打断事件。类型由 session_state.py 定义，仍可从 core.engine 导入。_worker 依据最后到达时间、首条等待上限和 max_batch_messages 取队列，按数据库 seq 排序。关注期采用较长的合并等待且总等待上限为 6 秒。批尾确定追踪轮次，真正回答的消息可以更早。专用拒绝与转达在通用决策之前处理。
- **初检与复检。** Engine._handle_batch 在观察前调用 [batch_filter](../core/reply_policy.py)，批内有可能的直接请求或智能点名时先按直接请求检查。active 模式选中目标后用该消息的真实指向和意图复检。两次均先做限频，再对普通消息检查批尾时效。视觉观察和读空气可能耗时，普通抽样在选候选和判断视觉返回后还会检查过期。
- **决策优先级。** select_candidate 从直接请求与补充中选最后一条非戳一戳消息，全是戳一戳则选最后一条。其余情况先看智能点名能否通过读空气开关，再按全群关注、智能点名、普通抽样的顺序决定入口。仅普通抽样消耗一次随机数，先考虑精力与兴趣，再按开关使用 DecisionTraffic 计算实际概率。窗口和时效用时间戳，动态流量和私聊请求限频用单调时钟。
- **模型边界。** 策略返回 DecisionPlan，直接选中或本地过滤时无需读空气。其余情况由 Engine._decide 构造可见历史，按 visible_targets 限定本轮编号。单靠点名进入时排除指向第三方的消息。Engine 负责视觉、模型、用量和异常处理，[decision.py](../core/decision.py) 校验输出，resolve_judgment 只对选中消息绑定意图和 query_signal。第三方消息的 requested 降为 joining。
- **限频与关注。** 私聊请求队列满 60 秒即淘汰，回复历史超过 60 秒才淘汰。每分钟总上限也约束直接请求。普通接话检查关注期结束冷却、滑动窗口主动密度和普通间隔。普通间隔只读取 SessionState.last_ordinary_reply，初始为 None，随会话回收，不入库。与最近自然接话相差恰好 unsolicited_gap_seconds 时放行。即使主动密度队列提前淘汰记录，间隔仍然有效。关注期内的普通续聊计数不会不断延长同一窗口。文本提交后 update_attention 先更新窗口或计数，如需写入续聊事件，Engine 等待写入后才调用 record_submission。媒体提交只走后者。
- **提交与独立计时。** [Engine._send](../core/engine.py) 在适配器确认每段普通文本后立即记录该段时间，先于写入历史。后段被拒、超时或打断时保留最后成功段的时间。整轮未提交、等待提示、@、明确点名和直接请求的语音、配图均不写此字段。媒体分析报告和观察后的接话沿用实际目标的 ordinary 属性。是否直接应答以复检结果为准，单纯提到名字仍可能是普通接话。原有 last_reply 继续记录非等待提示的文本与媒体提交，供去重等逻辑使用。replies 和 unsolicited 仍按整轮记账，分段不增加密度次数。
- **发送。** _respond 可提前处理取消、收集参考图、显式媒体动作和澄清。主回复可能返回 DeferredAction。普通文本经过滤、表情选择提取后分段提交；只记录实际被接受的部分。_interrupt 仅接受同一轮发起人的后续有效指令，补充沿用原查询状态。已提交段无法通过取消未发段收回。适配器接受与用户实际收到是两项证据。

## 3. 查询、工具与模型

```mermaid
flowchart TD
    A["授权工具清单与 ToolPlan"] --> B{"本轮允许公开预取？"}
    B -->|否| C["主回复及已授权工具"]
    B -->|是| D["链接、站点、query_signal 和 Dota 偏好"]
    D --> E{"规则形成计划？"}
    E -->|是| F["按档位执行读页或搜索"]
    E -->|否| G{"允许且需要查询辅助？"}
    G -->|否| C
    G -->|是| H["辅助模型规划，校验关键词"]
    H -->|无需查询| C
    H -->|有效计划| F
    F --> I{"本轮或会话缓存覆盖所需字段？"}
    I -->|是| J["裁剪公开证据和来源"]
    I -->|否| K["按路由、配额和期限发出请求"]
    K --> L["通用、Reddit 或 B 站入口按序回退"]
    K --> M["首个实际请求启动一次等待提示计时"]
    L --> N["解析与缺项检查，必要时跟读或辅助复核"]
    N --> J
    J --> C
    C --> O["本地资料、知识库或 Dota 专用工具"]
    C --> P["至多一次主模型网页补查，共用原预算"]
    C --> Q["形成回复或返回媒体动作"]
```

1. **规则与权限。** [Engine._model_reply](../core/engine.py) 先构造工具规格和 [ToolPlan](../core/routing.py)。公开网页能力可用且不属于排除的媒体、显式动作或表情轮时才调用 [QueryService.prepare](../core/web_query.py)。规则先识别分享对象、站点和字段。none、possible、required 是判断信号，不能授权工具。prefer_dota 抑制通用辅助规划。Dota 通过自己的工具读取资料、比赛和统计，OpenDota 有独立额度。
2. **辅助规划与复核。** 规则没有计划时，安全检查、意图、models.web_query_provider 与 web.query_helper_calls 共同决定能否调用辅助模型。返回关键词仍需校验。要求评论等字段时可预留读页请求，先搜再跟读；部分搜索结果可触发辅助复核。没有可用计划则回到主回复流程。
3. **主回复。** 证据按档位裁剪后进入 public_evidence。[ReplyService.run](../core/reply.py) 结合上下文、原生工具协议和当前授权执行多轮调用。[ToolRouter](../core/tools.py) 负责实际分发，工具发现可扩展已授权的集合。主模型网页补查至多一次，仍共享请求数与截止时间。调用失败、覆盖不足、原文缺失都不能视作验证成功。

### 默认路由与代价

[web_config.py](../core/web_config.py) 定义合法供应商集合及顺序，[web.py](../core/web.py) 执行鉴权、缓存、限流和降级，[web_content.py](../core/web_content.py) 提取页面字段。配置可改变以下默认顺序。只有满足能力与当前额度的入口才会实际调用。

| 入口 | 默认尝试顺序 |
|---|---|
| 通用搜索 | TinyFish → Tavily → Exa → Firecrawl → 百度 |
| Reddit 搜索 | TinyFish → Tavily → Firecrawl → Exa → 百度 |
| 通用与 Reddit 读页 | TinyFish → Firecrawl → Tavily → Exa |
| B 站基础 | B 站基础 API → TinyFish → Firecrawl → Exa |
| B 站深读、Opus | Firecrawl → TinyFish → Exa |

快速、标准、深度分别限制搜索、读取、总请求、秒数和证据 Token，另受全局限制。缓存复用需要相应字段覆盖，短链跳转与实际回退也占用请求。符合条件的等待提示从首个实际请求计时，web.ack_seconds 默认 5 秒，发送前复核授权。缓存直接满足时不会启动该计时。B 站视频页可提供元数据、简介与可见评论，网页图片可按配置另做观察。不能据此声称已读取口播或完整视频。

## 4. 身份、记忆与多模态

```mermaid
flowchart TD
    A["授权事件"] --> B["会话与人物引用"]
    B --> C["平台、适配器实例、发送者映射统一身份"]
    B --> D["messages 原文默认保留 7 天"]
    D --> E["按交流事件提取并校验记忆"]
    E --> F["事实、相关人物、修订和向量"]
    C --> G["按身份及人格选择认知来源"]
    F --> G
    G --> H["增量整理、审核草稿或应用"]
    H --> I{"引用版本和可见范围仍有效？"}
    I -->|否| J["本轮不注入认知卡"]
    I -->|是| K["回复上下文"]
    F --> L["可见范围内主动召回或被动注入"]
    L --> K
    A --> M["登记图片与附件编号"]
    M --> N["后台归档与容量清理"]
    M --> O["本轮或近期素材关联"]
    N --> P["授权历史回查"]
    O --> Q["视觉观察、缓存或 inspect_image 复查"]
    P --> Q
    Q --> K
```

**身份。** [identity.py](../core/identity.py) 保留 scope 与人物 ref 作为证据键。统一身份以平台、实例和 UID 区分，同名用户不会自动合并。关系按人格保存。跨账号绑定、共享私聊和当前会话权限独立核对。转达由 relay.py 单独处理，不借助记忆绕过会话授权。

**档案与提取。** persona.raw_retention_days 默认 7 天，和日志、长期记忆保留期独立。persona.history_enabled 控制档案与回查，history_cache_mb 默认 512。容量不足可先淘汰旧图。后台 [MemoryService](../core/memory.py) 按可用交流证据整理事实，写入前重新确认模式、开关及权限。表达学习使用独立设置和证据。主动召回会标记实际送出的有效记忆，被动注入不计主动召回。向量索引不能扩大原文可见范围。

**认知卡。** [CognitionService](../core/cognition.py) 根据来源 ID 和修订号计算增量。检查首次门槛、后续增量、时间间隔和应用模式。草稿可审核、拒绝，已有版本可回退。[Store.profile_for_reply](../core/store.py) 逐条检查来源存在、版本、状态、有效期、屏蔽与习惯授权。一条失效就不注入整卡。跨会话例外要求已共享的授权私聊及可用的 profile 或 core 事实，群内事实不能借统一身份跨群传播。

**媒体。** 图片入站后用 asset_ids 追踪关联、下载、归档和复查。前台取图与后台持久化有各自的结果，归档成功无法证明本轮已看图。近期素材按会话和请求对象筛选，inspect_image 按编号及关注点复查。历史回查还受文件存在与原会话权限约束。音视频入口在显式请求、普通观察和转写之间选择。生成或编辑可以经历多轮素材收集，最终动作由 MediaJobs 调度，取消、过期及撤权均须检查。

## 5. 存储、配置与管理页

[Store](../core/store.py) 打开 fiyu.sqlite3，使用 WAL 和 PRAGMA user_version。Schema 7 的建表入口为 store.DDL 与 identity.DDL。版本 0 初始化，1～6 在变更前生成一致性备份并做 quick_check，已有 config.json 随之复制，未知版本拒绝。不要用自动快照代替完整备份。

| 数据域 | 主库表 |
|---|---|
| 会话与原始证据 | sessions、observed_group_names、people、person_aliases、messages、chat_assets |
| 身份与认知 | person_identities、identity_memberships、identity_relationships、identity_bindings、identity_profiles |
| 记忆与表达 | memories、memory_people、memory_versions、vectors、styles、style_batch_evidence、style_evidence_messages、style_verified_v2、style_versions |
| 用量与维护 | daily_events、usage、private_usage、image_cache、kv |
| 关系、研究与转达 | relationship_days、habit_observations、research_runs、research_notes、relay_jobs |

ConfigStore 管 config.json、ui-preferences.json 和 timezone-state.json。session_config.py 限定可覆盖项，presets.py 保存可复用设置。Web 请求另有 web_usage.sqlite3 账本。配置、历史附件、数据库与日志的生命周期不同，停机备份应覆盖整个数据目录。

[页面入口](../views/dashboard/index.html) 加载 [样式](../views/dashboard/style.css) 与 app.js。页面通过 AstrBotPluginView 或 AstrBotPluginPage 的 apiGet / apiPost 调用 main.py 注册的路由。检查供应商保存时区分单项提交和整页草稿，连接测试和实际剩余额度分别显示。预览由 [构建脚本](../tests/build_webui_preview.py) 注入合成数据与模拟桥接，不连接线上服务。

## 6. 预算与诊断

[ModelGateway](../core/telemetry.py) 在锁内汇总当日已用与并发预留，并估算新请求。按以下顺序定位拒绝，不能仅凭客户端兜底句推断原因。

1. 有私聊计费账号且 access.private_open 或 access.private_limits_enabled 开启时，校验私聊总量与统一账号的个人上限，个人覆盖优先。
2. [budget_pool](../core/budget.py) 将 reply 及旧 reply_casual、reply_deep 归入 budget.chat_daily_tokens，其余用途归入 budget.aux_daily_tokens。池上限 0 表示不限，负值表示停用。非优先的后台辅助任务还受 soft_ratio 约束。跳过私聊专属限制仍要检查共享池。
3. 再检查模块次数及相应的独立限制。供应商余额、Web 手动请求次数与模型 Token 是不同口径。统计日按插件时钟计算。

**余额账户。** [BalanceService](../core/balance_service.py) 持有唯一的余额锁，按 [billing.py](../core/billing.py) 校验账户和匹配指纹，实际读取由 AstrHost 适配。管理页 billing/test 只试读草稿，不改累计状态、检查时间或提醒。手动 balance_check 强制检查启用账户，后台按各账户 attempted_ts 和间隔判断。检查期间再次请求立即返回忙。请求结束后重核启用状态与指纹，再写 billing_status_v1，兼容 legacy-deepseek 的 balance_status。失败保留上次成功值。正常时清除提醒时间，低余额只在 active、目标已授权且冷却结束时尝试通知，提交成功才记录时间。Web 额度刷新及模型 Token 预算走各自入口。

[diagnostics.py](../core/diagnostics.py) 提供轮次上下文和公开内容过滤。DailyLog 按日记录，维护循环按 logs.retention_days 清理。排查时先用 turn_id 定位批次，再按 message_seq、call_id、parent_call_id 和 asset_ids 对齐。具体事件与验收方法见[测试手册](TESTING.md)。
