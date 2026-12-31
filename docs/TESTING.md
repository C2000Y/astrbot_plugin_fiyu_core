# 回归测试手册

本页维护可复用的步骤和判断标准。版本结论记在[当前交付](RELEASE.md)。按改动选相关组，跨模块和发版时跑完整可用回归。下面的专项编号沿用首次编写时的版本语境。

## 运行环境

使用名为 astrbot_plugin_fiyu_core 的插件目录。以下命令从父目录运行。Python 使用模拟 Provider，真实 SDK 组依赖可导入的 AstrBot 4.29.x。下列两项 Node 基础检查分别验证管理数据流、独立预览桥接。完整 WebUI 回归见下节。

```sh
python -m unittest discover -s astrbot_plugin_fiyu_core/tests -p "test_*.py" -q
node astrbot_plugin_fiyu_core/tests/test_identity_dashboard.cjs
node astrbot_plugin_fiyu_core/tests/test_preview.cjs
```

真实宿主登录、网络、客户端和费用需独立取证。[早期升级脚本](../tests/verify_upgrade_v012.py) 仅适用目标 v0.3.5 的历史验证。

在 Launcher 隔离 4.29.3 或 4.29.4 测试实例、数据目录和测试账号。先核对调用上限，使用合成身份与授权媒体。未经明确授权不触发真实付费调用或外发。记录版本、提交、日期与插件时区、平台、测试编号、前置配置、预期与实际、可复测的脱敏标识。不要上传原始日志、签名地址和身份数据。

### Windows 资源与离线回归

在上节的 SDK 环境中，从插件父目录运行。每轮使用新目录。安装包在各自解包父目录执行，先从同一审查版本复制外部 tests。测试进程专用的 [sitecustomize](../tests/offline/sitecustomize.py) 只加到该进程的 PYTHONPATH，勿写入 Launcher 或系统设置。以下示例沿用已配置好的 Python、FFmpeg 和 FFprobe。

```powershell
$root = (Get-Location).Path
$tests = Join-Path $root 'astrbot_plugin_fiyu_core/tests'
$env:PYTHONPATH = "$tests/offline;$root"
$env:PYTHONUTF8 = '1'
foreach ($round in 1, 2) {
    $work = New-Item -ItemType Directory -Path (Join-Path $root ([guid]::NewGuid().ToString()))
    $env:TMP = $env:TEMP = $env:TMPDIR = $work.FullName
    $env:ASTRBOT_ROOT = Join-Path $work 'astrbot'
    $log = Join-Path $work 'discover.log'
    python -B -m unittest discover -s $tests -p 'test_*.py' -v *> $log
    $code = $LASTEXITCODE
    "exit=$code" | Add-Content $log
    $audit = Select-String -Path $log -Pattern '^offline audit mock=6 loopback=\d+ blocked=0$'
    $issues = Select-String -Path $log -Pattern 'offline blocked|ResourceWarning|unclosed |never awaited|Task was destroyed|skipped='
    if ($code -or !$audit -or $issues) { throw "检查第 $round 轮日志 $log" }
}
```

- **TEST-02**　先跑 [连接与配置专项](../tests/test_resource_lifecycle.py)。保留真实连接强引用，离开上下文后执行 SQL 必须报告已关闭。另开连接检查提交、拒绝、异常回滚和取消。核对初始化失败、快照读取和原始临时目录清理。写入与恢复分别注入失败，保留配置原字节、修订和备份。成功恢复后重读配置比较内容。按下节执行旧库、整包升级及回退。
- **TEST-03**　先跑 [网络与停机专项](../tests/test_offline_network.py) 和 [媒体生命周期](../tests/test_media_lifecycle.py)。重启用例将当日检查设为已到期，保留 Engine 调度。仅六个指定 GET 经[测试传输](../tests/offline_http.py)转到本地临时端口。空样本成功，其他来源受控返回 503。检查请求集合、服务端接收、响应、会话、连接器、配额线程和共享任务。回放时保持相同隔离路径，核对每轮六个模拟请求。
- **计数边界**　mock 只计上述路由转发，其他内存桩不计。loopback 为 Python 回环连接事件，含事件循环自身通信。blocked 为非回环解析或连接等拦截事件，含 Windows 异步直连检查。即使业务捕获错误，出现拦截、缺少汇总或资源告警也须核查。隔离自测用独立计数器模拟拒绝，不触网。该钩子只覆盖启用它的解释器，不能证明浏览器、独立子进程或原生库的全机流量。检查警告可对小范围追加 `-W always::ResourceWarning -X tracemalloc=5`，另存证据，不替代原始 discover。历史警告需依据分配栈归因。

### RC1 冻结验收复现

先对照 [Windows 实机单](WINDOWS-RC1.md)，离线只在隔离目录执行。普通磁盘先独占运行一次完整 discover，指定全新 TMPDIR，记录挂载类型、可用字节、时间、CPU 配额、Python、SQLite、SDK、首个退出码和失败堆栈。不要用管道最后一项替代测试进程退出码。内存文件系统用独立 tmpfs 临时目录，沿用同一解释器和真实 SQLite。两个 SDK 各自在临时目录用 _PluginUpdater.validate_plugin_archive 校验副本、_extract_plugin_archive 解包，加入外部 tests 副本，从临时父目录 discover，核对实际导入路径。没有 SDK 跳过项才算通过。另跑本页 WebUI 全组、专项和 TEST-01。

在插件仓库根目录执行下例。old、rc 为本地可信完整 ZIP 的绝对路径，base 为待验证部署提交。ZIP 内应只有 astrbot_plugin_fiyu_core 单根目录。保留每个执行环境的标准错误，失败先分析首个差异。跨包检查不连接现有数据库。

```sh
set -e
base=88beb36
work=$(mktemp -d)
mkdir -p "$work/source/astrbot_plugin_fiyu_core"
git archive --output="$work/tree.tar" "$base"
tar xf "$work/tree.tar" -C "$work/source/astrbot_plugin_fiyu_core"
python -m zipfile -e "$rc" "$work/package"
python -B tests/verify_rc1.py "$old" "$rc"
for tree in source package
do
    export PYTHONPATH="$work/$tree"
    for scenario in turns delivery media
    do
        PYTHONHASHSEED=31405 python -B tests/replay_rc1.py "$scenario" --rounds 20 >"$work/$tree.$scenario"
    done
    PYTHONHASHSEED=31405 python -B tests/test_reply_requests.py >"$work/$tree.requests"
    python -B tests/replay_reply_policy.py >"$work/$tree.policy"
    python -B tests/verify_store_upgrades.py >"$work/$tree.schema"
    python -B tests/replay_store.py --rounds 20 >"$work/$tree.store"
    PYTHONHASHSEED=31407 python -B tests/replay_dota.py --rounds 5 >"$work/$tree.dota"
done
for trace in turns delivery media requests policy schema store dota
do
    cmp "$work/source.$trace" "$work/package.$trace"
    wc -lc "$work/source.$trace"
    sha256sum "$work/source.$trace"
done
```

- [跨包验证](../tests/verify_rc1.py) 用 0.3.13 和 0.3.14 各自代码分进程读写，检查配置、身份、记忆、历史、用量、附件、合成快照和本地配额。模拟同步经过真实本地预留，手工预留另用 example.invalid 标识，核对完整顺序与各自条数。恢复目录先比较每个文件，再打开数据库验证。旧包回读只用于隔离测试。早期 verify_upgrade_v012.py 固定断言目标为 0.3.5，不能用来判定 Schema 7，按下方旧库矩阵验证。
- [异步固定时钟入口](../tests/replay_rc1.py) 直接调用原用例及其快照断言。固定应用时间 1800000000、全局随机和各 Engine 初始种子 31405。夹具的局部时钟推进与发送种子 31406 优先，事件循环、monotonic、线程和超时均真实运行。R3、决策、Store 与 Dota 沿用各自下文规则。
- R2 到 CHAT-08 的分类器应用 b1096f1 与 37cec56 两个对应提交。另对比 CHAT-08 与 RC1，后者额外的 SessionState.inflight 是集合，按回放器 default=list 编码。必须先逐批断言该值为 [] 才能移除此新增键，其他字段全等。RC1 源码与包直接 cmp，不消除任何额外差异。
- Dota 自动/手动竞争以 Event 保持自动任务在名单请求处暂停，手动任务仍须等待同步锁。公开端点的模拟请求等名单返回才继续，防止配额线程和恢复事件争先造成轨迹漂移。保留请求计数、超时、锁、状态及原数组顺序比较，另断言名单先于公开端点。该先后仅约束夹具，生产同步仍并发。

### UI-27 配置页交互规范

在仓库根目录执行。使用独立测试环境的 Node、jsdom、Playwright 与 Chromium。测试脚本使用临时回环服务和合成桥接。指定可导入项目的 Python 以及本机 Chromium 路径，JS 依赖放在测试环境，不随插件打包。预览只含合成数据，重新加载预览会重置模拟配置。验证保存后重载使用有持久化模拟响应的 test_dashboard.cjs。

```sh
set -e
export PYTHONDONTWRITEBYTECODE=1
export FIYU_TEST_PYTHON="$(command -v python)"
export FIYU_CHROMIUM="$(command -v chromium)"
out=$(mktemp -d)
"$FIYU_TEST_PYTHON" tests/build_webui_preview.py "$out/preview.html"
for script in tests/test_*.cjs
do
    node "$script"
done
```

1. 用全新浏览器上下文、空本地偏好及空宿主偏好打开配置中心。列表默认选「对话与回复」，当前 Schema 对应 8 个子导航按钮。具体分类只显示相应配置与匹配的分区。点子导航后核对当前高亮、标题与工具栏的相对位置。
2. 「全部模块」显示各组非旧版字段与所选后端适用子字段，子导航为空且隐藏。切回具体分类恢复导航。用 [jsdom](../tests/test_dashboard_dom.cjs) 将实际键集合与后端 SCHEMA 按上述可见规则逐项比较。另测后端切换后各自草稿。
3. 表单过滤始终服从当前分类。输入「记忆」时不在「对话与回复」中要求 models.memory_provider。保持查询切至「全部模块」后必须找到它。选「记忆与学习」后用 ordinary_days 定位 memory.ordinary_days。无匹配时表单和建议分别显示空态。清空查询应恢复当前分类的完整字段集合。
4. 列表搜索建议跨分类。用可控时钟在失焦后立即重新聚焦并输入新关键词，执行上次失焦的关闭时限后，新建议和 aria-expanded 必须保持打开。再次真正离开搜索框时应正常关闭。用「记忆提取模型 Provider ID」或 models.memory_provider，经点击及键盘选择，切至「模型、预算与日志」，清空搜索，核对目标字段高亮并在视口内。复合项「语音合成」定位到对应小节。以 AstrBot 作为语音合成后端时，选择 media.tts.native_voice 应定位 media.tts.backend 开关，不能自动切换后端或污染草稿。处理流程弹窗内的搜索仍限定在当前模块。
5. 搜索后编辑字段，切换分类、清空、跨模块定位及列表与处理流程切换均保留未保存草稿。隐藏无效字段也必须阻止提交。模拟保存拒绝，确认运行配置不变、草稿与修订号保留、按钮恢复。用户再次提交后核对请求与重载值，未编辑字段不变。独立密钥框只输入合成标记，检查密码类型、空初值、关闭清空和配置不回显。
6. [主页面](../tests/test_dashboard.cjs)和[预览](../tests/test_preview_browser.cjs)覆盖桌面、短窗口、390×844 移动视口，无横向溢出。无提交弹窗用右上角关闭按钮，提交弹窗保留取消与保存。主表单限定在 #page，避免命中隐藏弹窗残留控件。完整执行 test_identity_dashboard、test_preview、test_v036_dashboard、test_v038_dashboard、test_v039_dashboard，覆盖既有导航、总览、预设、管理页、日志与用量。T-06 仍需实际 AstrBot 嵌入环境验收。

### REF-07 存储行为回放

在 R5-A 仓库根目录运行。用同一 Python 和 SQLite 版本、同一份[回放器](../tests/replay_store.py)和[临时库夹具](../tests/test_store_replay.py)加载两个独立源码树。仅在临时合成库建故障触发器。

```sh
set -e
work=$(mktemp -d)
for rev in feea5ee HEAD
do
    dir="$work/$rev/astrbot_plugin_fiyu_core"
    mkdir -p "$dir"
    git archive "$rev" | tar -x -C "$dir"
    PYTHONPATH="$work/$rev" python -B tests/verify_store_upgrades.py > "$work/$rev-upgrades.jsonl"
    PYTHONPATH="$work/$rev" python -B tests/replay_store.py --rounds 20 > "$work/$rev.jsonl"
done
cmp "$work/feea5ee-upgrades.jsonl" "$work/HEAD-upgrades.jsonl"
cmp "$work/feea5ee.jsonl" "$work/HEAD.jsonl"
sha256sum "$work/"*.jsonl
```

- 每轮每例新建临时库与事件循环。固定 time.time 为 1750000000 秒，使用合成标识，自增序号和确定性身份 ID 保留。随机备份目录名、路径、耗时不入快照。只按键排序 JSON，方法返回列表维持原顺序。原始全表扫描无顺序契约，按行 repr 排序，保存行数与 SHA-256。双会话并发先核对每条胜出记录的会话与实际 seq，跨轮比较键集合、序号集合、计数和各表行数，不固定线程赢家。
- [旧库矩阵](../tests/verify_store_upgrades.py)从合成记录按版本移除附件表、认知字段、目录、身份或引用结构，分别设 user_version 1～6。比较升级前后库摘要、恢复备份及二次升级结果。这些是迁移分支夹具，未还原每个历史发行包。
- 对照 sqlite_master 的表和索引定义、table_info、foreign_key_list、index_list、index_xinfo、user_version 和所有表内容，排除注入的触发器。每次快照要求 quick_check 为 ok、foreign_key_check 为空。确认 Schema 6 缺 chat_assets 时备份库和配置可恢复，恢复后再升级结果相同。未知版本拒绝且不改库。重启处理失败应连同建表与版本号一起回滚。
- 在身份成员、消息、事件、绑定修订、记忆引用和完成位、编辑、向量维度、表达完成位、私聊用量、媒体结算和清理注入 ABORT，核对 IntegrityError、整库前后相等和撤销触发器后的操作。用独立连接在 seq 公布时核对已提交记录和锁占用。外部 BEGIN IMMEDIATE 阻塞写入时取消等待方，解除竞争后核实写线程完成，重投不重复计数。
- 另用前一版完整 ZIP 和新版 ZIP 分别在隔离进程打开合成数据目录。旧包写入后停机复制快照，新包打开、切回旧包、旧包恢复快照，逐次比对配置、Schema、索引、sessions、people、messages、memories、daily_events、usage、kv，增加 integrity_check。保留旧版本升级、CHAT-09、CHAT-10 和媒体生命周期专项。

### REF-07 Dota 行为回放

从 R5-B 仓库根目录用相同的[回放器](../tests/replay_dota.py)和[特征测试](../tests/test_dota_replay.py)加载两棵独立源码树。使用合成名单、对抗矩阵、分段与周统计、历史版本及本地配额库。HTTP 客户端替换为内存响应，知识查询复用 test_v023 的模拟 Valve 端点。禁止指向生产目录或真实接口。

```sh
set -e
work=$(mktemp -d)
for rev in 9505d9a HEAD
do
    dir="$work/$rev/astrbot_plugin_fiyu_core"
    mkdir -p "$dir"
    git archive "$rev" | tar -x -C "$dir"
    PYTHONPATH="$work/$rev" PYTHONHASHSEED=31407 python -B tests/replay_dota.py --rounds 5 > "$work/$rev.jsonl"
done
cmp "$work/9505d9a.jsonl" "$work/HEAD.jsonl"
sha256sum "$work/"*.jsonl
```

- 每轮使用新事件循环和临时目录。固定 time.time 到 2026-11-25 22:00:00 +08:00，按场景推进 29、1 或 60 秒，固定哈希种子避免集合遍历顺序漂移。按键输出 JSON，保留数组顺序、日期、精度、请求参数、失败原因和配额预留行序。随机目录只比较相对路径，JSON 文件按原字节计算 SHA-256。缓存签名保留来源、文件名、大小与快照日期，不比较临时绝对路径和文件系统修改时刻。SQLite 对照逻辑记录和窗口，排除页布局。任务编号、日志及耗时不进入结果。
- 检查别名和图纸、技能歧义、总体与段位、样本门槛、并列、零样本、双向排序、日趋势与原始周索引、对阵与分路、资料和版本差异、截断及来源。旧目录不得被写入。损坏的最新文件允许按原规则回退，显式日期不可换日。
- 用 Event 控制手动同步碰上自动同步、取消后重启、后台占用配额期间的前台查询。模拟无效 JSON、结构错误、超时、429 与单文件替换失败。对照各来源独立退避、保留旧快照、手动恢复、缓存命中与过期。
- 完整回归还要覆盖知识同步中断与恢复、职业样本、限流、历史配对缺失、工具路由和输出。用前后两个安装包在独立进程中读写同一合成目录，核对旧包能读新快照和配额，恢复旧备份后结果一致。真实来源与客户端按 R-11 单独验收。

### 引擎重构的离线对照

- 先在基线和目标版本使用相同解释器、SDK 和配置。用上面的 discover 命令把匹配模式换成 `test_v0314_refactor.py` 或 `test_astrbot4293.py` 可单独排查。前者使用 FakeHost 和临时数据库，后者需真实 SDK，余额读取仍模拟。完整回归保留所有测试。
- [行为特征测试](../tests/test_v0314_refactor.py) 从 core.engine 导入类型，检查独立容器、队列容量、事件与轮次。用可控时间比较检查到期与过期边界、强制查询、草稿试读、指纹变更、提醒冷却和恢复。并发时只执行一次查询，取消后可再次获取锁。
- 记录启动顺序，分别驱动维护、学习和外部循环。模拟时钟、异常、取消、开关、前台忙碌和到期条件，核对清理结果与任务顺序。用[真实 SDK 组](../tests/test_astrbot4293.py)并发初始化插件，核对四个受管任务、管理页试读和检查争锁、停机后的任务集合。
- 有 jsdom、Playwright 和 Chromium 时，在插件目录逐个运行 `tests/*.cjs`，保留每项退出码和首个失败点。独立预览按 [README](../README.md) 构建。遇到分类或搜索差异，核对初始分类、偏好和脚本操作顺序，保留前后对照。
- 安装包用匹配版本的 AstrBot 在临时目录校验并解包副本，用解包后的模块复跑两组测试。按 R-02 以旧包写合成数据，升级副本并执行 SQLite quick_check，再单独恢复升级前的快照。检查版本、主库 user_version、配置、权限、身份、记忆、用量和余额状态。

### 回复策略的独立测试与批次回放

从插件父目录执行下列命令。第一组只用标准库，构造最小会话、候选和已解析的判断，注入时间戳、单调时钟和随机采样值。第二组以合成数据和模拟服务检查 Engine 的两次过滤、视觉等待、决策用量和提交状态。

```sh
python -B -S -m unittest discover -s astrbot_plugin_fiyu_core/tests -p 'test_reply_policy.py' -v
python -B -m unittest discover -s astrbot_plugin_fiyu_core/tests -p 'test_v0314_decisions.py' -v
```

从插件仓库根目录执行以下命令，复核 R2 拆分前后的行为。取两个版本相同的测试脚本和样本，分别从临时副本加载插件。使用同一 Python 环境，输出放在仓库外。后续比较其他重构时按实际基线替换提交。

```sh
out=$(mktemp -d)
for rev in d599198 b1096f1
do
    mkdir -p "$out/$rev/astrbot_plugin_fiyu_core"
    git archive "$rev" | tar -x -C "$out/$rev/astrbot_plugin_fiyu_core"
    PYTHONPATH="$out/$rev" python -B tests/replay_reply_policy.py > "$out/$rev.jsonl" || exit 1
done
wc -l "$out/d599198.jsonl" "$out/b1096f1.jsonl"
cmp "$out/d599198.jsonl" "$out/b1096f1.jsonl"
```

[回放脚本](../tests/replay_reply_policy.py) 用种子 31404 生成 2048 批，每批按编号重置引擎随机数，模拟视觉与模型的等待。两份结果应各有 2048 行。行为保持型重构要求逐行一致。差异按 case 核对本地过滤原因、提交给判断模型的内容、入选编号和直接性、计数事件、消息字段、会话状态与下次随机值。脚本以假服务代替实际模型、发送和事件落库，真实宿主与客户端仍按 R-01、R-03、R-04 复验。

### CHAT-08 自然接话计时

在仓库根目录用同一套脚本比较合并 R2 的 main 与修复版本。HEAD 应指向 CHAT-08，后续复查时改成对应提交。R2 样本独立初始化，只有通用 last_reply，密度队列也单独生成，无法据此还原上次自然接话。默认场景将新时钟留空，另做两组对照。

```sh
out=$(mktemp -d)
for rev in b1096f1 HEAD
do
    mkdir -p "$out/$rev/astrbot_plugin_fiyu_core"
    git archive "$rev" | tar -x -C "$out/$rev/astrbot_plugin_fiyu_core"
done
PYTHONPATH="$out/b1096f1" python -B tests/replay_reply_policy.py > "$out/before.jsonl"
PYTHONPATH="$out/HEAD" python -B tests/replay_reply_policy.py > "$out/after.jsonl"
PYTHONPATH="$out/b1096f1" python -B tests/replay_reply_policy.py --control no-gap > "$out/no-gap.jsonl"
PYTHONPATH="$out/HEAD" python -B tests/replay_reply_policy.py --control prior-ordinary > "$out/prior-ordinary.jsonl"
python -B tests/compare_chat08.py "$out"
```

[差异分类](../tests/compare_chat08.py)逐批检查编号、普通文本提交与新时间戳，并比对全部原有字段。修复版无自然接话历史时应与只把 R2 间隔设为 0 的对照一致。将修复版的上次回复标为自然接话时应复现 R2。行为变化必须从 R2 的 ordinary_gap 开始，区分初检、复检以及放行后的静默、过滤和模拟提交。模拟媒体分支直接调用媒体记账，不能据此推断真实媒体授权或实际发送量。

[连续会话测试](../tests/test_v0314_decisions.py)补充跨轮验证。实机按 T-04 在新会话分别 @ 或明确点名，随后发送普通话题，核对过滤原因。首次自然接话成功后，在截止前再点名、@ 和发普通消息。直接应答应保留原截止时间，普通消息仍受间隔限制。到达边界时检查其他规则和成功后再次计时。复测等待提示、无提交、部分提交、打断、语音、图片和媒体分析，记录最后确认段和客户端实收情况。通过间隔检查仍可能因其他规则静默。

### REF-05 主模型请求对照

从仓库根目录运行。固定同一解释器、依赖、时区和测试脚本。下例以合并 CHAT-08 的 main 为基线。复核历史 R3 时把 HEAD 替换为相应提交，后续重构则同时替换基线。临时目录只保存合成数据。

```sh
set -e
out=$(mktemp -d)
for rev in 37cec56 HEAD
do
    mkdir -p "$out/$rev/astrbot_plugin_fiyu_core"
    git archive "$rev" | tar -x -C "$out/$rev/astrbot_plugin_fiyu_core"
    PYTHONPATH="$out/$rev" PYTHONHASHSEED=31405 python -B tests/test_reply_requests.py > "$out/$rev.requests"
    PYTHONPATH="$out/$rev" python -B tests/replay_reply_policy.py > "$out/$rev.decisions"
done
cmp "$out/37cec56.requests" "$out/HEAD.requests"
cmp "$out/37cec56.decisions" "$out/HEAD.decisions"
sha256sum "$out"/*.requests "$out"/*.decisions
PYTHONPATH="$out/HEAD" python -B -S -m unittest discover -s tests -p 'test_reply_context.py' -v
PYTHONPATH="$out/HEAD" python -B -m unittest discover -s tests -p 'test_reply_requests.py' -v
```

[独立构建测试](../tests/test_reply_context.py)用最小消息和注入的历史渲染函数，标准库环境可运行。[请求快照](../tests/test_reply_requests.py)经过真实的 Engine、ToolPlan、ReplyService 和 ModelGateway，在模拟宿主 generate 的入口立即复制每轮参数，避免共享列表追加结果后污染旧请求。测试复用实际 transcript 和工具定义。记忆、视觉、研究、查询、工具执行、发送及预算预留与记账使用模拟结果，真实预算实现另跑 R-06 和完整回归。

- 时间戳固定为 1800000000，使用插件默认时区。引擎抽样和等待提示选择使用种子 31405。工具调用 ID、身份、素材、服务输出和用量由样本给定。用量记录不比较单调时钟耗时。临时路径、事件对象、日志追踪标识不进入请求。实际传给模拟宿主的字段全部保留。
- 每行一个场景，按原键顺序写紧凑 UTF-8 JSON。Prompt 和 System 保持字符串原样，不排序、不去空白、不替换分隔符。逐字节比较 Provider、两段正文、示例角色和次序、工具定义、历史结果、图像参数、强制工具标志以及模拟输出和计量事件。差异先按 case 和请求序号定位，再核对权限、历史截断、默认分支和重试路径。
- 同时重跑决策回放与 CHAT-08 连续会话测试。R3 对合并后的 CHAT-08 要求零差异。实际宿主协议、外部服务和账单按 R-05、R-06、Q01～03 另验。

### TOOL-02 成本与发现回放

用同一版[场景](../tests/s2scenarios.py)、[回放器](../tests/replay_tool_cost.py)及[合并脚本](../tests/compare_tool_cost.py)比较两个部署树。基线取 `5281002`，候选取本次审查头。各树放在独立目录下的 astrbot_plugin_fiyu_core。不要把两份插件父目录同时放进搜索路径。Windows 从候选插件父目录运行，`$before` 和 `$after` 指向各自的插件父目录。使用上文相同 SDK 和隔离环境。

```powershell
$tests = Join-Path $after 'astrbot_plugin_fiyu_core/tests'
$env:PYTHONUTF8 = '1'
$env:PYTHONHASHSEED = '31405'
$out = (New-Item -ItemType Directory -Path ([guid]::NewGuid().ToString())).FullName
foreach ($run in 'old1','new1','new2','old2','old3','new3') {
    $root = if ($run.StartsWith('old')) { $before } else { $after }
    $env:PYTHONPATH = "$tests/offline;$root;$tests"
    $env:TEMP = $env:TMP = $env:TMPDIR = (New-Item -ItemType Directory "$out/$run").FullName
    $env:ASTRBOT_ROOT = "$env:TEMP/astrbot"
    python -P -B "$tests/replay_tool_cost.py" > "$out/$run.csv" 2> "$out/$run.err"
    if ($LASTEXITCODE -or !(Select-String -Quiet -Path "$out/$run.err" -Pattern '^offline audit mock=0 loopback=\d+ blocked=0$')) { throw $run }
}
python -P -B "$tests/compare_tool_cost.py" $out "$out/old1.csv" "$out/old2.csv" "$out/old3.csv" --after "$out/new1.csv" "$out/new2.csv" "$out/new3.csv"
```

- requests.csv 按版本、场景、请求序号列出授权后实际送给 FakeHost 的规格。scenarios.csv 对同场景求和，first_tools 只看首个主请求。request=0 为预算拒绝，无模型输入。整轮执行数、展开数、模拟出站、网页缓存及耗时仅在首行登记。executed 统计通过 Router 校验并进入 _call 的调用，含专用预查。expanded 统计成功发现事件。mock_http 在 WebTransport.request 计数，含超时和回退。cache_miss 按未命中的逻辑读页或搜索计数，未调用为零。缓存预热不计入追问，跨域、跨会话、屏蔽及预算另验 R-05、R-06。
- 输入按字段独立估算。每个 U+2E80～U+9FFF 码位权重 2，其他码位合计除 3 向上取整，沿用 util.conservative_tokens 的权重，不给各字段重复加预留常数。system 从 CHAT_RULES 开始含系统行为和领域规则。persona 包含此前的人格、额外约束、示例和行为数据。history 含原 chat 中的当前消息，question 另计重复的目标字段。memory 含关系、事实、表达和研究。tools 含参数 Schema，results 含视觉、预取和多轮结果。其余为 fixed。以紧凑 JSON 逐字段计，协议包装有误差。repeat_subset 仅计同轮中同名且整段完全相同的字段，已含在输入中。output_est 基于脚本回复及工具调用对象。reserve_attempt 为 Gateway 给 _reserve 的数值，含输出余量和拒绝尝试。供应商 Token、前缀缓存和实付金额均未知。
- 测量范围为 _model_reply 入口到首个模拟文本应答、方法返回。计时取三次中位数，任何非时间字段不一致即失败。固定目标、历史及模拟数据，真实运行 Prompt、发现、参数校验、查询、网页缓存和请求组装。跳过接话及真实视觉、知识、记忆、Dota 后端，生成、用量和预留结果均为桩。测试不衡量自然语言正确率、视觉模型费用、QQ 首条或 SDK 最终序列化字节。安全隔离以原始 discover 和网络审计为准。
- 对照 Q01 的 gpu、steam、reddit、video、opus、pin 和[第三轮](archive/releases/RELEASE-0.3.14.md)的 build、farm、patch、versus、source。各题独立注入前文或缓存，属于等价场景。pin 在视频后插入图文，cached、incomplete、conflict 分别检查域名、缺项和多个候选。含协议的 URL 可能在正文被替换为占位符，须核实域名和候选上下文是否真的可见。不能仅据命中判定答案正确。
- 对照 [成本特征](../tests/test_tool_cost.py)和[路由专项](../tests/test_tool_routing.py)。普通聊天只见发现入口，无额外模型或 HTTP。未授权、记忆、纯图片与禁网时检查预取、规格、可展开枚举和执行四层。检查错误类别、重复、取消、预算、超时和授权收窄。原 REF-05 快照保留全工具模式，另用本回放核对按需路径。

#### TOOL-02 外查准入与禁网

在上述离线环境中使用相同的候选测试目录和三个隔离插件父目录。先分别跑 [来源探针](../tests/replay_source_limits.py) 和 [专项](../tests/test_source_limits.py)。探针只改变合成输入，不把新题加入原始成本集合。Windows 示例沿用本节的 $tests 和 $out，$root 每次只指向一棵待验证树，$tag 取唯一标签。为每个解释器另设独立的临时目录和 ASTRBOT_ROOT。

```powershell
$env:PYTHONPATH = "$tests/offline;$root;$tests"
python -P -B "$tests/replay_source_limits.py" > "$out/$tag.jsonl" 2> "$out/$tag.err"
if ($LASTEXITCODE) { throw $tag }
python -P -B "$tests/test_source_limits.py" 2> "$out/$tag-tests.err"
if ($LASTEXITCODE) { throw $tag }
```

- 对照原始 46 题时分别对每树的三次记录调用 compare_tool_cost.load 及 by_case，按 case 连接。检查每树的非时间字段稳定，普通聊天只留发现入口，不为准入增加往返。新探针另按 case 比较 http 中的供应商、操作、完整合成查询词或网址与辅助次数。trace.prefer_dota 缺失表示未进入普通 prepare。
- 新专项覆盖上下文开关、强制查询信号、伪造调用、扩展、失败回退、空记忆、补充轮、撤权与取消。私人及禁网问题要求传输与网页辅助均为空。明确混合查询只接受可独立核对的目标，逐个检查回退参数。合成标记不得进入查询辅助或网页传输。仅有工具列表或最终回答不足以证明无外发。
- 保留原始失败输出。反向运行旧实现预期触发断言，按样本分析，不能作为候选通过证据。逐进程核对 offline audit 和未关闭资源告警，回环数含事件循环自唤醒。视频基础字段与置顶评论分别按配置中的基础和深度路线核对。

#### TOOL-02 独立表达和参数来源

在修改生产代码前固定 [已知与未见两组预期](../tests/replay_admission.py)。使用同一测试目录，依次将上节 $root 指向各自独立的旧树和候选树，每个进程重建临时目录、ASTRBOT_ROOT 和离线审计环境。

```powershell
$env:PYTHONPATH = "$tests/offline;$root;$tests"
python -P -B "$tests/replay_admission.py" > "$out/$tag-admission.jsonl" 2> "$out/$tag-admission.err"
if ($LASTEXITCODE) { throw $tag }
python -P -B "$tests/test_admission.py" 2> "$out/$tag-admission-tests.err"
if ($LASTEXITCODE) { throw $tag }
```

- 探针本身输出观测值，退出零不能替代断言。分开汇总 known 与 unseen 的 ok、exposed、http 和 aux，核对所有 provider、operation、参数、回退顺序、helper_inputs、offered、discoverable、executed 与 expanded。随机标记先检查再替换成占位符。普通网页桩缺项应按配置使用同一 URL 连续读页，视频基础信息走专用读取。
- [定向回归](../tests/test_admission.py) 同时检查短片段、空格、标点、改写、截断、历史字段、混合顺序、同用户撤权和换人、重排、超时、取消、缓存时效、工具开关、预算、信号与领域工具。发出一次后撤权，后续请求应为零，首次调用仍计入传输。重跑原来源、成本、发现、主模型请求和多人领域追问用例。单独核对合成授权边界和实际出站，普通回复模型看到本地上下文不等于搜索外发。

### REF-06 接入与合批边界

从插件父目录运行 `python -B -m unittest discover -s astrbot_plugin_fiyu_core/tests -p 'test_v0314_ingress.py' -v`。将同一份[接入特征测试](../tests/test_v0314_ingress.py)用于前后两版，保留真实临时 SQLite、on_event、worker 和 _run_batch。在 _handle_batch 处记录取批结果，目标选择与模型调用另用决策回放及 TEST-01 核对。

- 无屏障并发投递两个群，每群 8 个外部编号，各投两次。允许批数不同，按会话和外部编号比较消费多重集。核对入库、接收计数、群流量、批内顺序、批尾身份和任务回收。
- 故意延迟首条入库后的返回，让后写消息先入队。同批用例在 worker 取批前同步，核对 last_arrival、按 seq 排序、发送者与追踪轮次。分别在最后一批处理时和正常退出后投递，检查任务复用与替换。
- 可控时钟核对普通和关注窗口、总等待与满批立即取出。满队时区分拒收普通消息、替换最早可淘汰项和全受保护时直接请求替换队首。只入库的消息不计入预期消费集。另核对重排、停止、重复附件与私聊限频先后关系。
- 分别注入入库及计数异常，核对事务回滚和恢复后的去重。取消等待中的 worker 后，未取出的消息由后续入队重新触发。停机则按原生命周期清空会话和受管任务。

### REF-06 轮次与取消回放

跨时段比较前先核对夹具时钟。test_shutdown_during_generation 没有供应商用量回执，input_other 采用包含 social_energy 文本的输入估算。personality.baseline 会随时段改变。若与历史归档不同，保留全部用量字段，在同一时段重跑两树，再用 unittest.mock.patch 固定 time.time 到同一日期的 03:00 和 14:00（插件时区）分别比对两树。不要删除估算字段。

在插件根目录对照 CHAT-09 合并点和目标提交。两次使用同一份[回放程序](../tests/replay_turns.py)和[轮次夹具](../tests/test_turn_control.py)，每个用例重新创建事件循环。脚本只选择两版共用的 TurnTests 和 RaceTests。新模块的所有权和开关单测另随全量回归运行。

```sh
set -e
out=$(mktemp -d)
for rev in b772c3e HEAD
do
    mkdir -p "$out/$rev/astrbot_plugin_fiyu_core"
    git archive "$rev" | tar -x -C "$out/$rev/astrbot_plugin_fiyu_core"
    PYTHONPATH="$out/$rev" python -B tests/replay_turns.py --rounds 20 > "$out/$rev.turns"
done
cmp "$out/b772c3e.turns" "$out/HEAD.turns"
```

- 使用临时 SQLite、真实入队、决策、工具循环和网关。通过 asyncio.Event 暂停决策返回、模拟宿主生成、工具效果落地、草稿返回和首段入库。等待上限只用于报告卡死。跨会话先确认两次请求均已发起，再分别放行。
- 固定合成消息与模型返回。按实际顺序记录批次、父轮次、深度、目标、批尾、打断原因、工具效果、发送对象和文本。查询提交计数、用量、失败和预估标记，检查预算预留清零、机器人历史、会话和残留任务。省略墙钟、耗时、随机机器人消息 ID 与任务地址，last_reply 只比较是否设置。SQL 汇总和 JSON 键排序，保留事件先后。
- 观察显式停止、连续纠正、重复投递、第三方插话、后到先入队、同一用户跨群并发、旧 worker 退出与替换。取消正在执行的工具、联网和媒体子任务或在模型期间停机，检查取消向上传播。已完成的记忆写入只提交一次，已确认的首段保留，后续段不发送。实机继续按 R-03、R-04、Q03 复核。

补充隔离实验可复用 test_two_live_sessions_stop_only_one 的双屏障。两群同一用户都在生成时直接取消第一群 worker 并等待其抛出 CancelledError。确认第一群 turn 释放，第二群 turn 对象不变且事件未置位。第一群投递普通消息，等待新 worker 退出，再放行第二群。只有第二群提交，记录两次模型请求、一次失败和一次成功，预算预留和任务均清零。

### REF-06 发送与媒体回放

复核历史 R4-C 时在 R4-C 合并点 `17bfc45` 的插件仓库根目录运行。用同一份[发送夹具](../tests/test_delivery.py)和[回放入口](../tests/replay_delivery.py)加载 CHAT-10 合并树与目标树，不复用模块缓存。两版均运行 20 轮，遇到断言失败、跳过或同场景轨迹漂移时脚本报错。另按上节运行轮次回放，基线替换成同一合并点。

```sh
set -e
out=$(mktemp -d)
for rev in 17bfc45 243da71
do
    mkdir -p "$out/$rev/astrbot_plugin_fiyu_core"
    git archive "$rev" | tar -x -C "$out/$rev/astrbot_plugin_fiyu_core"
    PYTHONPATH="$out/$rev" python -B "$out/17bfc45/astrbot_plugin_fiyu_core/tests/replay_delivery.py" --rounds 20 > "$out/$rev.delivery"
done
wc -l "$out"/*.delivery
cmp "$out/243da71.delivery" "$out/17bfc45.delivery"
```

- 文本和运行任务使用种子 31406、合成宿主及真实临时 SQLite。墙钟从 1800000000 起，每次适配器尝试推进 1 秒。用 Event 暂停首段返回、第二段执行或媒体供应商返回，避免猜测调度时间。记录计划段数、尝试与确认顺序、完整标记、历史、计数、互动、精力、关注、间隔、用量、任务和作业。忽略 UUID、日志耗时和对象地址。CHAT-11 复用轮次夹具的时钟归一化，额外记录等待来源和已收编号。
- 第二段拒绝、异常或抛出 TimeoutError 时仅首段被确认。撤权、禁用、取消与旧轮打断分别核对停止原因，不重复首段，不追加表情。在 messages 为机器人插入设置 ABORT 触发器，确认首段更新普通计时、无历史及段计数、整轮仍记 replied。
- 网页 status_ack 和正式回复交错时，检查段数和正式回复数分别累计。另验媒体 started 直接提示。图片和语音核对模拟 Delivery 与占位历史，视频观察核对转主模型时禁止媒体动作。运行时取消与停机分别核对已知用量和未知预估、预留清零。旧任务结束时，同一用户的新等待及同群另一人的运行任务应保留。
- CHAT-11 在停止前发布两张图等待，再发送无关图片，截获 _handle_batch 里的接续标记，禁止执行编辑。R4-C 夹具固定当时的误绑定，修复后按下节对照。另查 CHAT-12 时，在 schedule 返回后不让出事件循环，立即调用 Engine.stop，分别检查任务取消、active 登记和实际调用。
- 实机按 R-04、R-09、R-10 分开核对适配器确认、客户端实际收件和供应商用量。离线模拟超时无法判断平台最终是否送达。

### 媒体生命周期回放

在仓库根目录运行[生命周期回放](../tests/replay_media_lifecycle.py)。[场景](../tests/test_media_lifecycle.py)使用临时 SQLite、合成图片和音频、模拟视频预处理、供应商及适配器。用 Event、Future 固定暂停位置。每轮新建测试实例和事件循环，基于 R4-B 回放器比较同一场景的规范化结果。运行任务保留各供应商调用次数、投递尝试、文本、近期状态、原因及账本，排除运行时刻、路径与随机作业号。等待场景复用轮次轨迹或保存保留的来源序号。

```sh
set -e
out=$(mktemp -d)
PYTHONPATH=.. python -B tests/replay_media_lifecycle.py --rounds 20 > "$out/media.jsonl"
for rev in 17bfc45 HEAD
do
    mkdir -p "$out/$rev/astrbot_plugin_fiyu_core"
    git archive "$rev" | tar -x -C "$out/$rev/astrbot_plugin_fiyu_core"
    PYTHONPATH="$out/$rev" python -B "$out/$rev/astrbot_plugin_fiyu_core/tests/replay_delivery.py" --rounds 20 > "$out/$rev.jsonl"
done
python -B - "$out" <<'PY'
import json, pathlib, sys
root = pathlib.Path(sys.argv[1])
old, new = [(root / f"{ref}.jsonl").read_bytes().splitlines() for ref in ("17bfc45", "HEAD")]
assert len(old) == len(new) == 500
changed = 0
for a, b in zip(old, new):
    if a == b:
        continue
    before, x = json.loads(a)
    after, y = json.loads(b)
    assert before == after == "test_chat11_published_before_stop"
    assert x.pop("collected") == ["img-4-1"] and y.pop("collected") == []
    assert x == y
    changed += 1
assert changed == 20
PY
```

- **CHAT-11** 在主模型暂停时发补充并确认等待已发布，先停再发无关图片。另在部分收图、历史索引暂停、首次停止迟到、后继已替换和等待过期时复验。只撤销对应来源。通过真实入站检查其他会话与用户隔离，通过 active_turn 区分批尾和目标。
- **CHAT-12** 调度返回后不让出事件循环就停机，再次停机后启动同一实例。检查首次执行前和进入授权后取消、拒绝创建、创建抛错、同键后继替换。检查未接管协程关闭，近期记录至多一次，不产生额外预留和调用。
- **CHAT-13** 在授权结果交还前暂停，通过 on_event 依次独立测试“停”“取消画图”“停一下”。分别改变授权、禁用、等待对象、到期时间与轮次。旧请求不应登记、调用、提交或删除新等待。另在收集提示、预留后、改图来源复核、供应商执行和适配器调用时打断。未调用时零用量，已调用时保留明确回执或未知预估，已确认投递只记一次。检查所有预留清零。
- 继续复跑 CHAT-10 两组错序测试。实机按 T-04、T-05、R-04、R-10 分别记录本地取消、供应商回执、费用与客户端收件。

### RC 前媒体故障回归

从仓库根目录运行。复现旧行为时将 a05c70f 解到独立临时父目录，用该目录替换下方 PYTHONPATH 中的 ..，保留当前 tests。旧实现先单跑 test_vis05.CacheFaultTests.test_dual_fault_main_model 和 test_chat14.ImageAccountingTests.test_shutdown_second_pending。新实现运行全部场景，任何一轮失败都保留记录并停止。

```sh
set -e
export PYTHONPATH="..:tests"
for round in $(seq 1 20)
do
    python -B -m unittest test_vis05 test_chat14
done
```

- [VIS-05](../tests/test_vis05.py) 仅在临时库给 image_cache 加 BEFORE INSERT 触发器。按合成描述选择首项、中间项、末项或全部 ABORT。核对所有授权描述、顺序、独立成功行与告警数。两图直接请求同时拦截 chat_assets 的 vision 更新，检查主模型输入、实际回复、视觉调用及用量。另验 OCR 旧缓存、重复图片、跨轮命中、返回前撤权、诊断脱敏和取消。联跑 test_v027_vision、test_v030_ocr、test_chat09_vision 覆盖普通、主动观察及工具路径。
- [CHAT-14](../tests/test_chat14.py) 模拟生成 1～4 张图，用 Event 阻塞首图前、授权复核、投递与聚合写账。分别执行媒体取消、Task.cancel 和 Engine.stop。用户取消后仍获肯定回执的在途项计入确认。未返回、拒绝或抛出超时的项均不计入。确认 n 张时 sent_parts 为 n，n 大于零才有一条图片历史、一次直接回复和一次 replied。检查申请次数、供应商回报单位、预留归零、任务回收及近期状态。另用零宽限模拟写账一直不返回，检查超时诊断和写入协程退出，不要求虚构落库成功。
- 联跑生命周期和发送回放。实机按 T-05、R-10 分栏记录适配器确认、客户端收件、供应商账单。停机用正常插件关闭流程。进程强杀不适用协程收尾保证。

### VIS-06 单图多段描述

在插件根目录运行 `PYTHONPATH=..:tests python -B -m unittest test_vis06 test_v035.StructuredInputTests test_v027_vision test_v030_ocr test_chat09_vision test_vis05 test_v0311.WebRoutingTests`。对照旧实现时仅替换 PYTHONPATH 中的插件父目录，保留当前 [专项测试](../tests/test_vis06.py)。

- 模拟一图返回 8 条或 6 条 captions，按序合成一条，核对普通回复请求、工具 images、missing、历史描述和用量。聚焦复查不覆盖普通缓存。部分命中或重复图片以实际上传数为准。
- 对照无效 JSON、类型混杂、空段、不可用提示、裸多项数组、超长响应和多图数量不符。核对多图顺序及空位，不允许部分错写。模型已成功返回但解析失败仍保留一次调用，不补发。撤权不写入，取消向上传播，预算拒绝不请求供应商。
- 用模拟传输和合成图片检查网页单图、缓存复用和两图错数。实机对照 [T-05](WINDOWS-RC1.md)，记录工具有效结果，不能只看执行状态。

### CHAT-10 补充与停止的入队错序

从插件根目录运行[补充错序专项](../tests/test_chat10.py)。对照时两版使用当前夹具，将源码分别解到临时父目录。基线使用 R4-B 合并点，预期部分新断言失败。逐例保存模型顺序、工具次数、批次、发送目标与文本，禁止对失败用例单独重试。稳定性验证时两版都将下方 unittest 命令各执行 20 轮。

```sh
out=$(mktemp -d)
for rev in 25a0d95 HEAD
do
    mkdir -p "$out/$rev/astrbot_plugin_fiyu_core"
    git archive "$rev" | tar -x -C "$out/$rev/astrbot_plugin_fiyu_core"
    PYTHONPATH="$out/$rev:$PWD/tests" python -B -m unittest -v test_chat10
done
```

1. 用 asyncio.Event 暂停首个直接请求的模拟模型。补充消息使用真实临时 SQLite，在 Store.call 完成 ingest 后、把结果交还接入协程前暂停。等待同一发送者的停止处理结束，再依次放行补充和模型。核对 3 条历史、3 次接收、1 次主模型用量、零额外工具和提交。重复投递不重新计数。普通补充将抽样固定为 1，预期也不进入读空气。
2. 改变屏障，覆盖原 worker 退出、后继轮次运行、两轮均已停止、决策期逆序入队、连续纠正、重复停止、首段提交后、取消与停机。核对后继事件未被旧消息触发、已确认段保留、预算预留清零、会话登记与任务回收。
3. 反向延迟停止，验证序号更新的直接请求保留且不继承重排。分别改变用户、会话、序号下界、独立请求文本、补充开关和重排深度。暂停实际写入时用最终 seq 判定先后。提交前模拟事务回滚，核对登记释放及重投。
4. 上述两版另按 R4-B 手册运行轮次回放和 2048 批决策回放。跨 CHAT-10 对照决策时，先断言基线无 state.inflight 且新版每批该字段严格等于空数组，仅移除此新增字段，逐字节核对其余内容。同版对照保留完整字段。决策夹具直接调用 _handle_batch，不经过异步接入，错序行为由本专项验证。

### CHAT-10 重复停止与媒体发布边界

在插件根目录运行[重复停止专项](../tests/test_chat10_stops.py)，两版使用相同的当前夹具和真实临时 SQLite。下列命令记录每轮结果。旧提交预期出现新断言失败，保留首轮与其余各轮结果。修复版要求全部通过。原 24 项 test_chat10 另行完整运行。

```sh
out=$(mktemp -d)
for rev in 081320f HEAD
do
    mkdir -p "$out/$rev/astrbot_plugin_fiyu_core"
    git archive "$rev" | tar -x -C "$out/$rev/astrbot_plugin_fiyu_core"
    for i in $(seq 1 20)
    do
        PYTHONPATH="$out/$rev:$PWD/tests" python -B -m unittest -v test_chat10_stops > "$out/$rev-$i.log" 2>&1 || echo "$rev $i failed"
    done
done
```

- 暂停 seq1 的模型返回。seq2 “停”在真实提交后、接入恢复前暂停，seq3 为明确 @ 的“补充一下，是新版”。分别让 seq3 先入队或继续暂停。seq4 再次停止，确认立即设置事件且边界为 2，再恢复早停与补充。应仅给 seq3 提交一次新回复，原用量仍计入。对照正常顺序、三次倒序、决策期积压与跨轮退出。
- 停止候选在提交前回滚时，将异常返回也暂停，允许后续记录复用序号。禁止、其他发送者、已退出的取消登记均不提供边界。已经被采纳的有效停止随后取消或返回失败，仍须传播异常、保留边界并释放登记。
- 让较早或较晚的重复停止跨过后继轮次，确认后继事件和媒体等待未改动。后继轮次开始后才提交的有效停止应继续生效。
- 分别在补充入库后和历史素材索引中暂停。核对历史索引、实时缓存、等待对象身份和已收附件 ID。迟到消息不得创建等待、恢复旧等待、绑定旧附件或取消新任务。另按 CHAT-11 独立复核停止前就已发布的等待状态。

### CHAT-09 接收事务与附件故障恢复

从插件父目录运行 `python -B -m unittest discover -s astrbot_plugin_fiyu_core/tests -p 'test_chat09*.py' -v`。[专项](../tests/test_chat09.py)使用临时 SQLite、合成附件、真实 worker、模拟模型与适配器。触发器仅在各用例私有数据库创建。Store 每次操作新建连接，故障需跨连接生效。严禁在生产库注入故障。

1. 分别在 messages 插入、daily_events 的 received 插入及冲突更新时用 SQLite 触发器中止语句。核对消息与成员写入回滚、原计数不变、无新增群流量、链接、附件、worker、模型调用或发送。移除故障后并发重投同一 scope 和 ext_id，核对消息、计数、消费、模拟调用与提交各一次。
2. 在 chat_assets 的图片、语音和视频插入时逐一中止，再测试一条消息多个附件部分失败。核对索引成功集合、原始序号、引用来源、缓存权限、归档任务和真实取批。恢复后重投应被去重。禁用媒体、开放私聊访客和屏蔽发送者均不得借降级取得新权限。
3. 持续阻断语音索引或仅阻断说明更新。检查合成转写进入请求，转写、计量、模型、适配器均各一次。另测链接、表情候选、图片归档调度、流量和诊断写入故障。日志禁止含原始异常内容、路径和消息正文。
4. 用事件同步，在一条消息的第二个索引执行中取消 on_event。断言取消传播，释放并等待线程结束。允许已提交消息、接收计数及已完成索引保留，不允许半组附件进入本轮缓存、调度归档、入队或发送。再次投递仍去重。
5. 按[视觉专项](../tests/test_chat09_vision.py)在临时 chat_assets 上设置 BEFORE UPDATE 触发器，限定 `NEW.observation_type='vision'`，执行 `RAISE(ABORT, ...)`。保留成功的入站 INSERT。核对直接请求 vision → chat，普通群聊和主动观察 vision → judge → chat，读字请求 ocr → judge → chat。模型请求应包含真实模拟描述，适配器只收到预期回复，usage 中相应识别模块仅一次成功计费。
6. 跨轮复用同内容图片，第二轮不再请求视觉模型。两张图片只让第一条历史更新失败，第二条仍写入，原归档状态不变。经 inspect_image 工具核对结果与缺失编号，不额外调用 index。关闭历史、屏蔽来源、取消写入分别核对无写回、无越权和取消传播。检查 asset_caption_failed 的阶段和素材编号，禁止出现识别内容、异常原文及文件路径。

### TEST-01 合批时序和并行回归

两个原始用例要求所有相关消息处在同一批。[入队屏障](../tests/batch_sync.py)只用于单会话、无在途 worker 的夹具。消息逐条经过 on_event、真实临时库和入队流程。核对队列中的事件对象及顺序后放行原 worker，不手工构造批次。原有调用次数、寻址、识图复用、发送与静默断言全部保留。

| 场景 | 同批输入 | 跨窗口输入 | 模型调用顺序 |
|---|---|---|---|
| [第三方提及](../tests/test_v027_decision.py) | 普通发言和第三方提及同批，先前概率为零的样本不调用模型 | 50 ms 窗口，间隔至少 80 ms，两批各一条 | 同批 judge，跨窗 judge → judge |
| [重复图片](../tests/test_v027_vision.py) | 两图和提问同批，图像内容只识别一次，判断与回复共享描述 | 180 ms 窗口，首图后间隔至少 230 ms，第二张图与提问同批 | 同批 vision → judge → chat，跨窗 vision → judge → chat → vision → judge |

跨窗口用例让原 worker 使用真实单调时钟、等待和取批。先确认首次取批未提前，再投递后续消息。即使调度器唤醒晚于预期，也以已取批事件为界。首批模型调用结束后，只有后续输入尚未全部入队才等候屏障。首轮机器人回复可能占用数据库序号，按实际批次核对 new_ids。80 和 230 ms 是注入的消息间隔，不调整合批配置。保留 3 秒任务超时。

从插件父目录运行下列命令。每个进程使用独立的临时目录，每轮执行四个用例各一次，失败计入退出状态，不重试。先独立运行，再以四个进程并行。替换并发数时记录进程数、每个进程轮数和运行环境。

```sh
out=$(mktemp -d)
export PYTHONPATH="$PWD:$PWD/astrbot_plugin_fiyu_core/tests"
python -B -m trace_batch_timing --rounds 20 > "$out/solo.jsonl"
pids=""
for n in 1 2 3 4
do
    python -B -m trace_batch_timing --rounds 20 > "$out/parallel-$n.jsonl" 2> "$out/parallel-$n.log" &
    pids="$pids $!"
done
status=0
for pid in $pids
do
    wait "$pid" || status=1
done
wc -l "$out"/*.jsonl
test "$status" = 0
```

[时序记录器](../tests/trace_batch_timing.py)仅在单个测试期间包裹异步入口。每个 JSON 行标记用例、轮次和结果，events 以执行顺序记录相对毫秒数和任务编号。arrival 是进入 on_event，ingest_start 的 count_received 标记是否请求同事务计数，ingest_end 的 received_committed 标记新消息与计数均已提交。仅旧版独立计数会出现 received_count 事件，queued 的 enqueued_ms 取自入队后写入的 last_arrival。worker_enter、batch、model 和 worker_exit 分别标记原 worker 入口、取批后的实际组成、模拟宿主调用与任务结束。不记录正文、账号或模型内容。

idle_deadline_ms 按最近入队时刻与有效等待计算。max_wait_ms 为本批从开始等待起算的总上限时长。两者共同约束等待，达到容量也会提前取批。实际取批还受任务唤醒顺序影响。比较下一条消息的到达、实际入队和前批取批时刻，不能仅凭调用次数推断具体调度原因。诊断旧版时把该版插件父目录和该版 tests 依次放在 PYTHONPATH 前面，本版 tests 放最后，用 `python -B -m trace_batch_timing --same-only` 运行原有两项。

## 每次发布的核心检查

| 编号 | 操作 | 通过判据 |
|---|---|---|
| R-01 安装 | 新装并分别使用 off、observe、active。两人普通发言、真实 @、注册命令、私聊和未授权群 | off 不接管，observe 不发言且无自动学习，active 无双回，命令让行，未授权消息无越权工具 |
| R-02 数据 | 旧版写合成事实、昵称、用量和配置，按 [回退步骤](../README.md) 停机备份。升级后对照，再单独保存新数据并恢复旧包及原快照 | 版本、权限、关联和历史一致；Schema 6 升 7 有备份，7 到 7 不要求新快照；旧实例可重启且不混入新增记录 |
| R-03 群聊 | 合批、点名、第三方 @、跨成员关注、窗口结束、长间隔、戳一戳和静默。记录选中的目标与过滤原因 | 不把第三方请求当作自己被叫到。区分抽样未中、冷却、密度、普通间隔和硬上限。私聊无群聊措辞 |
| R-04 打断 | 长回复中同一人停止、补充、另一人插话，模拟一段失败和未完成表情 | 不重复已发段，非本人不取消，补充最多重排一次，未完整发送不追加表情 |
| R-05 权限 | 知识库、主动识图、媒体、转达逐项开关，任务中途撤权、取消或重启 | 核对注册、模型可见、实际调用和交付四层。无权时不执行；不确定投递不盲目重发 |
| R-06 预算 | 共享池、私聊总量、个人覆盖、模块次数分别设低，对照白名单限制和开放私聊，触发并发、失败与日界 | 检查已用、预留、释放、实际用量、辅助后台暂停及重启持久化。余额提醒按目标和冷却去重 |

## 日志诊断（v0.3.13）

按统计日筛 turn_id。用 message_seqs 对齐合批，message_seq 找目标，call_id 和 parent_call_id 区分调用。TOKEN/model_call 比较 input_other、cached、output、estimated、elapsed_ms；WEB/request 对实际请求。REPLY/submitted_to_adapter 与客户端收件分别核对。

| 编号 | 操作 | 预期 |
|---|---|---|
| LOG-01 | 让两条相关群消息合并，再触发一次读空气。进入「用量与日志 → 运行日志」，点击回复事件的轮次编号 | 可按轮次查到合批入站、选中的消息、读空气、工具路由、各模型调用与回复提交。`message_seq` 在目标和轮次锚点不同时保留原条目编号。 |
| LOG-02 | 在「日志与运维」启用公开查询诊断，复测「黑水基地」，随后重复相同查询并验证缓存 | 出站搜索词与实际供应商一致，排名与摘要可回看；`model_evidence` 对应具体主模型调用。复查 `followup` 的触发条件。缓存命中只有相应缓存事件，外部请求账本不多记。 |
| LOG-03 | 图片先到和文字先到各发送一次「分析下图片」。再用缺图、不可读文件和已有观察缓存复测 | 依据 `asset_ids` 查入站、关联、前台下载、后台归档和复查。对照 `response_shape` 与 `image_summary` 区分空、格式错误、真实观察与复用。记录任何没有关联或重复下载的样本，供后续看图版本修复。 |
| LOG-04 | 关闭开关后重复公开查询，再开启开关在白名单私聊做一次同类测试 | 轮次和用量可查。两种情况下均无搜索词、正文摘录或私聊原文，关闭开关后的新增日志只含诊断元数据。 |

## 查询与管理页（v0.3.12）

| 编号 | 操作 | 预期 |
|---|---|---|
| Q01 | 用同一会话重跑下列基线的显卡新闻、Steam Machine、Dota Reddit、BV、Opus、置顶追问六题 | 对照主模型和辅助模型调用、缓存/未缓存 Token、外部请求与耗时。检查来源和日期是否支持答案。 |
| Q02 | 分别关闭和启用查询辅助模型，测试含糊询问与普通闲聊 | 明确链接继续走规则，含糊查询可调用辅助模型，普通闲聊按原路径回复。 |
| Q03 | 测试快查询、慢查询、重复命中、打断和补充 | 快查询、缓存无提示。慢查询达到设定阈值才提示一次。补充共享外部预算。 |
| Q04 | 顺序查看 TinyFish 和 Exa，修改一路由草稿再单独保存 Exa | 只保存当前供应商。其他草稿保留。三类额度分别可用。测试成功显示连接绿灯，额度独立显示。 |
| Q05 | 核对真实额度接口及手动次数，重启后检查 | 自动快照、未知和本地估算可区分。次数记账不因重启清零。可设周期恢复。 |
| Q06 | 在配置中心切换分区、反复开关供应商详情及 JSON 编辑，检查桌面和窄屏 | 当前详情单独挂载。返回时释放组件。用浏览器性能工具对照首屏节点、输入和切换延迟。 |

### Q01 六题成本基线

Q01 是一组六题，Q02～Q06 是另外五项检查。按顺序在相同模型、历史、开关、供应商和缓存条件下回放，记录冷、热缓存。没有原始措辞时标为等价场景，不能声明同输入降幅。

| 顺序 | 问题主题 | 要核实的证据 |
|---|---|---|
| 1 | 显卡新闻 | 来源与发布日期，过期结果不能冒充近期 |
| 2 | Steam Machine Reddit | 目标帖子与社区归属 |
| 3 | Dota Reddit 评论 | 原帖、评论与样本范围分开 |
| 4 | B 站 BV 视频 | 标题、作者、时间及可见字段 |
| 5 | Opus 图文 | 正文、图片来源及视觉是否真的运行 |
| 6 | 追问前一视频置顶 | 跨图文保持视频对象，缺字段才补读 |

2026-12-06 参考记录为主模型 19 次，输入 234,124（缓存 99,840，未缓存 134,284），输出 5,507，共 239,631 Token。原估算目标为主模型 6～8 次、总输入约 60,000～80,000。新统计需列主模型、读空气、查询辅助各自用量及总量，另报实际请求、费用、端到端延迟、答案正确性、证据缺口和语气。不同计量口径分列。补测拒绝授权、供应商失效、辅助关闭、空结果、超时和打断。

## 按模块追加

| 编号 | 测试动作与判据 |
|---|---|
| R-07 身份 | 用两个不同账号同名、同人跨群和两个人格对照。人工绑定 QQ 与微信，使用不在问题中提示答案的合成私聊事实盲测。共享前、关共享后、解绑及屏蔽后均不可越权召回 |
| R-08 学习 | 跨批输入同一交流事件，核对事实来源、去重、修订、向量缺失回退、草稿审批和回滚。修改或撤销任一来源后不再注入旧卡。分别开关记忆、表达、习惯和研究，检查实际证据与停用效果 |
| R-09 档案 | 先图后问、倒序、无图、同群不同人、重启、容量淘汰与过期。文件缺失需明确占位，不能误取其他人的图。检查表情收录、重评、真实头像、敏感素材排除及完整回复后的发送 |
| R-10 媒体 | Wan 逐张参考图并交叉两名发起人，核对顺序、追问、取消和超时。音视频普通分享与显式分析对照。真实安装 FFmpeg 后核对音轨、容器、大小、CosyVoice 播放、用量和 QQ／微信收件 |
| R-11 Dota | 对照英雄别名、版本技能与装备、补丁、胜率分段、克制、普通排位和职业比赛。检查日期、局数、限流、迟到回补与缺字段。分路不能冒充精确位置，购买分段不能冒充逐件顺序 |
| R-12 配置 | 在桌面和窄屏加载旧配置、修改预设、会话覆盖及时间设置，保存重启。确认未改项稳定、状态反馈、异常文案与统计日界正确。对照真实账户余额及触发频率 |

更细的历史步骤见[迁移前测试手册](archive/legacy/TESTING.md)，其中旧版本号、旧默认值与当时待办仅供复现。

## S1 离线安全回归

沿用 [完整环境](#运行环境) 和 [冻结验收](#rc1-冻结验收复现)。分别在 4.29.3、4.29.4 隔离环境设置全新 ASTRBOT_ROOT、TEMP、TMP 和 TMPDIR。只使用合成账号、本地回环和模拟传输。测试机按 [升级检查](../README.md#v0315-s1-升级前检查) 提供两项已核实工具及各自版本、摘要。测试程序使用 SDK、Pillow、Node、jsdom、Playwright 和 Chromium，不打入安装包。

1. 先在正式基线完整 discover 和运行八项 WebUI，再在开发分支父目录运行 `python -B -m unittest discover -s astrbot_plugin_fiyu_core/tests -p "test_s1_*.py" -v` 及全组。不要只统计退出码为零的脚本。Windows 无目录符号链接权限时，专项用实际目录联接。断言旧值、授权拒绝、副本内容、来源隔离、替换与恢复，以及失败后无额外操作。
2. [管理身份](../tests/test_s1_admin.py) 遍历所有路由，并结合 SDK 真实组件测试允许场景。[本地输入](../tests/test_s1_media.py) 与 test_v034_media、test_media_lifecycle 一起执行，覆盖同目录连续读取、格式、完整音轨、取消和原始文件不变。
3. [凭据](../tests/test_s1_credentials.py) 使用模拟密钥，核对轮换、授权写入失败、原值保留、诊断、重载与备份。test_v036_dashboard.cjs 检查普通导出。另用 Windows ACL 查看器验证新文件的继承和访问范围。[工具](../tests/test_s1_tools.py) 配合 test_v035、test_v036 检查模拟安装、错误摘要、实际文件替换、版本变化和异常状态恢复。
4. 从仓库根目录执行 `python -B tests/verify_rc1.py OLD.zip S1.zip --s1`，使用绝对路径。保留旧版默认版本对照。对两个 SDK 分别校验安装包并在全新父目录展开，核对导入路径、复制外部测试目录再全量运行。依照冻结验收逐行比较八类轨迹。实际字节、行数、差异归类与未覆盖范围写入 RELEASE。
5. Windows 原始 discover 若在清理时报告文件占用，先保存原始退出码并定位文件和连接。可用独立进程在临时目录原始 cleanup 前执行一次 `gc.collect()` 做条件对照，仍调用原清理并传播所有异常。单列对照结果，不能作为原始环境通过的依据。真实停机与重启验收见 [Windows S1](WINDOWS-S1.md)。

### S1 复审专项

- [前后端共享样例](../tests/credential_cases.json) 由 Python 凭据用例和 [管理页测试](../tests/test_v036_dashboard.cjs) 共同读取。比对 Basic、Bearer、Cookie、多段引号、换行、嵌套结构、普通正文和预算字段。用合成值依次校验、保存、重读、变更无关字段、切换来源、轮换、清除、重启和恢复。分别检查原始快照、旧日志、查询、诊断、错误提示、剪贴板和下载结果。禁用模拟桥接，确保分享失败不输出草稿。保留索引损坏和写入拒绝的对照。
- [安装取消](../tests/test_s1_install_cancel.py) 从 DependencyManager.start 进入，沿用 CHAT-12 的调度顺序。创建后不让出事件循环就重复取消或立即调用 Engine.stop。等待完成后检查取消异常、管理器终态、任务集合、零下载、无暂存文件和原归档完整。恢复同一管理器的调度条件，重新申请并完成一次模拟安装。把后继申请回调排在管理器回调之前，验证旧回调不覆盖后继。另验拒绝创建、创建抛错、重复申请和摘要失败。
- 运行中取消使用本地合成包与事件屏障，覆盖解压、归档和程序摘要、最后发布点、重复取消、Engine.stop 与发布冲突。释放屏障前必须仍在等待，释放后核对线程先结束再清理、取消传播、任务集合、状态与原文件内容。用 test_v035 的正常安装核对成功路径。
- 从仓库父目录设置 PYTHONPATH 为该目录，使用已核实摘要和版本的 PATH 工具，运行 `python -B astrbot_plugin_fiyu_core/tests/benchmark_s1_tools.py`。使用独立进程分别记录首次与五次重复状态、合成 WAV、OGG 和 MP4 的总耗时、工具校验、文件摘要、版本查询及事件循环心跳。工具校验包含摘要和版本耗时，不重复累加。区分并发回归和单独运行，不能把首次进程查询标为磁盘冷启动。此脚本不替代真实托管归档验收。
