# Fiyu Core 运行架构

本页描述 [metadata.yaml](../metadata.yaml) 对应实现。排查一次回复时先找到轮次和实际命中的分支，再跟进相应模块。配置默认值以 [SCHEMA](../core/config.py) 为准，运行时还要看会话覆盖和当前授权。

## v0.3.15 S1 边界

- 宿主只通过 main.py 和 host.py 进入。Engine 持有服务、会话与受管任务。接入、合批、轮次、决策、模型请求、发送和媒体调度沿下图分工。旧的 Pending、SessionState、TurnControl 仍可从 engine 导入。聊天约束常量由 reply_prompt 提供，记忆意图正则由 ingress 提供。
- Store 统一暴露异步 call 和同步方法。Store 的三个存储 Mixin 使用同一实例的连接管理，Schema 初始化复用传入连接。DotaService 复用同一套同步状态和配额，解析与统计不反向持有服务。详见第 3、5 节。
- turn_control 只在 TYPE_CHECKING 下引用会话和 Web 类型。clock 的配置读写在方法内延迟导入 util，避免模块加载时相互初始化。OpenDota 同 URL 的请求由配额组件持有，可在单个调用方取消后继续，不能据 Engine.tasks 为空推断远端已停止。

### 管理与媒体信任边界

```mermaid
flowchart TD
    A["AstrBot 登录及插件请求"] --> B{"Fiyu 实例管理员复核"}
    B -->|拒绝| C["结束请求"]
    B -->|允许| D["管理操作"]
    D --> E["脱敏配置与诊断"]
    D --> F["本地独立凭据写入"]
    F --> N["受限匹配索引"]
    N --> E
    D --> O["普通分享草稿"] --> E
    G["适配器本地文件或已落地图片"] --> H["限定目录与打开句柄"]
    H --> I["有界私有副本"]
    I --> J["图片解码或音视频探测"]
    D --> R["登记安装任务"]
    R -->|首次执行前取消| S["仅释放当前任务的安装状态"]
    R -->|下载和归档校验通过| P
    P["隔离解压与摘要复核"] --> Q["取消则等工作线程退出后清理"]
    P -->|全部通过| K
    K["受信安装包或管理员固定值"] --> L["验证实际工具"]
    L --> J
    J --> M["复核业务授权与用量后调用"]
```

- [main.py](../main.py) 仅使用 [AstrBot 插件 Web API](https://docs.astrbot.app/dev/star/guides/plugin-views/web-api.html) 上下文中的请求身份与宿主默认配置进行实例级复核。管理接口与普通消息权限分离，不自行签发或保存登录凭证。
- [host.py](../host.py) 区分 AstrBot 临时目录、OneBot 额外目录与插件历史目录。[local_media.py](../core/local_media.py) 在工作线程限定普通文件、链接、实际句柄和长度。图片解码验证后，私有副本跟随路径对象生命周期。音视频在准备目录内单独复制，沿用 [media_input.py](../core/media_input.py) 的格式、轨道与时长检查。回查、表情和参考图沿用业务授权。抽象测试 Host 提供已物化输入，真实宿主走适配器边界。
- [credential_protection.py](../core/credential_protection.py) 提供脱敏、原位保留与写入前权限控制。ConfigStore 保留内部快照及修订校验，管理回包使用投影。WebCredentials 仍独立持锁，宿主、环境与本地文件的选择顺序见 [README](../README.md#v0315-s1-升级前检查)。完整备份仍需由运维保护，未改变 Schema 或引入插件自管加密密钥。
- 配置快照与占位符投影分离。保存和校验仅在相同位置、当前投影一致时回填，结构变化或编辑过的占位符拒绝写入。普通 JSON 复制和导出经管理员鉴权的 `config/share` 投影，再由前端检查常见格式。字段名带敏感内容时拒绝分享。原始配置、备份和日志文件不做破坏性回写。
- 独立凭据与环境变量在初始化、来源读取或更新时登记。`credential_history.json` 仅含本机随机匹配材料、长度和标准库 BLAKE2b 指纹，按独立密钥同级保护。原值退出当前集合后按已登记长度在可打印 ASCII 内比对，短于 6 字符只保证整个值相等时匹配。索引不加密配置，读到索引者仍可能离线猜测弱值。损坏时阻止相关配置输出、独立密钥改写和带内容日志写入。旧快照自带的索引只能覆盖其登记范围，丢失索引无法从新密钥推回旧值。宿主管理的其他密钥、从未观察到的旧值、分割或变形的自由文本不在保证范围。
- 日志写入前先做凭据投影，再清洗及限长。公开诊断同样先保护内容，历史搜索在投影上匹配。Cookie 按整行处理，可能同时隐去同行说明。历史记录中已截断的孤立片段无法可靠识别。
- [dependencies.py](../core/dependencies.py) 把校验后的归档成员摘要缓存在进程内，每次启动程序前重核实际文件。手动与系统来源先核实独立摘要再查版本。管理页探测与异步媒体准备卸载到线程。安装由 Engine.spawn 创建并由 Engine.stop 取消和等待。DependencyManager 持有本次任务引用，完成回调按任务身份释放引用，仅对仍为 downloading 的已取消任务补写取消状态。若新申请先于旧回调到达，先结清已完成的任务，旧回调不能改变后继状态。拒绝调度或调度抛错时释放未接管的协程。进入 install 后由协程负责终态、取消传播与暂存目录清理。
- 安装先在暂存目录核验归档、解压和两个程序。与媒体输入共用 bounded_io，收到取消后等待当前有界线程关闭文件，再传播取消和清理。最后一次取消检查通过后，不再让出事件循环，依次保留完整归档、重命名程序目录。发布失败仅撤回本次新建且仍指向原文件的归档链接。使用受限目录仍是前提，插件不能隔离具有相同系统权限的并发写入者。

## 1. 宿主和生命周期

```mermaid
flowchart TD
    A["AstrBot 消息事件"] --> B["FiyuCore.receive"]
    B --> C["Engine.on_event"]
    C --> D["AstrHost 读取适配器字段"]
    D --> E["Engine 校验会话和私聊限频"]
    E --> REG["track_ingress · 按模式与打断开关登记"]
    REG --> IN["MessageIngress · 寻址、接收事务与附件"]
    IN -->|排除旧补充与已归属旧轮的停止| ENQ["Engine._enqueue · 媒体取消与 turn_control.interrupt"]
    ENQ --> QUEUE["batching.enqueue · 容量与入队时间"]
    QUEUE -->|成功后 Engine 复用或创建 worker| S["session_state.py · 各 scope 的 SessionState"]
    S --> WORK["Engine._worker 调用 batching.collect_batch"]
    WORK --> F["Engine 校验批尾身份与调度读空气"]
    F --> AA["reply_policy.py · 限频、候选和关注窗口"]
    AA --> AB["decision.py · 信号、流量与判断结果类型"]
    F -->|校验模型输出| AB
    F -->|目标复检通过| TURN["turn_control.active_turn · 绑定目标，复查待处理消息"]
    TURN -->|未打断| G["回复与工具调度"]
    G --> H["公开查询、知识库与 Dota"]
    G --> I["记忆与认知"]
    G --> J["MediaScheduler · 等待输入与动作准入"]
    J --> JOB["MediaJobs · 绑定输入与执行"]
    JOB -->|观察结果| OBS["Engine._reply_from_observation"]
    OBS --> M
    JOB -->|状态或报告| M
    JOB -->|图片或语音已提交| LEDGER
    G --> AC["reply_context.py · 话题、参与者与历史"]
    G --> AD["reply_prompt.py · 系统与条件提示"]
    G --> AE["ReplyService · 多轮工具和回退"]
    AE --> K["ModelGateway 预算与调用"]
    K --> L["AstrHost 对接 Provider"]
    G --> M["ReplySender · 分段与表情提交"]
    M --> LEDGER["SubmissionLedger · 历史、统计与互动"]
    LEDGER --> AA
    LEDGER --> N
    I --> N["Store · 统一访问入口"]
    N --> DB["Store.connection · RLock 与主库"]
    IN -->|同一事务去重、入库、记 received| N
    O["Dashboard"] --> P["main.py 注册的视图接口"]
    P --> Q["配置、运维与记录查询"]
    Q --> N
    Q --> R["ConfigStore 与独立账本"]
    P -->|账户测试| T["BalanceService"]
    T -->|状态与提醒时间| N
    T -->|账户读取与通知| U["AstrHost"]
    V["Engine.start / stop"] -->|恢复余额| T
    V -->|创建与取消任务| W["维护、学习、外部检查和表情收录"]
    V -->|停机时收回共享请求| OD["已创建的 OpenDotaQuota.shutdown"]
    W --> X["MaintenanceService 的三个循环"]
    W --> Y["StickerService.loop"]
    X -->|维护| N
    X -->|学习与整理| I
    X -->|到期后调度| Z["Engine.start_action"]
    Z -->|余额检查| T
```

[FiyuCore.initialize](../main.py) 在初始化锁内取宿主分配的数据目录，用后台线程构造 [Engine](../core/engine.py)，启动服务后注册管理路由。重复初始化会检查运行状态。适配器差异集中于 [AstrHost](../host.py)。Dota 服务按需获取。并发初始化的防重入口在 FiyuCore.initialize。Engine.start 先启动媒体服务，置 running，再恢复余额，依次派发 maintenance、learning、external 和 sticker_collection。Engine.spawn 绑定插件时钟、登记任务并观察结束异常。Engine.stop 先清除运行标志，取消并等待所有受管任务，再取消并等待已创建的 OpenDota 共享请求，最后清空任务集、会话和会话媒体缓存。动作去重、取消状态和历史记录仍由 Engine.start_action 维护。

### 后台周期与所有权

[MaintenanceService](../core/maintenance.py) 接收运行状态判断和每个循环所需的服务或回调。循环对本轮普通异常记日志，取消向外传播。下表为每轮处理后的休眠，实际间隔还包括执行耗时。

| 入口 | 休眠 | 顺序与约束 |
|---|---|---|
| maintenance_loop | 30 秒 | 首轮即检查，成功后 900 秒到期，异常后约 60 秒再试。与手动维护共用同一把锁，忙时立即返回。按 Store、历史素材、表情库、日志、会话的顺序清理，配置出错时表情库接收 None |
| learning_loop | 12 秒 | 仅 active。先尝试记忆学习，表达学习独立受 learning.enabled 控制。表达与向量分别超过 90 秒再调，自动认知整理还要求 profile_auto_enabled 且超过 180 秒 |
| external_loop | 45 秒 | 仅 active。依次检查自主研究、Dota 同步、知识、公开样本、余额和 Web 额度。保留研究开关与前台空闲条件，Dota 延迟获取，Web 刷新前再次检查空闲并经 Engine.spawn 派发 |

会话表和私聊频率表由 Engine 持有。维护锁内最后同步调用 Engine._recycle_sessions，淘汰过期附件和音视频，保留有在途接入登记、排队消息、未完成 worker 或媒体任务的会话。其余会话空闲超过 3600 秒与主动密度窗口的较大值才移除。私聊频率表只保留最近一次记录距今不足 60 秒的队列。表情收录由 StickerService.loop 单独运行。

### 修改入口

以下文件均在 [core](../core/) 下，按问题选读。涉及后台任务时同时检查停机、取消和运行中撤权。

| 问题 | 首查 | 联动检查 |
|---|---|---|
| 消息没有到达、命令被接管 | 仓库根目录 host.py、main.py，engine.py 的 on_event | access.py、mentions.py、groups.py |
| 入库、引用、接收计数与附件 | [ingress.py](../core/ingress.py) 的 MessageIngress.ingest、prepare | store.py 的 ingest、store_usage.py 的 _count_event，chat_history.py 的 index_for_chat，engine.py 的 _archive_image |
| 队列容量、溢出与合批 | [batching.py](../core/batching.py) 的 enqueue、collect_batch | engine.py 的 _enqueue、_worker、_run_batch |
| 会话状态与任务所有权 | [session_state.py](../core/session_state.py) 的 Pending、SessionState | engine.py 的 spawn、_worker、_recycle_sessions、stop |
| 停止、补充、在途取消 | [turn_control.py](../core/turn_control.py) 的 track_ingress、instruction_for、_claim_stops、TurnControl、active_turn、interrupt、cancel_and_join | engine.py 的 _enqueue、_handle_batch，reply.py、web.py、conversation_media.py |
| 周期任务、清理和停机 | [maintenance.py](../core/maintenance.py) 的三个循环和 maintain | engine.py 的 start、spawn、start_action、stop，stickers.py 的 loop |
| 沉默、候选、普通间隔、关注与冷却 | [reply_policy.py](../core/reply_policy.py) 的 batch_filter、reply_limit、select_candidate、update_attention | decision.py、personality.py，engine.py 的 _handle_batch、_decide |
| 文本与表情提交、重复回复、计时 | [delivery.py](../core/delivery.py) 的 ReplySender.send、with_sticker | stickers.py 的 submit、turn_control.py 的 interrupted |
| 部分提交、历史与计数 | [SubmissionLedger](../core/delivery.py) 的 text_part、finish_text、sticker、media | store.py 的 ingest、interaction，reply_policy.py 的 update_attention、record_submission |
| 等待素材、媒体调度与取消 | [media_scheduler.py](../core/media_scheduler.py) 的 schedule、bind_queued_attachment | ingress.py 的 _update_waiting、attachments.py、[MediaJobs._finish](../core/media_jobs.py)、[MediaGateway.run](../core/media.py)、engine.py 的 _reply_from_observation |
| 主模型历史、参与者、人格或提示异常 | [reply_context.py](../core/reply_context.py)、[reply_prompt.py](../core/reply_prompt.py) | engine.py 的 _model_reply、memory.py 的 transcript、personality.py、reply.py |
| 工具可见但未执行 | routing.py、reply.py、tools.py | tool_contracts.py、capabilities.py、当前会话权限 |
| 搜索、评论、费用 | web_query.py、web.py | web_config.py、web_content.py、diagnostics.py |
| Dota 服务与资料查询 | [DotaService](../core/dota.py)、[名称与别名](../core/dota_aliases.py) | dota_details.py、dota_knowledge.py、dota_items.py |
| 胜率、对阵、历史与同步 | [统计快照](../core/dota_snapshots.py)、[统计同步](../core/dota_sync.py)、[排序与趋势](../core/dota_query.py) | [Dota 数据流](#dota-数据流)、opendota_quota.py |
| 分路、出装与职业比赛 | dota_public.py、dota_matches.py | dota_items.py、opendota_quota.py |
| 建库、升级、事务与重启恢复 | [Store](../core/store.py) 的 connection、call、[initialize](../core/store_schema.py) | [主库事务边界](#主库事务边界)、identity.py |
| 认知、学习和用量 | [store_profiles.py](../core/store_profiles.py)、[store_learning.py](../core/store_learning.py)、[store_usage.py](../core/store_usage.py) | cognition.py、memory.py、telemetry.py、media.py |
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
    E --> F["私聊限频，识别真实 @、引用、点名与第三方"]
    F --> G{"Store.ingest 去重、入库与接收计数"}
    G -->|重复或屏蔽| DROP["此条不入队"]
    G -->|事务失败| FAIL["回滚并向上抛出，允许平台重投"]
    G -->|新记录提交| LIVE["记录链接和群流量，检查静默与附件权限"]
    LIVE -->|静默| DROP
    LIVE -->|继续| ASSET["按附件写历史索引"]
    ASSET -->|单项异常| WARN["记录脱敏告警，继续其他项"]
    WARN --> LATE
    ASSET -->|成功或无需索引| LATE{"已归属停止轮次的补充或重复停止？"}
    LATE -->|是，保留历史与接收计数| DROP
    LATE -->|否| PREP["发布本轮附件并更新澄清状态"]
    PREP --> STOP{"媒体取消已处理或命中明确停止？"}
    STOP -->|是| DROP
    STOP -->|否，补充可标记父轮次| ADMIT{"batching.enqueue 接纳？"}
    ADMIT -->|否| DROP
    ADMIT -->|是| H["会话 worker 等待、按 seq 排序取批，再核对批尾身份"]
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
    Q -->|是| TURN{"active_turn 复查 pending 后已打断？"}
    TURN -->|是| P
    TURN -->|否| R{"专用媒体或固定回复？"}
    R -->|是| S["澄清、调度媒体或直接回应"]
    R -->|否| RC["话题、历史、记忆与多模态上下文"]
    RC --> T["工具计划和预取 → Prompt 组装 → 主模型与工具"]
    S -->|固定回复或澄清| U
    S -->|媒体| PLAN["MediaScheduler · 复核等待序号与权限"]
    T -->|DeferredAction 或语音| PLAN
    PLAN --> CHECK{"授权返回后仍属原轮次、原等待且未取消？"}
    CHECK -->|否| P
    CHECK -->|是且已获授权、输入齐备| JOB["MediaJobs · 独立中断事件"]
    CHECK -->|已获授权、待补充| WAIT["WaitingTask · 按会话与请求者保存"]
    JOB -->|分析文字或观察后主回复| U
    JOB -->|已提交图片或语音| MED["SubmissionLedger.media"]
    T -->|文本| U["ReplySender · 逐段复核权限与打断"]
    U -->|普通文本每段确认且非等待提示| GAP["更新本会话 last_ordinary_reply"]
    U -->|发送结束且有非等待提示提交| X["update_attention → 续聊计数落库 → record_submission"]
    U -->|完整且选中表情| V["复核并提交表情"]
    U -->|停止或补充| W["取消未发段，补充最多重排一次"]
```

- **入站。** receive 由宿主事件过滤器调用。on_event 先检查运行状态，随后调用 AstrHost.info。会话未纳管直接返回。active 在命令让行和 AI 开关判断后调用 consume，随后仍可能因自身消息、屏蔽、空内容或重复记录退出。observe 保留原链路，可产生判断开销，在回复前退出。
- **授权。** [access.py](../core/access.py) 区分 session_managed、allowed 与 trusted_features。群按允许列表中的群标识或 UMO 匹配，也可显式允许全部群。私聊要开启 private_enabled，并满足 private_open 或白名单。开放私聊访客不能由此获得可信功能。微信只允许私聊。身份绑定也不会扩大平台准入。
- **寻址。** 私聊和对机器人的直接请求优先。点名由 decision.name_mode 等设置决定是否强制指向；第三方 @ 不能仅靠出现机器人名字变为直接请求。未确认的引用需要匹配历史。reply_policy.solicited 还检查补充深度、读空气给出的意图与称呼位置。
- **接收事务。** Engine 先执行原有身份与私聊限频检查。MessageIngress.ingest 解析引用、用户规则和媒体追问后调用 Store.ingest，实时入站显式传入 `count_received=True`。按 scope 和 ext_id 去重，重复或屏蔽不计数。只有插入新消息后才在同一 SQLite 事务内写 received。写入失败时事务回滚并传播异常，恢复后可按原规则重投。既有直接写库调用默认不计接收，发送记账沿用 count_submission。
- **提交后。** 新消息在自己的 TurnTrace 内登记可信链接和群聊流量，再检查静默、过期附件和媒体授权。链接、流量、单项历史索引、归档派发、表情候选与接入日志分别隔离。可用性降级不授予权限。用户限制、澄清与取消状态、打断和队列规则仍在主链路执行。received 表示已接收入库，不能推断已入队或已发送。
- **取消边界。** 事务与内存队列分离。CancelledError 继续传播，正在运行的线程可能完成数据库写入。提交后取消或进程退出可能仅留下历史，重复投递仍受去重约束。没有持久化队列或自动补发。
- **队列与任务。** 每个 scope 的 SessionState 持有 pending、last_arrival、worker 引用和 TurnControl。Pending 随消息保留身份、素材与追踪信息。这些类型仍可从 core.engine 导入。Engine._enqueue 先处理媒体取消和原打断规则，再同步调用 batching.enqueue。满队先淘汰最早的非重排普通消息。若全受保护，拒绝新普通消息，直接或重排请求则替换队首。队列丢弃不撤销入库或接收计数。仅追加成功才写单调时钟 last_arrival，至检查并启动 worker 之间没有异步让出点。
- **合批。** Engine 按会话复用未结束的 worker，每批重新读取有效配置。collect_batch 以实际入队时间计算静默等待，以本次开始等批为总等待起点。唤醒时复查关注状态与容量，关注期取两种静默等待的较大值且总上限 6 秒。达到 max_batch_messages 时不再等待。先按数据库 seq 对整个待处理队列排序，再取至多一批。批尾提供 uid、UMO 和追踪轮次，复核授权后调用 _run_batch，回复目标可以更早。专用拒绝与转达先于通用决策。正常退出清空 worker 引用，异常或取消结束的任务可在下次入队时替换。Engine.spawn 回收任务，stop 取消并等待任务后清理会话。
- **初检与复检。** Engine._handle_batch 在观察前调用 [batch_filter](../core/reply_policy.py)，批内有可能的直接请求或智能点名时先按直接请求检查。active 模式选中目标后用该消息的真实指向和意图复检。两次均先做限频，再对普通消息检查批尾时效。视觉观察和读空气可能耗时，普通抽样在选候选和判断视觉返回后还会检查过期。
- **决策优先级。** select_candidate 从直接请求与补充中选最后一条非戳一戳消息，全是戳一戳则选最后一条。其余情况先看智能点名能否通过读空气开关，再按全群关注、智能点名、普通抽样的顺序决定入口。仅普通抽样消耗一次随机数，先考虑精力与兴趣，再按开关使用 DecisionTraffic 计算实际概率。窗口和时效用时间戳，动态流量和私聊请求限频用单调时钟。
- **模型边界。** 策略返回 DecisionPlan，直接选中或本地过滤时无需读空气。其余情况由 Engine._decide 构造可见历史，按 visible_targets 限定本轮编号。单靠点名进入时排除指向第三方的消息。Engine 负责视觉、模型、用量和异常处理，[decision.py](../core/decision.py) 校验输出，resolve_judgment 只对选中消息绑定意图和 query_signal。第三方消息的 requested 降为 joining。
- **限频与关注。** 私聊请求队列满 60 秒即淘汰，回复历史超过 60 秒才淘汰。每分钟总上限也约束直接请求。普通接话检查关注期结束冷却、滑动窗口主动密度和普通间隔。普通间隔只读取 SessionState.last_ordinary_reply，初始为 None，随会话回收，不入库。与最近自然接话相差恰好 unsolicited_gap_seconds 时放行。即使主动密度队列提前淘汰记录，间隔仍然有效。关注期内的普通续聊计数不会不断延长同一窗口。文本提交后 update_attention 先更新窗口或计数，如需写入续聊事件，SubmissionLedger 等待写入后才调用 record_submission。媒体提交只走后者。
- **提交与独立计时。** [ReplySender.send](../core/delivery.py) 在适配器确认每段普通文本后立即记录该段时间，先于写入历史。后段被拒、超时或打断时保留最后成功段的时间。整轮未提交、等待提示、@、明确点名和直接请求的语音、配图均不写此字段。媒体分析报告和观察后的接话沿用实际目标的 ordinary 属性。是否直接应答以复检结果为准，单纯提到名字仍可能是普通接话。原有 last_reply 继续记录非等待提示的文本与媒体提交，供去重等逻辑使用。replies 和 unsolicited 仍按整轮记账，分段不增加密度次数。
- **发送。** _respond 可提前处理取消、收集参考图、显式媒体动作和澄清。主回复可能返回 DeferredAction。普通文本经过滤、表情选择提取后分段提交；只记录实际被接受的部分。已提交段无法通过取消未发段收回。适配器接受与用户实际收到是两项证据。

### 轮次所有权与取消边界

| 所有者 | 生命周期与约束 |
|---|---|
| Engine 与会话 worker | Engine 按 scope 持有 SessionState，登记 worker 到任务集合。唯一在途 worker 持有已取出的 batch，串行执行各批。入队到认领任务、最后判空到正常退出均无 await。取消结束的 worker 引用可由下次入队替换 |
| SessionState.inflight | active 且允许打断时，track_ingress 在异步入库前为每次接入登记独立 IngressReceipt。只在当前会话有效，退出时由 finally 移除，包括重复、失败和取消。规模受并发接入数限制，不累计停止历史 |
| active_turn | 目标复检通过才登记 TurnControl。uid 来自目标，seq 来自批尾，深度取批中该发送者的最大值。复查读空气期间积压的 pending，再进入 _respond。返回、异常或取消均在 finally 中按对象身份释放本轮 |
| TurnControl | 每轮独有 event 和 action。仅开关允许、未被拒绝、同发送者且 seq 大于批尾的消息可打断。先按最长匹配去掉人格名前缀，整句停止优先于补充前缀。首次有效停止设置事件，记录 stop_seq，清理该轮停止前的补充。重复停止仍被消费，边界不后移。后续补充不能覆盖停止 |
| SessionState.pending | 允许补充且深度为零时，设置旧轮事件，给新消息标记父批尾和深度 1，已有 WebTurn 随补充共享。新消息按原队列容量、排序及候选规则处理。原批不回填。深度 1 时进一步补充按通常消息处理 |
| 模型与工具 | Engine 在原阶段检查 interrupted，ReplyService 在模型前后和各工具前检查存活。普通停止不会强制取消已发出的主模型调用，ModelGateway 仍在 finally 计量并释放预留。已执行工具不因重排自动重放。工具参数去重仅在本次 ReplyService.run 内有效 |
| 联网与媒体请求 | WebService._wait_request 按已完成集合处理停止与超时，conversation_media.interruptible 按事件状态丢弃结果。各自创建操作及等待任务，在 finally 调用 cancel_and_join 取消未完成项并等待两者结束。外层 CancelledError 继续传播 |
| 发送与停机 | ReplySender.send 持有本次发送的信号，逐段复核。已接受部分保留提交记录。在途适配器调用可能已送达。Engine.stop 先关闭运行标记，再取消并等待受管任务，最后清空会话与缓存 |

TurnControl 在 [轮次模块](../core/turn_control.py)定义，保留 session_state 与 engine 导入路径。轮次模块运行时仅使用标准库，由调用方传入本会话、消息、配置和日志。它不创建 worker，也不持有 Engine。

### 分段发送与提交记账

Engine 构造 [ReplySender 与 SubmissionLedger](../core/delivery.py)，注入同一个随机数源、运行标记读取函数和单调时钟。实例上的 _send、_record_media_submission、_schedule_media 是绑定方法，供原调用点和回放复用。发送不另建队列。

1. 取显式中断事件或捕获当前轮事件。过滤协议标记、转换 QQ 列表、限长、普通重复过滤、分段。后续段先按原随机间隔等待，再检查中断、查人、读实时配置和授权、再查中断和禁用。轮次更换不会替换已捕获的信号。
2. 适配器返回成功才追加到本次确认列表，普通段立即更新独立计时。随后每段用 Store.ingest 的 count_submission 在同一事务写机器人历史与 sent_parts。拒绝、异常、30 秒超时或历史失败都停止后续段，不补发。异常或超时无法确定客户端实收。历史失败时本段已确认，可能缺少历史和段计数。
3. finally 汇总实际确认段。完整成功才标记 reply_complete，完整模型文本才可按原选择调用 StickerService.submit，经再次检查后单记表情历史和段数。已提交文本用完整内容或确认前缀依次更新关注、续聊事件、密度、精力、replied 与互动。取消继续传播。网页 status_ack 只写段和历史，不重置完整标记、不改回复状态。
4. 图片和语音按已提交数量记段数，用占位历史更新一次直接回复状态。媒体分析文字保留 ordinary 属性。媒体长任务 started 提示仍是直接文本，和网页 status_ack 走不同路径。以上均为适配器确认，与客户端送达、供应商扣费分别取证。

### 媒体等待与运行任务

| 所有者 | 创建、接续与收尾 |
|---|---|
| SessionState.media_clarifications | 会话内按 uid 保存 [WaitingTask](../core/attachments.py)。接入在入队前可发布等待，模型规划也可补建。wait_for_task 阻止较早 after_seq 覆盖较新等待，最多 80 项，按 task_wait_seconds 过期，读取或维护时淘汰 |
| [MessageIngress](../core/ingress.py) | 多张参考图按原 after_seq 去重收集至多四张，用新对象替换并刷新期限。入库和历史索引可能让出执行权，恢复时只接续同来源的有效等待，使用当前已收列表。较早的消息不能越过媒体取消序号重新发布等待 |
| [TurnControl](../core/turn_control.py) | 批尾 seq 负责打断边界。target_seq 指选中消息，followup_origin 指该目标接续的等待来源，supplement_origin 记录当前轮发布等待的补充消息。均随轮次释放，不写库、不追加全局历史 |
| [MediaScheduler](../core/media_scheduler.py) | 授权前记录原轮次与等待对象。授权返回后先检查轮次身份、打断、媒体取消序号和当前等待身份，再决定能否拒绝或继续。获准后复查用户禁用与实时配置。补充询问或忙碌提示生成后再次复查，动作启动成功才消费对应等待 |
| [MediaJobs](../core/media_jobs.py) | 按 (scope, uid) 互斥，全局最多 24 项。按 source_seq 区分取消与后继请求。任务由 Engine.spawn 持有，媒体中断事件与聊天事件分开。启动失败或拒绝时关闭协程并撤销自身登记。已启动任务走 finally，首次执行前取消由完成回调核对任务身份后兜底。两条路径共用 _finish，只移除同一对象，最近记录最多 30 项 |

**停止归属。** 先确定 CHAT-10 首个有效 stop_seq。聊天停止只撤销同一用户、来源早于该边界且属于本次目标、目标接续或被撤补充的等待。扫描 pending 时也可能先见停止，按来源消息与原补充规则核对。部分收图保留原 after_seq，新的独立等待使用新序号。聊天停止不会清空图片缓存，也不撤销已启动的独立媒体作业。专用 CANCEL_MEDIA 维护每人单调递增的取消序号，最多 80 人，只移除更早的等待并通知更早的运行任务。“停一下”可同时触发两类检查。

```mermaid
flowchart TD
    A["原请求与等待"] --> B["异步授权与用户复核"]
    B -->|已过期、打断、换轮或替换| C["退出，保留后继等待"]
    B -->|有效且可执行| D["登记作业并交给 Engine.spawn"]
    D -->|未成功创建| E["关闭协程并撤销自身登记"]
    D -->|首次执行前取消| F["完成回调复核 Task"]
    D -->|开始执行| G["准备附件、额度预留及授权复核"]
    G --> H{"供应商调用前仍有效？"}
    H -->|否| I["释放预留，未调用不计费用"]
    H -->|是| J["供应商调用与计量"]
    J -->|可投递| K["逐项复核取消与权限后提交适配器"]
    J -->|取消或结果不明| L["保留回报用量或按原规则估算"]
    F --> M["按作业身份清理并登记近期状态"]
    I --> M
    L --> M
    K -->|图片逐张确认| N["同步保存本作业已确认张数"]
    K -->|没有确认| M
    N -->|正常结束或取消| O["一次聚合记账，取消时限时收尾"]
    K -->|已确认语音| P["按原语音路径记账"]
    O --> M
    P --> M
```

**计量边界。** MediaGateway.run 在 wait_for 创建的子协程内完成最后检查。改图在此先复核引用来源。进入实际调用前取消不计供应商用量。进入后本地取消不证明远端已撤回，沿用回执优先、未知时预估的结算规则。ConversationMedia 在适配器子协程内复核取消和实时权限。已确认的图片与语音按提交数记账，即使本地作业随后标为 cancelled。未知提交不自动重发。观察模式仍回调 Engine 复核上下文与禁用状态，禁用媒体动作再进主模型。

**图片部分提交（CHAT-14）。** [ConversationMedia.draw / deliver](../core/conversation_media.py) 仅在适配器返回肯定结果时同步通知当前作业。已确认张数只保存在本次 _run 局部，下一张等待授权或投递时也能取得。正常返回使用 Delivery.submitted，任务取消且 Delivery 尚未返回时使用已确认前缀。两条路径互斥，不重发。只有正数进入 [SubmissionLedger.media](../core/delivery.py)，一次更新直接回复状态、replied、sent_parts、聚合历史及按设置启用的互动。供应商的用量和预留由原网关独立结算。

[MediaJobs._record_images](../core/media_jobs.py) 持有并等待唯一的记账子任务。用户取消设置作业事件，已在途的肯定回执仍有效。作业被取消或 Engine.stop 时，从开始取消收尾起给记账最多 10 秒宽限，沿用 SQLite 一次忙等待的时长。重复取消不延长截止时间。到期记录 accounting_timeout，取消并回收写入协程，再传播取消。原有多步写入不具备跨表原子性，线程内已启动的 SQLite 操作可能仍结束于超时之后。数据库失败、超时或进程强杀可能留下部分记录，不能据此推断平台未收到或自动补发。

### CHAT-10 的消息顺序

SQLite 的 messages.seq 决定先后。MessageIngress 在完成接入校验后，按入库文本清理规则与 instruction_for 标记未被拒绝的停止或允许重排的补充。Store.ingest 在 SQLite 成功提交后、释放同一可重入写锁前，通过 concurrent.futures.Future 公布序号。写入线程不修改会话容器。去重、屏蔽和回滚不公布序号。

1. 有效停止到达时立即设置本轮事件。首次处理时，_claim_stops 检查当前会话仍在接入且已提交的有效停止，再检查决策期间已经排队的停止。只认同一发送者、严格晚于批尾的指令。在清队或标记补充前，按这些候选和当前指令的最小序号确定 stop_seq，不等待其他协程。
2. 只有可重排轮次中满足 `批尾 seq < 补充 seq < stop_seq` 的补充才被清除或标记为已停止。已排队的较新请求若暂挂本轮，撤销临时父标记、深度和继承的 WebTurn，保留正常决策。其他用户、独立请求和其他会话不受影响。
3. 已提交的在途重复停止绑定原轮。active_turn 释放已停止的轮次前，再认领收尾期间提交的重复停止，不改变既定边界。后继轮次开始后才提交的停止仍可正常打断。登记在采纳前因取消或失败退出则不参与，采纳后的接入异常继续传播，既定停止不撤销。
4. 授权的历史索引完成后、发布会话附件前复查登记。已停止的补充记 `late_supplement_stopped`，已认领的迟到停止记 `explicit_stop`，均关联原批尾，不再写入实时图片与音视频缓存、更新等待任务或入队。保留历史、received 和已计量用量，不刷新 last_arrival。停止前已经发布的媒体等待任务见 [停止归属](#媒体等待与运行任务)。

## 3. 查询、工具与模型

### 主模型请求从哪里来

常规回复从 Engine._respond 进入，音视频观察从 Engine._reply_from_observation 进入。两者共用 _model_reply。观察路径带上 media_observations 并禁用新媒体动作。读空气判断有自己的 Prompt，仍由 Engine._decide 组装。

```mermaid
flowchart TD
    A["选定目标或媒体观察"] --> B["reply_context.select_focus · 当前说话人、话题和意图"]
    B --> C["Engine · 近期用语、示例、可见身份与分享链接"]
    C --> D["记忆和学习表达 → 打断检查 → 按需识图 → 打断检查"]
    D --> E["绑定工具权限、网页等待回调及实际媒体输入"]
    E --> F["reply_context · 参与者、时间与历史消息"]
    F --> G["行为、反例、补充提示、研究笔记及媒体上下文"]
    G --> H["Engine._reply_plan · 选取工具、限制来源、预取、打断检查与能力清单"]
    H --> I["授权私聊事实、审核画像及表情候选"]
    I --> J["dump 数据与 reply_prompt.system_prompt"]
    J --> K["ReplyTurn → ReplyService.run"]
    K --> L["ModelGateway → AstrHost"]
    L -->|需要工具| M["复核授权、执行工具并追加结果"]
    M --> K
```

- [reply_context.py](../core/reply_context.py) 只处理传入数据。ReplyFocus 保留目标原文和可继承前文的话题，两者分别用于记忆召回和表达选择。引用和提及按原顺序去重。分享链接受可见范围、屏蔽、批次与 180 秒窗口限制，去重后保留末 8 个。参与者按当前、相关、最近 15 行中非机器人逆序排列，别名共用 320 字符预算，输出前 15 人。历史复用 [memory.transcript](../core/memory.py)，保留完整消息优先、最新长消息尾部、时间间隔与批次标记。
- [reply_prompt.py](../core/reply_prompt.py) 管理系统正文与媒体、补充、证据、表情提示。系统正文依次使用人格或回退、额外指令、CHAT_RULES、独立性、能力边界、话题和参与意图，再按条件追加私聊、风格、分段、反例、静默与表情指令。用户数据按插入顺序序列化。人格示例独立传给 contexts。
- Engine 持有跨 await 的状态和授权边界，先保存待补充的媒体任务，再读取互动与研究资料。_reply_tool_meta、_bind_reply_web 和 _bind_media_inputs 绑定本轮能力与回调。_add_speaker_context 仅按原条件读取绑定事实与审核画像。两次检索后的打断检查和工具预取后的复核均保留。两个新模块不接收 Engine、宿主、数据库连接或模型服务。
- [ReplyService](../core/reply.py) 继续在每轮模型调用前复核工具、追加领域规则与重试提示，按原生协议携带工具结果或转入摘要。模型选择、预留、用量与异常分类仍在 [ModelGateway](../core/telemetry.py)。

### 公开查询与工具调用

```mermaid
flowchart TD
    A["ToolRouter.specs · 本轮授权上限"] --> A1["ToolPlan · 场景与首批规格"]
    A1 --> A2["route_sources · 限制预取和可发现范围"]
    A2 --> S{"本轮来源限制"}
    S -->|仅本地| S1["仅查授权缓存，缺项停止"]
    S -->|私人| S2["本地记忆，独立公开对象可单独读取或搜索"]
    S1 --> C
    S2 --> C
    S -->|无上述限制| B{"当前消息有独立公开对象、分享引用或空参数资料指令？"}
    B -->|否| C["主回复及已授权工具"]
    B -->|是| D["链接、站点、query_signal 和 Dota 偏好"]
    D --> E{"规则形成计划？"}
    E -->|是| F["按档位执行读页或搜索"]
    E -->|否| G{"空参数资料指令且允许辅助？"}
    G -->|否| C
    G -->|是| H["固定公开任务与信号，校验规划输出"]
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
    C --> E1{"需要扩展且有后续轮次和次数？"}
    E1 -->|调用 open_tools| E2["复核权限与取消状态，限本轮缺少的能力"]
    E2 -->|回填展开结果| C
    C --> O["本地资料、知识库或 Dota 专用工具"]
    C --> P["主模型网页补查至多一次，复核对象来源和原预算"]
    C --> Q["形成回复或返回媒体动作"]
```

1. **规则与权限。** [Engine._reply_plan](../core/engine.py) 先构造工具规格和 [ToolPlan](../core/routing.py)。公开网页能力可用且不属于排除的媒体、显式动作或表情轮时才调用 [QueryService.prepare](../core/web_query.py)。规则先识别分享对象、站点和字段。none、possible、required 是判断信号，不能授权工具。prefer_dota 抑制通用辅助规划。Dota 通过自己的工具读取资料、比赛和统计，OpenDota 有独立额度。
2. **辅助规划与复核。** 规则先按分享索引取链接，或用 [web_admission](../core/web_admission.py) 识别当前消息给出的完整公开对象。只有不带具体对象的简短资料、核实指令可进入兜底规划，输入是固定任务和信号，核实指令本身不能触发规划后的搜索。资料指令的返回词限公开资料、新闻或资讯形式。常规搜索缺项时，原网页辅助可看到已准入的关键词和裁剪后的公开证据。只能跟读返回结果中的索引，或移除一次时效修饰后重新通过对象检查。调用仍受原配置、身份、时限和预算约束。
3. **主回复。** 证据按档位裁剪后进入 public_evidence。[ReplyService.run](../core/reply.py) 结合上下文、原生工具协议和当前授权执行多轮调用。[ToolRouter](../core/tools.py) 负责实际分发，工具发现可扩展已授权的集合。主模型网页补查至多一次，仍共享请求数与截止时间。调用失败、覆盖不足、原文缺失都不能视作验证成功。

### 工具按需加载

- [ToolRouter.specs](../core/tools.py) 仍按当前身份和配置生成完整授权清单。优化落在交给模型的规格与领域指令，未缓存或跨会话共享可变 Schema。[ToolPlan](../core/routing.py) 使用当次文本、作用域内的短前文、场景、别名和工具自带的提示选择类别。未知问题有余量时仅留发现入口。没有可执行的后续轮次时，未解析的明确查找仍可看到完整授权清单。关闭 contextual_tools 沿用全量模式，零调用或零轮次不提供工具。
- 直接回复本身不再加载媒体规划。明确意图、自然创作请求、补充任务和真实素材继续沿用媒体授权。当前图片、OCR、细节问题或有可回看资产时提供 inspect_image。Dota 先提供相关规格，deferred 只保存本轮延后的名称，原领域规则仍按已选类别追加。授权能力说明与当前可执行列表分离。
- [Engine._source_turn](../core/engine.py) 在首次响应等待前把同一批内目标用户的约束绑定到 [WebTurn](../core/web.py)。同用户补充消息沿用已有轮次和剩余预算。禁网、私人上下文只可收紧，不按会话持久化，不继承其他发言者的禁令。新独立消息重新判断。
- [route_sources](../core/web_query.py) 同时限制预取和可发现范围。禁网使用 NFKC 及保留英文词界的匹配，中文可忽略字间空白。对概念、离线功能的提问单独处理。禁网或私人上下文触发 ToolPlan.local_only，排除网页和可能刷新的 Dota 工具，保留只读分路。纯图片及带群内提及的文本不直接搜索。无对象的简短确认可以保留已选领域工具，前文不能成为网页参数。
- [公开对象识别](../core/web_admission.py) 只消费开头的请求修饰。一般查找需要有界主题和可公开查证的字段、站点主题，或带公开来源要求的完整问题。作品名中的人称词仅在实体类型或书名号与公开属性构成完整请求时按名称处理，仍检查私有语境、敏感标识和链接。单有引号、时效、通用动作或 query_signal 不足以转发文本。规则不能证明实体确实公开，未识别的查找默认留在本地，普通聊天仍可发现工具。
- [QueryService](../core/web_query.py) 的 cached 只访问授权缓存，过期或字段不足即停止。私人问题走本地记忆和聊天记录。isolated 按分句筛选，允许唯一可独立识别的公开查找或可核验的分享读取，顺序不限。多候选或不可分离时不外查。历史视频引用只从可见分享索引取 URL。隔离路径不传整句给辅助模型，不恢复主模型网页工具。每次供应商回退沿用已核定参数。
- [ReplyService](../core/reply.py) 只执行当前请求实际提供的规格。open_tools 消耗原轮次与次数，下一轮才提供新规格。等待屏蔽检查后按初始规格和实时授权取交集，重复类别不重新加载。读取会话记忆后收回外查能力。[ToolRouter](../core/tools.py) 分发搜索前调用 model_query_allowed，已识别对象只接受完整原词，不接受任意子串、拼接或自由改写。省略补丁指代只接受对应的新旧类型。未给出对象的发现只支持固定公共栏目。为兼容单消息资料工具协议，仅在无额外历史、记忆、图像等内容时允许有限形式的主题词，另对参与者值做规范化片段检查。这仍不能证明语义来源。读页继续核对合法公开 URL 和链接来源。
- WebService 在等待 person 检查前后、实际供应商尝试及回退前检查授权和取消。补充禁令只阻止尚未提交的动作，不能撤回此前已交给供应商的内容。禁网范围为当前轮公开检索，不改变主回复模型和后台维护。ModelGateway 沿用原预留与结算，没有新增分类请求或预算池。

### Dota 数据流

```mermaid
flowchart TD
    A["工具、研究、管理动作、维护循环"] --> B["Engine._get_dota · 按需构造"]
    B --> C["DotaService · 一个实例"]
    C --> N["AliasIndex · 英雄与物品分开解析"]
    C --> K["KnowledgeStore · 资料、公告与版本快照"]
    C --> M["DotaMatches / PublicSamples · 职业与普通排位样本"]
    C --> S["StatsSyncMixin · 同实例的同步与快照选择"]
    S --> T["StatsSnapshot / WinRateSnapshot · 校验与计算"]
    T --> N
    C --> Q["dota_query · 从校验结果排序或比较"]
    S --> F["DotaService._fetch"]
    K --> F
    M --> F
    C -->|目录与详情| F
    F -->|Valve| V["_request · 固定地址和响应校验"]
    F -->|OpenDota| O["OpenDotaQuota · 缓存、合并、预留与退避"]
    O --> V
    O -->|预留与响应观察| IO["bounded_io · 等待账本线程收尾"]
    S -->|校验通过后写入| D["各来源快照与同步状态"]
```

- **所有权。** Engine 按需创建 DotaService。构造函数只在原数据目录的 `dota/` 初始化一次路径、四把锁、别名表、缓存、同步状态及四个外部协作对象。同步逻辑作为唯一混入类复用实例，依赖原 _fetch、quota、目录、日志、别名和目录缓存，不独立构造服务。原 core.dota 上的类、函数与常量仍可导入。知识库读取同一服务的目录缓存和 _fetch，比赛与采样通过原回调请求。
- **口径。** dota_aliases 按 ID、内部名、中英文及 assets/dota-aliases.json 建索引，歧义返回候选。dota_snapshots 校验名单与日期，分别计算 Valve 对抗矩阵的 rank、OpenDota 总体或 bracket、Valve 周统计的 rank_chunk 与 week。缺失配对和无样本保留缺失含义。dota_query 处理字段可用性、筛选、排序与趋势。fit_stats_payload 留在工具出口。分路与装备样本另走 PublicSamples，职业对局与购买汇总走 DotaMatches。
- **同步与恢复。** sync_lock 串行化后台和手动同步。stats_lock 保护读取、选取与发布，前台仅刷新 heroStats 并复用轮内结果。统计写入取消时先等正在执行的原子写结束。stats_sync_state.json 按来源保存尝试、失败和退避。自动检查跳过今日已有快照的来源并遵循 retry_after，手动重试有 60 秒间隔，force 保留原语义。普通失败从 900 秒起最多 2 小时，结构失败从 4 小时起最多 24 小时。
- **目录与缓存。** snapshots、partial_matchups、public_stats、weekly_stats 保留 YYYYMMDD.json。外部旧对阵目录只读。同日优先完整快照，部分结果按有效配对比较。读取缓存键含来源、解析路径、纳秒修改时间与大小，最多 15 项。仅清理成功同步的来源，部分对阵更新保留完整历史。catalog_lock 与 detail_lock 分别保护 catalog.json 和 detail，对应版本知识保存在 knowledge 下的 snapshots、staging、announcements。
- **请求收尾。** [OpenDotaQuota.fetch](../core/opendota_quota.py) 持有每个 URL 的共享任务。单个等待者取消时由 shield 保护请求，其余等待者仍可取得结果。停机时 shutdown 对在途任务取快照、取消并等待，完成回调按身份移除。预留和响应头观察复用从安装器移至 [util](../core/util.py) 的 bounded_io，取消时等待已交给线程的操作结束。[_request](../core/dota.py) 按响应、会话的顺序退出上下文，会话持有连接器。未启用 Dota 的停机路径不会创建服务。
- **配额与样本。** OpenDotaQuota 使用 opendota-quota.sqlite3 和实例内锁，按 URL 合并在途请求并缓存成功响应 30 秒。实际发起前按请求上下文扣减，后台小时上限保留前台空间，429 根据响应和本地状态暂停。公开采样使用 public-samples.json，职业样本、健康和装备缓存沿用 open_dota_pro_sample.json、opendota_sample_health.json、opendota-item-catalog.json。

### 大型模块评估

| 模块 | 保留边界与后续审查条件 |
|---|---|
| [dota.py](../core/dota.py) | 统计校验可离线独立计算，名称解析由统计与资料共用，同步与恢复共同修改同一状态，以上三项分开维护。英雄、装备、技能、机制和补丁查询仍在服务内共享当前版本、目录、详情、Markdown 回退及历史快照选择。已有 dota_details 与 KnowledgeStore 负责解析与发布，另建资料服务会增加跨对象失效协调 |
| [config.py](../core/config.py) | SCHEMA 集中描述默认值、校验和界面字段。ConfigStore 的 RLock 保护快照、修订与保存，沿用 config.json、ui-preferences.json、timezone-state.json 及备份。按文件长度拆声明会分散顺序和默认值核对。仅当某组配置有独立迁移与验证契约时再评估 |
| [memory.py](../core/memory.py) | MemoryService 共享 Store、模型网关、宿主与配置。learn_lock、按会话与模块的冷却和失败状态关联证据提交。embed_lock、索引游标、查询缓存、向量维度和授权复核关联写入。已有 embedding、habits 与 Store 处理独立职责。后续先固定授权撤销、版本及重试一致性，再考虑移出整组索引逻辑 |
| [web.py](../core/web.py) | WebCredentials 与 WebLedger 已分别以 RLock 隔离 web_credentials.json、web_usage.sqlite3。WebTransport 负责请求，WebService 共享刷新锁、会话缓存和图片缓存。WebTurn 关联本轮请求预算、链接授权与取消。访问之前和等待恢复后的授权、预留与结算需一起跟踪。若独立演进账本，先固定窗口、失败与取消对照 |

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
    D --> M["按授权及历史开关逐项登记附件"]
    M -->|图片已索引| N["后台归档与容量清理"]
    M -->|索引结束，含单项失败| O["按原权限发布本轮缓存并关联近期素材"]
    N --> P["授权历史回查"]
    O --> Q["视觉观察、缓存或 inspect_image 复查"]
    P --> Q
    Q -->|命中缓存| V["登记本轮全部有效授权描述"]
    Q -->|需调用模型| PARSE["按实际上传张数解析，单图可合并多段文本"]
    PARSE -->|返回后复核授权| V
    V -->|可缓存的新结果| CACHE["逐项写 image_cache"]
    V -->|无需写缓存| AUTH["返回前重查素材权限"]
    CACHE -->|尝试完成，含单项失败| AUTH
    AUTH -->|已授权描述| K
    AUTH -->|历史开启| CAP["ChatHistory.save_vision 逐图更新已有记录"]
    CAP -->|单项失败| WARN["记录脱敏诊断，继续其他描述"]
```

**身份。** [identity.py](../core/identity.py) 保留 scope 与人物 ref 作为证据键。统一身份以平台、实例和 UID 区分，同名用户不会自动合并。关系按人格保存。跨账号绑定、共享私聊和当前会话权限独立核对。转达由 relay.py 单独处理，不借助记忆绕过会话授权。

**档案与提取。** persona.raw_retention_days 默认 7 天，和日志、长期记忆保留期独立。persona.history_enabled 控制档案与回查，history_cache_mb 默认 512。容量不足可先淘汰旧图。后台 [MemoryService](../core/memory.py) 按可用交流证据整理事实，写入前重新确认模式、开关及权限。表达学习使用独立设置和证据。主动召回会标记实际送出的有效记忆，被动注入不计主动召回。向量索引不能扩大原文可见范围。

**认知卡。** [CognitionService](../core/cognition.py) 根据来源 ID 和修订号计算增量。检查首次门槛、后续增量、时间间隔和应用模式。草稿可审核、拒绝，已有版本可回退。[Store.profile_for_reply](../core/store_profiles.py) 逐条检查来源存在、版本、状态、有效期、屏蔽与习惯授权。一条失效就不注入整卡。跨会话例外要求已共享的授权私聊及可用的 profile 或 core 事实，群内事实不能借统一身份跨群传播。

**附件与历史。** [ChatHistory.index_for_chat](../core/chat_history.py) 为聊天流程逐个写历史索引。入站图片和音视频先暂存，索引尝试结束后再同步发布本条消息的短期引用，保留原始编号、来源与顺序。音视频缓存仍受 STT 或 Omni 权限约束。图片索引失败不派发该图的归档，也不改走表情收录。已授权音视频理解成功后，索引或说明写入失败不覆盖已取得的结果，转写仍需原有授权与用户规则复核。历史缺项可能影响后续回查。

**视觉响应（VIS-06）。** [parse_captions](../core/vision.py) 按本次送入模型的图片数解析。聊天侧用授权、去重、缓存处理后的 missing，网页侧用 [WebService.inspect_images](../core/web.py) 的 paths。仅上传一图时，JSON 对象的 captions 数组若含多项，要求每项都是去空白后非空、通过既有不可用提示过滤的字符串，按原序换行合成一条。任一项无效则整组拒绝。多图须数量相等，按位置匹配，保留空项位置。没有图号的响应无法检测模型自行调换的等长内容。两条路径仍逐图清洗并限制为 1000 字符。网页按正文图片编号返回，沿用本轮观察和网页缓存，不写聊天历史。

**视觉结果写回。** [Engine._describe_vision 与 _inspect_images](../core/engine.py) 在原有素材授权和可见性复核后使用识别结果。历史开启时，[ChatHistory.save_vision](../core/chat_history.py) 对普通识图、主动观察、OCR、缓存复用和工具复查的描述按 scope 与 asset_id 逐项 UPDATE。图片不补建索引，不覆盖后台归档维护的文件状态。图片与音视频共用说明写入的异常隔离逻辑。单项失败记录 asset_caption_failed 和原阶段，当前结果仍可用于判断、回复和工具返回，取消继续向上传播。

**图片描述缓存（VIS-05）。** [VisionService.describe](../core/vision.py) 先按授权复核结果登记本轮新取得的非空描述，再按原顺序逐项写 image_cache。单项异常只记录 image_cache_write_failed、阶段、任务与异常类型等脱敏字段。继续写其他项，取消向上传播。按原顺序和消息归属返回前再次复核权限。沿用作用域、模型、内容摘要和 OCR 隔离规则，聚焦复查不写通用缓存。缓存写入失败可能让后续轮次重新识别，本轮不重试模型。

**媒体。** 图片入站后用 asset_ids 追踪关联、下载、归档和复查。前台取图与后台持久化有各自的结果，归档成功无法证明本轮已看图。近期素材按会话和请求对象筛选，inspect_image 按编号及关注点复查。历史回查还受文件存在与原会话权限约束。音视频入口在显式请求、普通观察和转写之间选择。生成或编辑可以经历多轮素材收集，最终动作由 MediaJobs 调度，取消、过期及撤权均须检查。

## 5. 存储、配置与管理页

[Store](../core/store.py) 打开 fiyu.sqlite3，使用 WAL 和 PRAGMA user_version。Schema 7 的建表入口为 store_schema.DDL 与 identity.DDL。原 store.DDL、store.SCHEMA_VERSION 可继续导入。版本 0 初始化，1～6 在变更前生成一致性备份并做 quick_check，已有 config.json 随之复制，未知版本拒绝。不要用自动快照代替完整备份。

| 数据域 | 主库表 |
|---|---|
| 会话与原始证据 | sessions、observed_group_names、people、person_aliases、messages、chat_assets |
| 身份与认知 | person_identities、identity_memberships、identity_relationships、identity_bindings、identity_profiles |
| 记忆与表达 | memories、memory_people、memory_versions、vectors、styles、style_batch_evidence、style_evidence_messages、style_verified_v2、style_versions |
| 用量与维护 | daily_events、usage、private_usage、image_cache、kv |
| 关系、研究与转达 | relationship_days、habit_observations、research_runs、research_notes、relay_jobs |

### 主库事务边界

```mermaid
flowchart TD
    A["接入、回复、认知、学习、后台及管理页"] --> B["Store.call · 时钟上下文与 to_thread"]
    B --> C["Store · 单实例方法分派"]
    C --> P["ProfileMixin · 来源、审核、版本与可见性"]
    C --> L["LearningMixin · 批次、表达和证据"]
    C --> U["UsageMixin · 事件、Token 与总计"]
    C --> T["Store.connection · 实例 RLock"]
    P --> T
    L --> T
    U --> T
    H["ChatHistory、MediaLedger、PersonaMerge"] --> T
    T --> D["每次打开一个 SQLite 连接"]
    D -->|连接设置失败| R
    D -->|首次构造| S["store_schema.initialize · 备份、升级、重启恢复"]
    D -->|运行时| W["调用方选定的读写与同连接助手"]
    S --> R["正常提交或异常回滚，关闭连接"]
    W --> R
    R -->|仅成功接入且有 seq| F["ingest 外层锁内公布 seq"]
```

Store 持有 path 与实例级 RLock。三个无状态混入类只通过 Store 的 connection 和同组方法访问数据库。调用方继续使用 Store 上的原方法名，不另建仓库对象或线程池。连接启用外键，超时 10 秒，busy_timeout 为 10000 毫秒。从设置 row_factory 和 PRAGMA 起，连接上下文捕获 BaseException，回滚后原样抛出，最终关闭。取消等待 to_thread 的协程可能早于写线程结束，不能据此认定事务已回滚。

| 边界 | 不可分开的操作及外部调用 |
|---|---|
| 初始化 | 版本检查、WAL、旧库快照后，executescript 内部执行 BEGIN IMMEDIATE。initialize 接收已有连接、路径和身份回填与别名回调。结构、回填、外键检查、user_version 与转达和研究的重启处理在该事务内完成 |
| 消息 | ingest 持外层可重入锁。_ingest 的会话更新、作用域去重、人物与身份、消息和按需调用的 UsageMixin._count_event 共用 db。CHAT-09 的 received 或发送的 sent_parts 失败时整笔回滚。CHAT-10 在提交、关闭连接后，外层解锁前发布 seq。重复或被禁用的消息不发布。ChatHistory 附件投影另有边界 |
| 身份与记忆 | link_identity 在 BEGIN IMMEDIATE 内复核修订号并交给 identity.py 变更绑定、成员、关系和修订号。commit_memory 将记忆、版本、参与者、亲密度、习惯归纳和 LearningMixin.mark_done 放在同一事务。habits.rollup 复用 _insert_memory。persona_merge 复用引用助手，原有同时持锁路径先取配置锁再取 Store 锁。save_embedding_batch 同时写向量与维度 |
| 认知与学习 | list_identities 在自己的连接上调用 _decode_profile 和 _profile_sources。审核通过沿用先读草稿、退出连接、再由 save_identity_profile 复核 expected 和来源的两阶段逻辑。commit_styles 的证据、防重、状态和消息完成位共用 db |
| 用量与维护 | add_usage 同时写 usage 和可选 private_usage。telemetry 仍处理预算预留。MediaLedger 独立使用 Store.connection，每次预留、结算或恢复各自用 BEGIN IMMEDIATE 保护 kv。maintenance 保留一次连接内的记忆、消息、用量、关系、习惯、转达与研究清理 |

研究、转达与旧身份回填仍需与启动恢复、保留期清理、证据引用一起审查。完整保留跨表操作有助于追踪回滚范围。新增存储方法应检查三个混入类和 Store 的同名覆盖，传入 db 的助手不得再打开连接。

### 配置与独立账本

ConfigStore 管 config.json、ui-preferences.json 和 timezone-state.json。session_config.py 限定可覆盖项，presets.py 保存可复用设置。保存配置时先复制旧文件，再对同目录临时文件写入、刷新、fsync、关闭并替换。恢复复用保存入口。配置、历史附件、数据库与日志的生命周期不同，停机备份应覆盖整个数据目录。

[WebLedger.db](../core/web.py)、[StickerLibrary.connection](../core/stickers.py) 与 [OpenDotaQuota](../core/opendota_quota.py) 分别短开 web_usage.sqlite3、stickers.sqlite3、opendota-quota.sqlite3。内层连接上下文负责事务退出，外层 closing 负责关闭连接。Web 和表情的原有实例锁覆盖关闭过程。配额与 Web 预留保留 BEGIN IMMEDIATE，事务内读写仍共用同一连接。主库升级快照由 initialize 另开目标连接，校验后显式关闭。

[页面入口](../views/dashboard/index.html) 加载 [样式](../views/dashboard/style.css) 与 app.js。页面通过 AstrBotPluginView 或 AstrBotPluginPage 的 apiGet / apiPost 调用 main.py 注册的路由。检查供应商保存时区分单项提交和整页草稿，连接测试和实际剩余额度分别显示。预览由 [构建脚本](../tests/build_webui_preview.py) 注入合成数据与模拟桥接，不连接线上服务。

**配置定位。** [app.js](../views/dashboard/app.js) 的 drawFields 用当前分类和关键词过滤表单。搜索框重获焦点时撤销旧的延迟关闭操作。列表页的 configSearchIndex 按后端 Schema 建立全局建议，chooseConfigResult 切换分类、清空搜索并重绘。focusConfigResult 在当前表单或弹窗内定位可见字段、复合配置小节或未启用字段对应的后端开关。定位只改变视图，不改草稿、后端选择或保存权限。详见 [UI-27 交互规范](TESTING.md#ui-27-配置页交互规范)。

## 6. 预算与诊断

[ModelGateway](../core/telemetry.py) 在锁内汇总当日已用与并发预留，并估算新请求。按以下顺序定位拒绝，不能仅凭客户端兜底句推断原因。

1. 有私聊计费账号且 access.private_open 或 access.private_limits_enabled 开启时，校验私聊总量与统一账号的个人上限，个人覆盖优先。
2. [budget_pool](../core/budget.py) 将 reply 及旧 reply_casual、reply_deep 归入 budget.chat_daily_tokens，其余用途归入 budget.aux_daily_tokens。池上限 0 表示不限，负值表示停用。非优先的后台辅助任务还受 soft_ratio 约束。跳过私聊专属限制仍要检查共享池。
3. 再检查模块次数及相应的独立限制。供应商余额、Web 手动请求次数与模型 Token 是不同口径。统计日按插件时钟计算。

**余额账户。** [BalanceService](../core/balance_service.py) 持有唯一的余额锁，按 [billing.py](../core/billing.py) 校验账户和匹配指纹，实际读取由 AstrHost 适配。管理页 billing/test 只试读草稿，不改累计状态、检查时间或提醒。手动 balance_check 强制检查启用账户，后台按各账户 attempted_ts 和间隔判断。检查期间再次请求立即返回忙。请求结束后重核启用状态与指纹，再写 billing_status_v1，兼容 legacy-deepseek 的 balance_status。失败保留上次成功值。正常时清除提醒时间，低余额只在 active、目标已授权且冷却结束时尝试通知，提交成功才记录时间。Web 额度刷新及模型 Token 预算走各自入口。

[diagnostics.py](../core/diagnostics.py) 提供轮次上下文和公开内容过滤。DailyLog 按日记录，维护循环按 logs.retention_days 清理。排查时先用 turn_id 定位批次，再按 message_seq、call_id、parent_call_id 和 asset_ids 对齐。具体事件与验收方法见[测试手册](TESTING.md)。
