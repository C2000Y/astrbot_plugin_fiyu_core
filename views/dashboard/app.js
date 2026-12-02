const $ = (id) => document.getElementById(id);
const page = $("page");
const bridge = window.AstrBotPluginView || window.AstrBotPluginPage;
const state = {
  tab: "overview",
  config: null,
  draft: null,
  dirty: false,
  invalidJson: {},
  mappingDrafts: {},
  editMode: "form",
  configSearch: "",
  configCategory: "",
  activeSubblock: "",
  options: {},
  sessions: [],
  directory: {sessions: [], users: []},
  mediaStatus: {items: [], jobs: []},
  filters: {},
  expandedUsers: new Set(),
  moduleTabs: {},
  asyncBusy: {},
  epoch: 0,
};
const i18n = {
  core: "核心事实",
  profile: "人物记忆",
  experience: "重要/普通经历",
  ordinary: "日常琐事",
  temporary: "临时事项",
  habit: "习惯印象",
  active: "活跃",
  archived: "存档",
  expired: "已失效",
  vivid: "清晰",
  clear: "清楚",
  fuzzy: "模糊",
  trace: "仅剩印象",
  pending: "待审核",
  approved: "已批准",
  rejected: "已拒绝",
  expression: "表达方式",
  slang: "黑话",
  off: "停用",
  observe: "观察模式",
  decision: "读空气",
  reply: "聊天回复",
  memory: "记忆学习",
  style: "语言学习",
  vision: "视觉理解",
  reply_casual: "角色闲聊（历史）", reply_deep: "深度回答（历史）", ocr: "文字识别",
  chat: "主聊天", auxiliary: "辅助任务", unauthorized: "未授权", unobserved: "尚未观察",
  platform_disabled: "平台未授权",
  image: "绘图与编辑", stt: "语音识别", tts: "语音合成", omni: "音视频理解",
  images: "张", seconds: "秒", characters: "字符", tokens: "Token",

  vision_observe: "主动视觉理解",
  economy: "经济",
  balanced: "平衡",
  full: "完整",
  local_skip: "本地跳过",
  model_silent: "模型选择不接话",
  model_reply: "模型选择回复",
  direct: "直接触发",
  decision_budget: "决策预算不足",
  decision_error: "决策调用异常",
  model_chose_silence: "模型选择不接话",
  below_confidence_threshold: "置信度不足",
  provider_unavailable: "模型服务不可用",
  paused: "冷却中", ready: "可用", disabled: "未启用",
  quiet: "安静", normal: "常态", busy: "高流量", burst: "突发",
  timeout: "响应超时",
  rate_limit: "供应商限频",
  quota_exhausted: "供应商额度不足",
  content_rejected: "供应商内容审核拒绝",
  invalid_response: "响应格式无效",
  credential_missing: "未获取密钥",
  credential_invalid: "密钥鉴权失败",
  provider_endpoint_invalid: "官方接口地址不匹配",
  provider_request_invalid: "供应商拒绝请求参数",
  provider_ambiguous: "多个同模型 Provider",
  media_permission_denied: "会话未授权媒体",
  media_input_missing: "缺少媒体输入",
  media_source_unavailable: "附件地址或文件不可用",
  media_download_failed: "附件下载失败",
  media_size_limit: "文件大小超限",
  media_duration_limit: "媒体时长超限",
  media_converter_missing: "转换组件未安装",
  media_conversion_failed: "媒体读取或转码失败",
  image_input_missing: "缺少原图",
  media_job_busy: "媒体任务繁忙",
  media_result_unknown: "供应商结果未确认",
  media_generation_failed: "媒体生成失败",
  submission_unknown: "媒体发送未确认",
  queued: "排队中", preparing: "准备中", running: "执行中", succeeded: "已完成",
  unavailable: "未就绪", reachable: "模型列表接口可用", auth_error: "鉴权失败",
  http_error: "HTTP 错误", connection_error: "连接失败", not_applicable: "仅检查配置",
  unsupported_modality: "模型不支持该媒体类型",
  astrbot: "AstrBot", native: "插件原生",
  embedding: "向量检索",
  research: "自主学习",
  submitted: "已提交",
  failed: "失败",
  unknown: "结果未确认",
  drafting: "草稿整理中",
  sending: "发送中",
  completed: "已完成",
  skipped: "跳过",
  interrupted: "已中断",
  cancelled: "已取消",
  budget: "预算暂停",
  rss_first: "优先 RSS，API 备用",
  api_first: "优先 API，RSS 备用",
  rss_only: "仅 RSS",
  api_only: "仅 API",
  dota_news: "Dota 2 公告",
  cs2_news: "CS2 公告",
  dota_pro: "Dota 职业比赛",
  dota_pro_cache: "Dota 职业比赛缓存",
  dota_meta: "Dota 胜率快照",
  downloading: "下载中",
  verifying: "校验中",
  installing: "安装中",
  idle: "未检测",
  review: "待审核预览",
  auto: "自动生效",
  profile_organize: "人物认知卡整理",
};
const names = {
  overview: ["运行总览", "回复、记忆与工具统一运行状态"],
  config: ["配置中心", "可视化设置和同一份 JSON 配置"],
  users: ["用户管理", "一个真实 ID 对应一个人物档案，会话规则与人格关系分别维护"],
  groups: ["群聊管理", "同一群聊共用名称，按人格查看会话、成员、统计与权限"],
  memory: ["记忆管理", "分层记忆、语义要旨、原始证据和历史版本"],
  learning: ["语言学习", "表达方式与黑话审核，独立于核心人格"],
  research: ["自主学习", "公开游戏见闻、主观看法、证据与每日预算"],
  relay: ["跨会话转达", "明确授权的私聊转达任务及提交状态"],
  usage: ["Token 用量", "分模型、模块、输入/缓存/输出用量"],
  logs: ["运行日志", "查看每一步决策、工具和异常，默认保留 15 天"],
};
// Keep the existing leaf page IDs, filters, API calls and cross-page links.
// Only the navigation hierarchy is changed.
const modules = {
  overview: ["overview"],
  config: ["config"],
  people: ["users", "groups", "memory"],
  learning: ["learning", "research"],
  relay: ["relay"],
  operations: ["usage", "logs"],
};
const moduleForTab = (tab) =>
  Object.keys(modules).find((key) => modules[key].includes(tab));

const configFamilies = [
  { key: "access", label: "接入与转达", sections: ["access", "relay"] },
  { key: "persona", label: "人格与表达", sections: ["persona", "social"] },
  { key: "conversation", label: "对话与回复", sections: ["decision", "reply", "interrupt", "sessions"] },
  { key: "memory", label: "记忆与学习", sections: ["memory", "habits", "learning", "research"] },
  { key: "knowledge", label: "知识与工具", sections: ["tools", "dota"] },
  { key: "system", label: "模型、预算与日志", sections: ["models", "budget", "logs", "media"] },
];

// UI-02: Fine-grained sub-block grouping per section, each with title and concise description.
const configSubblocks = {
  access: [
    { id: "access_mode", title: "运行模式与平台接入", desc: "控制插件接管模式、允许平台及框架指令让行",
      fields: ["mode", "allowed_platforms", "command_prefixes"] },
    { id: "access_groups", title: "群聊接管与显示名称", desc: "管理授权群聊白名单、全群开关及群显示备注",
      fields: ["allowed_groups", "allow_all_groups", "group_labels"] },
    { id: "access_private", title: "私聊接管与用量限额", desc: "配置私聊白名单、开放私聊开关及每人/全局限额",
      fields: ["private_enabled", "private_users", "private_open", "private_limits_enabled",
               "private_user_daily_tokens", "private_user_overrides", "private_daily_tokens", "private_requests_per_minute"] },
    { id: "access_block", title: "黑名单控制", desc: "屏蔽指定发送者，不记录、不学习也不回复",
      fields: ["blocked_users"] },
  ],
  relay: [
    { id: "relay_main", title: "跨会话受控转达", desc: "授权私聊向指定白名单群转达普通文字与草稿确认规则",
      fields: ["enabled", "allowed_users", "group_aliases", "daily_limit", "max_chars", "confirmation_minutes"] },
  ],
  persona: [
    { id: "persona_core", title: "宿主人格与长期规则", desc: "绑定或跟随 AstrBot 人格，维护名字别名与管理员长期规则",
      fields: ["persona_id", "fallback_prompt", "extra_prompt", "names"] },
    { id: "persona_context", title: "短期上下文与留存", desc: "控制回复读取的近期消息窗口与原文保留策略",
      fields: ["context_messages", "context_chars", "raw_retention_days", "raw_max_per_scope", "history_enabled", "history_cache_mb"] },
  ],
  social: [
    { id: "social_style", title: "人格与场景表达", desc: "设置场景化文风规范、关注话题及正反表达示例",
      fields: ["enabled", "interests", "style_prompt", "examples_count", "examples_chars", "examples",
               "negative_examples_count", "negative_examples"] },
    { id: "social_energy", title: "熟悉度与社交精力", desc: "区分真实互动熟悉度、轻量精力恢复及普通闲聊自然不接话",
      fields: ["relationships_enabled", "energy_enabled", "casual_silence"] },
    { id: "social_phrase", title: "口头禅冷却", desc: "减少最近发言中的重复表达（按段数与时间窗限频，非禁词表）",
      fields: ["phrase_control", "phrases", "phrase_window", "phrase_limit", "phrase_cooldown_minutes"] },
    { id: "social_filter", title: "闲聊风格清理", desc: "轻量去除普通闲聊中明显的模板化套话开头或结尾",
      fields: ["light_filter"] },
  ],
  decision: [
    { id: "decision_trigger", title: "读空气触发与合并", desc: "控制非 @ 接话判断、名字/戳一戳策略与连续消息合并",
      fields: ["enabled", "ordinary_check_probability", "name_mode", "poke_reply", "poke_reply_text",
               "confidence_threshold", "decision_messages", "decision_chars", "timeout_seconds",
               "merge_wait_seconds", "merge_max_wait_seconds", "max_batch_messages", "max_pending_messages", "extra_prompt"] },
    { id: "decision_dynamic", title: "群聊流量自适应采样", desc: "根据短时突发流量与活跃发言人数动态调节普通判断采样率",
      fields: ["dynamic_enabled", "dynamic_short_seconds", "dynamic_window_seconds", "dynamic_busy_rate",
               "dynamic_busy_speakers", "dynamic_min_probability", "dynamic_max_probability", "dynamic_recovery_seconds"] },
    { id: "decision_limits", title: "插话密度与限频保护", desc: "限制普通插话间隔、窗口密度、续聊优先及硬限频",
      fields: ["continuation_seconds", "attention_merge_seconds", "unsolicited_window_seconds", "max_unsolicited_replies",
               "unsolicited_gap_seconds", "max_replies_per_minute", "stale_seconds"] },
  ],
  reply: [
    { id: "reply_delivery", title: "分段发送与备用短句", desc: "控制换行分段、长文长度、段间延迟与模型故障备用文案",
      fields: ["split_enabled", "split_on_newline", "split_chars", "max_parts", "gap_min", "gap_max",
               "max_reply_chars", "failure_replies"] },
    { id: "reply_tools", title: "工具轮次与结果预算", desc: "约束每轮主聊天的工具轮次、总调用次数与单次返回字符",
      fields: ["max_tool_rounds", "max_tool_calls", "tool_result_chars"] },
    { id: "reply_vision", title: "普通图片理解策略", desc: "配置识图时机（经济/平衡/完整）、回看窗口与描述缓存",
      fields: ["image_enabled", "vision_strategy", "vision_observe_daily_calls", "vision_observe_interval_seconds",
               "images_per_reply", "image_lookback_seconds", "image_cache_entries"] },
  ],
  interrupt: [
    { id: "interrupt_main", title: "轻量打断与补充", desc: "允许当前交谈者明确停止未发段落或补充纠正",
      fields: ["enabled", "supplement_enabled"] },
  ],
  sessions: [
    { id: "sessions_override", title: "会话级行为覆盖", desc: "查看各作用域独立覆盖参数；可通过顶部「场景预设与会话覆盖」快速配置",
      fields: ["overrides"] },
  ],
  memory: [
    { id: "memory_extract", title: "记忆提取与捕获", desc: "控制批量语义提取节奏、置信度下限及私聊长期记忆开关",
      fields: ["enabled", "batch_messages", "batch_chars", "flush_minutes", "explicit_immediate",
               "minimum_confidence", "capture_private", "pause_experimental_learning"] },
    { id: "memory_lifecycle", title: "清晰度与归档周期", desc: "管理核心事实、重要经历、普通琐事与临时约定的留存周期",
      fields: ["core_blur_after_days", "important_threshold", "experience_clear_days", "experience_fuzzy_days",
               "experience_archive_days", "ordinary_days", "ordinary_archive_days", "default_task_days"] },
    { id: "memory_recall", title: "自动与主动召回", desc: "控制回复前自动注入的相关记忆数量、字符预算与向量阈值",
      fields: ["auto_recall_count", "auto_recall_chars", "recall_top_k", "semantic_similarity"] },
    { id: "memory_profile", title: "人物认知卡自动整理", desc: "配置 OC 风格人物认知卡的触发记忆阈值、最短间隔与审核生效方式",
      fields: ["profile_auto_enabled", "profile_initial_threshold", "profile_delta_threshold",
               "profile_min_interval_hours", "profile_apply_mode", "profile_max_evidence"] },
  ],
  habits: [
    { id: "habits_main", title: "自愿习惯归纳", desc: "仅针对本人明确授权的群友按独立日期归纳非敏感兴趣习惯",
      fields: ["enabled", "min_days", "window_days", "stale_days", "max_per_batch"] },
  ],
  learning: [
    { id: "learning_style", title: "表达与黑话学习", desc: "控制群特有表达的严格程度、审核门槛、注入预算及基础好感度",
      fields: ["enabled", "batch_messages", "flush_minutes", "auto_approve", "strictness",
               "max_new_per_batch", "min_evidence_batches", "max_injected", "inject_chars", "affinity_enabled"] },
  ],
  research: [
    { id: "research_schedule", title: "自主学习计划与预算", desc: "配置后台公开资料学习的会话、每日主题数与独立 Token 上限",
      fields: ["enabled", "session_umo", "daily_topics", "start_hour", "interval_minutes",
               "daily_tokens", "data_requests"] },
    { id: "research_sources", title: "数据源、冷却与笔记", desc: "配置公告传输策略、超时冷却、允许来源及见闻注入预算",
      fields: ["news_transport", "network_timeout", "model_timeout_seconds", "network_retries",
               "source_cooldown_minutes", "source_failover", "sources", "interests",
               "dedupe_days", "note_days", "recall_count", "recall_chars"] },
  ],
  tools: [
    { id: "tools_general", title: "工具调度与网页搜索", desc: "控制按场景加载工具与复用 AstrBot 原生网页搜索缓存",
      fields: ["contextual_tools", "web_enabled", "web_cache_minutes"] },
    { id: "tools_kb", title: "文档知识库映射", desc: "为各会话绑定独立的 AstrBot 文档知识库及检索片段数",
      fields: ["kb_enabled", "kb_bindings", "kb_top_k"] },
  ],
  dota: [
    { id: "dota_quota", title: "OpenDota 配额与高分抽样", desc: "所有 OpenDota 请求共用配额；后台每小时目标10场，遇429或缺字段保留缓存并暂停。",
      fields: ["api_minute_limit", "api_hour_limit", "api_day_limit", "background_hour_percent", "foreground_reserve_percent", "query_request_limit", "sample_enabled", "sample_hourly_matches", "sample_min_rank", "sample_days"] },
    { id: "dota_sync", title: "Dota 2 统计与同步", desc: "配置每日胜率/周统计/对阵自动同步、旧快照复用与网络超时",
      fields: ["enabled", "auto_sync", "sync_hour", "existing_snapshots_dir", "existing_catalog_md",
               "default_rank", "rank_labels", "snapshot_retention_days", "detail_ttl_hours", "network_timeout"] },
    { id: "dota_knowledge", title: "版本资料与技能映射", desc: "控制英雄/装备详情同步、自定义技能别名与人工按键映射",
      fields: ["knowledge_auto_sync", "knowledge_batch_size", "skill_aliases", "skill_slots", "patchnotes_json"] },
  ],
  models: [
    { id: "models_routing", title: "模型分工", desc: "为主聊天、读空气、记忆、视觉、OCR、Embedding 分别选择 Provider",
      fields: ["chat_provider", "decision_provider", "memory_provider", "style_provider",
               "vision_provider", "ocr_provider", "research_provider", "embedding_provider", "embedding_limits"] },
    { id: "models_timeout", title: "分任务超时与并发", desc: "按任务独立设置 API 超时和最大并行请求数",
      fields: ["timeout_seconds", "memory_timeout_seconds", "style_timeout_seconds",
               "vision_timeout_seconds", "ocr_timeout_seconds", "embedding_timeout_seconds", "max_parallel_requests"] },
  ],
  budget: [
    { id: "budget_pools", title: "双池预算与模块限次", desc: "独立控制主聊天与辅助任务每日 Token 预算及模块调用次数",
      fields: ["chat_daily_tokens", "aux_daily_tokens", "soft_ratio", "module_call_limits"] },
    { id: "budget_balance", title: "估算单价与余额监测", desc: "配置每百万 Token 估算价及 DeepSeek 官方余额提醒",
      fields: ["pricing", "balance_enabled", "balance_provider", "balance_threshold", "balance_currency",
               "balance_interval_minutes", "balance_target_umo", "balance_mention_id", "balance_remind_hours"] },
  ],
  media: [
    { id: "media_global", title: "媒体全局凭证、依赖与时限", desc: "配置百炼备用凭证、FFmpeg 目录、并行任务与参考图保留时长",
      fields: ["credential_provider", "api_origin", "ffmpeg_directory", "max_parallel_jobs",
               "acknowledge_long_tasks", "reference_seconds", "task_wait_seconds"] },
    { id: "media_caps", title: "分能力授权与用量", desc: "分别开关并配置绘图编辑、语音识别、语音合成与音视频理解",
      fields: ["image", "stt", "tts", "omni"] },
  ],
  logs: [
    { id: "logs_main", title: "独立日志与轮转", desc: "控制独立运行日志等级、保留天数与单日分片体积上限",
      fields: ["level", "retention_days", "max_file_mb"] },
  ],
};

function configGroups(schema) {
  const remaining = new Map(schema.map(section => [section.key, section]));
  const groups = [];
  for (const family of configFamilies) {
    const sections = family.sections.map(key => remaining.get(key)).filter(Boolean);
    for (const section of sections) remaining.delete(section.key);
    if (sections.length) groups.push({ ...family, sections });
  }
  if (remaining.size) groups.push({ key: "other", label: "其他配置", sections: [...remaining.values()] });
  return groups;
}

async function goToConfig(section) {
  state.configCategory = configFamilies.find(group => group.sections.includes(section))?.key ?? "other";
  state.configSearch = "";
  state.editMode = "form";
  await pageChange("config");
  if (state.tab === "config") $("config-section-" + section)?.scrollIntoView?.({block: "start"});
}

function openModule(key) {
  if (!modules[key]) return;
  return pageChange(state.moduleTabs[key] || modules[key][0]);
}
function drawSectionTabs(module, tab) {
  const root = $("sectionTabs");
  const tabs = modules[module];
  root.hidden = tabs.length < 2;
  root.replaceChildren(...(tabs.length < 2 ? [] : tabs.map((id) =>
    h("button", {
      type: "button",
      class: id === tab ? "selected" : "",
      "data-tab": id,
      "aria-pressed": id === tab,
      onclick: () => pageChange(id),
    }, names[id][0])
  )));
}
const label = (v) => i18n[v] || v || "—";
const clone = (v) => JSON.parse(JSON.stringify(v));
const fmt = (v) => Number(v || 0).toLocaleString("zh-CN");
const dt = (v) =>
  v
    ? new Date(v * 1000).toLocaleString("zh-CN", {
        timeZone: "Asia/Shanghai",
        hour12: false,
      })
    : "—";

function h(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === undefined || v === null) continue;
    if (k === "class") node.className = v;
    else if (k === "text") node.textContent = v;
    else if (k.startsWith("on") && typeof v === "function")
      node.addEventListener(k.slice(2), v);
    else if (k === "checked" || k === "disabled" || k === "selected")
      node[k] = Boolean(v);
    else if (k === "value") node.value = v;
    else node.setAttribute(k, String(v));
  }
  for (const child of children.flat(Infinity))
    if (child !== undefined && child !== null)
      node.append(
        child instanceof Node ? child : document.createTextNode(String(child)),
      );
  return node;
}
function btn(text, action, cls = "secondary") {
  return h(
    "button",
    { type: "button", class: "button " + cls, onclick: action },
    text,
  );
}
function badge(v, cls = "") {
  return h("span", { class: "badge " + cls }, label(v));
}
// UI-01: Unified 4-state semantic status component (waiting=yellow, running=blue, success=green, failed=red).
function statusTone(raw) {
  const s = String(raw || "").toLowerCase();
  if (["running", "loading", "checking", "connecting", "syncing", "downloading", "verifying", "installing",
       "queued", "preparing", "drafting", "sending", "同步中", "加载中", "检测中", "连接中", "整理中", "进行中", "同步装备资料", "同步英雄资料"].some(k => s.includes(k)))
    return "running";
  if (["success", "ok", "ready", "reachable", "available", "succeeded", "completed", "done", "submitted", "approved",
       "同步成功", "已发布", "已同步", "可用", "连接成功", "正常", "有已验证样本", "上次可用"].some(k => s.includes(k)))
    return "success";
  if (["failed", "error", "bad", "missing", "unavailable", "auth_error", "http_error", "connection_error",
       "timeout", "rejected", "失败", "不可用", "缺失", "异常", "余额低", "连接失败"].some(k => s.includes(k)))
    return "failed";
  return "waiting";
}
function statusPill(text, tone = null) {
  const resolved = tone || statusTone(text);
  return h("span", { class: "status-pill status-" + resolved, "data-status": resolved }, label(text));
}
function panel(title, ...children) {
  return h("div", { class: "panel" }, h("h2", {}, title), ...children);
}
function card(title, value, sub = "") {
  return h(
    "div",
    { class: "card" },
    h("div", { class: "label" }, title),
    h("div", { class: "metric" }, value),
    h("div", { class: "sub" }, sub),
  );
}
function notice(text, kind = "") {
  const e = $("notice");
  e.hidden = !text;
  e.className = "notice " + kind;
  e.textContent = text || "";
}
async function get(path, params = {}) {
  if (!bridge) throw new Error("请在 AstrBot 插件可视化视图中打开此页面。");
  return await bridge.apiGet(path, params);
}
async function post(path, body) {
  if (!bridge) throw new Error("AstrBot 未连接");
  const r = await bridge.apiPost(path, body);
  if (r?.ok === false) throw new Error(r.error || "操作未完成");
  return r;
}
async function safe(fn) {
  try {
    await fn();
  } catch (e) {
    notice(e?.message || String(e), "error");
  }
}
function modeText(m) {
  $("modeText").textContent = m === "active" ? "正式运行" : label(m);
  $("modeDot").className =
    "dot " + (m === "active" ? "live" : m === "observe" ? "observe" : "");
}
function setVersion(version) {
  if (!version) return;
  const current = String(version).replace(/^v/, "");
  if ($("brandVersion")) $("brandVersion").textContent = "CHAT ENGINE · " + current;
  if ($("footerVersion")) $("footerVersion").textContent = "Fiyu Core v" + current;
}
function selected(val, options, onchange) {
  const s = h("select", { onchange: (e) => onchange?.(e.target.value) });
  for (const item of options) {
    const [v, n] = Array.isArray(item) ? item : [item, label(item)];
    s.append(h("option", { value: String(v) }, n));
  }
  s.value = val ?? "";
  return s;
}
function input(value, oninput, placeholder = "", type = "text") {
  const e = h("input", {
    type,
    value: value ?? "",
    placeholder,
    oninput: (ev) => oninput?.(ev.target.value),
  });
  return e;
}
function textarea(value, oninput, rows = 4, cls = "") {
  return h(
    "textarea",
    { rows, class: cls, oninput: (e) => oninput?.(e.target.value) },
    value ?? "",
  );
}
function table(headers, rows, extraClass = "") {
  if (!rows.length) return h("div", { class: "empty" }, "暂无符合条件的数据");
  return h(
    "div",
    { class: "table-wrap" + (extraClass ? " " + extraClass : "") },
    h(
      "table",
      {},
      h(
        "thead",
        {},
        h(
          "tr",
          {},
          headers.map((x) => h("th", {}, x)),
        ),
      ),
      h(
        "tbody",
        {},
        rows.map((r) =>
          h(
            "tr",
            {},
            r.map((cell) => h("td", {}, cell)),
          ),
        ),
      ),
    ),
  );
}
function groupDisplay(row) {
  return row.group_display_name || row.group_name || (!row.uid && row.kind === "group" ? row.display_name : "") || "";
}
function sessionLabel(row, persona = true) {
  if (!row) return "—";
  const location = row.location || row.scope || "—";
  const name = groupDisplay(row);
  const title = row.kind === "group" ? (name && name !== location ? name : "群聊") : "私聊";
  return [title, location, ...(persona && row.persona ? [row.persona] : [])].join(" · ");
}
function scopeName(id) {
  let s = state.sessions.find((x) => x.scope === id);
  // Logs deliberately store only a short scope prefix. Resolve it only when
  // the prefix is unique; never guess another group's identity.
  if (!s && typeof id === "string" && id.length === 12) {
    const matches = state.sessions.filter(x => x.scope.startsWith(id));
    if (matches.length === 1) s = matches[0];
  }
  return s ? sessionLabel(s) : id || "—";
}
async function refreshSessions() {
  state.sessions = (await get("sessions")).items || [];
  return state.sessions;
}
function scopeSelect(value, change, all = true) {
  return selected(
    value,
    [
      ...(all ? [["", "全部会话"]] : [["", "请选择会话"]]),
      ...state.sessions.map((s) => [s.scope, scopeName(s.scope)]),
    ],
    change,
  );
}
function filterFor(name) {
  return (state.filters[name] ||= { q: "", scope: "", offset: 0, limit: 60 });
}
function pager(f, count, fn, total = null) {
  return h(
    "div",
    { class: "pager" },
    btn(
      "上一页",
      () => {
        if (f.offset) {
          f.offset = Math.max(0, f.offset - f.limit);
          fn();
        }
      },
      "small",
    ),
    `第 ${1 + Math.floor(f.offset / f.limit)} 页 · ${count} 条${total === null ? "" : " / 共 " + fmt(total) + " 条"}`,
    btn(
      "下一页",
      () => {
        if (total === null ? count >= f.limit : f.offset + count < total) {
          f.offset += f.limit;
          fn();
        }
      },
      "small",
    ),
  );
}
function pageChange(tab, force = false) {
  const module = moduleForTab(tab);
  if (!module) return;
  if (tab === state.tab && tab === "config" && state.dirty && !force) return;
  if (
    tab !== state.tab &&
    state.dirty &&
    !confirm("配置尚未保存，确定离开编辑页？")
  )
    return;
  if (tab !== state.tab && state.dirty) {
    state.dirty = false;
    state.config = null;
    state.draft = null;
    state.invalidJson = {};
    state.mappingDrafts = {};
  }
  const changed = tab !== state.tab;
  state.tab = tab;
  state.moduleTabs[module] = tab;
  for (const e of $("nav").querySelectorAll("button[data-module]")) {
    const active = e.dataset.module === module;
    e.classList.toggle("selected", active);
    if (active) e.setAttribute("aria-current", "page");
    else e.removeAttribute("aria-current");
  }
  drawSectionTabs(module, tab);
  if (changed) window.scrollTo?.(0, 0);
  $("pageTitle").textContent = names[tab][0];
  $("pageDesc").textContent = names[tab][1];
  notice("");
  const token = ++state.epoch;
  const preserveExisting = !changed && page.children.length && !page.children[0]?.className?.includes("loading");
  if (!preserveExisting) {
    page.replaceChildren(h("div", { class: "loading" }, statusPill("加载中…", "running")));
  }
  return (async () => {
    try {
      if (tab === "overview") await renderOverview(token);
      else if (tab === "config") await renderConfig(force, token);
      else if (tab === "users") await renderUsers(token);
      else if (tab === "groups") await renderGroups(token);
      else if (tab === "memory") await renderMemory(token);
      else if (tab === "learning") await renderLearning(token);
      else if (tab === "research") await renderResearch(token);
      else if (tab === "relay") await renderRelay(token);
      else if (tab === "usage") await renderUsage(token);
      else if (tab === "logs") await renderLogs(token);
    } catch (e) {
      if (!still(token)) return;
      const msg = e?.message || String(e);
      notice(msg, "error");
      if (preserveExisting) {
        const oldBanner = $("staleBanner");
        if (oldBanner) oldBanner.remove?.();
        page.prepend(h("div", { id: "staleBanner", class: "stale-banner" },
          h("span", {}, statusPill("本次刷新失败", "failed"), " 已保留上次成功数据 · ", msg),
          btn("重试", () => pageChange(tab, true), "small")));
      } else {
        page.replaceChildren(h("div", { class: "panel" },
          statusPill("加载失败", "failed"), " ", msg, " ",
          btn("重试", () => pageChange(tab, true), "small")));
      }
    }
  })();
}
function still(token) {
  return token === state.epoch;
}
function refresh() {
  if (
    state.tab === "config" &&
    state.dirty &&
    !confirm("放弃当前未保存配置并重新加载？")
  )
    return;
  state.dirty = false;
  pageChange(state.tab, true);
}

async function runAction(name, scope, triggerBtn = null) {
  if (state.asyncBusy[name]) return;
  state.asyncBusy[name] = true;
  if (triggerBtn) triggerBtn.disabled = true;
  const token = state.epoch;
  try {
    await post("action", { name, scope: scope || undefined });
    notice("任务已开始，正在执行中…", "success");
    if (state.tab === "overview" && still(token)) await renderOverview(token);
  } catch (e) {
    notice(e?.message || String(e), "error");
  } finally {
    delete state.asyncBusy[name];
    if (triggerBtn && still(token)) triggerBtn.disabled = false;
  }
}

function budgetBars(budgets) {
  return ["chat", "auxiliary"].filter(key => budgets?.[key]).map(key => {
    const pool = budgets[key];
    const ratio = pool.limit > 0 ? (pool.used + pool.reserved) / pool.limit : 0;
    const state = pool.disabled ? "池已停用" : pool.exhausted ? "额度已用完" : pool.background_paused ? "后台已暂停" : pool.limit === 0 ? "不限" : "正常";
    return h("div", {class:"budget-pool"},
      h("div", {class:"budget-pool-title"}, h("strong",{},label(key)),
        badge(state, pool.exhausted ? "bad" : pool.background_paused ? "warn" : "good")),
      h("div", {class:"muted"}, `${fmt(pool.used)} / ${pool.limit < 0 ? "停用" : pool.limit === 0 ? "不限" : fmt(pool.limit)} Token`),
      pool.limit > 0 ? h("div", {class:"progress " + (pool.exhausted ? "bad" : pool.background_paused ? "warn" : "")},
        h("i",{style:`width:${Math.min(100,ratio*100)}%`})) : null,
      h("small",{},`在途预留 ${fmt(pool.reserved)}${pool.remaining === null ? "" : " · 剩余 " + fmt(pool.remaining)}`));
  });
}
async function renderOverview(token) {
  const [s] = await Promise.all([get("overview"), refreshSessions().catch(() => [])]);
  if (!still(token)) return;
  modeText(s.mode);
  setVersion(s.version);
  const t = s.totals || {},
    today = t.today || {},
    mem = t.memories || {},
    styles = t.styles || {},
    usage = s.usage || {},
    counts = usage.modules || {};
  const cards = h(
    "div",
    { class: "cards" },
    card("今日收到消息", fmt(today.received), "实际接管/观察会话"),
    card("今日回复", fmt(today.replied), `${fmt(today.sent_parts)} 个发送段`),
    card(
      "活跃长期记忆",
      fmt(mem.active),
      `${fmt(mem.archived)} 深层存档 · ${fmt(mem.expired)} 失效`,
    ),
    card("已批准表达", fmt(styles.approved), `${fmt(styles.pending)} 待审查`),
    card(
      "今日 Token",
      fmt(usage.tokens),
      s.budgets ? `主聊天 ${fmt(s.budgets.chat?.used)} · 辅助 ${fmt(s.budgets.auxiliary?.used)}` : "主聊天与辅助任务分池",
    ),
    card(
      "正在处理",
      fmt(s.queue),
      `${fmt(s.workers)} 会话 · ${fmt(s.model_running)} 模型请求`,
    ),
  );
  const welcome =
    s.mode === "off"
      ? h(
          "div",
          { class: "warning" },
          "首次安装：插件默认停用，不会接管任何群消息。先在配置中心设置群聊白名单、模型及知识库权限，再选择观察或正式模式。",
          h(
            "div",
            { class: "toolbar" },
            btn("前往配置", () => pageChange("config"), "primary"),
          ),
        )
      : s.mode === "observe"
        ? h(
            "div",
            { class: "warning" },
            "观察模式只记录允许的会话并模拟回复决策，不发送消息、不自动学习。现有 AstrBot 回复链仍会运行。",
          )
        : null;
  const budget = h(
    "div",
    { class: "panel" },
    h("h2", {}, "Token 预算 · " + s.today),
    budgetBars(s.budgets),
    h(
      "p",
      { class: "help" },
      "两池独立计数。辅助池接近软预算时暂缓后台学习；主聊天不会借用辅助额度。用量缺失时按估算计入。",
    ),
    btn("配置预算", () => goToConfig("budget"), "small"),
    btn("查看完整用量", () => pageChange("usage"), "small"),
  );
  const dotaEnabled = s.dota?.state !== "已关闭";
  const actions = s.actions || {};
  const actionRunning = (key) => actions[key]?.state === "running" || !!state.asyncBusy[key];
  const actionBtn = (text, key, scope) => {
    const b = btn(actionRunning(key) ? text + "（进行中…）" : text, () => runAction(key, scope, b));
    b.disabled = actionRunning(key);
    return b;
  };
  const external = h(
    "div",
    { class: "panel" },
    h("h2", {}, "外部数据"),
    h(
      "p",
      {},
      "Dota 2：",
      statusPill(s.dota?.state || "未同步"),
      s.dota?.date ? " " + s.dota.date : "",
    ),
    dotaEnabled ? [
      ["public", "OpenDota · 公开/段位胜率"],
      ["weekly", "Valve · 分组周统计"],
      ["matchups", "Valve · 对抗/同队"],
    ].map(([key, title]) => {
      const data = s.dota?.sources?.[key];
      return h(
        "div",
        { class: "help" },
        title + "：",
        statusPill(data?.state || "无已校验数据"),
        data?.date ? " " + data.date + (data.date !== s.today ? "（非今日）" : "") : "",
        data?.weighted_win_rate_pct !== undefined ? ` · 加权 ${Number(data.weighted_win_rate_pct).toFixed(2)}%` : "",
        data?.reason ? h("div", {}, data.reason) : null,
        data?.expected_pairs ? h("div", {}, `有效配对 ${fmt(data.valid_pairs)} / ${fmt(data.expected_pairs)}（${data.coverage_pct}%）`) : null,
        data?.expected_pairs ? h("div", {}, "最近完整快照 " + (data.last_complete_date || "暂无")) : null,
        data?.success_date && !data.date ? h("div", {}, "最近成功日期 " + data.success_date) : null,
        data?.last_attempt ? h("div", {}, "最近尝试 " + data.last_attempt.replace("T", " ")) : null,
        data?.next_attempt && data.state !== "同步中"
          ? h("div", {}, "自动重试最早 " + data.next_attempt.replace("T", " ")) : null,
        (data?.failure_kind || data?.partial) && data.next_manual_attempt
          ? h("div", {}, "再次手动同步最早 " + data.next_manual_attempt.replace("T", " ")) : null,
      );
    }) : null,
    dotaEnabled ? h("p", {}, "Dota 版本资料：", statusPill(s.dota_knowledge?.state || "未同步"),
      s.dota_knowledge?.patch ? " · " + s.dota_knowledge.patch : "") : null,
    dotaEnabled ? [["hero", "英雄与技能"], ["item", "装备与合成"]].map(([key, title]) => {
      const data = s.dota_knowledge?.[key];
      const n = Number(data?.total || 0), done = Number(data?.done || 0);
      return h("div", {class:"help"},
        title + "：",
        data?.published ? statusPill("已发布", "success") : statusPill(n ? "同步中" : "待同步", n ? "running" : "waiting"),
        n ? " " + fmt(done) + " / " + fmt(n) : "",
        data?.metadata_only ? " · 仅目录 " + fmt(data.metadata_only) : "",
        data?.latest_published ? " · 可用版本 " + data.latest_published + "（共 " + data.versions + " 版）" : "",
        n ? h("div", {class:"progress"}, h("i", {style:"width:" + Math.min(100, done/n*100) + "%"})) : null
      );
    }) : null,
    s.dota_knowledge?.reason ? h("div", {class:"help"}, "资料同步异常：" + s.dota_knowledge.reason) : null,
    s.dota_knowledge?.failures ? h("div", {class:"help"}, "本批失败 " + fmt(s.dota_knowledge.failures) + " 项，保留已提交资料，稍后重试。") : null,
    (s.dota_samples || []).map((entry) => h("div", {class:"help"},
      ({
        opendota_pro:"OpenDota 职业样本",
        opendota_match_detail:"OpenDota 比赛明细",
        opendota_item_popularity:"OpenDota 购买频次",
      })[entry.source] + "：", statusPill(entry.state),
      entry.sample_count != null ? " · " + fmt(entry.sample_count) + " 场" : "",
      entry.observed_at ? " · " + entry.observed_at.replace("T", " ") : "",
      entry.stale ? "（缓存已过期）" : "",
      entry.reason ? " · " + entry.reason : "")),
    s.opendota_quota?.windows ? table(["OpenDota 窗口", "已请求 / 本地上限", "后台", "即时", "服务端剩余"],
      Object.entries(s.opendota_quota.windows).map(([key,value])=>[
        ({minute:"滚动一分钟",hour:"滚动一小时",day:"滚动24小时"})[key],`${fmt(value.used)} / ${fmt(value.limit)}`,
        fmt(value.background),fmt(value.foreground),
        s.opendota_quota.server?.["remaining_"+key]?.[1]>Date.now()/1000?s.opendota_quota.server["remaining_"+key][0]:"未获取"])) : null,
    s.opendota_quota?.server?.paused_until > Date.now()/1000
      ? h("p",{class:"help"},"接口冷却至 "+dt(s.opendota_quota.server.paused_until)) : null,
    s.dota_public ? h("p",{class:"help"},`高分抽样 ${fmt(s.dota_public.count)} 场 · 含分路 ${fmt(s.dota_public.parsed_lane_matches)} 场 · 含购买记录 ${fmt(s.dota_public.purchase_matches)} 场`,
      h("div",{},"最近采样："+(s.dota_public.checked_at||"尚未采样")),
      s.dota_public.last_note?h("div",{},s.dota_public.last_note):null,
      s.dota_public.last_error?h("div",{},"采样暂停："+s.dota_public.last_error):null) : null,
    h(
      "p",
      {},
      "DeepSeek：",
      statusPill(s.balance?.state || "未检查"),
      s.balance?.amount !== undefined
        ? " " + s.balance.amount + " " + s.balance.currency
        : "",
      s.balance?.reason ? " · " + s.balance.reason : "",
    ),
    h(
      "div",
      { class: "toolbar" },
      dotaEnabled ? actionBtn("同步 Dota 统计", "dota_sync") : null,
      dotaEnabled ? actionBtn("同步 Dota 版本资料", "dota_knowledge") : null,
      dotaEnabled ? actionBtn("检测 OpenDota 样本来源", "dota_sample_probe") : null,
      dotaEnabled ? actionBtn("采集本小时高分样本", "dota_public_collect") : null,
      actionBtn("检查余额", "balance_check"),
    ),
    h(
      "p",
      { class: "help" },
      "统计来源与英雄/装备版本资料独立校验；中断自动续传，旧版快照保留。条件查询等待完整目录发布。同数据同步、余额检查均不消耗对话模型 Token。",
    ),
  );
  const actionRows = Object.entries(actions).map(([key, val]) => [
    label(key),
    statusPill(
      val.state === "running" ? "进行中" : val.state === "done" ? "已完成" : val.state === "error" ? "失败" : val.state,
      val.state === "error" ? "failed" : val.state === "running" ? "running" : val.state === "done" ? "success" : "waiting",
    ),
    h(
      "div",
      { class: "action-result" },
      JSON.stringify(val.result || val.exception || val.started || {}, null, 2),
    ),
    val.finished || "—",
  ]);
  page.replaceChildren(
    ...(welcome ? [welcome] : []),
    ...(s.config_error ? [h("div", { class: "warning" }, s.config_error)] : []),
    cards,
    h("div", { class: "grid-two" }, budget, external),
    ...(s.embedding ? [panel("语义向量索引",
      h("p", {}, `${label(s.embedding.state)} · ${s.embedding.provider || "未选择 Provider"} · 已索引 ${fmt(s.embedding.indexed)} · 待处理 ${fmt(s.embedding.pending)}`),
      s.embedding.max_texts ? h("p", {class: "help"}, `每次最多 ${s.embedding.max_texts} 条 · 维度 ${s.embedding.dimension || "待验证"}`) : null,
      table(["会话", "已索引", "待处理", "故障", "下次重试"],
        (s.embedding.scopes || []).map(x => [scopeName(x.scope), fmt(x.indexed), fmt(x.pending), label(x.error_kind), x.retry_at || "—"])),
    )] : []),
    ...((s.decision_activity || []).length ? [panel("群聊活跃度",
      table(["会话", "活动档位", "有效采样率", "近期发言人数"],
        s.decision_activity.map(x => [scopeName(x.scope), label(x.activity), `${(100 * x.probability).toFixed(1)}%`, fmt(x.speakers)])),
    )] : []),
    panel("今日读空气消耗",table(["判断来源","调用","输入","缓存输入","输出","回复","失败","估算调用"],
      Object.entries(s.decision_usage||{}).map(([mode,v])=>[
        ({attention:"全群续聊关注",sampled:"普通采样",named:"名字触发"})[mode]||mode,
        fmt(v.calls),fmt(v.input_other),fmt(v.input_cached),fmt(v.output),fmt(v.replies),fmt(v.failed),fmt(v.estimated_calls)])),
      h("p",{class:"help"},"按供应商用量记录；未返回用量时标记估算。关注窗口内合并新消息后才判断，自动回复不延长窗口。")),
    ...(s.chat_history ? [panel("聊天档案与记忆进度",
      h("p",{},`保留 ${fmt(s.chat_history.days)} 天 · 附件 ${fmt(s.chat_history.assets)} 个 · 图片 ${(Number(s.chat_history.bytes||0)/1048576).toFixed(1)} / ${fmt(s.chat_history.cap_mb)} MB`),
      h("p",{class:"help"},"聊天档案可按需回查；容量与每会话条数上限可能提前清理。语音/视频仅保留实际理解结果，未触发则为占位符。"),
      table(["会话","类型","待提取条数","最早待提取"],(s.chat_history.memory_pending||[]).map(x=>[
        scopeName(x.scope),x.kind==="private"?"私聊":"群聊",fmt(x.pending),dt(x.oldest)])))] : []),

    panel(
      "数据维护",
      h(
        "p",
        { class: "muted" },
        `已记录 ${fmt(t.sessions)} 个会话、${fmt(t.people)} 位独立用户（${fmt(t.memberships ?? t.people)} 条会话身份）。待记忆整理 ${fmt(t.pending_memory)} 条，待语言学习 ${fmt(t.pending_style)} 条。`,
      ),
      h(
        "div",
        { class: "toolbar" },
        actionBtn("立即清理/维护", "maintenance"),
        actionBtn("整理一批记忆", "memory_flush"),
        actionBtn("学习一批表达", "style_flush"),
        actionBtn("整理人物认知卡", "profile_organize"),
      ),
      table(["任务", "状态", "结果", "完成时间"], actionRows),
    ),
  );
}

function markDirty() {
  state.dirty = true;
  const e = $("dirtyStatus");
  if (e) e.textContent = "未保存修改";
}
function currentConfig() {
  if (state.editMode === "json" && $("jsonEditor")) {
    const text = $("jsonEditor").value;
    const result = JSON.parse(text);
    if (!result || Array.isArray(result) || typeof result !== "object")
      throw new Error("JSON 根必须是对象");
    return result;
  }
  const bad = Object.keys(state.invalidJson);
  if (bad.length)
    throw new Error("以下字段格式不完整或无效：" + bad.join("、"));
  for (const group of state.config?.schema || []) {
    for (const f of group.fields) {
      for (const child of f.children?.length ? f.children : [f]) {
        if (child.min === undefined) continue;
        const nested = child !== f;
        const section = nested ? state.draft[group.key]?.[f.key] : state.draft[group.key];
        const value = section?.[child.key] ?? child.default;
        if (typeof value !== "number" || !Number.isFinite(value) || value < child.min || value > child.max ||
            (child.type === "integer" && !Number.isInteger(value)))
          throw new Error(fieldPath(group,child,nested?f:null) + " 范围 " + child.min + "～" + child.max);
      }
    }
  }
  return clone(state.draft);
}
async function loadConfig() {
  const [c, directory, mediaStatus] = await Promise.all([
    get("config"),
    get("directory").catch(() => ({sessions: [], users: []})),
    get("media/status").catch(() => ({items: [], jobs: []})),
  ]);
  state.config = c;
  state.draft = clone(c.config);
  state.options = c.options || {};
  state.directory = directory || {sessions: [], users: []};
  state.mediaStatus = mediaStatus || {items: [], jobs: []};
  state.dirty = false;
  state.invalidJson = {};
  state.mappingDrafts = {};
  modeText(c.config.access.mode);
  setVersion(c.version);
}
async function saveConfig() {
  const token = state.epoch;
  await safe(async () => {
    const draft = currentConfig();
    const save = $("saveConfig");
    if (save) save.disabled = true;
    try {
      const r = await post("config/save", {
        revision: state.config.revision,
        config: draft,
      });
      state.config = { ...state.config, ...r };
      state.draft = clone(r.config);
      state.dirty = false;
      state.invalidJson = {};
      state.mappingDrafts = {};
      modeText(r.config.access.mode);
      [state.mediaStatus, state.directory] = await Promise.all([
        get("media/status").catch(() => state.mediaStatus), get("directory").catch(() => state.directory),
      ]);
      if (still(token)) {
        notice("配置已保存并生效（旧配置已备份）。", "success");
        drawConfig();
      }
    } finally {
      if (save) save.disabled = false;
    }
  });
}
function copyJson() {
  safe(async () => {
    const text = JSON.stringify(currentConfig(), null, 2);
    try {
      await navigator.clipboard.writeText(text);
      notice("已复制完整 JSON。", "success");
    } catch {
      state.draft = currentConfig();
      state.editMode = "json";
      drawConfig();
      $("jsonEditor").select();
      notice("已选中完整 JSON，请按 Ctrl+C / 复制。");
    }
  });
}
function exportJson() {
  safe(async () => {
    const text = JSON.stringify(currentConfig(), null, 2);
    const url = URL.createObjectURL(
      new Blob([text], { type: "application/json" }),
    );
    const a = h("a", { href: url, download: "Fiyu-Core-config.json" });
    document.body.append(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 2000);
  });
}
function switchMode(mode) {
  if (mode === state.editMode) return;
  safe(async () => {
    state.draft = currentConfig();
    state.mappingDrafts = {};
    state.invalidJson = {};
    state.editMode = mode;
    drawConfig();
  });
}
function chooseFile() {
  const f = h("input", {
    type: "file",
    accept: ".json,application/json",
    onchange: () =>
      safe(async () => {
        const file = f.files[0];
        if (!file) return;
        if (file.size > 250000) throw new Error("配置文件过大");
        const obj = JSON.parse(await file.text());
        if (!obj || typeof obj !== "object" || Array.isArray(obj))
          throw new Error("JSON 根必须是对象");
        state.draft = obj;
        state.invalidJson = {};
        state.mappingDrafts = {};
        state.editMode = "json";
        markDirty();
        drawConfig();
        notice("已载入草稿，检查无误后点击保存。");
      }),
  });
  f.click();
}
function optBinding(group, field, value, change) {
  const opts = state.options[field.widget] || [];
  const all = [
    [
      "",
      field.widget === "persona"
        ? "跟随会话人格"
        : field.widget === "embedding_provider"
          ? "禁用向量检索"
          : "未指定 / 按设置继承",
    ],
    ...opts.map((x) => [x.id, x.label || x.id]),
    ...(field.fallback_options || []).filter(x => !opts.some(p => p.id === x))
      .map(x => [x, x + "（自动匹配 / 备用）"]),
  ];
  if (value && !all.some((x) => x[0] === value))
    all.push([value, value + "（当前未列出）"]);
  return selected(value, all, change);
}

// All authorization/target pickers use the same observed, identity-aware
// directory. Old raw IDs and IDs from a not-yet-observed session remain valid.
function directoryOptions(kind) {
  const directory = state.directory || {};
  const rows = directory.sessions?.length ? directory.sessions : state.sessions;
  const labels = state.draft?.access?.group_labels;
  if (kind === "users" || kind === "user_id") {
    return (directory.users || []).map(row => ({
      value: row.id, label: (row.name || "未命名用户") + " · " + row.id + " · " + (row.platform_id || row.platform || ""),
      raw: row.id,
    }));
  }
  return (rows || []).filter(row => kind === "session_umo" || row.kind === "group").map(row => {
    const name = row.kind === "group" ? ((labels ? labels[row.umo] : row.custom_name) || row.group_name ||
        row.relay_aliases?.[0] || (row.name_source === "custom" && labels ? "" : groupDisplay(row)) || "未命名群聊") :
      ((directory.users || []).find(u => u.id === row.location && (!row.platform_id || u.platform_id === row.platform_id))?.name || "私聊");
    return {value: row.umo || row.location, raw: kind === "groups" ? row.location : "",
      label: name + " · " + row.location + " · " + (row.platform_id || row.platform || "") + (row.observed === false ? "（尚未观察）" : "")};
  });
}

function directoryPicker(kind, value, update, multiple = false) {
  const candidates = directoryOptions(kind);
  let values = multiple ? [...(Array.isArray(value) ? value : [])] : (value ? [value] : []);
  const list = h("div", {class: "selection-list"});
  const select = h("select", {"aria-label": "选择已有群聊或用户"});
  const search = input("", refreshOptions, "搜索名称 / ID", "search");
  search.setAttribute("aria-label", "搜索可选群聊或用户");
  const find = v => candidates.find(x => x.value === v) ||
    (candidates.filter(x => x.raw && x.raw === v).length === 1 ? candidates.find(x => x.raw === v) : null);
  function refreshOptions(q = "") {
    const query = String(q).trim().toLowerCase();
    select.replaceChildren(h("option", {value:""}, candidates.length ? "选择已有记录…" : "尚无记录，可手动输入"));
    const seen = new Set();
    for (const row of candidates) {
      if (seen.has(row.value) || (multiple && values.includes(row.value))) continue;
      if (query && !(row.label + " " + row.value).toLowerCase().includes(query)) continue;
      seen.add(row.value);
      select.append(h("option", {value:row.value}, row.label));
    }
    select.value = "";
  }
  function refreshSelected() {
    list.replaceChildren(...values.map((v, i) => {
      const row = find(v);
      return h("div", {class:"selection-chip"},
        h("div", {}, h("strong", {}, row?.label || "自定义 ID"),
          h("small", {class:"mono"}, v)),
        btn("移除", () => {
          values.splice(i, 1);
          commit();
        }, "small"));
    }));
    if (!values.length) list.append(h("small", {}, multiple ? "当前未选择" : "未设置"));
  }
  function commit() {
    update(multiple ? [...values] : (values[0] || ""));
    refreshSelected();
    refreshOptions(search.value);
  }
  function add(items) {
    const next = items.map(v => String(v).trim()).filter(Boolean);
    if (!next.length) return;
    if (multiple) values = [...new Set([...values, ...next])];
    else values = [next[0]];
    commit();
  }
  select.addEventListener("change", e => {
    if (e.target.value) add([e.target.value]);
  });
  const manual = multiple ? h("textarea", {rows:2, placeholder:"每行一个 ID / UMO", "aria-label":"手动输入 ID"})
    : input("", null, kind.includes("umo") ? "完整会话 UMO" : "自定义 ID");
  const custom = h("details", {class:"custom-selection"}, h("summary", {}, "手动输入 / 粘贴"),
    h("div", {class:"custom-selection-row"}, manual, btn(multiple ? "添加" : "使用", () => {
      add(String(manual.value || "").split("\n"));
      manual.value = "";
    }, "small")));
  refreshSelected();
  refreshOptions();
  return h("div", {class:"directory-picker"}, list, h("div", {class:"directory-inputs"}, search, select), custom);
}

function relayMappingEditor(value, update, path) {
  const outer = h("div", {class:"group-mappings"});
  const rows = state.mappingDrafts[path] || Object.entries(value || {}).map(([key, v])=>({name:key, umo:v}));
  function commit() {
    state.mappingDrafts[path] = rows;
    const entries = rows.filter(r => r.name.trim() && r.umo).map(r=>[r.name.trim(), r.umo]);
    const duplicate = new Set(entries.map(x => x[0])).size !== entries.length;
    if (duplicate || entries.length !== rows.length) state.invalidJson[path] = "映射未填写完整或重复";
    else delete state.invalidJson[path];
    update(Object.fromEntries(entries));
  }
  function draw() {
    outer.replaceChildren(...rows.map((row, idx) => h("div", {class:"binding group-mapping"},
      h("label", {}, "转达别名",
        input(row.name, v => { row.name = v; commit(); }, "例如 刀塔群")),
      directoryPicker("group_umo", row.umo, v => { row.umo = v; commit(); }),
      btn("移除", () => { rows.splice(idx, 1); commit(); draw(); }, "small danger"))),
      btn("＋ 添加群映射", () => { rows.push({name:"",umo:""}); commit(); draw(); }, "small"));
  }
  draw();
  return outer;
}
function kbEditor(values, change) {
  const outer = h("div");
  const list = Array.isArray(values) ? values : [];
  const rebuild = () => {
    outer.replaceChildren();
    for (let idx = 0; idx < list.length; idx++) {
      const x = list[idx];
      const update = (k, v) => {
        x[k] = v;
        change(list);
      };
      const kbs = state.options.knowledge_bases || [];
      const choices = [
        ["", "请选择现有知识库"],
        ...kbs.map((k) => [k.name, k.name]),
      ];
      if (x.name && !choices.some((k) => k[0] === x.name))
        choices.push([x.name, x.name + "（未加载）"]);
      const lab = (n, control) => h("label", {}, n, control);
      outer.append(
        h(
          "div",
          { class: "binding" },
          h(
            "div",
            { class: "binding-grid" },
            lab(
              "模型调用别名",
              input(x.alias, (v) => update("alias", v), "sap / dota_docs"),
            ),
            lab(
              "AstrBot 知识库",
              selected(x.name, choices, (v) => update("name", v)),
            ),
            lab(
              "用途说明",
              input(
                x.description,
                (v) => update("description", v),
                "如 SAP 官方技术文档",
              ),
            ),
            lab(
              "允许查询的群 OpenID / UMO（每行一个）",
              directoryPicker("groups", x.allowed_groups || [], v => update("allowed_groups", v), true),
            ),
          ),
          h(
            "div",
            { class: "toolbar" },
            h(
              "label",
              { class: "check-line" },
              h("input", {
                type: "checkbox",
                checked: x.allow_private,
                onchange: (e) => update("allow_private", e.target.checked),
              }),
              "允许已授权私聊",
            ),
            h("div", { class: "spacer" }),
            btn(
              "移除映射",
              () => {
                list.splice(idx, 1);
                change(list);
                rebuild();
              },
              "danger small",
            ),
          ),
        ),
      );
    }
    outer.append(
      btn(
        "＋ 添加知识库映射",
        () => {
          let i = list.length + 1;
          while (list.some((x) => x.alias === "kb" + i)) i++;
          list.push({
            alias: "kb" + i,
            name: "",
            description: "",
            allowed_groups: [],
            allow_private: false,
          });
          change(list);
          rebuild();
        },
        "small",
      ),
    );
  };
  rebuild();
  return outer;
}
function fieldPath(group, f, parent) {
  return group.key + "." + (parent ? parent.key + "." : "") + f.key;
}
function legacyStt(kind, section) {
  return kind === "stt" && (section?.backend === "auto" ||
    (!section?.backend && !!section?.provider));
}
function activeMediaBackend(kind, section) {
  if (!legacyStt(kind, section)) return section?.backend || "astrbot";
  const saved = (state.mediaStatus?.items || []).find(item =>
    item.kind === kind && item.selection === section.provider);
  if (saved?.backend) return saved.backend;
  const stt = state.config?.schema?.find(g => g.key === "media")?.fields?.find(f => f.key === "stt");
  const native = stt?.children?.find(f => f.key === "native_provider");
  return (state.options.stt_native_provider || []).some(p => p.id === section.provider) ||
    (native?.fallback_options || []).includes(section.provider) ? "native" : "astrbot";
}
function materializeSttBackend(kind, section) {
  if (!legacyStt(kind, section)) return;
  const backend = activeMediaBackend(kind, section);
  if (backend === "native") {
    section.native_provider = section.provider;
    // The legacy single selection was already a native route, not a
    // configured host STT service. Keep the native selection and ask for a
    // real host Provider when switching to the other side.
    section.provider = "";
  }
  section.backend = backend;
}
function fieldControl(group, f, parent = null, refresh = drawConfig) {
  const top = (state.draft[group.key] ||= {});
  const section = parent ? (top[parent.key] ||= clone(parent.default)) : top;
  const val = parent && legacyStt(parent.key, section) && f.key === "native_provider" ?
    section.provider : section[f.key] ?? clone(f.default);
  const update = (v) => {
    if (parent && ["provider", "native_provider"].includes(f.key)) materializeSttBackend(parent.key, section);
    section[f.key] = v;
    markDirty();
  };
  if (f.widget === "media_backend") {
    const active = activeMediaBackend(parent.key, section);
    return h("div", {class:"backend-switch", role:"group", "aria-label":f.label},
      ["astrbot","native"].map(backend => h("button", {
        type:"button", class:"backend-option" + (active === backend ? " active" : ""),
        "aria-pressed":active === backend ? "true" : "false",
        onclick: () => {
          if (active === backend && !legacyStt(parent.key, section)) return;
          materializeSttBackend(parent.key, section);
          section.backend = backend;
          markDirty();
          refresh();
        }
      }, label(backend))));
  }
  if (f.widget === "kb_bindings") return kbEditor(clone(val), update);
  if (["groups","users","group_umo","session_umo","user_id"].includes(f.widget))
    return directoryPicker(f.widget, val, update, f.type === "array");
  if (f.widget === "group_labels") return h("div", {class:"toolbar"},
    h("small",{},`已维护 ${Object.keys(val || {}).length} 个群聊名称`), btn("前往群聊管理", () => pageChange("groups"), "small"));
  if (group.key === "access" && f.key === "private_user_overrides")
    return h("div", {class:"toolbar"}, h("small",{},`已设置 ${Object.keys(val||{}).length} 位用户`),
      btn("前往用户管理",()=>pageChange("users"),"small"));
  if (group.key === "media" && f.key === "ffmpeg_directory")
    return h("div",{},input(val,update,"留空自动检测"),dependencyControl());
  if (f.widget === "relay_groups")
    return relayMappingEditor(val, update, fieldPath(group,f,parent));
  if (f.widget?.endsWith("_provider") || f.widget === "persona")
    return optBinding(group, f, val, update);
  if (f.choices)
    return selected(
      val,
      f.key === "mode"
        ? [
            ["off", "停用"],
            ["observe", "观察模式"],
            ["active", "正式运行"],
          ]
        : f.key === "video_resolution" ? f.choices.map(v => [v, v + "p"]) : f.choices,
      f.type === "integer" || f.type === "number" ? v => update(Number(v)) : update,
    );
  if (f.type === "boolean")
    return h(
      "div",
      { class: "check-line" },
      h("input", {
        type: "checkbox",
        checked: val,
        onchange: (e) => update(e.target.checked),
      }),
      h("span", { class: "muted" }, "启用"),
    );
  if (f.widget === "lines")
    return textarea(
      (val || []).join("\n"),
      (v) =>
        update(
          v
            .split("\n")
            .map((v) => v.trim())
            .filter(Boolean),
        ),
      3,
    );
  if (f.widget === "json" || f.type === "object" || f.type === "array") {
    const path = fieldPath(group, f, parent);
    const e = textarea(
      state.invalidJson[path] ?? JSON.stringify(val, null, 2),
      (v) => {
        try {
          update(JSON.parse(v));
          delete state.invalidJson[path];
          e.setCustomValidity("");
        } catch {
          state.invalidJson[path] = v;
          e.setCustomValidity("JSON 格式错误");
          markDirty();
        }
      },
      4,
      "mono",
    );
    if (path in state.invalidJson) e.setCustomValidity("JSON 格式错误");
    return e;
  }
  if (f.widget === "textarea") return textarea(val, update, 4);
  if (f.type === "integer" || f.type === "number") {
    const e = input(
      val,
      (v) => {
        if (v !== "" && Number.isFinite(Number(v))) update(Number(v));
        else {
          section[f.key] = v;
          markDirty();
        }
      },
      "",
      "number",
    );
    if (f.min !== undefined) e.min = f.min;
    if (f.max !== undefined) e.max = f.max;
    e.step = f.type === "integer" ? 1 : "any";
    e.required = true;
    return e;
  }
  return input(val, update);
}
let helpCounter = 0;
let activeHelpDismiss = null;
function helpTip(description) {
  if (!description) return null;
  const id = "field-help-" + (++helpCounter);
  const bubble = h("span", {id, class:"help-bubble", role:"tooltip"}, description);
  const wrapper = h("span", {class:"field-help"});
  function place() {
    // UI-01: Single active tooltip, fixed above sticky headers and clamped to viewport.
    if (activeHelpDismiss && activeHelpDismiss !== dismiss) activeHelpDismiss();
    activeHelpDismiss = dismiss;
    if (!trigger.getBoundingClientRect || !bubble.style) return;
    const viewport = document.documentElement;
    const rect = trigger.getBoundingClientRect();
    const width = Math.min(320, Math.max(180, (viewport?.clientWidth || 800) - 24));
    Object.assign(bubble.style, {position:"fixed", zIndex:"220", width:width+"px", left:"0", top:"0"});
    const height = bubble.getBoundingClientRect().height || 64;
    const below = rect.bottom + 7;
    const viewH = viewport?.clientHeight || 600;
    const viewW = viewport?.clientWidth || 800;
    const top = below + height <= viewH - 8 ? below : Math.max(8, rect.top - height - 7);
    bubble.style.left = Math.max(8, Math.min(rect.left, viewW - width - 8)) + "px";
    bubble.style.top = top + "px";
  }
  function dismiss() {
    wrapper.className = "field-help dismissed";
    trigger.setAttribute("aria-expanded","false");
    if (activeHelpDismiss === dismiss) activeHelpDismiss = null;
  }
  // Avoid a native browser title tooltip competing with the real explanation.
  const trigger = h("button", {type:"button", class:"help-trigger",
    "aria-label":"查看配置说明", "aria-describedby":id, "aria-expanded":"false",
    onmouseenter: () => { if (wrapper.className !== "field-help open") wrapper.className = "field-help"; place(); },
    onfocus: () => { if (wrapper.className !== "field-help open") wrapper.className = "field-help"; place(); },
    onclick: () => {
      const open = wrapper.className === "field-help open";
      if (open) dismiss();
      else { wrapper.className = "field-help open"; trigger.setAttribute("aria-expanded","true"); place(); }
    },
    onkeydown: event => {
      if (event.key === "Escape") dismiss();
    },
    onblur: dismiss,
  }, "?");
  wrapper.append(trigger, bubble);
  return wrapper;
}
function fieldRow(group, f, parent = null, refresh) {
  const path = fieldPath(group, f, parent);
  const wide = ["kb_bindings","group_labels","relay_groups"].includes(f.widget);
  return h("div", {class:"field" + (wide ? " wide" : ""), "data-field": path},
    h("div", {},
      h("div", {class:"field-title"}, h("span", {class:"label"}, f.label), helpTip(f.description)),
      h("div", {class:"key"}, path),
      f.min !== undefined ? h("div", {class:"field-range"}, "范围 " + f.min + " ～ " + f.max) : null),
    h("div", {class:"control"}, fieldControl(group, f, parent, refresh)));
}
function mediaCredentialStatus(kind) {
  const item = (state.mediaStatus?.items || []).find(x => x.kind === kind);
  const tools = state.mediaStatus?.preprocessing;
  const probeBadge = h("span", {}, statusPill("未检测", "waiting"));
  const result = h("span", {class:"help"}, item?.message || (item?.origin ? item.origin : ""));
  let checking = false;
  const testBtn = btn("检测连接", () => safe(async () => {
    if (checking) return;
    if (state.dirty) throw new Error("请先保存配置，再检测已保存的 Provider。");
    checking = true;
    testBtn.disabled = true;
    probeBadge.replaceChildren(statusPill("检测中…", "running"));
    result.textContent = "正在验证配置与连接…";
    try {
      const response = await post("media/test", {kind});
      const ok = ["reachable", "ready", "not_applicable", "ok"].includes(response.probe || response.status);
      probeBadge.replaceChildren(statusPill(ok ? "连接成功" : "连接失败", ok ? "success" : "failed"));
      result.textContent = label(response.probe || response.status) +
        (response.http_status ? " · HTTP " + response.http_status : "") +
        (response.message ? " · " + response.message : "");
    } catch (err) {
      probeBadge.replaceChildren(statusPill("连接失败", "failed"));
      result.textContent = err?.message || "检测请求失败";
      throw err;
    } finally {
      checking = false;
      testBtn.disabled = false;
    }
  }), "small");
  return h("div", {class:"media-provider-status"},
    statusPill(item?.status || "未检测", item?.status === "ready" ? "success" : item?.status === "unavailable" ? "failed" : "waiting"),
    item?.backend ? h("span", {class:"help"}, label(item.backend)) : null,
    item?.provider ? h("span", {class:"help"}, "已保存：" + item.provider) : null,
    item?.model && item.model !== item.provider ? h("span", {class:"help"}, item.model) : null,
    item?.source ? h("span", {class:"help"}, item.source === "astrbot" ?
      (item.backend === "astrbot" ? "调用宿主语音服务" : "复用 AstrBot Provider") : "环境变量备用") : null,
    kind === "omni" && tools ? [
      statusPill("FFmpeg " + (tools.ffmpeg ? "可用" : "缺失"), tools.ffmpeg ? "success" : "failed"),
      statusPill("FFprobe " + (tools.ffprobe ? "可用" : "缺失"), tools.ffprobe ? "success" : "failed"),
    ] : null,
    kind === "stt" && tools ? statusPill("SILK 解码 " + (tools.silk ? "可用" : "未检测到"), tools.silk ? "success" : "waiting") : null,
    probeBadge, result, testBtn,
    helpTip("插件原生检查配置及固定模型列表接口连接/鉴权；AstrBot 路径仅检查宿主配置。不消耗媒体额度，不代表实际生成或识别成功。"));
}
function dependencyControl() {
  const initial=state.mediaStatus?.preprocessing||{};
  const token=state.epoch;
  const statusBox=h("span",{class:"toolbar",style:"margin-bottom:0"});
  const install=btn("一键安装",()=>safe(async()=>{
    if(state.dirty)throw new Error("请先保存配置");
    if(!confirm("从 Gyan 官方发布站下载 Windows x64 FFmpeg 9.0.2（约109 MB），校验固定 SHA-256 后安装到插件目录。不改变系统 PATH。继续？"))return;
    install.disabled=true;
    render({...state.mediaStatus?.preprocessing, status:"downloading", message:"准备下载…"});
    try{
      const result=await post("media/dependencies/install",{confirm:true});
      render(result);
      if(["downloading","verifying","installing"].includes(result.status))await poll();
    }finally{ if(still(token))install.disabled=false; }
  }),"small");
  function render(data) {
    const sources={manual:"手动目录",managed:"插件安装版",system:"系统 PATH"};
    const progress=["downloading","verifying","installing"].includes(data.status);
    const bothReady=Boolean(data.ffmpeg&&data.ffprobe);
    const showMessage=bothReady&&data.status==="failed"?"":(data.message||"");
    const stateNode=progress
      ? statusPill(label(data.status)+" "+Math.round((data.downloaded_bytes||0)/1048576)+" MB","running")
      : bothReady ? statusPill("已就绪","success")
      : data.status==="failed" ? statusPill("安装失败","failed")
      : statusPill("待安装/配置","waiting");
    statusBox.replaceChildren(
      h("span",{class:"help"},sources[data.source]||"自动检测"),
      statusPill("FFmpeg "+(data.ffmpeg?"可用":"缺失"),data.ffmpeg?"success":"failed"),
      statusPill("FFprobe "+(data.ffprobe?"可用":"缺失"),data.ffprobe?"success":"failed"),
      stateNode,
      ...(showMessage?[h("span",{class:"help"},showMessage)]:[]),
    );
    install.hidden=!data.install_supported||data.source==="manual"||bothReady;
    install.disabled=progress;
  }
  async function poll() {
    for(let attempt=0;attempt<310&&still(token);attempt++){
      await new Promise(resolve=>setTimeout(resolve,2000));
      if(!still(token))return;
      const status=await get("media/status");
      state.mediaStatus=status;
      render(status.preprocessing||{});
      if(!["downloading","verifying","installing"].includes(status.preprocessing?.status))return;
    }
  }
  render(initial);
  let refreshing=false;
  const refresh=btn("刷新状态",()=>safe(async()=>{
    if(refreshing)return;
    refreshing=true;
    refresh.disabled=true;
    statusBox.append(statusPill("检测中…","running"));
    try{
      state.mediaStatus=await get("media/status");
      render(state.mediaStatus.preprocessing||{});
    }finally{
      refreshing=false;
      if(still(token))refresh.disabled=false;
    }
  }),"small");
  return h("div",{class:"toolbar"},statusBox,install,refresh,
    helpTip("安装从服务器联网下载，不需要在浏览器电脑安装。手动目录优先；安装失败不覆盖旧文件。Linux 等平台请自行安装系统 FFmpeg。"));
}
function renderSectionField(group, f, q, matches, refresh) {
  if (f.children?.length) {
    const backend = group.key === "media" ? activeMediaBackend(f.key, state.draft.media?.[f.key]) : "";
    const allMatches = f.children.filter(child => matches(f) || matches(child, f));
    const children = allMatches.filter(child => !child.backend || child.backend === backend);
    // A search for an inactive field should still reveal the switch rather
    // than show an empty form with no way to reach that other backend.
    if (allMatches.some(child => child.backend && child.backend !== backend) &&
        !children.some(child => child.widget === "media_backend")) {
      const toggle = f.children.find(child => child.widget === "media_backend");
      if (toggle) children.unshift(toggle);
    }
    if (!children.length) return null;
    return h("div", {class:"config-subsection"},
      h("div", {class:"config-subheading"}, h("h4", {}, f.label), helpTip(f.description)),
      group.key === "media" ? mediaCredentialStatus(f.key) : null,
      children.map(child => fieldRow(group,child,f,refresh)));
  }
  return matches(f) ? fieldRow(group,f,null,refresh) : null;
}

function configSection(group, q, refresh, navItems) {
  const matches = (f, parent=null) => !q || [
    group.label, group.key, f.label, f.key, fieldPath(group,f,parent), f.description,
  ].join(" ").toLowerCase().includes(q);
  const defs = configSubblocks[group.key];
  const nodes = [];
  if (defs?.length) {
    const byKey = new Map(group.fields.map(f => [f.key, f]));
    const assigned = new Set();
    const blocks = defs.map(def => ({
      ...def,
      items: def.fields.map(k => { assigned.add(k); return byKey.get(k); }).filter(Boolean),
    }));
    const extra = group.fields.filter(f => !assigned.has(f.key));
    if (extra.length) blocks.push({ id: group.key + "_extra", title: "其他设置", desc: "本模块其余配置字段", items: extra });
    for (const block of blocks) {
      const rendered = block.items.map(f => renderSectionField(group, f, q, matches, refresh)).filter(Boolean);
      if (!rendered.length) continue;
      navItems?.push({ id: block.id, title: block.title });
      nodes.push(h("div", { class: "config-subblock", id: "config-subblock-" + block.id, "data-subblock": block.id },
        h("div", { class: "config-subblock-head" },
          h("h4", {}, block.title),
          block.desc ? h("p", { class: "subblock-desc" }, block.desc) : null),
        rendered));
    }
  } else {
    for (const f of group.fields) {
      const node = renderSectionField(group, f, q, matches, refresh);
      if (node) nodes.push(node);
    }
  }
  if (!nodes.length) return null;
  return h("section", { class: "config-section", id: "config-section-" + group.key },
           h("h3", {}, group.label), nodes);
}

function drawFields(container, subnav = null) {
  container.replaceChildren();
  const navItems = [];
  const q = state.configSearch.trim().toLowerCase();
  for (const family of configGroups(state.config.schema)) {
    if (state.configCategory && state.configCategory !== family.key) continue;
    const sections = family.sections.map(group => configSection(group, q, () => drawFields(container, subnav), navItems)).filter(Boolean);
    if (sections.length) container.append(
      h("section", {class: "panel config-group"}, h("h2", {}, family.label), sections));
  }
  if (!container.children.length)
    container.append(h("p", { class: "empty" }, "没有匹配的配置字段"));
  if (subnav) {
    if (!navItems.some(item => item.id === state.activeSubblock)) {
      state.activeSubblock = navItems[0]?.id || "";
    }
    subnav.replaceChildren(...navItems.map(item => h("button", {
      type: "button",
      class: "config-subnav-btn" + (state.activeSubblock === item.id ? " active" : ""),
      "data-jump-subblock": item.id,
      onclick: () => {
        state.activeSubblock = item.id;
        for (const el of subnav.children) el.className = "config-subnav-btn" + (el["data-jump-subblock"] === item.id ? " active" : "");
        $("config-subblock-" + item.id)?.scrollIntoView?.({ behavior: "smooth", block: "start" });
      },
    }, item.title)));
    subnav.hidden = !navItems.length;
  }
}
async function editScenario(initialScope = "") {
  await refreshSessions();
  const presets = state.config.presets || {};
  const presetNames = {quiet: "安静熟人群", normal: "普通聊天群", busy: "高流量群", questions: "问答为主"};
  const scopeChoices = [["", "全局配置"], ...(state.sessions || []).map(item => [
    item.scope, sessionLabel(item),
  ])];
  const preview = h("div");
  const scope = selected(initialScope, scopeChoices, refresh);
  const preset = selected("", [["", "选择预设"], ...Object.keys(presets).map(key => [key, presetNames[key] || key])], refresh);
  const names = {ordinary_check_probability: "普通采样率", dynamic_enabled: "动态采样",
    max_unsolicited_replies: "主动回复次数", unsolicited_gap_seconds: "主动回复间隔"};
  function selectedOverride() {
    return state.draft.sessions?.overrides?.[scope.value] || {};
  }
  function refresh() {
    const current = selectedOverride();
    const changes = presets[preset.value]?.decision || {};
    const rows = Object.entries(changes).map(([key, value]) => [
      names[key] || key, JSON.stringify(current.decision?.[key] ?? state.draft.decision[key]),
      JSON.stringify(value), key in (current.decision || {}) ? "会话覆盖" : "全局继承",
    ]);
    preview.replaceChildren(table(["字段", "当前生效", "拟应用", "当前来源"], rows));
    if (scope.value && Object.keys(current).length) {
      preview.append(btn("移除该会话覆盖", () => {
        delete state.draft.sessions.overrides[scope.value];
        markDirty();
        refresh();
      }, "small"));
    }
  }
  refresh();
  showDialog("场景预设与会话覆盖", [line("应用范围", scope), line("预设", preset),
    h("p", {class: "help"}, "预览仅列行为字段。应用写入草稿，保存配置后生效。"),
    preview], async () => {
    const change = presets[preset.value];
    if (!change) throw new Error("请选择预设");
    if (scope.value) {
      const overrides = (state.draft.sessions ||= {overrides: {}}).overrides;
      const existing = overrides[scope.value] || {};
      overrides[scope.value] = {...existing, decision: {...existing.decision, ...change.decision}};
    } else Object.assign(state.draft.decision, change.decision);
    markDirty();
    drawConfig();
  }, "应用到草稿");
}

function drawConfig() {
  const form = state.editMode === "form";
  const groupContainer = h("div");
  const subnav = h("div", { class: "config-subnav", "aria-label": "当前模块子区块导航" });
  const picker = selected(state.configCategory,
    [["", "全部模块"], ...configGroups(state.config.schema).map(group => [group.key, group.label])],
    value => { state.configCategory = value; state.activeSubblock = ""; drawFields(groupContainer, subnav); });
  picker.setAttribute("aria-label", "配置模块分类");
  const b = btn(
    "保存配置",
    () => {
      for (const x of page.querySelectorAll("textarea,input"))
        if (!x.checkValidity()) {
          x.reportValidity();
          return;
        }
      saveConfig();
    },
    "primary",
  );
  b.id = "saveConfig";
  const dirty = h(
    "span",
    { class: "help", id: "dirtyStatus" },
    state.dirty ? "未保存修改" : "当前已保存",
  );
  const controls = h(
    "div",
    { class: "config-controls" },
    h(
      "div",
      { class: "toolbar" },
      btn("可视化", () => switchMode("form"), form ? "active" : "secondary"),
      btn(
        "JSON 编辑",
        () => switchMode("json"),
        !form ? "active" : "secondary",
      ),
      state.config.presets ? btn("场景预设与会话覆盖", () => safe(editScenario), "secondary") : null,
      form
        ? h("div", { class: "category-picker" }, picker)
        : null,
      form
        ? h(
            "div",
            { class: "grow search" },
            input(
              state.configSearch,
              (v) => {
                state.configSearch = v;
                drawFields(groupContainer, subnav);
              },
              "搜索名称、字段、描述…",
            ),
          )
        : h("div", { class: "spacer" }),
      dirty,
      b,
    ),
    // UI-02: Visual mode shows sub-block quick navigation; JSON operations appear ONLY in JSON edit mode.
    form
      ? subnav
      : h(
          "div",
          { class: "toolbar" },
          btn("复制完整 JSON", copyJson, "small"),
          btn("导入 JSON 文件", chooseFile, "small"),
          btn("导出 JSON", exportJson, "small"),
          btn(
            "加载默认草稿",
            () =>
              safe(async () => {
                if (!confirm("加载默认配置到草稿？保存前不会生效。")) return;
                state.draft = (await get("config/defaults")).config;
                state.invalidJson = {};
                state.mappingDrafts = {};
                markDirty();
                drawConfig();
              }),
            "small",
          ),
        ),
  );
  const backups = state.config.backups || [];
  const restoreSelect = selected("", [
    ["", "选择历史配置"],
    ...backups.map((x) => [x, x]),
  ]);
  const backupPanel = panel(
    "历史备份",
    h(
      "div",
      { class: "toolbar" },
      h("div", { class: "grow" }, restoreSelect),
      btn("恢复选中版本", () =>
        safe(async () => {
          if (!restoreSelect.value) throw new Error("请先选择备份");
          if (!confirm("恢复选中备份会立即替换当前配置，继续？")) return;
          const r = await post("config/restore", {
            backup: restoreSelect.value,
            revision: state.config.revision,
          });
          state.config = { ...state.config, ...r };
          state.draft = clone(r.config);
          state.dirty = false;
          state.invalidJson = {};
          state.mappingDrafts = {};
          modeText(r.config.access.mode);
          drawConfig();
          notice("已恢复，并备份被替换的配置。", "success");
        }),
      ),
    ),
  );
  if (form) {
    drawFields(groupContainer, subnav);
    page.replaceChildren(controls, groupContainer, backupPanel);
  } else {
    const editor = textarea(
      JSON.stringify(state.draft, null, 2),
      markDirty,
      22,
      "code",
    );
    editor.id = "jsonEditor";
    editor.spellcheck = false;
    page.replaceChildren(
      controls,
      panel(
        "完整 JSON 配置",
        h(
          "p",
          { class: "help" },
          "可直接全选、复制、替换粘贴。保存时检查字段与值；缺少字段使用默认值。未授权的群聊不会被接管。",
        ),
        editor,
      ),
      backupPanel,
    );
  }
}
async function renderConfig(force, token) {
  if (force || !state.config) await loadConfig();
  if (still(token)) drawConfig();
}

function showDialog(title, fields, submit, button = "保存") {
  const dlg = $("dialog");
  $("dialogTitle").textContent = title;
  $("dialogBody").replaceChildren(...fields.filter(node=>node!==null&&node!==undefined));
  $("dialogSubmit").textContent = button;
  $("dialogSubmit").hidden = !submit;
  $("dialogForm").onsubmit = async (e) => {
    e.preventDefault();
    if (!submit) return;
    const b = $("dialogSubmit");
    b.disabled = true;
    try {
      await submit();
      dlg.close();
    } catch (err) {
      notice(err?.message || String(err), "error");
      const prior = $("dialogError");
      if (prior) prior.remove();
      $("dialogBody").prepend(
        h(
          "p",
          { id: "dialogError", class: "error-text" },
          err?.message || String(err),
        ),
      );
    } finally {
      b.disabled = false;
    }
  };
  if (dlg.open) dlg.close();
  dlg.showModal();
}
function line(title, control, help) {
  return h(
    "div",
    { class: "form-line" },
    h("label", {}, title),
    control,
    help ? h("small", {}, help) : null,
  );
}
function check(title, checked, onchange) {
  return h(
    "label",
    { class: "check-line" },
    h("input", {
      type: "checkbox",
      checked,
      onchange: (e) => onchange(e.target.checked),
    }),
    title,
  );
}
function filterToolbar(name, extra = []) {
  const f = filterFor(name);
  const go = () => {
    f.offset = 0;
    pageChange(state.tab);
  };
  const sc = scopeSelect(f.scope, (v) => {
    f.scope = v;
  });
  const q = input(
    f.q,
    (v) => {
      f.q = v;
    },
    "关键词",
  );
  q.addEventListener("keydown", (e) => {
    if (e.key === "Enter") go();
  });
  return h(
    "div",
    { class: "toolbar" },
    h("div", { class: "grow" }, sc),
    h("div", { class: "grow" }, q),
    ...extra,
    btn("查询", go),
  );
}

const groupSources = {custom:"自定义名称", platform:"平台群名", relay:"转达别名", id:"仅有 ID"};
const groupAccess = {active:"正式接管", observe:"观察模式", off:"全局停用",
  unobserved:"尚未观察", unauthorized:"群聊未授权", platform_disabled:"平台未授权"};
const accessSourceNames = {all:"全部群聊", raw_id:"原始群 ID", umo:"完整 UMO"};

function jumpToScope(tab, scope, q = "") {
  const f = filterFor(tab);
  Object.assign(f, {scope, q, offset:0});
  return pageChange(tab);
}

async function copyGroupUMO(umo) {
  try {
    await navigator.clipboard.writeText(umo);
    notice("已复制群聊 UMO。", "success");
  } catch {
    const value = input(umo, null);
    value.readOnly = true;
    showDialog("复制群聊 UMO", [line("完整 UMO", value)], null);
    value.select?.();
  }
}

async function groupScenario(scope) {
  await goToConfig("sessions");
  if (state.tab === "config" && state.config?.presets) await editScenario(scope);
}

function editGroupLabel(group, revision) {
  const token = state.epoch;
  let name = group?.custom_name || "", umo = group?.umo || "";
  showDialog(group ? "修改群聊显示名称" : "添加群聊显示名称", [
    line("完整群聊 UMO", group ? h("div", {class:"mono"}, umo) : input(umo, v => umo=v, "适配器ID:GroupMessage:群ID")),
    ...(group ? [line("平台群名", h("span", {}, group.group_name || "未提供")),
      line("转达别名", h("span", {}, (group.relay_aliases || []).join("、") || "—"))] : []),
    line("自定义显示名称", input(name, v => name=v, group?.group_display_name || "给群聊起一个易识别的名称"),
      group ? "清空即恢复平台群名或原转达别名。" : "仅增加显示备注，不创建真实会话、不会自动授权。"),
  ], async () => {
    if (!group && !name.trim()) throw new Error("请输入群聊名称");
    await post("groups/save", {umo:umo.trim(), name:name.trim(), revision});
    state.config = null;
    state.draft = null;
    state.directory = {sessions:[],users:[]};
    const f = filterFor("groups");
    f.q = ""; f.offset = 0;
    if (still(token)) await renderGroups(token);
    notice("群聊显示名称已更新，权限、记忆和转达别名不变。", "success");
  });
}

async function showGroupMembers(group) {
  const token = state.epoch;
  const f = {q:"",offset:0,limit:60};
  const resultBox = h("div", {class:"loading"}, "加载成员…");
  let generation = 0;
  const go = () => { f.offset=0; safe(refresh); };
  const search = input("", v => f.q=v, "搜索群友名称 / ID");
  search.addEventListener("keydown", e => { if(e.key === "Enter") { e.preventDefault(); go(); } });
  async function refresh() {
    const requestId = ++generation;
    const r = await get("groups/members", {umo:group.umo,...f});
    if (!still(token) || requestId !== generation || !$('dialog').open) return;
    const rows = r.items || [];
    resultBox.className = "";
    resultBox.replaceChildren(h("p", {class:"muted"}, `已识别 ${fmt(r.total)} 位用户；不代表平台完整群成员名单。`),
      table(["群友", "使用过的人格", "最近活跃", "会话屏蔽", "操作"], rows.map(p => [
        h("div", {}, h("strong",{},p.name), h("small",{class:"mono"},p.uid)),
        (p.personas || []).join("、"), dt(p.last_seen), `${fmt(p.blocked_memberships)} / ${fmt(p.memberships)}`,
        btn("查看档案", () => { $('dialog').close(); jumpToScope("users", p.scope, p.uid); }, "small")
      ])), pager(f, rows.length, () => safe(refresh), r.total));
  }
  showDialog((group.group_display_name || "群聊") + " · 已识别成员", [
    h("div",{class:"toolbar"},h("div",{class:"grow"},search),btn("查询",go)), resultBox,
  ], null);
  await refresh();
}

function groupCard(group, revision) {
  const memberBadge = group.observed ? badge(groupAccess[group.access_state] || label(group.access_state),
    group.access_state === "active" ? "good" : group.access_state === "observe" ? "warn" : "") : badge("尚未观察");
  const count = (title,value) => h("div",{class:"group-metric"},h("strong",{},fmt(value)),h("small",{},title));
  const scopeRows = (group.scopes || []).map(item => [
    h("div",{},h("strong",{},item.persona),h("small",{class:"mono"},item.scope)),
    fmt(item.members), fmt(item.messages), `${fmt(item.active_memories)} / ${fmt(item.memories)}`, dt(item.last_seen),
    Object.keys(item.overrides || {}).length ? badge("会话覆盖") : badge("全局继承"),
    h("div",{class:"toolbar group-scope-actions"},
      btn("用户",()=>jumpToScope("users",item.scope),"small"),
      btn("记忆",()=>jumpToScope("memory",item.scope),"small"),
      btn("会话配置",()=>safe(()=>groupScenario(item.scope)),"small"))
  ]);
  return h("article", {class:"group-card", "data-group-umo":group.umo},
    h("div",{class:"group-card-head"},
      h("div",{class:"grow"},h("h3",{},group.group_display_name || "未命名群聊"),
        h("small",{},`${group.platform || "平台待识别"} · ${group.platform_id} · ${groupSources[group.name_source] || "仅有 ID"}`)),
      memberBadge, btn("修改名称",()=>editGroupLabel(group,revision),"small")),
    h("div",{class:"group-identifiers"}, h("span",{},"群 ID"),h("code",{class:"mono"},group.location),
      h("span",{},"完整 UMO"),h("div",{class:"toolbar"},h("code",{class:"mono grow"},group.umo),btn("复制",()=>copyGroupUMO(group.umo),"small")),
      h("span",{},"平台群名"),h("span",{},group.group_name || "未提供"),
      h("span",{},"转达别名"),h("span",{},(group.relay_aliases||[]).join("、") || "—"),
      h("span",{},"最后活跃"),h("span",{},dt(group.last_seen))),
    h("div",{class:"group-metrics"},count("已识别成员",group.members),count("保留消息",group.messages),
      count("活跃记忆",group.active_memories),count("今日收到",group.received_today),
      count("今日回复",group.replied_today),count("统计期回复",group.replies)),
    h("div",{class:"toolbar"},
      h("span",{class:"muted"},"接管来源："+(group.access_sources?.map(s=>accessSourceNames[s]||s).join("、")||"无")),
      btn("接管配置",()=>goToConfig("access"),"small"),
      group.observed ? btn("查看群成员",()=>safe(()=>showGroupMembers(group)),"small") : null),
    h("div",{class:"group-media"},h("span",{class:"muted"}, "媒体授权"),
      ...(group.media||[]).map(item=>badge(item.label+" · "+(item.authorized ? "已授权" : item.enabled ? "未授权" : "未启用"), item.authorized?"good":"")),
      btn("媒体配置",()=>goToConfig("media"),"small")),
    scopeRows.length ? h("div",{class:"group-personas"}, h("h4",{},"人格与会话"),
      table(["人格 / Scope","成员","保留消息","活跃 / 全部记忆","最近活跃","行为配置","操作"],scopeRows)) :
      h("small",{class:"muted"},"尚无已观察会话；只有真实收到并记录的群消息才能建立会话数据。"));
}

async function renderGroups(token) {
  const f = filterFor("groups");
  const [result] = await Promise.all([get("groups", {q:f.q,offset:f.offset,limit:f.limit}),refreshSessions()]);
  if (!still(token)) return;
  const rows = result.items || [];
  const go = () => { f.offset=0; pageChange("groups"); };
  const q = input(f.q, v=>f.q=v, "搜索群名称 / ID / 人格");
  q.addEventListener("keydown",e=>{if(e.key==="Enter")go();});
  page.replaceChildren(panel("群聊档案",
    h("div",{class:"toolbar"}, h("div",{class:"grow"},q),btn("查询",go),
      btn("添加群聊备注",()=>editGroupLabel(null,result.revision),"small"),
      h("span",{class:"help"},`共 ${fmt(result.total)} 个群聊`),
      helpTip("按照完整群聊 UMO 汇总不同人格。名称只改变界面；成员为已观察用户，消息为仍保留的记录，回复统计随日志统计保留期清理。")),
    rows.length ? h("div",{class:"group-list"},rows.map(row=>groupCard(row,result.revision))) : h("div",{class:"empty"},"没有匹配群聊"),
    pager(f,rows.length,()=>pageChange("groups"),result.total)));
}

async function renderUsers(token) {
  await refreshSessions();
  const f = filterFor("users");
  const res = await get("users/identities", f);
  if (!still(token)) return;
  const rows=(res.items||[]).map(r=>identityCard(r,f.scope));
  page.replaceChildren(
    panel(
      "用户档案",
      h(
        "p",
        { class: "help" },
        "同平台身份自动关联；跨平台账号仅由管理员确认绑定。通用称呼与同人格关系共用，聊天记录和会话权限仍隔离。展开可管理跨平台、认知概述与私聊额度。",
      ),
      filterToolbar("users"),
      h("div",{class:"identity-list"},rows.length?rows:h("div",{class:"empty"},"没有匹配的用户档案")),
      pager(f, rows.length, () => pageChange("users")),
    ),
  );
}

function membershipName(m) {
  const session = state.sessions.find(s => s.scope === m.scope);
  return sessionLabel(session || m);
}
function identityCard(r, selectedScope) {
  const aliases=[...new Set([...(r.custom_aliases||[]),...(r.historical_aliases||[])])];
  const members=r.memberships||[];
  const expanded=state.expandedUsers.has(r.identity_id);
  const body=h("div",{class:"identity-memberships"},members.map(m=>h("div",
    {class:"identity-membership"+(selectedScope===m.scope?" match":"")},
    h("div",{class:"identity-member-heading"},h("strong",{},membershipName(m)),
      badge(m.blocked?"该会话已屏蔽":"该会话允许",m.blocked?"bad":"good")),
    h("div",{class:"help"},"平台昵称："+(m.name||"—")+" · 称呼："+(m.display_name||r.display_name||m.name||"—")),
    h("div",{class:"help"},(m.platform||"")+" · 互动 "+fmt(m.interactions)+" 次"),
    h("details",{class:"help"},h("summary",{},"账号标识"),h("div",{class:"mono"},m.uid+" · "+m.ref)),
    (m.custom_aliases||[]).length?h("div",{class:"help"},"专属别名："+m.custom_aliases.join("、")):null,
    m.note?h("div",{class:"identity-member-note"},m.note):null,
    h("div",{class:"actions"},
      btn("会话设置",()=>editUser(m),"small"),
      btn("迁移旧称呼",()=>editLegacyTitles(m),"small")))));
  const bound=r.bound_accounts||[];
  body.prepend(h("div",{class:"identity-membership"},
    h("div",{class:"identity-member-heading"},h("strong",{},"跨平台账号"),
      btn("关联已有账号",()=>safe(()=>linkUser(r)),"small")),
    h("div",{class:"help"},"统一身份："+r.identity_id+" · "+(r.platform||"")+" · "+r.uid),
    ...bound.map(a=>h("div",{class:"identity-member-heading"},
      h("div",{},h("div",{},a.platform+" · "+a.uid),h("small",{class:"help"},a.share_private?"共享已授权私聊个人事实":"仅共享通用称呼和关系")),
      h("div",{class:"actions"},
        btn(a.share_private?"关闭事实共享":"开启事实共享",()=>safe(()=>changeLink(r,a,"share")),"small"),
        btn("解除关联",()=>safe(()=>changeLink(r,a,"unbind")),"small danger")))),
    r.private_budget?h("div",{class:"identity-member-heading"},
      h("div",{},h("strong",{},"私聊今日 Token"),h("div",{class:"help"},
        fmt(r.private_budget.used)+" / "+fmt(r.private_budget.limit)+(r.private_budget.enabled?"":" · 暂未限制")+
        (r.private_budget.override!==null?" · 专属":" · 默认"))),
      btn("调整额度",()=>editPrivateLimit(r),"small")):null,
    ...(r.relationships||[]).map(rel=>{
      const profile=(r.profiles||[]).find(p=>p.persona===rel.persona);
      const histCount=(profile?.history||[]).length;
      return h("div",{class:"identity-member-heading"},
        h("div",{},h("strong",{},rel.persona+" · 认知概述 / OC 认知卡"),
          profile?.summary?h("div",{class:"help"},profile.summary.slice(0,160)+(profile.summary.length>160?"…":""),
            profile.stale?statusPill("来源已变化","waiting"):statusPill("已生效","success"),
            profile.pending?statusPill("有待审核预览","waiting"):null,
            histCount?h("span",{class:"help"}," · 认知变化 "+histCount+" 条"):null)
          :profile?.pending?h("div",{class:"help"},statusPill("有待审核预览","waiting")," ",String(profile.pending.summary||"").slice(0,120))
          :h("small",{class:"help"},statusPill("尚未生成","waiting"))),
        btn("查看/编辑概述",()=>editIdentityProfile(r,rel.persona),"small"));
    })));
  body.hidden=!expanded;
  const toggle=btn(expanded?"收起会话":"展开会话",()=>{
    body.hidden=!body.hidden;
    if(body.hidden)state.expandedUsers.delete(r.identity_id);else state.expandedUsers.add(r.identity_id);
    toggle.textContent=body.hidden?"展开会话":"收起会话";
    toggle.setAttribute("aria-expanded",String(!body.hidden));
  },"small");
  toggle.setAttribute("aria-expanded",String(expanded));
  const count=Number(r.blocked_count||0), total=members.length;
  return h("article",{class:"identity-card","data-user":r.identity_id},
    h("div",{class:"identity-summary"},
      h("div",{class:"identity-person"},
        h("strong",{},r.display_name||(r.name!==r.identity_id?r.name:"未提供昵称")),
        bound.length?badge((bound.length+1)+" 个已关联账号","good"):null,
        h("div",{class:"help"},r.platform||""),
        aliases.length?h("div",{class:"help",title:aliases.join("、")},"别名："+aliases.slice(0,6).join("、")+(aliases.length>6?"…":"")):null),
      h("div",{class:"identity-scope-count"},
        badge(fmt(r.membership_count??total)+" 个会话"),
        h("div",{class:"help"},fmt(r.group_count)+" 群 · "+fmt(r.private_count)+" 私聊"),
        badge(count===0?"无会话屏蔽":count===total?"全部会话屏蔽":"部分会话屏蔽",count===0?"good":count===total?"bad":"warn")),
      h("div",{class:"identity-relations"},(r.relationships||[]).map(rel=>h("div",{class:"identity-relation"},
        h("div",{},h("strong",{},rel.persona||"默认人格")," · ",badge(rel.familiarity||"初识")),
        h("div",{class:"help"},"累计 "+fmt(rel.interactions)+" 次 · 近7天 "+fmt(rel.recent_interactions)+" 次")))),
      h("div",{class:"actions identity-actions"},
        btn("编辑档案",()=>editGlobalUser(r),"primary small"),toggle,
        btn("关联记忆",()=>{const f=filterFor("memory");Object.assign(f,{scope:"",q:r.identity_id,kind:"",state:"",offset:0});pageChange("memory");},"small"))),
    body);
}

async function linkUser(target) {
  const token=state.epoch;
  let items=[],query="",chosen="",share=false,confirmed=false;
  let name=target.display_name||(target.name!==target.identity_id?target.name:"");
  const choices=selected("",[["","选择已观察的另一平台账号"]],v=>chosen=v);
  async function search() {
    const response=await get("users/identities",{q:query,limit:200});
    items=(response.items||[]).filter(u=>u.identity_id!==target.identity_id&&u.platform!==target.platform&&!(u.bound_accounts||[]).length);
    chosen="";
    choices.replaceChildren(h("option",{value:""},"选择已观察的另一平台账号"),
      ...items.map(u=>h("option",{value:u.identity_id},(u.display_name||(u.name===u.identity_id?"未提供昵称":u.name))+
        " · "+u.platform+" · "+u.uid)));
    choices.value="";
  }
  await search();
  if(!still(token))return;
  showDialog("跨平台账号关联",[
    line("保留为统一身份",h("div",{},target.display_name||target.name," · ",target.platform," · ",target.uid)),
    line("查找可关联账号",h("div",{class:"toolbar"},input(query,v=>query=v,"昵称 / ID"),btn("查询",()=>safe(search),"small"))),
    line("关联账号",choices,"先让另一个平台发送消息并进入用户管理。不会按同名自动合并。"),
    line("共同称呼",input(name,v=>name=v),"用于各已关联账号；不会覆盖会话专属称呼。"),
    check("共享两个已授权私聊中本人稳定事实（不共享群聊、聊天记录、其他人记忆）",share,v=>share=v),
    check("已确认两个账号属于同一人，并获得事实共享所需授权",confirmed,v=>confirmed=v),
  ],async()=>{
    const source=items.find(u=>u.identity_id===chosen);
    if(!source||!confirmed)throw new Error("请选择账号并确认身份");
    await post("users/identity/link",{action:"bind",source:source.identity_id,target:target.identity_id,
      source_revision:source.revision,target_revision:target.revision,display_name:name.trim(),share_private:share,confirm:true});
    notice("账号已关联。原会话、记忆证据及访问权限未改动。","success");
    if(still(token))await renderUsers(token);
  },"确认关联");
}
async function changeLink(target,source,action) {
  const token=state.epoch;
  const message=action==="unbind"?"解除关联？原会话及原记忆不删除，关系和预算恢复分开。":
    source.share_private?"停止两个账号之间的私聊事实共享？":"确认本人同意共享两个已授权私聊中的个人稳定事实？";
  if(!confirm(message))return;
  await post("users/identity/link",{action,source:source.identity_id,target:target.identity_id,
    source_revision:source.revision,target_revision:target.revision,share_private:!source.share_private,confirm:true});
  if(still(token))await renderUsers(token);
}
function editPrivateLimit(r) {
  const token=state.epoch, budget=r.private_budget;
  let value=budget.override??"";
  showDialog("专属私聊额度 · "+(r.display_name||r.name),[
    line("今日用量",h("div",{},fmt(budget.used)+" Token")),
    line("每日 Token 上限",input(value,v=>value=v,"留空继承默认","number"),
      "0 表示不允许模型调用。跨平台统一身份合计；全局私聊预算与主/辅助预算仍同时生效。"),
  ],async()=>{
    const parsed=String(value).trim()===""?null:Number(value);
    if(parsed!==null&&(!Number.isInteger(parsed)||parsed<0||parsed>10000000))throw new Error("范围 0 ～ 10000000");
    await post("users/identity/private_limit",{identity_id:r.identity_id,revision:budget.config_revision,daily_tokens:parsed});
    notice("已保存专属额度","success");
    if(still(token))await renderUsers(token);
  });
}
function editIdentityProfile(r,persona) {
  const token=state.epoch, existing=(r.profiles||[]).find(p=>p.persona===persona);
  let summary=existing?.summary||"", sources=clone(existing?.source_ids||[]);
  let firstImpression=existing?.first_impression||"";
  let card=clone(existing?.card||{facts:[],interests:[],interaction_style:"",impression:""});
  let changeNote="";
  const field=textarea(summary,v=>summary=v,5);
  const firstField=textarea(firstImpression,v=>firstImpression=v,2);
  const factsField=textarea((card.facts||[]).join("\n"),v=>card.facts=v.split("\n").map(x=>x.trim()).filter(Boolean),3);
  const interestsField=input((card.interests||[]).join("、"),v=>card.interests=v.split(/[、,，\n]/).map(x=>x.trim()).filter(Boolean),"留空表示暂无证据");
  const styleField=input(card.interaction_style||"",v=>card.interaction_style=v,"无证据留白");
  const impressionField=textarea(card.impression||"",v=>card.impression=v,3);
  const changeField=input("",v=>changeNote=v,"选填：记录本次认识变化原因（留空不新增历程）");
  const evidence=h("div",{class:"help"});
  const genStatus=h("span",{});
  const renderSources=()=>{evidence.textContent=sources.length?
    "来源："+sources.map(s=>"#"+s.id+(s.title?" "+s.title:"")).join(" · "):
    "无来源记忆；手动概述仅供管理查看。";};
  renderSources();
  const request=btn("按现有记忆生成",()=>safe(async()=>{
    if(!confirm("使用辅助模型生成一份可审核 OC 认知卡预览？本次会消耗辅助 Token，不自动保存。"))return;
    request.disabled=true;
    genStatus.replaceChildren(statusPill("整理中…","running"));
    try{
      const result=await post("users/identity/profile",{action:"generate",identity_id:r.identity_id,persona,confirm:true});
      summary=result.summary||"";field.value=summary;
      if(result.first_impression&&!firstImpression){firstImpression=result.first_impression;firstField.value=firstImpression;}
      if(result.card){
        card=clone(result.card);
        factsField.value=(card.facts||[]).join("\n");
        interestsField.value=(card.interests||[]).join("、");
        styleField.value=card.interaction_style||"";
        impressionField.value=card.impression||"";
      }
      if(result.change_note){changeNote=result.change_note;changeField.value=changeNote;}
      sources=result.sources||[];renderSources();
      genStatus.replaceChildren(statusPill("已生成预览","success"));
    }catch(err){
      genStatus.replaceChildren(statusPill("整理失败","failed"));
      throw err;
    }finally{request.disabled=false;}
  }),"small");
  const pending=existing?.pending;
  const pendingBox=pending?h("div",{class:"oc-pending-box"},
    h("div",{class:"toolbar"},statusPill("待审核自动整理预览","waiting"),
      btn("审核通过并生效",()=>safe(async()=>{
        if(!confirm("确认将待审核预览生效为当前认知卡？"))return;
        await post("users/identity/profile",{action:"approve_pending",identity_id:r.identity_id,persona,revision:existing.revision,confirm:true});
        $("dialog").close();notice("待审核认知卡已生效","success");if(still(token))await renderUsers(token);
      }),"small primary"),
      btn("忽略本次预览",()=>safe(async()=>{
        await post("users/identity/profile",{action:"reject_pending",identity_id:r.identity_id,persona,revision:existing.revision});
        $("dialog").close();notice("已忽略待审核预览");if(still(token))await renderUsers(token);
      }),"small")),
    h("p",{class:"help"},pending.summary||""),
    pending.change_note?h("p",{class:"help"},"变化说明："+pending.change_note):null):null;
  const history=existing?.history||[];
  const historyBox=history.length?h("div",{class:"oc-history-list"},
    ...history.slice().reverse().map(item=>h("div",{class:"oc-history-item"},
      h("strong",{},dt(item.at))," · ",item.change,
      item.source_ids?.length?h("small",{class:"help"},"（证据 "+item.source_ids.map(x=>"#"+x).join("、")+"）"):null))):
    h("small",{class:"help"},"暂无认知变化记录。");
  showDialog("认知概述 · "+(r.display_name||r.name)+" / "+persona,[
    pendingBox,
    line("初印象（建立后保留）",firstField,"首次根据有效证据建立后保留，不随普通更新自动覆盖。"),
    line("概述",field,"只有已保存、全部来源仍有效且在当前会话可见的摘要才提供给聊天模型；不根据跨群资料推断。"),
    line("客观事实（有证据才填，每行一条）",factsField,"未知或无依据项保持留白。"),
    line("兴趣偏好（顿号或逗号分隔）",interestsField),
    line("相处方式",styleField),
    line("肥鱼主观印象（与客观事实分开）",impressionField),
    line("本次变化说明（可选）",changeField),
    line("认知变化历程",historyBox),
    evidence,existing?.stale?statusPill("来源已变化，请重新生成","waiting"):null,
    h("div",{class:"toolbar"},request,genStatus,
      existing?.versions?.length?btn("回退上一版本",()=>safe(async()=>{
        if(!confirm("回退到上一次保存的认知卡版本？"))return;
        await post("users/identity/profile",{action:"rollback",identity_id:r.identity_id,persona,revision:existing.revision,confirm:true});
        $("dialog").close();notice("已回退上一版本","success");if(still(token))await renderUsers(token);
      }),"small"):null,
      existing?btn("清除概述",()=>safe(async()=>{
        if(!confirm("清除概述？原始记忆不删除。"))return;
        await post("users/identity/profile",{action:"clear",identity_id:r.identity_id,persona,revision:existing.revision,confirm:true});
        $("dialog").close();if(still(token))await renderUsers(token);
      }),"small danger"):null)
  ],async()=>{
    if(!summary.trim())throw new Error("概述不能为空");
    await post("users/identity/profile",{action:"save",identity_id:r.identity_id,persona,
      revision:existing?.revision||0,summary:summary.trim(),sources,
      first_impression:firstImpression.trim(),card,change_note:changeNote.trim()});
    notice("概述已保存","success");
    if(still(token))await renderUsers(token);
  });
}

function editGlobalUser(r) {
  const token=state.epoch;
  const d={identity_id:r.identity_id,revision:r.revision,display_name:r.display_name||"",
    custom_aliases:clone(r.custom_aliases||[]),relationships:clone(r.relationships||[])};
  showDialog("编辑档案 · "+(r.display_name||r.name),[
    line("真实 ID / 统一身份",h("div",{class:"mono"},r.uid," / ",r.identity_id)),
    line("平台实例",h("div",{},r.platform||""," · ",r.platform_id||"")),
    line("通用称呼",input(d.display_name,v=>d.display_name=v),
      "在所有关联会话可用；已有会话专属称呼优先。留空则使用各会话原昵称。"),
    line("历史昵称（所有会话汇总）",h("div",{},(r.historical_aliases||[]).join("、")||"—"),
      "自动观察的其他会话昵称仅用于后台识别，不会自动发送给当前聊天模型。"),
    line("通用别名（每行一个）",textarea(d.custom_aliases.join("\n"),v=>d.custom_aliases=v.split("\n").map(x=>x.trim()).filter(Boolean)),
      "只填写适合所有这些会话使用的称呼；不改变真实身份。"),
    ...d.relationships.map(rel=>h("div",{class:"panel identity-relation-editor"},
      h("h3",{},rel.persona||"默认人格"),
      h("p",{class:"help"},"同人格的 "+fmt(rel.membership_count)+" 个会话共享 · 累计 "+fmt(rel.interactions)+" 次互动"),
      line("关系标签",selected(rel.role,[["member","普通群友"],["friend","朋友"]],v=>rel.role=v)),
      line("熟悉度",selected(rel.familiarity_override||"auto",
        [["auto","自动（累计真实互动）"],["stranger","初识"],["normal","一般"],["familiar","熟悉"],["close","常聊"]],
        v=>rel.familiarity_override=v)),
      line("好感度（0-100）",input(rel.affinity,v=>rel.affinity=Number(v),"","number"))))
  ],async()=>{
    const prior=new Map((r.relationships||[]).map(x=>[x.persona,x]));
    const changes=d.relationships.filter(x=>{
      const old=prior.get(x.persona);
      return ["role","familiarity_override","affinity"].some(key=>x[key]!==old?.[key]);
    }).map(x=>({persona:x.persona,revision:x.revision,role:x.role,affinity:x.affinity,familiarity_override:x.familiarity_override}));
    await post("users/identity/save",{identity_id:d.identity_id,revision:d.revision,display_name:d.display_name,
      custom_aliases:d.custom_aliases,relationships:changes});
    notice("统一用户档案已保存。会话规则未改变。","success");
    if(still(token))await renderUsers(token);
  });
}

function editUser(r) {
  const token = state.epoch;
  const d = {
    scope:r.scope,uid:r.uid,display_name:r.display_name||"",note:r.note||"",deny_reply:r.deny_reply||"",
    blocked: !!r.blocked,
    habit_opt_in:!!r.habit_opt_in,
    deny_keywords: clone(r.deny_keywords || []),
    custom_aliases: clone(r.custom_aliases || []),
  };
  showDialog(
    `会话设置 · ${r.display_name || r.name}`,
    [
      line("真实 ID · 内部身份代号", h("div", { class: "mono" }, r.uid, " / ", r.ref)),
      line("所属会话",h("div",{},membershipName(r))),
      line("当前平台昵称（自动更新）", h("div", {}, r.name || "—")),
      line(
        "本会话专属称呼",
        input(d.display_name, (v) => (d.display_name = v)),
        "留空使用通用称呼或本会话平台昵称，不影响其他会话。",
      ),
      line("历史昵称（自动记录）", h("div", {}, (r.historical_aliases || []).join("、") || "—")),
      line("自定义别名（每行一个）", textarea(d.custom_aliases.join("\n"), (v) => {
        d.custom_aliases = v.split("\n").map((x) => x.trim()).filter(Boolean);
      }), "可维护群友叫法。重复昵称不会被自动合并为同一个人。"),
      line(
        "备注 / 称呼规则",
        textarea(d.note, (v) => (d.note = v)),
      ),
      check("仅在该会话屏蔽（不回复、不学习）", d.blocked, (v) => (d.blocked = v)),
      check("本人已同意归纳习惯（撤回会删除其习惯候选和派生记录）",d.habit_opt_in,v=>d.habit_opt_in=v),
      line(
        "拒绝回答的关键词（每行一个）",
        textarea(
          d.deny_keywords.join("\n"),
          (v) =>
            (d.deny_keywords = v
              .split("\n")
              .map((x) => x.trim())
              .filter(Boolean)),
        ),
        "触发时使用固定回复，不让模型处理被拒绝的请求。",
      ),
      line(
        "拒绝回复",
        input(d.deny_reply, (v) => (d.deny_reply = v)),
      ),
    ],
    async () => {
      await post("users/save", d);
      notice("会话设置已保存", "success");
      if (still(token)) await renderUsers(token);
    },
  );
}

function editLegacyTitles(r) {
  const token=state.epoch;
  let old="老大", name=/^(老大|主人|主人大人|owner|管理员)$/i.test(r.display_name||r.name||"")?"":(r.display_name||r.name||"");
  let plan=null, chosen=new Set(), rename=true;
  const output=h("div",{class:"legacy-preview"});
  const invalidate=()=>{plan=null;chosen.clear();output.replaceChildren(h("p",{class:"help"},"名称或范围已变更，请重新预览。"));};
  const preview=async()=>safe(async()=>{
    plan=await post("users/legacy_preview",{scope:r.scope,ref:r.ref,old,name});
    chosen=new Set();
    output.replaceChildren(
      h("p",{class:"help"},"命中 "+plan.rows.length+" 条关联记忆。请逐条核对并选择。只改变派生正文；原证据、日期、人物 ID 和历史版本保留。"),
      ...plan.rows.map(item=>h("div",{class:"panel legacy-record"},
        check("修改记忆 #"+item.id,false,v=>v?chosen.add(item.id):chosen.delete(item.id)),
        ...Object.entries(item.changes).map(([key,val])=>h("div",{},
          h("div",{class:"label"},key),
          h("pre",{class:"legacy-before"},val.before),
          h("pre",{class:"legacy-after"},val.after))))))
    ;
  });
  showDialog("迁移旧称呼 · "+(r.name||r.ref),[
    line("固定身份",h("div",{class:"mono"},r.uid," / ",r.ref)),
    line("旧称呼",selected(old,["老大","主人","主人大人","owner","管理员"],v=>{old=v;invalidate()})),
    line("正常昵称",input(name,v=>{name=v;invalidate()})),
    check("同时设为此人的聊天称呼",rename,v=>rename=v),
    btn("预览替换",preview,"secondary"),output
  ],async()=>{
    if(!plan) throw new Error("请先预览并选择需要修改的记录");
    if(!chosen.size&&!rename) throw new Error("没有选中修改项");
    if(!confirm("确认按预览定向替换所选记录？")) throw new Error("已取消操作");
    const res=await post("users/legacy_apply",{scope:r.scope,ref:r.ref,old,name,revision:plan.revision,selected:[...chosen],rename_display:rename,confirm:true});
    notice("已修改 "+res.changed+" 条记忆；原始证据保留。","success");
    if(still(token)) await renderUsers(token);
  },"确认所选修改");
}

async function renderMemory(token) {
  await refreshSessions();
  const f = filterFor("memory");
  const kind = selected(
    f.kind || "",
    [
      ["", "所有类型"],
      ...["core", "profile", "experience", "ordinary", "temporary","habit"].map((x) => [
        x,
        label(x),
      ]),
    ],
    (v) => (f.kind = v),
  );
  const stat = selected(
    f.state || "",
    [
      ["", "全部状态"],
      ...["active", "archived", "expired"].map((x) => [x, label(x)]),
    ],
    (v) => (f.state = v),
  );
  const [res,directory] = await Promise.all([get("memories", f),get("directory").catch(()=>state.directory)]);
  if (!still(token)) return;
  const persons=new Map();
  for(const u of (directory?.users||[]))if(u.identity_id&&!persons.has(u.identity_id))
    persons.set(u.identity_id,(u.name||"未提供昵称")+" · "+u.id);
  const personFilter=selected(persons.has(f.q)?f.q:"",[["","全部相关人物"],...[...persons].map(([id,name])=>[id,name])],v=>{
    f.q=v;f.offset=0;pageChange("memory");
  });
  const rows = (res.items || []).map((r) => [
    h(
      "div",
      {},
      h("strong", {}, r.title),
      h("div", { class: "help" }, r.subject === "group" ? "该会话公共事实/事件" : r.subject_name || r.subject),
      ...(r.participants || []).map((p) => h("div", { class: "help identity-detail" },
        `${p.display_name || p.common_display_name || (p.ref===r.subject?r.subject_name:p.name) || "未提供昵称"}`)),
      h("div", { class: "help" }, scopeName(r.scope)),
    ),
    h(
      "div",
      { class: "statusline" },
      badge(r.kind),
      badge(r.state, r.state === "active" ? "good" : "warn"),
      badge(r.clarity),
      r.pinned ? badge("置顶", "good") : null,
    ),
    r.display_text || r.visible_text,
    `${r.importance} / ${Number(r.confidence).toFixed(2)}`,
    dt(r.updated),
    h(
      "div",
      { class: "actions" },
      btn("查看/编辑", () => editMemory(r), "small"),
      btn("历史", () => memoryHistory(r), "small"),
      btn(
        r.state === "active" ? "归档" : "恢复",
        () =>
          safe(async () => {
            await post("memories/action", {
              id: r.id,
              action: r.state === "active" ? "archive" : "restore",
            });
            if (still(token)) await renderMemory(token);
          }),
        "small",
      ),
      btn(
        "删除",
        () =>
          safe(async () => {
            if (
              !confirm(
                `删除「${r.title}」及其历史版本？短期原始消息仍按保留期清理。`,
              )
            )
              return;
            await post("memories/action", {
              id: r.id,
              action: "delete",
              confirm: true,
            });
            if (still(token)) await renderMemory(token);
          }),
        "small danger",
      ),
    ),
  ]);
  page.replaceChildren(
    panel(
      "长期记忆",
      h(
        "p",
        { class: "help" },
        "重要性不随时间降低；清晰度影响日常回忆的内容。深层存档保留详细事实。支持按用户ID、稳定身份代号、现用或历史昵称搜索个人及关联的多人记忆。",
      ),
      h(
        "div",
        { class: "toolbar" },
        btn("＋ 手动添加记忆", () => editMemory(null), "primary"),
        btn("人格数据管理", editPersonaMerge, "small"),
        btn("整理一批", () => runAction("memory_flush", f.scope), "small"),
      ),
      filterToolbar("memory", [personFilter,kind, stat]),
      table(
        [
          "记忆",
          "类型 / 状态",
          "当前可见内容",
          "重要性 / 置信度",
          "更新时间",
          "操作",
        ],
        rows,
      ),
      pager(f, rows.length, () => pageChange("memory")),
    ),
  );
}
async function editPersonaMerge() {
  await safe(async () => {
    const token = state.epoch;
    const result = await get("personas/merge_options");
    if (!still(token)) return;
    const personas = result.personas || [];
    if (personas.length < 2) {
      showDialog("人格数据管理", [
        h("p", { class: "help" }, "请先在同一授权会话中分别使用两个人格，系统需要已有的来源和目标会话。"),
      ], null);
      return;
    }
    const names = {
      people: "人物和唯一别名", memories: "记忆", relationships: "人格关系",
      interactions: "会话互动", styles: "已批准表达", research: "公开学习笔记",
    };
    const statuses = { copy: "可复制", conflict: "冲突", identical: "目标已有", imported: "已迁移" };
    const enabled = new Set(["people", "memories", "relationships"]);
    const choices = new Map();
    const output = h("div", {});
    const scope = selected("", [], reset);
    const options = [["", "请选择"], ...personas.map((person) => [person.id, person.id])];
    const source = selected("", options, refreshScopes);
    const target = selected("", options, refreshScopes);
    let revision = 0;
    let plan = null;
    let currentSpec = null;

    function reset() {
      ++revision;
      plan = null;
      choices.clear();
      output.replaceChildren();
    }
    function chatKey(chat) {
      return JSON.stringify([chat.platform, chat.platform_id, chat.kind, chat.location]);
    }
    function chatLabel(chat) {
      return chat ? sessionLabel(chat,false) + " · " + chat.platform_id : "—";
    }
    function refreshScopes() {
      reset();
      const from = personas.find((person) => person.id === source.value)?.sessions || [];
      const to = new Set((personas.find((person) => person.id === target.value)?.sessions || []).map(chatKey));
      scope.replaceChildren(h("option", { value: "" }, "全部匹配会话"),
        ...from.filter((chat) => to.has(chatKey(chat)))
          .map((chat) => h("option", { value: chat.scope }, chatLabel(chat))));
    }
    refreshScopes();

    function projectRow(item, sessions) {
      const info = [h("strong", {}, item.title),
        h("small", { class: "help" }, item.scope ? chatLabel(sessions.get(item.scope)) : "该人格的公开资料")];
      let control = label(statuses[item.status]);
      if (item.status === "copy")
        control = check("复制", true, (value) => {
          if (value) choices.set(item.id, { id: item.id, choice: "copy" });
          else choices.delete(item.id);
        });
      if (item.status === "conflict") {
        const values = { ...item.target };
        const manual = h("div", { hidden: true });
        const setValue = (key, value) => { values[key] = value; };
        const textFields = { title: "标题", full_text: "完整记忆", gist: "要旨", trace: "印象" };
        if (item.kind === "memories") {
          for (const [key, name] of Object.entries(textFields))
            manual.append(line(name, textarea(values[key], (value) => setValue(key, value), 2)));
        } else {
          manual.append(
            line("关系", selected(values.role, [["member", "普通群友"], ["friend", "朋友"]],
              (value) => setValue("role", value))),
            line("好感", input(values.affinity, (value) => setValue("affinity", value.trim() ? Number(value) : null),
              "0–100", "number")),
            line("熟悉度", selected(values.familiarity_override,
              [["auto", "自动"], ["stranger", "陌生"], ["normal", "普通"], ["familiar", "熟悉"], ["close", "亲近"]],
              (value) => setValue("familiarity_override", value))),
          );
        }
        control = h("details", {},
          h("summary", {}, "查看冲突与处理方式"),
          h("p", {}, "来源"),
          h("pre", {}, item.kind === "memories" ? Object.keys(textFields)
            .map((key) => textFields[key] + " " + item.source[key]).join("\n") : JSON.stringify(item.source)),
          h("p", {}, "目标"),
          h("pre", {}, item.kind === "memories" ? Object.keys(textFields)
            .map((key) => textFields[key] + " " + item.target[key]).join("\n") : JSON.stringify(item.target)),
          selected("target", [["target", "保留目标"], ["source", "使用来源"], ["manual", "手工合并"]], (value) => {
            manual.hidden = value !== "manual";
            if (value === "target") choices.delete(item.id);
            else choices.set(item.id, { id: item.id, choice: value, ...(value === "manual" ? { values } : {}) });
          }),
          manual,
        );
      }
      return [h("div", {}, ...info), names[item.kind], statuses[item.status], control];
    }

    async function preview() {
      reset();
      const request = revision;
      currentSpec = { source: source.value, target: target.value, scope: scope.value, sections: [...enabled] };
      const next = await post("personas/merge_preview", currentSpec);
      if (request !== revision || !still(token) || !$("dialog").open) return;
      plan = next;
      const sessions = new Map(plan.sessions.map((chat) => [chat.scope, chat]));
      for (const item of plan.items) {
        if (item.status === "copy") choices.set(item.id, { id: item.id, choice: "copy" });
      }
      output.replaceChildren(
        h("p", { class: "help" }, "匹配会话 " + plan.sessions.length + " 个 · 预览 " + plan.items.length
          + " 项 · 因身份/权限/习惯同意跳过的记忆 " + (plan.skipped?.memory_permission || 0) + " 条"),
        table(["项目 / 会话", "类别", "状态", "操作"], plan.items.map((item) => projectRow(item, sessions))),
      );
    }

    showDialog("人格数据管理", [
      h("p", { class: "help" }, "仅复制已授权的匹配现有会话数据。源人格、目标安全设置、原始消息与用量账本都会保留。冲突默认保留目标。"),
      line("来源人格", source),
      line("目标人格", target),
      line("来源会话", scope),
      h("div", { class: "toolbar" }, ...Object.entries(names)
        .filter(([key]) => key !== "interactions")
        .map(([key, title]) => check(title, enabled.has(key), (value) => {
          if (value) enabled.add(key);
          else enabled.delete(key);
          reset();
        }))),
      btn("只读预览", () => safe(preview)),
      output,
    ], async () => {
      if (!plan || !choices.size) throw new Error("请先预览并选择要复制或处理的项目");
      if (!confirm("确定将所选的 " + choices.size + " 项数据写入目标人格？系统将先创建一致性备份。"))
        throw new Error("已取消确认，数据库未修改");
      const report = await post("personas/merge_apply", {
        ...currentSpec, revision: plan.revision, actions: [...choices.values()], confirm: true,
      });
      if (still(token)) await renderMemory(token);
      notice("人格合并完成 · " + Object.entries(report.counts).filter(([key, value]) => names[key] && value)
        .map(([key, value]) => names[key] + " " + value + " 项").join("、")
        + " · 已处理冲突 " + report.conflicts_resolved + " 项 · 备份 persona_merge_backups/" + report.backup,
        "good");
    }, "确认合并");
  });
}
async function editMemory(r) {
  const token = state.epoch;
  if(r?.kind==="habit"){
    const d={...r,pinned:false};
    showDialog("修正习惯印象",[
      line("人物 / 稳定主题",h("p",{},r.subject_name||r.subject," · ",r.topic_key)),
      line("有效期（随实际新证据更新）",h("p",{},dt(r.valid_until))),
      line("标题",input(d.title,v=>d.title=v)),
      line("完整印象",textarea(d.full_text,v=>d.full_text=v,4),"只允许粗略兴趣或自愿分享的聊天习惯，不记录现实时刻与行踪。"),
      line("语义要旨",textarea(d.gist,v=>d.gist=v,3)),
      line("简短印象",input(d.trace,v=>d.trace=v)),
      line("重要性",input(d.importance,v=>d.importance=Number(v),"","number")),
      line("归纳证据（只读）",h("pre",{},JSON.stringify(r.evidence||[],null,2)))
    ],async()=>{
      await post("memories/save",d);notice("已修正归纳文本；证据和有效期未改变。","success");
      if(still(token)) await renderMemory(token);
    });
    return;
  }
  await safe(async () => {
    if (!state.sessions.length)
      throw new Error("先让插件观察或接管至少一个会话。");
    const d = r
      ? { ...r, pinned: !!r.pinned, participant_refs: (r.participant_refs || []).filter((ref) => ref !== r.subject) }
      : {
          scope: filterFor("memory").scope || state.sessions[0].scope,
          subject: "group",
          participant_refs: [],
          kind: "core",
          topic_key: "",
          title: "",
          full_text: "",
          gist: "",
          trace: "",
          importance: 80,
          pinned: false,
          valid_until: null,
        };
    const subjectBox = h("div");
    const relatedBox = h("div", { class: "identity-options" });
    let found = [], lookupQ = "", revision = 0;
    const persons = new Map((r?.participants || []).map((p) => [p.ref, p]));
    function identityLabel(p) {
      return `${p.effective_display_name || p.display_name || p.common_display_name || p.name || p.ref} · ${p.uid || p.ref}`;
    }
    const redraw = () => {
      const refs = [...new Set([d.subject, ...d.participant_refs, ...found.map((p) => p.ref)])].filter((ref) => ref !== "group");
      const list = refs.map((ref) => persons.get(ref) || { ref, name: ref });
      subjectBox.replaceChildren(
        selected(
          d.subject,
          [
            ["group", "该会话公共事实/事件"],
            ...list.map((p) => [p.ref, identityLabel(p)]),
          ],
          (v) => {
            d.subject = v;
            d.participant_refs = d.participant_refs.filter((ref) => ref !== v);
            redraw();
          },
        ),
      );
      const other = list.filter((p) => p.ref !== d.subject);
      relatedBox.replaceChildren(...(other.length ? other.map((p) => check(identityLabel(p), d.participant_refs.includes(p.ref), (yes) => {
        d.participant_refs = yes ? [...new Set([...d.participant_refs, p.ref])] : d.participant_refs.filter((ref) => ref !== p.ref);
        redraw();
      })) : [h("p", { class: "help" }, "没有其他匹配人物。") ]));
    };
    const updatePersons = async () => {
      const rev = ++revision;
      const list = (await get("users", { scope: d.scope, q: lookupQ, limit: 200 })).items || [];
      if (rev !== revision) return;
      found = list;
      for (const person of list) persons.set(person.ref, person);
      redraw();
    };
    const lookup = input("", (v) => (lookupQ = v), "昵称 / 别名 / 真实 ID / 内部代号");
    lookup.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); safe(updatePersons); } });
    await updatePersons();
    const fields = [
      line(
        "会话（作用域）",
        r
          ? h("p", { class: "mono" }, scopeName(r.scope))
          : scopeSelect(
              d.scope,
              async (v) => {
                d.scope = v;
                d.subject = "group";
                d.participant_refs = [];
                found = [];
                persons.clear();
                lookupQ = "";
                lookup.value = "";
                redraw();
                await safe(updatePersons);
              },
              false,
            ),
      ),
      line("查找人物", h("div", { class: "actions" }, lookup, btn("查找", () => safe(updatePersons), "small")), "搜索此会话内的用户；结果最多200位，已选择的关联人物保留。"),
      line("记忆对象", subjectBox),
      line("其他关联人物（可多选）", relatedBox, "个人记忆自动关联主体。多人经历可以选择其他相关群友；关联通过稳定ID保存，不依赖正文昵称。"),
      line(
        "记忆类型",
        selected(
          d.kind,
          ["core", "profile", "experience", "ordinary", "temporary"],
          (v) => (d.kind = v),
        ),
      ),
      line(
        "稳定主题键",
        input(
          d.topic_key,
          (v) => (d.topic_key = v),
          "例如 birthday，空白时使用标题",
        ),
      ),
      line(
        "标题",
        input(d.title, (v) => (d.title = v)),
      ),
      line(
        "完整事实 / 经历",
        textarea(d.full_text, (v) => (d.full_text = v), 5),
      ),
      line(
        "语义要旨（清楚/模糊时可见）",
        textarea(d.gist, (v) => (d.gist = v), 3),
        "保留主旨，不能添加未经证实的细节。",
      ),
      line(
        "最短印象",
        input(d.trace, (v) => (d.trace = v)),
      ),
      line(
        "重要程度（0-100）",
        input(d.importance, (v) => (d.importance = Number(v)), "", "number"),
      ),
      check("永久置顶", d.pinned, (v) => (d.pinned = v)),
      line(
        "临时事项有效期（ISO 日期／时间）",
        input(
          d.valid_until ? new Date(d.valid_until * 1000).toISOString() : "",
          (v) => (d.valid_until = v),
          "YYYY-MM-DDTHH:mm:ss+08:00",
        ),
      ),
    ];
    if (r?.evidence?.length)
      fields.push(
        line(
          "原始证据（只读）",
          h("pre", {}, JSON.stringify(r.evidence, null, 2)),
        ),
      );
    showDialog(r ? "编辑记忆" : "添加记忆", fields, async () => {
      await post("memories/save", d);
      notice("记忆已保存", "success");
      if (still(token)) await renderMemory(token);
    });
  });
}
async function memoryHistory(r) {
  safe(async () => {
    const v = await get("memories/versions", { id: r.id });
    const items = v.items || [];
    showDialog(
      "记忆历史 · " + r.title,
      [
        h(
          "p",
          { class: "help" },
          "修订前内容作为历史保存，不会自动当成当前事实。",
        ),
        ...(items.length
          ? items.map((x) =>
              h(
                "div",
                { class: "panel" },
                h("h3", {}, dt(x.saved) + " · " + x.reason),
                x.snapshot?.participant_refs?.length ? h("p", { class: "help" }, `关联身份：${x.snapshot.participant_refs.join("、")}`) : null,
                h("pre", {}, x.snapshot?.full_text || "暂无正文"),
              ),
            )
          : [h("div", { class: "empty" }, "暂无历史版本")]),
      ],
      null,
    );
  });
}

async function renderLearning(token) {
  await refreshSessions();
  const f = filterFor("learning");
  const sel = selected(
    f.status || "",
    [
      ["", "所有状态"],
      ...["pending", "approved", "rejected"].map((v) => [v, label(v)]),
    ],
    (v) => (f.status = v),
  );
  const res = await get("styles", f);
  if (!still(token)) return;
  const rows = (res.items || []).map((r) => [
    scopeName(r.scope),
    h(
      "div",
      {},
      h("strong", {}, r.pattern),
      h("div", { class: "help" }, label(r.kind)),
    ),
    r.meaning,
    h("div", {}, r.example),
    h("div",{},`${Number(r.confidence).toFixed(2)} · ${r.count} 次`,
      h("small",{class:"help"},r.verified_batches?`学习价值 ${Number(r.learning_value).toFixed(2)} · 独立证据 ${r.verified_batches} 批`:"旧版 / 手动记录")),
    badge(
      r.status,
      r.status === "approved"
        ? "good"
        : r.status === "rejected"
          ? "bad"
          : "warn",
    ),
    h(
      "div",
      { class: "actions" },
      btn("编辑", () => editStyle(r), "small"),
      r.status !== "approved"
        ? btn("批准", () => styleAction(r, "save", "approved"), "small")
        : null,
      r.status !== "rejected"
        ? btn("拒绝", () => styleAction(r, "save", "rejected"), "small")
        : null,
      btn("回滚", () => styleAction(r, "undo"), "small"),
      btn("删除", () => styleAction(r, "delete"), "small danger"),
    ),
  ]);
  page.replaceChildren(
    panel(
      "表达模式与黑话",
      h(
        "p",
        { class: "help" },
        "优先学习群独有含义与重复群梗；置信度和学习价值独立。新记录需真实证据，自动审批需独立批次支持。已审核的旧记录保留。",
      ),
      h(
        "div",
        { class: "toolbar" },
        btn("学习一批", () => runAction("style_flush", f.scope)),
      ),
      filterToolbar("learning", [sel]),
      table(
        ["会话", "表达", "含义", "示例", "置信度 / 学习价值", "状态", "操作"],
        rows,
      ),
      pager(f, rows.length, () => pageChange("learning")),
    ),
  );
}
function styleAction(r, action, status) {
  const token = state.epoch;
  safe(async () => {
    if (action === "delete" && !confirm(`删除表达「${r.pattern}」？`)) return;
    await post("styles/action", {
      id: r.id,
      action,
      status,
      confirm: action === "delete",
    });
    if (still(token)) await renderLearning(token);
  });
}
function editStyle(r) {
  const d = { ...r },
    token = state.epoch;
  showDialog(
    "编辑表达",
    [
      line(
        "表达",
        input(d.pattern, (v) => (d.pattern = v)),
      ),
      line(
        "含义",
        textarea(d.meaning, (v) => (d.meaning = v)),
      ),
      line(
        "示例",
        textarea(d.example, (v) => (d.example = v)),
      ),
      line(
        "状态",
        selected(
          d.status,
          ["pending", "approved", "rejected"],
          (v) => (d.status = v),
        ),
      ),
    ],
    async () => {
      await post("styles/action", { ...d, action: "save" });
      if (still(token)) await renderLearning(token);
    },
  );
}

async function renderUsage(token) {
  const f = filterFor("usage");
  f.days ||= 15;
  const [res, mediaStatus] = await Promise.all([
    get("usage", {days: f.days}),
    get("media/status").catch(() => ({jobs: [], items: []})),
  ]);
  if (!still(token)) return;
  const rows = (res.items || []).filter(r=>!f.pool || r.budget_pool===f.pool);
  const total = rows.reduce(
    (s, r) => s + r.input_other + r.input_cached + r.output,
    0,
  );
  const cache = rows.reduce((s, r) => s + r.input_cached, 0);
  const calls = rows.reduce((s, r) => s + r.calls, 0);
  const estimated = rows.reduce((s, r) => s + r.estimated, 0);
  const m = {};
  for (const r of rows)
    m[r.module] =
      (m[r.module] || 0) + r.input_other + r.input_cached + r.output;
  const bars = Object.entries(m)
    .sort((a, b) => b[1] - a[1])
    .map(([k, v]) =>
      h(
        "div",
        { class: "bar-row" },
        h("span", {}, label(k)),
        h(
          "div",
          {},
          h("i", { style: `width:${total ? (v / total) * 100 : 0}%` }),
        ),
        h("span", {}, fmt(v)),
      ),
    );
  page.replaceChildren(
    panel("今日独立 Token 预算", budgetBars(res.budgets), btn("配置预算",()=>goToConfig("budget"),"small")),
    ...((res.private||[]).length?[panel("今日私聊 Token",
      h("p",{class:"help"},"按统一身份汇总已接管私聊的主聊天与辅助用量。专属额度在用户管理中设置。"),
      table(["统一身份","Token","调用数"],res.private.map(r=>[r.identity_id,fmt(r.tokens),fmt(r.calls)])),
      btn("用户管理",()=>pageChange("users"),"small"))]:[]),
    h(
      "div",
      { class: "cards" },
      card("合计 Token", fmt(total)),
      card("缓存输入", fmt(cache)),
      card("API 调用", fmt(calls)),
      card("估算调用", fmt(estimated), "未收到供应商 Token 用量"),
    ),
    panel(
      "模块分布",
      h(
        "div",
        { class: "toolbar" },
        h("label", { class: "help" }, "时间范围"),
        selected(
          String(f.days),
          [
            ["7", "过去7天"],
            ["15", "过去15天"],
            ["30", "过去30天"],
            ["90", "过去90天"],
          ],
          (v) => {
            f.days = Number(v);
            pageChange("usage");
          },
        ),
        selected(f.pool || "", [["", "全部预算池"],["chat","主聊天"],["auxiliary","辅助任务"]],
          v => { f.pool=v; pageChange("usage"); }),
      ),
      ...bars,
    ),
    ...((res.media || []).length ? [panel("媒体用量",
      table(["日期", "能力", "Provider", "用量（含估算）", "成功 / 失败 / 未知 / 取消", "估算费用 CNY"],
        res.media.map(row => [row.day, label(row.kind), row.provider,
          `${fmt(row.used)} ${label(row.unit)} · ${fmt(row.estimated_units)} 估算 · ${fmt(row.pending_units)} 预留`,
          `${row.success} / ${row.failed} / ${row.unknown} / ${row.cancelled}`, row.cost_cny_estimate ?? "未配置"])),
    )] : []),
    ...((mediaStatus.jobs || []).length ? [panel("媒体任务状态",
      h("div", {class:"toolbar"}, h("small", {}, "执行与发送状态分开记录；失败/未知后不会自动重试。"),
        btn("刷新任务", () => pageChange("usage"), "small")),
      table(["任务","能力","Provider","状态","开始时间","原因"], mediaStatus.jobs.map(job =>
        [job.job, label(job.kind), [label(job.backend), job.provider].filter(Boolean).join(" · "),
          badge(job.status), dt(job.started), label(job.reason)]))
    )] : []),
    panel(
      "每日用量明细",
      h("p", { class: "help" }, res.note || ""),
      table(
        [
          "日期",
          "预算池",
          "模块",
          "Provider",
          "请求 / 错误",
          "未缓存输入",
          "缓存输入",
          "输出",
          "估算调用",
          "平均耗时",
          "估算费用 CNY",
        ],
        rows.map((r) => [
          r.day,
          label(r.budget_pool),
          label(r.module),
          r.provider,
          `${r.calls} / ${r.failures}`,
          fmt(r.input_other),
          fmt(r.input_cached),
          fmt(r.output),
          r.estimated,
          `${(r.elapsed_ms / Math.max(1, r.calls) / 1000).toFixed(2)}s`,
          r.cost_cny_estimate ?? "未配置",
        ]),
      ),
    ),
  );
}

async function renderLogs(token) {
  const f = filterFor("logs");
  f.limit = 400;
  const [r] = await Promise.all([get("logs", {
    day: f.day || "",
    q: f.q || "",
    level: f.level || "",
    module: f.module || "",
    limit: f.limit,
  }),refreshSessions().catch(()=>[])]);
  if (!still(token)) return;
  if (!f.day) f.day = (r.days || [])[0] || "";
  const days = [["", "今日"], ...(r.days || []).map((x) => [x, x])];
  const d = selected(f.day, days, (v) => (f.day = v));
  const level = selected(
    f.level || "",
    [["", "全部等级"], ...["DEBUG", "INFO", "WARNING", "ERROR"]],
    (v) => (f.level = v),
  );
  const mod = selected(
    f.module || "",
    [
      ["", "所有模块"],
      ...[
        "CORE",
        "CHAT",
        "DECISION",
        "REPLY",
        "MEMORY",
        "LEARNING",
        "TOKEN",
        "TOOL",
        "VISION",
        "MEDIA",
        "DOTA",
        "BALANCE",
        "CONFIG",
        "USER",
        "PERSONA",
        "INTERRUPT",
        "RESEARCH",
        "RELAY",
      ],
    ],
    (v) => (f.module = v),
  );
  const q = input(f.q, (v) => (f.q = v), "搜索日志");
  q.addEventListener("keydown", (e) => {
    if (e.key === "Enter") pageChange("logs");
  });
  const rows = (r.items || []).map((x) => [
    h("span",{title:x.time},String(x.time||"—").replace("T"," ").replace(/\+08:00$/,"")),
    badge(
      x.level,
      x.level === "ERROR" ? "bad" : x.level === "WARNING" ? "warn" : "",
    ),
    x.module,
    x.code,
    scopeName(x.scope),
    [...new Set([x.status, x.error_kind === "unknown" ? "故障详情不可识别" : x.error_kind, x.reason]
      .filter(Boolean).map(label))].join(" · "),
    h(
      "span",
      { class: "mono" },
      Object.entries(x)
        .filter(
          ([k]) =>
            !["time", "level", "module", "code", "scope", "reason"].includes(k),
        )
        .map(([k, v]) => `${k}=${v}`)
        .join(" · "),
    ),
  ]);
  page.replaceChildren(
    panel(
      "独立日志",
      h(
        "p",
        { class: "help" },
        "原因列区分本地跳过、模型静默、预算与调用异常，支持按原因码搜索。每日或分片日志按配置自动清理，显示最近最多 400 条匹配记录。",
      ),
      h(
        "div",
        { class: "toolbar log-filters" },
        d,
        level,
        mod,
        h("div", { class: "grow" }, q),
        btn("搜索", () => pageChange("logs")),
        btn("立即维护", () => runAction("maintenance"), "small"),
      ),
      table(
        ["北京时间", "等级", "模块", "事件", "会话短标识", "原因", "统计"],
        rows,
        "logs-table",
      ),
    ),
  );
}

function sourceLink(s){
  const text=(s.title||"来源")+" · "+(s.date||"未知日期");
  if(!/^https:\/\/(?:www\.opendota\.com\/matches\/\d+|api\.opendota\.com\/api\/heroStats|store\.steampowered\.com\/news\/app\/\d+\/view\/\d+)$/.test(s.url||""))
    return h("span",{},text);
  return h("a",{href:s.url,target:"_blank",rel:"noopener noreferrer"},text);
}
async function renderResearch(token){
  const f=filterFor("research");
  const result=await get("research",{q:f.q,offset:f.offset,limit:f.limit});
  if(!still(token)) return;
  const settings=result.settings||{};
  const overview=result.overview||{};
  const q=input(f.q,v=>f.q=v,"公开主题或见闻关键词");
  const go=()=>{f.offset=0;pageChange("research");};
  q.addEventListener("keydown",e=>{if(e.key==="Enter")go();});
  const notes=(result.items||[]).map(r=>{
    const sourceMap=new Map((r.sources||[]).map(s=>[s.id,s]));
    const citations=p=>(p.refs||[]).map(ref=>sourceMap.has(ref)?h("span",{class:"help citation"},sourceLink(sourceMap.get(ref))):null);
    const op=r.opinion||{};
    const action=async act=>safe(async()=>{
      if(act==="delete"&&!confirm("删除本条公开见闻？"))return;
      await post("research/action",{id:r.id,action:act,confirm:act==="delete"});
      if(still(token))await renderResearch(token);
    });
    return h("article",{class:"panel research-note"},
      h("div",{class:"statusline"},badge(r.state),r.stale?badge("已过有效期","warn"):badge("有效期内","good"),badge(r.source)),
      h("h3",{},r.topic),
      h("p",{class:"help"},r.persona+" · 查阅 "+dt(r.created)+" · 有效期至 "+dt(r.expires)),
      h("div",{class:"label"},"资料事实"),
      ...(r.facts||[]).map(p=>h("div",{class:"research-fact"},h("p",{},p.text),citations(p))),
      op.text?h("div",{class:"research-opinion"},h("div",{class:"label"},"角色观点（非事实）"),h("p",{},op.text),citations(op)):null,
      h("div",{class:"actions"},btn(r.state==="archived"?"恢复":"存档",()=>action(r.state==="archived"?"restore":"archive"),"small"),
        btn("删除",()=>action("delete"),"danger small")));
  });
  const runs=(result.runs||[]).map(r=>[dt(r.started),r.persona,label(r.source),r.topic||"—",badge(r.state),r.reason||"—",fmt(r.tokens)]);
  const sources=(result.source_status||[]).map(s=>[
    s.label,
    label(s.last_source),
    badge(({ok:"上次可用",failed:"连接/解析失败",empty:"暂无资料",retry_due:"待重试",untested:"尚未检测",unavailable:"未接入"})[s.state]||s.state,
      s.state==="ok"?"good":s.state==="failed"?"bad":s.state==="untested"?"":"warn"),
    dt(s.checked_at),
    s.cooling?dt(s.retry_after):"—",
    s.elapsed_ms==null?"—":fmt(s.elapsed_ms)+" ms",
    s.reason||"—",
  ]);
  const actions=result.actions||{};
  const busy=["research_once","research_probe"].some(k=>actions[k]?.state==="running");
  const start=(name)=>safe(async()=>{
    await post("action",{name});
    if(still(token)){
      await renderResearch(token);
      notice(name==="research_probe"?"已提交网络检测，不消耗模型 Token；稍后刷新查看结果。":"已提交学习任务；受每日次数和预算约束，请稍后刷新。","success");
    }
  });
  const actionStatus=["research_once","research_probe"].map(key=>{
    const a=actions[key];
    if(!a)return null;
    return h("div",{class:"help"},key==="research_probe"?"最近检测：":"最近执行：",
      badge(a.state==="running"?"进行中":a.state==="error"?"失败":a.result?.state||a.state),
      a.result?.reason?" "+a.result.reason:"",
      a.result?.requests!=null?" · "+a.result.requests+" 次公开接口请求":"");
  });
  page.replaceChildren(
    h("div",{class:"cards"},card("今日选题次数",fmt(overview.today_runs)+" / "+fmt(settings.daily_topics),"同一任务的重试、备用选题不另计；最终失败也计一次"),
      card("今日自主学习 Token",fmt(result.tokens)+" / "+fmt(settings.daily_tokens),"同时计入辅助任务预算"),
      card("公开见闻",fmt(overview.notes),settings.enabled?"自主学习已开启":"未启用")),
    panel("自主查阅",
      h("p",{class:"help"},"肥鱼自行选择允许的公开游戏主题。官方 RSS/API 可切换，失败的来源暂时冷却；最多一个备用主题。不会定时发群，不向公共数据接口发送群友聊天内容。"),
      h("div",{class:"toolbar"},
        h("button",{type:"button",class:"button primary",disabled:busy,onclick:()=>start("research_once")},"执行一次自主学习"),
        h("button",{type:"button",class:"button secondary",disabled:busy,onclick:()=>start("research_probe")},"检测数据源"),
        btn("前往配置", () => goToConfig("research"))),
      actionStatus),
    panel("数据源状态",h("p",{class:"help"},"显示最近一次真实读取/检测的状态，不代表永久在线。手动检测仅访问已配置的固定公开接口，不占每日学习次数或消耗 Token。Steam 接口状态由两个游戏共享，并标注实际测试的游戏。"),
      table(["数据源","最近使用","状态","最近检测","下次可重试","耗时","原因"],sources)),
    panel("公开知识笔记",h("div",{class:"toolbar"},h("div",{class:"grow"},q),btn("查询",go)),
      notes.length?notes:h("p",{class:"empty"},"还没有自主学习笔记。"),pager(f,notes.length,()=>pageChange("research"))),
    panel("近期学习任务",table(["时间","人格","来源","主题","状态","原因","Token"],runs)));
}
async function renderRelay(token){
  await refreshSessions();
  const r=await get("relay");
  if(!still(token))return;
  page.replaceChildren(panel("受控转达",
    h("p",{class:"help"},"只在已授权的私聊使用。群别名必须对应同一平台实例、同一人格内已观察的白名单群。清楚指定正文可直接转达；要求润色时，必须私聊确认草稿。没有接收回执时不重复发送。"),
    h("pre",{},"肥鱼，去刀塔群发：今晚九点开黑\n肥鱼，去刀塔群组织语言发：今晚九点开黑\n确认发送 任务编号\n取消发送"),
    btn("前往转达配置", () => goToConfig("relay"))),
    panel("最近转达记录（不展示私聊正文）",table(["时间","来源会话","目标别名","状态","任务编号"],
      (r.items||[]).map(x=>[dt(x.created),scopeName(x.scope),x.target_display_name && x.target_display_name!==x.alias ? `${x.target_display_name}（${x.alias}）` : x.alias,badge(x.status==="pending"?"待确认":x.status),String(x.id)]))));
}

$("nav").addEventListener("click", (e) => {
  const b = e.target.closest("button[data-module]");
  if (b) openModule(b.dataset.module);
});
$("refresh").addEventListener("click", refresh);
$("dialogClose").addEventListener("click", () => $("dialog").close());
$("dialogCancel").addEventListener("click", () => $("dialog").close());
window.addEventListener?.("scroll", () => { if (activeHelpDismiss) activeHelpDismiss(); }, true);
window.addEventListener("beforeunload", (e) => {
  if (state.dirty) {
    e.preventDefault();
    e.returnValue = "";
  }
});
(async () => {
  try {
    if (!bridge)
      throw new Error(
        "本页面需要 AstrBot 4.29.x 的插件视图，请从 AstrBot 的插件详情进入。",
      );
    if (bridge.ready) await bridge.ready();
    await pageChange("overview");
  } catch (e) {
    page.replaceChildren(h("div", { class: "warning" }, e.message));
    notice(e.message, "error");
  }
})();
