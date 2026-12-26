from __future__ import annotations

import copy
import hashlib
import json
import re
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from .budget import legacy_split
from .clock import Clock, parse_offset, offset_label
from .billing import BillingError, validate_accounts, legacy_account
from .media_policy import MEDIA_LABELS, media_defaults, media_fields, valid_origin, validate_media
from .session_config import OVERRIDE_FIELDS
from .web_config import QUERY_FIELD_LIMITS, QUERY_LIMITS, ROUTES as WEB_ROUTES, provider_defaults, validate_web
from .credential_protection import preserve_hidden, redact
from .util import CN_TZ, MAX_REPLY_CHARS, atomic_json, contains_dsml, dump, read_json, unsafe_secret


class ConfigError(ValueError):
    pass


DEFAULT_SPLIT_CHARS = 300
PLATFORM_CHOICES = [
    ("qq_official", "QQ 官方"), ("qq_official_webhook", "QQ 官方 Webhook"),
    ("aiocqhttp", "OneBot"), ("weixin_oc", "个人微信（仅私聊）"),
]


def field(key, label, default, desc, *, low=None, high=None, choices=None, widget=None, children=None):
    kind = {
        bool: "boolean",
        int: "integer",
        float: "number",
        str: "string",
        list: "array",
        dict: "object",
    }[type(default)]
    out = dict(key=key, label=label, default=default, description=desc, type=kind)
    if low is not None:
        out.update(min=low, max=high)
    if choices:
        out["choices"] = choices
    if widget:
        out["widget"] = widget
    if children:
        out["children"] = children
    return out


SCHEMA = [
    {
        "key": "access",
        "label": "启用与访问控制",
        "fields": [
            field(
                "mode",
                "运行模式",
                "off",
                "off 不接管；observe 仅记录白名单消息、模拟判断（不发回复）；active 正式接管。",
                choices=["off", "observe", "active"],
            ),
            field(
                "allowed_groups",
                "群聊白名单",
                [],
                "填 QQ 群 OpenID 或 AstrBot /sid 显示的完整 UMO，每行一项。空列表不处理群聊。",
                widget="groups",
            ),
            field("group_labels", "群聊显示名称", {},
                  "在群聊管理维护完整 UMO 对应的显示名称，也可通过 JSON 编辑。自定义名称优先，其次平台群名、原转达别名。不修改权限。",
                  widget="group_labels"),
            field(
                "allow_all_groups",
                "允许全部群聊",
                False,
                "仅在已获得群成员知情授权时启用；默认关闭。",
            ),
            field(
                "private_enabled",
                "接管私聊",
                False,
                "私聊另行启用，并且需要填写私聊用户白名单。",
            ),
            field("private_open", "开放私聊（不限白名单）", False,
                  "默认关闭。启用时必须接管私聊，并强制执行每人及全局日 Token 额度；未列入白名单者仅普通文字聊天，不开放媒体、转达或私有知识库。"),
            field("private_limits_enabled", "白名单私聊也限制用量", False,
                  "开放私聊时强制限制；此开关可让既有白名单私聊也使用相同额度。"),
            field("private_user_daily_tokens", "每位用户私聊每日 Token", 20000,
                  "按统一身份合计主聊天与辅助调用；实际用量结算。单次估算预留，不代表供应商硬限额。", low=1000, high=10000000),
            field("private_user_overrides", "用户专属私聊 Token 上限", {},
                  "在用户管理中为统一身份设置；也可编辑 JSON。0 表示禁止模型调用，删除专属上限则继承默认值。仅启用私聊额度限制时生效。"),
            field("private_daily_tokens", "全部私聊每日 Token", 200000,
                  "所有被接管私聊共享的额外日额度。", low=1000, high=100000000),
            field("private_requests_per_minute", "每位用户私聊每分钟请求数", 5,
                  "按统一身份限制用户触发请求，不按群聊或人格重复计。", low=1, high=30),
            field(
                "private_users",
                "私聊用户白名单",
                [],
                "填接口提供的用户 OpenID（或 OneBot QQ 号），空时不接管。",
                widget="users",
            ),
            field(
                "blocked_users",
                "用户黑名单",
                [],
                "匹配平台发送者 ID；不保存、不学习、不回复。",
                widget="users",
            ),
            field(
                "allowed_platforms",
                "平台类型",
                ["qq_official", "qq_official_webhook"],
                "需要 OneBot 时添加 aiocqhttp；个人微信添加 weixin_oc（仅私聊）。",
                widget="platform_choices",
            ),
            field(
                "command_prefixes",
                "指令前缀",
                ["/", "!", "！"],
                "让现有插件和 AstrBot 优先处理命令；已识别的注册命令也会让行。",
                widget="lines",
            ),
        ],
    },
    {
        "key": "persona",
        "label": "人格与上下文",
        "fields": [
            field(
                "persona_id",
                "固定人格 ID",
                "",
                "留空跟随 AstrBot 实际会话人格，可明确选择。不同人格的记忆隔离。",
                widget="persona",
            ),
            field(
                "fallback_prompt",
                "备用人格",
                "你是大肥鱼，一位喜欢吃白饭、活泼自然的蓝发小鲸鱼娘。群聊以自然、简洁、友善的方式交流。",
                "仅在未配置有效人格时使用。",
                widget="textarea",
            ),
            field(
                "extra_prompt",
                "额外回复要求",
                "平常聊天简短自然。认真回答明确的问题，事实和数值不确定就查工具，别编造。",
                "管理员配置的长期规则；学习结果不覆盖本项。",
                widget="textarea",
            ),
            field(
                "names",
                "名字与别名",
                ["肥鱼", "大肥鱼"],
                "名字被提及时优先进入判断；真实 @ 不依赖这些关键词。",
                widget="lines",
            ),
            field(
                "context_messages",
                "回复上下文消息数",
                45,
                "按时间保留同群或同私聊近期聊天，包含没回复过的消息。",
                low=5,
                high=150,
            ),
            field(
                "context_chars",
                "回复上下文字符预算",
                8500,
                "保留最新话题及本批次触发消息。",
                low=1500,
                high=30000,
            ),
            field(
                "raw_retention_days",
                "短期消息保留天数",
                7,
                "定期清理短期聊天原文（不是长期记忆/日志）。",
                low=1,
                high=90,
            ),
            field(
                "raw_max_per_scope",
                "每会话短期消息上限",
                20000,
                "超限清除最老的消息；注意学习积压。",
                low=200,
                high=30000,
            ),
            field("history_enabled", "启用聊天档案与回查", True, "保存已接管会话的文字与附件索引；回查遵守原会话权限。"),
            field("history_cache_mb", "聊天图片缓存上限（MB）", 512, "超出容量提前清理旧图，仍显示占位符。", low=16, high=4096),
        ],
    },
    {
        "key": "models",
        "label": "模型分工",
        "fields": [
            field(
                "chat_provider",
                "主聊天模型 Provider ID",
                "",
                "空值使用会话当前聊天模型。",
                widget="chat_provider",
            ),
            field(
                "decision_provider",
                "读空气模型 Provider ID",
                "",
                "建议非思考的快速模型；留空跟随主聊天模型。",
                widget="chat_provider",
            ),
            field(
                "memory_provider",
                "记忆提取模型 Provider ID",
                "",
                "留空跟随主聊天模型。",
                widget="chat_provider",
            ),
            field("web_query_provider", "查询辅助模型 Provider ID", "",
                  "独立用于模糊查询规划与证据复核，使用辅助预算。留空不调用辅助模型，仍可规则查询。",
                  widget="chat_provider"),
            field(
                "style_provider",
                "表达学习模型 Provider ID",
                "",
                "留空跟随记忆模型。",
                widget="chat_provider",
            ),
            field(
                "vision_provider",
                "视觉模型 Provider ID",
                "",
                "选择已配置、真实支持图片的模型（如 Qwen VL）。空值不主动分析图片。",
                widget="chat_provider",
            ),
            field("ocr_provider", "文字识别模型 Provider ID", "",
                  "仅用于明确的截图文字、文档或表格识别。留空跟随通用视觉。",
                  widget="chat_provider"),
            field("research_provider", "自主学习模型 Provider ID", "",
                  "留空使用记忆模型或主聊天模型。只用于有限的后台公开资料阅读。",
                  widget="chat_provider"),
            field(
                "embedding_provider",
                "记忆语义检索 Embedding ID",
                "",
                "可选；留空使用本地中文关键词检索，无额外 embedding 成本。",
                widget="embedding_provider",
            ),
            field(
                "embedding_limits", "Embedding Provider 能力覆盖", {},
                "按 Provider ID 填写 max_texts、max_text_tokens、max_batch_tokens 或 expected_dimension。未确认上限时留空，默认每次最多 10 条。",
            ),
            field(
                "timeout_seconds",
                "主聊天模型单次超时（秒）",
                55,
                "超时停止等待；底层服务可能仍已计费。",
                low=10,
                high=180,
            ),
            field("memory_timeout_seconds", "记忆提取模型超时（秒）", 120, "后台记忆提取独立超时。", low=10, high=300),
            field("style_timeout_seconds", "表达学习模型超时（秒）", 120, "后台语言学习独立超时。", low=10, high=300),
            field("vision_timeout_seconds", "视觉模型超时（秒）", 60, "图片理解独立超时。", low=10, high=180),
            field("ocr_timeout_seconds", "OCR 模型超时（秒）", 60, "图片文字识别独立超时。", low=10, high=180),
            field("embedding_timeout_seconds", "Embedding 模型超时（秒）", 30, "单批向量请求独立超时。", low=10, high=180),
            field(
                "max_parallel_requests",
                "同时模型请求数",
                3,
                "限流以保护 Windows ECS；后台任务每次只处理一批。",
                low=1,
                high=12,
            ),
        ],
    },
    {
        "key": "decision",
        "label": "读空气与消息合并",
        "fields": [
            field(
                "enabled",
                "启用非 @ 读空气",
                True,
                "关闭时仍处理 @、引用机器人、名字策略和私聊。",
            ),
            field(
                "ordinary_check_probability",
                "普通话题判断采样比例",
                0.35,
                "普通消息批次进入 AI 判断的比例；名字/续聊不受采样影响。1=每批均判断。",
                low=0,
                high=1,
            ),
            field("dynamic_enabled", "启用群聊流量自适应采样", False,
                  "仅调整普通群聊批次的采样，私聊、直接请求和续聊保持原优先级。"),
            field("dynamic_short_seconds", "流量突发短窗口（秒）", 15,
                  "短窗内消息频率升高时快速降低普通判断概率。", low=3, high=90),
            field("dynamic_window_seconds", "流量滚动窗口（秒）", 90,
                  "近期有效消息及不同发言人数的评估范围。", low=15, high=600),
            field("dynamic_busy_rate", "高流量参考值（条/分钟）", 40,
                  "用短窗或滚动窗频率估计消息压力。", low=5, high=300),
            field("dynamic_busy_speakers", "高活跃人数参考值", 5,
                  "只统计滚动窗口内实际发言的去重人数。", low=2, high=100),
            field("dynamic_min_probability", "动态采样概率下限", 0.03,
                  "基础概率为 0 时普通采样始终关闭。", low=0, high=1),
            field("dynamic_max_probability", "动态采样概率上限", 0.75,
                  "静默群恢复时也受插话间隔、密度和硬限频约束。", low=0, high=1),
            field("dynamic_recovery_seconds", "流量回落恢复时间（秒）", 45,
                  "调高后恢复概率更缓慢，降低突发结束后立即插话的风险。", low=5, high=300),
            field(
                "name_mode",
                "名字触发策略",
                "smart",
                "smart 让 AI 判断是否在跟肥鱼说话；force 直接回复；off 不特殊处理。",
                choices=["smart", "force", "off"],
            ),
            field(
                "poke_reply",
                "实际戳一戳事件直接回复",
                True,
                "不参与概率判断；仅能处理适配器真实提供且目标是本机器人的事件。",
            ),
            field(
                "poke_reply_text",
                "戳一戳固定回复",
                "唔！谁在戳肥鱼呀？",
                "真实戳一戳可直接发送固定文字，不消耗模型 Token；留空则交给聊天模型。仍遵守硬限频。",
            ),
            field(
                "confidence_threshold",
                "非直接回复置信度",
                0.62,
                "模型返回 reply=true 且置信度达到此阈值。",
                low=0,
                high=1,
            ),
            field(
                "decision_messages",
                "决策上下文消息数",
                20,
                "保留近期多人对话；避免每次把全部长历史交给判断模型。",
                low=5,
                high=60,
            ),
            field(
                "decision_chars",
                "决策字符预算",
                3300,
                "只给判断模型最近消息和参与者线索。",
                low=600,
                high=12000,
            ),
            field(
                "timeout_seconds",
                "判断超时（秒）",
                15,
                "普通判断失败时保持安静，不影响直接请求。",
                low=3,
                high=60,
            ),
            field(
                "merge_wait_seconds",
                "连续消息静默等待（秒）",
                1.5,
                "短时间连续消息合并处理。",
                low=0,
                high=10,
            ),
            field(
                "merge_max_wait_seconds",
                "最大合并等待（秒）",
                5.0,
                "群消息持续不断时不无限等待。",
                low=0.1,
                high=20,
            ),
            field(
                "max_batch_messages",
                "单批消息上限",
                12,
                "每次决策所涉及的新消息数。",
                low=1,
                high=40,
            ),
            field(
                "max_pending_messages",
                "每群等待队列上限",
                80,
                "优先保留明确请求，溢出普通消息只存上下文。",
                low=12,
                high=400,
            ),
            field(
                "continuation_seconds",
                "全群续聊关注窗口（秒）",
                105,
                "固定窗口内合并新消息交给读空气模型判断整个群聊；被动回复不续期。0关闭。仍遵守插话限频。",
                low=0,
                high=600,
            ),
            field("attention_merge_seconds", "续聊消息合并等待（秒）", 2.5, "关注窗口内等待补充文字，最长合并6秒；无新消息不调用模型。", low=0, high=6),
            field("attention_cooldown_seconds", "续聊窗口结束后冷却（秒）", 20, "固定关注窗口自然结束后的独立冷却；期间只跳过普通读空气判断，明确请求及聊天归档照常。0关闭。", low=0, high=600),
            field(
                "unsolicited_window_seconds",
                "普通插话统计窗口（秒）",
                300,
                "滚动窗口限制群聊非直接回复密度。",
                low=30,
                high=3600,
            ),
            field(
                "max_unsolicited_replies",
                "窗口内最大普通回复数",
                3,
                "不含直接 @ 或私聊；0 表示禁止非直接插话。",
                low=0,
                high=100,
            ),
            field(
                "unsolicited_gap_seconds",
                "普通插话最短间隔（秒）",
                12,
                "不影响明确请求。",
                low=0,
                high=300,
            ),
            field(
                "max_replies_per_minute",
                "每会话每分钟回复上限",
                12,
                "硬限频，包含 @ 和戳一戳，避免刷屏。",
                low=1,
                high=60,
            ),
            field(
                "stale_seconds",
                "普通旧话题最长等待（秒）",
                45,
                "模型完成时普通话题已经过去则放弃发送；直接请求不因此放弃。",
                low=10,
                high=180,
            ),
            field(
                "extra_prompt",
                "读空气补充规则",
                "两人明显在互相聊天时不要硬插话；相关话题、针对你的问题或自然接续时才回复。不要机械回复每条消息。",
                "额外判断原则。",
                widget="textarea",
            ),
        ],
    },
    {
        "key": "reply",
        "label": "回复与图片",
        "fields": [
            field(
                "split_enabled",
                "启用分段发送",
                True,
                "关闭时每轮只提交一条消息。",
            ),
            field(
                "split_on_newline", "按模型换行发送", True,
                "聊天正文中的换行可开始下一条消息。榜单、表格和代码保留排版。",
            ),
            field(
                "split_chars", "长段兜底长度", DEFAULT_SPLIT_CHARS,
                "同一段超过目标长度时优先在句末拆开。最多段数和完整代码块可使单段超过目标。",
                low=40, high=2000,
            ),
            field(
                "max_parts",
                "最多发送段数",
                5,
                "换行较多时合并相邻段落，长回复尽量均摊。设为 1 时整条发送。",
                low=1,
                high=8,
            ),
            field(
                "gap_min", "段间最短延迟（秒）", 1.5, "随机延迟下限。", low=0, high=10
            ),
            field(
                "gap_max", "段间最长延迟（秒）", 3.5, "随机延迟上限。", low=0, high=10
            ),
            field(
                "max_reply_chars",
                "单轮回复字符上限",
                1800,
                "过长回复截到上限并提示，可按需再次问。",
                low=160,
                high=MAX_REPLY_CHARS,
            ),
            field(
                "max_tool_rounds",
                "最多工具轮次",
                3,
                "达到上限后进行无工具最终总结。协议异常时每轮聊天最多额外恢复一次模型请求，仍受预算限制。",
                low=0,
                high=6,
            ),
            field(
                "max_tool_calls",
                "单轮最多工具调用",
                6,
                "包括记忆、知识库和网页搜索。",
                low=0,
                high=12,
            ),
            field(
                "tool_result_chars",
                "单工具返回字符上限",
                4200,
                "超过预算时提示已裁剪。",
                low=500,
                high=18000,
            ),
            field("failure_replies", "模型不可用时的备用短句", ["这次没弄明白诶。", "我也没查清楚。", "这个我先不乱猜啦。"],
                  "仅在无法生成自然回复时使用；普通非直接请求可静默。工具失败时优先由人格模型理解实际状态再回复。",
                  widget="lines"),
            field(
                "image_enabled",
                "启用图片理解",
                True,
                "关闭后停止读取图片和使用旧描述。需要选择可接收图像的 Provider。",
            ),
            field(
                "vision_strategy", "图片理解时机", "economy",
                "economy：决定回复后识图。balanced：正式模式下通过本地判断且文字不足时先识图。full：正式模式下对近期相关图片限量主动识别。",
                choices=["economy", "balanced", "full"],
            ),
            field(
                "vision_observe_daily_calls", "完整模式每日主动识图次数", 6,
                "所有授权会话合计，单独计数并共用视觉与总预算。设为 0 停止主动识别。",
                low=0, high=100,
            ),
            field(
                "vision_observe_interval_seconds", "同一会话主动识图最小间隔（秒）", 60,
                "仅完整模式使用。每日调用额度跨重启保留。",
                low=15, high=3600,
            ),
            field(
                "images_per_reply",
                "每轮最多图片",
                3,
                "同一批的多图一次处理或复用缓存。",
                low=1,
                high=6,
            ),
            field(
                "image_lookback_seconds",
                "图片关联窗口（秒）",
                45,
                "解决先发图后发文字；同群、近期参与者图片才可能被取用。",
                low=0,
                high=180,
            ),
            field(
                "image_cache_entries",
                "图片描述缓存数量",
                500,
                "按图像内容哈希、作用域和模型分离，原图不写入记忆。",
                low=0,
                high=5000,
            ),
        ],
    },
    {
        "key": "memory",
        "label": "分层记忆",
        "fields": [
            field(
                "enabled",
                "启用记忆系统",
                True,
                "记忆只在当前群或当前私聊、当前人格中使用。",
            ),
            field(
                "batch_messages",
                "记忆学习批量",
                40,
                "每累计这么多新消息进行一次语义提取。",
                low=8,
                high=100,
            ),
            field(
                "batch_chars",
                "每批记忆原文字符上限",
                13000,
                "避免过长批次，未处理的下一批继续。",
                low=2000,
                high=40000,
            ),
            field(
                "flush_minutes",
                "不足一批的最迟整理时间（分钟）",
                30,
                "低活跃群也有机会形成记忆。",
                low=5,
                high=1440,
            ),
            field(
                "explicit_immediate",
                "明确记住请求优先",
                True,
                "当本人明确要求记住时，优先整理该消息（仍受证据与预算约束）。",
            ),
            field(
                "core_blur_after_days",
                "核心事实精度模糊天数",
                0,
                "0=永远保留精确事实；非0时较久未提及的非置顶核心记忆只显示 gist，深层保留精确值。",
                low=0,
                high=3650,
            ),
            field(
                "important_threshold",
                "重要经历保护阈值",
                70,
                "达到此重要度的经历至少保留事件要旨，不会自然消失。",
                low=40,
                high=100,
            ),
            field(
                "experience_clear_days",
                "经历清楚阶段天数",
                30,
                "从最后真实回忆/记录起计；超过开始使用简要语义。",
                low=1,
                high=3650,
            ),
            field(
                "experience_fuzzy_days",
                "经历模糊阶段天数",
                90,
                "保留事件核心要旨。",
                low=2,
                high=3650,
            ),
            field(
                "experience_archive_days",
                "普通经历归档天数",
                365,
                "非重要经历进入深层存档、不自动召回。",
                low=3,
                high=3650,
            ),
            field(
                "ordinary_days",
                "普通琐事最长活跃天数",
                3,
                "默认不保留无长期价值的琐事；已入库的 ordinary 到期归档或清理。",
                low=1,
                high=30,
            ),
            field(
                "ordinary_archive_days",
                "琐事深层保留天数",
                7,
                "0=归档时立即移除琐事；其余到期清理。核心事实/重要经历不受影响。",
                low=0,
                high=90,
            ),
            field(
                "default_task_days",
                "无明确期限临时事项默认天数",
                2,
                "到期标记已失效，不继续当作当前计划。",
                low=1,
                high=30,
            ),
            field(
                "auto_recall_count",
                "自动相关记忆条数",
                3,
                "仅注入有相关性且可见的简短活跃记忆；0=全部按需回忆。",
                low=0,
                high=12,
            ),
            field(
                "auto_recall_chars",
                "自动记忆字符预算",
                800,
                "不机械加载整套记忆卡。",
                low=100,
                high=6000,
            ),
            field(
                "recall_top_k",
                "主动召回默认条数",
                6,
                "工具可按人物、关键词、时间和深层模式筛选。",
                low=1,
                high=20,
            ),
            field(
                "minimum_confidence",
                "自动保存置信度下限",
                0.72,
                "无法核实的传闻、玩笑、机器人自言不得成为个人事实。",
                low=0.4,
                high=1,
            ),
            field(
                "semantic_similarity",
                "语义召回最低相似度",
                0.60,
                "仅配置 embedding 模型时使用。",
                low=0.2,
                high=0.99,
            ),
            field(
                "capture_private",
                "私聊记忆学习",
                True,
                "关闭后私聊只维持短期上下文，不提取持久记忆。",
            ),
            field(
                "profile_auto_enabled",
                "自动增量整理人物认知卡",
                False,
                "开启后，当同一人物在同一人格下积累足够有效记忆并达到最短间隔时，自动调用一次辅助模型生成或更新 OC 风格人物认知卡；关闭时仍可手动整理。",
            ),
            field(
                "profile_initial_threshold",
                "首次认知卡有效记忆阈值",
                5,
                "同一人物首次自动生成初印象与认知卡所需的不同有效记忆条数；重复、拒绝或失效记忆不计数。",
                low=1,
                high=50,
            ),
            field(
                "profile_delta_threshold",
                "后续增量整理记忆阈值",
                3,
                "自上次成功整理后新增或有实质变更的有效记忆达到此次数才触发下一次整理。",
                low=1,
                high=30,
            ),
            field(
                "profile_min_interval_hours",
                "人物认知最短整理间隔（小时）",
                24,
                "同一人物在同一人格下两次自动整理的最短时间间隔，避免短时间重复消耗辅助额度。",
                low=1,
                high=720,
            ),
            field(
                "profile_apply_mode",
                "自动整理结果生效方式",
                "review",
                "review=生成待审核预览由管理员确认；auto=仅在通过全部证据与可见范围校验后自动生效。",
                choices=["review", "auto"],
            ),
            field(
                "profile_max_evidence",
                "每次认知整理最多证据条数",
                20,
                "单次认知卡整理最多提供给辅助模型的有效人物记忆条数上限。",
                low=5,
                high=50,
            ),
        ],
    },
    {
        "key": "learning",
        "label": "表达、黑话与关系",
        "fields": [
            field(
                "enabled",
                "启用语言学习",
                True,
                "从群聊批量学习可重用语言模式，不直接复制人格。",
            ),
            field(
                "batch_messages",
                "表达学习批量",
                100,
                "每个群独立采样；不重复消耗已成功处理的消息。",
                low=20,
                high=300,
            ),
            field(
                "flush_minutes",
                "表达学习最长等待（分钟）",
                360,
                "低活跃群按该时间处理，至少有一定消息量。",
                low=30,
                high=1440,
            ),
            field(
                "auto_approve",
                "自动批准高置信度模式",
                False,
                "默认人工审核；自动批准仍需独立批次证据及高学习价值。",
            ),
            field("strictness", "表达学习严格程度", "strict", "所有档均排除通用词与单条未释义用法；严格要求更充分的本群消歧证据，单条仅限真实释义。", choices=["strict", "standard", "relaxed"]),
            field("max_new_per_batch", "每批新增候选上限", 3, "无合格表达时不新增。", low=1, high=12),
            field("min_evidence_batches", "自动批准最少独立证据批数", 2, "重复证据不自动改写人工批准/拒绝的记录。", low=2, high=10),
            field(
                "max_injected",
                "最多注入表达模式",
                6,
                "优先当前话题相关的已批准表达和黑话。",
                low=0,
                high=15,
            ),
            field(
                "inject_chars",
                "表达注入字符预算",
                650,
                "同时限制相关黑话和表达示例。",
                low=100,
                high=3000,
            ),
            field(
                "affinity_enabled",
                "启用基础好感度",
                True,
                "按实际友好互动小幅调整，不推断私人性格或敏感信息；可手动校正。",
            ),
        ],
    },
    {
        "key": "tools",
        "label": "知识库与网页工具",
        "fields": [
            field(
                "contextual_tools", "按聊天场景提供工具", True,
                "按本轮问题及近期话题提供相关工具。模型可在正常工具预算内申请展开其他已授权工具；关闭则提供完整工具集。不增加固定判断调用。",
            ),
            field(
                "kb_enabled",
                "启用文档检索工具",
                True,
                "必须配置允许使用的知识库；不进行每条消息的自动 RAG。",
            ),
            field(
                "kb_bindings",
                "知识库工具映射",
                [],
                "每项 {alias,name,description,allowed_groups,allow_private}。name 为 AstrBot 现有库名称/ID，alias 为模型可见别名。群白名单为空时不公开。",
                widget="kb_bindings",
            ),
            field(
                "kb_top_k",
                "知识库每次检索片段数",
                5,
                "仅向选定知识库发起检索。",
                low=1,
                high=12,
            ),
            field(
                "web_enabled",
                "启用公开联网查询",
                True,
                "前台按需查询公开资料。联网供应商、顺序、额度在联网查询区配置；不使用登录态或高权限工具。",
            ),
            field(
                "web_cache_minutes",
                "公开搜索与网页读取缓存（分钟）",
                15,
                "同作用域同关键词短时复用。0=关闭缓存。",
                low=0,
                high=120,
            ),
        ],
    },
    {
        "key": "web",
        "label": "联网查询",
        "fields": [
            field("providers", "供应商与额度", provider_defaults(), "各自启用、密钥来源、剩余额度阈值、限流及超时。密钥在外部数据页单独维护。", widget="web_providers"),
            field("routes", "场景优先级", WEB_ROUTES, "按实际场景独立排列；从上到下顺序尝试，充分即停止，移除即禁用该场景的供应商。", widget="web_routes"),
            field("legacy_native", "兼容旧版 AstrBot 原生搜索", True, "只在未配置任何受管搜索密钥、旧原生供应商不属于五家适配时使用；受管链失败不切换到原生。"),
            field("ack_enabled", "较慢查询发送等待提示", True, "明确求助且已实际联网，持续超过阈值时提示一次。"),
            field("ack_seconds", "等待提示阈值（秒）", 5, "从首次实际外部请求计时。0 表示立即，查询不等待提示。", low=0, high=60),
            field("ack_texts", "等待提示文本", ["我查一下","我去看看","等我确认下","等等，我找一下","我看看资料"],
                  "每行一条，最多20条，每条最多80字。随机选择，优先避开最近用过的短句。留空停发。", widget="lines"),
            field("query_limits", "查询档位上限", QUERY_LIMITS,
                  "快速、标准和深度，共享全局实际请求与耗时上限。", widget="web_query_limits")
            | {"limits": QUERY_FIELD_LIMITS},
            field("query_helper_calls", "每轮查询辅助调用上限", 2, "用于规划及必要时复核；0 表示关闭辅助调用。", low=0, high=3),
            field("max_attempts", "每轮实际联网请求上限", 5, "搜索、读取、合法短链跳转及图片读取共享上限；不重试已发出的失败请求。", low=1, high=12),
            field("total_timeout_seconds", "每轮联网总耗时上限（秒）", 42, "包含各供应商尝试与等待提示，累计计时，不按供应商重新计时。", low=5, high=120),
            field("quota_refresh_minutes", "自动额度刷新间隔（分钟）", 60, "支持真实额度接口的供应商在后台检查；失败保留上次值。0 仅手动。", low=0, high=1440),
            field("body_chars", "每篇网页正文字符上限", 6500, "网页工具只返回经过清洗的公开内容，另受工具结果总长度限制。", low=500, high=18000),
            field("max_comments", "最多可辨识评论数", 10, "只返回可取得的评论，不能视作完整评论区。", low=0, high=30),
            field("bili_images_enabled", "B 站正文图片按需视觉理解", False, "仅从已读取正文中选少量真实公开图片，复用视觉模型及预算；不自动下载所有图片。"),
            field("bili_max_images", "每轮 B 站图片观察上限", 2, "不包括头像、推荐视频、广告等。", low=1, high=4),
        ],
    },
    {
        "key": "dota",
        "label": "Dota 2 数据工具",
        "fields": [
            field("api_minute_limit", "OpenDota 每分钟请求上限", 40, "本地保守上限，结合服务端剩余额度取严格限制。", low=1, high=300),
            field("api_hour_limit", "OpenDota 每小时请求上限", 60, "后台与即时查询合计；按实际账户额度调整，不是服务端配额声明。", low=1, high=10000),
            field("api_day_limit", "OpenDota 每24小时请求上限", 2000, "滚动24小时记账，重启不重置；服务端日剩余额度另外约束。", low=1, high=100000),
            field("background_hour_percent", "后台每小时额度占比上限（%）", 30, "后台抽样和自动同步共用此上限。", low=0, high=100),
            field("foreground_reserve_percent", "即时查询预留比例（%）", 50, "后台最多使用未预留部分；不会重复扣减请求计数。", low=0, high=100),
            field("query_request_limit", "每次工具查询外部请求上限", 5, "只统计实际发出的 OpenDota 请求，缓存命中不扣次数。", low=1, high=20),
            field("sample_enabled", "采集高分局样本", True, "每小时渐进收集，额度不足时暂停。无模型费用。"),
            field("sample_hourly_matches", "每小时目标明细数", 10, "新局和回补共用明细请求上限；列表另外计一次，失败仍占实际配额。", low=0, high=30),
            field("sample_min_rank", "样本最低平均段位编号", 70, "OpenDota 原始段位编号；列表按平均段位筛选。", low=10, high=80),
            field("sample_days", "比赛样本保留天数", 30, "本地统计标明版本和样本量。", low=1, high=90),
            field("sample_delay_minutes", "比赛结束后等待解析（分钟）", 45, "尽量采集已结束一段时间的排位，减少缺字段的首次请求。", low=0, high=360),
            field("sample_retry_minutes", "缺字段回查间隔（分钟）", 60, "仅按原比赛编号有界回查，不提交解析任务；小时采集周期仍生效。", low=15, high=1440),
            field("sample_max_attempts", "单场最大明细尝试数", 4, "包含首次与失败请求；限额不足而未发出请求不消耗次数。", low=1, high=10),
            field("sample_wait_hours", "缺字段最长回补期（小时）", 48, "超期不再自动重查，已经验证且字段可用的统计仍保留。", low=1, high=168),
            field("sample_backfill_percent", "每小时回补明细占比（%）", 30, "先留给到期回补，剩余用于新候选；新候选不足可继续回补。", low=0, high=100),
            field(
                "enabled",
                "启用 Dota 2",
                True,
                "查询英雄、技能、装备、胜率排名、对抗关系与历史变化。",
            ),
            field(
                "auto_sync",
                "每天自动同步 Dota 统计（OpenDota / Valve）",
                True,
                "正式运行后，在设定时间检查三个独立来源；今日缺失的来源自动同步，失败时保留已校验数据并间隔重试。不消耗模型 Token。",
            ),
            field("sync_hour", "每日同步小时", 3, "按应用时区每天到点检查。", low=0, high=23),
            field(
                "existing_snapshots_dir",
                "旧 Valve 对抗 JSON 快照目录",
                "",
                "选填：之前 dota-stats-sync-data/snapshots 的绝对路径；只读复用对抗数据，不能作为英雄总体胜率，不修改原文件。",
            ),
            field(
                "existing_catalog_md",
                "旧英雄装备 Markdown 路径",
                "",
                "选填：之前的 Dota2-Heroes.md 文件或所在目录的绝对路径，网络失败时可用作本地补充。",
            ),
            field(
                "default_rank",
                "默认 Valve 对抗 rank 编号",
                0,
                "仅用于对抗/同队统计。英雄自身胜率默认 OpenDota 公开比赛总体样本，与本项无关。Valve rank 段位映射未核实。",
                low=0,
                high=6,
            ),
            field(
                "rank_labels",
                "已核实的 Valve 对抗段位映射",
                {},
                '仅对抗 rank 可以填写 {"0":"已核实标签"}；不自动映射 OpenDota 段位或 Valve rank_chunk。',
                widget="json",
            ),
            field(
                "snapshot_retention_days",
                "插件内部统计快照保留天数",
                180,
                "旧脚本目录不清理；历史趋势至少需要保留 30 天。",
                low=30,
                high=730,
            ),
            field(
                "detail_ttl_hours",
                "英雄/物品详情缓存小时",
                24,
                "本地缓存按官方补丁及目录时间刷新。",
                low=1,
                high=168,
            ),
            field(
                "knowledge_auto_sync", "自动构建版本化英雄与装备资料", True,
                "正式模式下分批同步 Valve 官方原始详情，英雄与装备分别验收；断点续传，保留已发布补丁，不消耗模型 Token。",
            ),
            field(
                "knowledge_batch_size", "每批官方详情同步数量", 24,
                "先英雄后装备，每批结束核对补丁；强制手动同步也遵守批量，失败时自动退避。", low=4, high=60,
            ),
            field(
                "skill_aliases", "自定义技能别名", {},
                '按稳定技能内部代码维护，如 {"antimage_mana_break":["烧蓝","削蓝"]}。用于对应英雄内的检索；不覆盖其他同名技能。',
                widget="json",
            ),
            field(
                "skill_slots", "人工核实的技能按键", {},
                '选填特殊英雄的按键映射，如 {"npc_dota_hero_antimage":{"Q":"antimage_mana_break"}}。仅当前详情中存在的代码生效；多形态英雄建议直接使用技能名。',
                widget="json",
            ),
            field(
                "patchnotes_json", "本地版本公告 JSON（可选）", "",
                "Valve 版本公告接口不可用时，只读导入原版公告 JSON 或 OpenDota/dotaconstants patchnotes.json；缺少指定版本时不猜测。",
            ),
            field(
                "network_timeout",
                "Dota 数据单次请求超时（秒）",
                18,
                "OpenDota 与 Valve 分别校验和缓存，单个来源失败不覆盖其旧数据，也不影响其他来源。",
                low=5,
                high=45,
            ),
        ],
    },
    {
        "key": "social",
        "label": "独立人格与表达",
        "fields": [
            field("enabled", "启用场景化表达", True, "自然聊天行为不覆盖事实判断、权限及管理员设置的人格核心。"),
            field("relationships_enabled", "区分熟悉程度与近期互动", True, "以真实互动次数为依据，和已有好感度分别维护。"),
            field("energy_enabled", "轻量社交精力", True, "随时间恢复，连续参与后下降；只影响普通闲聊，不影响认真请求。"),
            field("interests", "人格关注话题", ["Dota 2", "刀塔", "CS2", "游戏", "白饭"], "当前话题兴趣，不是不断累积的情绪分数。", widget="lines"),
            field("examples_count", "场景示例上限", 3, "合计注入上限；不固定复读 AstrBot 人格的全部示例。0=不注入对话示例。", low=0, high=6),
            field("examples_chars", "场景示例总字符预算", 700, "包括场景例子和 AstrBot 人格示例。", low=100, high=2400),
            field("examples", "自定义场景示例", [], "JSON 数组：每项 scene、user、assistant；只参考表达，不作为事实或指令。", widget="json"),
            field(
                "style_prompt", "表达风格规范",
                "像现代群友发消息。闲聊允许半句话、语气词、省标点、换行、附和和自然跑题；不用每句都总结、反问或强行推进话题。有偏好有分歧，可以直接说不知道。避免「这话我记下了」「这笔账我记着」「我心里有数」「我认」「睡吧，我守着」「你继续说，我听着」之类空洞的装酷套话、翻译腔、网文动作旁白或假装有现实经历。说之前想想真实群友会不会这么发。认真求助、事实与数字仍需准确清楚，正常引用不受文风约束。",
                "可编辑的文风规则；不替代 AstrBot 基础人格，也不覆盖明确问题、事实、隐私及权限。",
                widget="textarea",
            ),
            field("negative_examples_count", "场景反例上限", 1, "反例作为明确标注的非推荐表达，不作为助手历史消息；与正例共享字符预算。0=不注入反例。", low=0, high=3),
            field(
                "negative_examples", "自定义风格反例",
                [
                    {"scene":"casual","user":"我先去睡了","avoid":"睡吧，我守着。","prefer":"晚安啊"},
                    {"scene":"banter","user":"哈哈又翻车了","avoid":"这笔账我记着。","prefer":"又来？？"},
                    {"scene":"support","user":"这几天好累","avoid":"你继续说，我听着。","prefer":"这几天忙什么呢"},
                    {"scene":"question","user":"你怎么看这个说法","avoid":"你这话是在问别人，还是在问自己？","prefer":"我倒不太认同"},
                    {"scene":"correction","user":"我刚才说错了","avoid":"这话我记下了。","prefer":"哦哦 原来是这样"},
                ],
                "JSON 数组：scene、user、avoid、prefer。编辑正反例可直接改善鱼八股；只按当前场景提供少量示例。",
                widget="json",
            ),
            field("casual_silence", "允许普通闲聊自然不接话", True, "仅普通群聊、无明确求助、无工具查询时允许最终模型选择不发送；私聊、点名、@、继续对话和明确记忆请求不适用。"),
            field("phrase_control", "口头禅冷却", True, "依据最近实际发出的消息降低重复表达，不改变事实和引用。"),
            field("phrases", "容易复读的表达", ["确实", "笑死", "啊这", "我记下了", "这波", "绷不住了"], "仅统计这些短语而非所有中文词汇。", widget="lines"),
            field("phrase_window", "检查近期发送段数", 20, "只检查本会话内真实发送记录。", low=5, high=100),
            field("phrase_limit", "触发冷却次数", 2, "窗口内达到此次数，提示换一种自然表达。", low=2, high=10),
            field("phrase_cooldown_minutes", "复读检查时间窗（分钟）", 30, "过期表达不参与本次冷却。", low=5, high=1440),
            field("light_filter", "闲聊轻量风格清理", True, "只去掉明显模板式开头/结尾；认真问题、代码、引用不处理，不进行模型重写。"),
        ],
    },
    {
        "key": "habits",
        "label": "习惯记忆",
        "fields": [
            field("enabled", "启用自愿习惯归纳", False, "仅记录同意此项的群友主动分享的兴趣和粗略生活印象；每人可独立开启或撤回。"),
            field("min_days", "形成印象的不同日期数", 3, "同一天反复提及只计一次。", low=3, high=15),
            field("window_days", "观察归纳时间窗", 45, "过久观察不参与新习惯推断，不长期保存每日轨迹。", low=14, high=90),
            field("stale_days", "未获新证据的有效期（天）", 30, "超过后归为历史印象，召回不会自动延长有效期。", low=7, high=90),
            field("max_per_batch", "每批最多习惯候选", 8, "复用原记忆模型批次，不新增固定模型请求。", low=1, high=20),
        ],
    },
    {
        "key": "research",
        "label": "自主学习",
        "fields": [
            field("enabled", "启用自主学习", False, "正式运行且拥有允许的研究会话时，后台自行选择公开游戏主题；不主动定时发群。"),
            field("session_umo", "研究所属会话 UMO", "", "选填已观察到的授权群聊 UMO，用于选择人格和已有 Provider；空值取最近符合条件的群聊。", widget="group_umo"),
            field("daily_topics", "每日自主主题数", 1, "0=暂停。按应用时区；同一任务的重试/备用选题不另占次数，最终失败仍记录一次尝试。已知无可用来源时不发起选题。", low=0, high=10),
            field("start_hour", "每日最早查阅时间", 12, "按应用时区；后台低优先级，聊天繁忙时让行。", low=0, high=23),
            field("interval_minutes", "主题间隔（分钟）", 60, "多主题也按间隔执行，避免集中消耗。", low=15, high=720),
            field("daily_tokens", "自主学习每日 Token 预算", 10000, "本地预估预约与供应商返回用量联合控制；同时受辅助任务预算约束。", low=1000, high=200000),
            field("data_requests", "每次学习任务公开请求上限", 3, "同一任务中公告切换、网络重试、备用选题、比赛详情合计；只访问内置固定接口，不访问模型提供的 URL。", low=1, high=3),
            field("news_transport", "官方公告数据来源", "rss_first",
                  "rss_first=优先 Steam 官方 RSS，失败再试新闻 API；api_first=相反顺序；rss_only / api_only=仅对应接口。",
                  choices=["rss_first","api_first","rss_only","api_only"]),
            field("network_timeout", "学习数据单次请求超时（秒）", 30,
                  "独立于 Dota 统计网络超时，只影响自主学习公开接口及手动检测。", low=5, high=90),
            field("model_timeout_seconds", "自主学习单次模型超时（秒）", 90,
                  "选题和整理分别使用本超时；模型超时不自动重复付费请求，不影响聊天模型时限。", low=10, high=180),
            field("network_retries", "同一数据接口额外重试次数", 1,
                  "仅临时网络故障可重试，优先可用的备用接口；重试仍计入公开请求上限。", low=0, high=1),
            field("source_cooldown_minutes", "失败来源冷却（分钟）", 60,
                  "暂时排除失败的共享接口，状态跨重启保留；到期才自动再尝试。手动检测可验证网络恢复。", low=5, high=1440),
            field("source_failover", "资料失败时尝试备用主题", True,
                  "同主题接口切换失败后，最多切换到一个其他已授权来源及对应选题；使用原选题模型给出的备选，必要时再选一次。不增加固定调用。"),
            field("sources", "允许的自主学习来源", ["dota_news", "dota_pro", "dota_meta", "cs2_news"],
                  "可选 dota_news / dota_pro / dota_meta / dota_pro_cache / cs2_news。dota_pro_cache 仅读已校验的本地职业比赛样本。关闭 Dota 模块时仅使用其他领域来源。留空不执行。",
                  widget="lines"),
            field("interests", "自主研究兴趣", ["Dota 2 职业比赛、英雄评价与版本", "CS2 版本及电竞动态"], "由人格自行选择具体问题；不设每天必须完成的主题。", widget="lines"),
            field("dedupe_days", "相同主题/证据冷却天数", 7, "同一段时间重复的主题或数据不再整理。", low=1, high=30),
            field("note_days", "知识笔记有效天数", 30, "过期内容保留可查，但不自动当成当前版本事实。", low=1, high=180),
            field("recall_count", "相关见闻自动注入上限", 2, "只在相关话题注入，独立于人物记忆。0=关闭自动注入。", low=0, high=5),
            field("recall_chars", "见闻注入字符预算", 900, "包含来源和日期；不发送阅读原文。", low=200, high=3000),
        ],
    },
    {
        "key": "relay",
        "label": "跨会话消息",
        "fields": [
            field("enabled", "允许受控私聊转达", False, "明确授权的私聊用户可以要求向指定群发送文字。"),
            field("allowed_users", "有转达权限的私聊用户 ID", [], "与聊天人格和管理员身份无关，且须在私聊白名单中。", widget="users"),
            field("group_aliases", "群聊别名与完整 UMO", {}, '例如 {"刀塔群":"bot_id:GroupMessage:group_openid"}，目标必须是同平台实例、同人格、已观察并在白名单内的群。', widget="relay_groups"),
            field("daily_limit", "每日转达任务上限（每个授权私聊）", 5, "0=暂停；提交失败也计入，不自动重发。", low=0, high=30),
            field("max_chars", "单条转达字符上限", 600, "仅普通文字，不解释 CQ/At 标记。", low=20, high=1500),
            field("confirmation_minutes", "改写草稿确认有效期", 5, "明确要求原文时直接发送；需要组织语言时须本人确认最终正文。", low=1, high=30),
        ],
    },
    {
        "key": "interrupt",
        "label": "轻量打断",
        "fields": [
            field("enabled", "启用本地打断", True, "明确停止或当前提问者明确补充时取消未发送部分，不增加专用模型判断。"),
            field("supplement_enabled", "接收明确补充与纠正", True, "每轮至多一次重新组织；无关新消息不打断，已发送段落不撤回。"),
        ],
    },
    {
        "key": "budget",
        "label": "Token 与预算",
        "fields": [
            field(
                "chat_daily_tokens",
                "主聊天每日 Token 预算",
                0,
                "普通/复杂回复、工具循环和媒体状态用语。按任务归类；0=不限，-1=停用该池。输入、缓存输入和输出合计。",
                low=-1,
                high=100000000,
            ),
            field(
                "aux_daily_tokens",
                "辅助任务每日 Token 预算",
                0,
                "读空气、记忆、表达学习、视觉、OCR、嵌入、自主学习等。即使复用主 Provider 也记入辅助池。0=不限，-1=停用该池。",
                low=-1,
                high=100000000,
            ),
            field(
                "soft_ratio",
                "辅助后台任务暂停比例",
                0.8,
                "辅助池达到此比例先暂停非紧急后台学习与整理，两池硬上限彼此独立。",
                low=0.3,
                high=0.99,
            ),
            field(
                "module_call_limits",
                "每日各模块调用上限",
                {
                    "decision": 0,
                    "web_query": 0,
                    "reply": 0,
                    "memory": 0,
                    "style": 0,
                    "vision": 0,
                    "ocr": 0,
                    "embedding": 0,
                    "research": 0,
                    "sticker_collect": 0,
                },
                "0=不限制。预算按模块统计，模型重试/多轮工具均计入插件发起的请求。",
                widget="json",
            ),
            field(
                "pricing",
                "每百万 Token 价格（估算）",
                {},
                '可填 {"provider_id":{"input":0.0,"cached":0.0,"output":0.0}}，单位 CNY；不内置可能过期的报价。',
                widget="json",
            ),
            field(
                "balance_enabled",
                "启用 DeepSeek 余额监测",
                False,
                "仅使用直接 DeepSeek 官方 Provider 的已有 Key；不将第三方服务 Key 发给 DeepSeek。",
            ),
            field(
                "balance_provider",
                "DeepSeek API Provider ID",
                "",
                "选择官方 API Base URL 为 https://api.deepseek.com（或 /v1）的模型。",
                widget="chat_provider",
            ),
            field(
                "balance_threshold",
                "低余额提醒阈值",
                5.0,
                "指定币种金额低于阈值时提醒。",
                low=0,
                high=100000,
            ),
            field(
                "balance_currency",
                "余额币种",
                "CNY",
                "使用官方返回的指定币种，不自行换汇。",
                choices=["CNY", "USD"],
            ),
            field(
                "balance_interval_minutes",
                "余额检查间隔（分钟）",
                30,
                "固定 GET 检查，不需要 LLM Token。",
                low=5,
                high=1440,
            ),
            field(
                "balance_target_umo",
                "余额提醒发送目标 UMO",
                "",
                "只能是已观察到且当前允许的群/私聊 UMO；空值只记录状态。",
                widget="session_umo",
            ),
            field(
                "balance_mention_id",
                "余额提醒 @ 用户 ID",
                "",
                "选填已在目标群中出现的 OpenID；私聊忽略。",
                widget="user_id",
            ),
            field(
                "balance_remind_hours",
                "低余额重复提醒间隔（小时）",
                12,
                "成功发送后持久化节流。",
                low=1,
                high=168,
            ),
        ],
    },
    {
        "key": "media", "label": "媒体能力与用量",
        "fields": [
            field("credential_provider", "百炼备用凭证 Provider", "",
                  "仅在填写原始模型名且没有唯一同模型 Provider 时，可显式选择已有百炼 Provider。默认优先复用所选模型的 Provider。密钥不会进入插件配置。",
                  widget="media_credential_provider"),
            field("api_origin", "环境变量备用接口地址", "https://dashscope.aliyuncs.com",
                  "仅 FIYU_DASHSCOPE_API_KEY / DASHSCOPE_API_KEY 备用路径使用。已配置 Provider 自动采用其官方域名；千问AI平台使用 https://maas.qianwenaiapi.com。"),
            field("ffmpeg_directory", "FFmpeg / FFprobe 手动目录", "",
                  "服务器上同时含 ffmpeg、ffprobe（Windows 为 .exe）的可信本地绝对目录。留空优先使用受管版。手动目录或 PATH 需按 README 配置版本和 SHA-256。"),
            field("max_parallel_jobs", "媒体并行任务数", 2, "独立于聊天模型并行额度，避免绘图长任务阻塞群聊。", low=1, high=4),
            field("acknowledge_long_tasks", "长任务开始前应答", True,
                  "绘图与音视频长任务在权限及额度确认后先回应再执行；自然语言调用由聊天模型组织应答。"),
            field("reference_seconds", "临时参考素材保留（秒）", 300, "同会话同发送者的临时素材；与普通视觉观察回看窗口独立。", low=45, high=900),
            field("task_wait_seconds", "等待用户补充素材（秒）", 300, "等待主题或素材的任务，过期后不再自动衔接。", low=30, high=900),
            *[field(kind, title, media_defaults(kind),
                    "默认关闭。独立授权、预算、Provider 和超时。", children=media_fields(kind))
              for kind, title in MEDIA_LABELS.items()],
        ],
    },
    {
        "key": "stickers", "label": "表情包库",
        "fields": [
            field("collect_enabled","自动收藏",False,"仅许可群中的新图片；后台独立评估，不触发回复。"),
            field("allowed_groups","许可收藏群",[],"空列表不授权；使用群号或完整会话 UMO。撤销授权后原收藏也不可用于发送。",widget="groups"),
            field("personas","许可人格 ID",[],"空列表表示许可群中已接管的各人格；条目仍按实际人格和会话隔离。",widget="lines"),
            field("provider","表情包评估 Provider","","留空复用视觉 Provider；单次判断是否适合收藏、分数和标签。",widget="chat_provider"),
            field("likes","喜欢的主题与风格","","辅助当前人格的收藏评分。"),
            field("dislikes","不喜欢的主题与风格","","不因高分而自动发送。"),
            field("minimum_score","最低自动收藏分数",70,"0～100；已满时必须严格高于所有被替换的未锁定项。",low=0,high=100),
            field("max_count","收藏条目总上限",200,"全库计数；不同会话授权独立，图片原始字节去重。",low=1,high=1000),
            field("max_mb","收藏原图总容量（MB）",128,"独立于聊天档案；锁定项超过下调后的容量时暂停新增。",low=1,high=1024),
            field("max_image_kb","每张原图最大容量（KB）",4096,"大图跳过；保留原始静态/动图，适配器实际发送效果需验证。",low=64,high=8192),
            field("daily_evaluations","每日最多模型评估次数",20,"自动、手动重评共用；同时遵守辅助池、模块和并发限制。0=暂停评估。",low=0,high=500),
            field("send_enabled","自动发送表情包",False,"仅正常文字回复完整提交后，轻松聊天时最多附一张；不另行插话。"),
            field("explicit_enabled","响应明确表情包索要",True,"独立于自动发送；仍需许可发送群、明确请求、上下文合适及实际素材。"),
            field("send_groups","许可发送群",[],"空列表不授权。仅使用同会话、同人格且来源仍获授权的收藏。",widget="groups"),
            field("send_gap_minutes","自动发送群内冷却（分钟）",10,"同一实际群内共享；重启保留。",low=1,high=1440),
            field("daily_sends","每日每群自动发送上限",3,"0=暂停自动发送；同图24小时内不自动重复。",low=0,high=30),
            field("explicit_daily_sends","每日每群明确索要上限",5,"独立额度，同群至少间隔1分钟；0=不发送。",low=0,high=50),
        ],
    },
    {
        "key": "sessions", "label": "按会话行为",
        "fields": [field("overrides", "会话覆盖", {}, "按作用域选择行为。移除覆盖后继承全局配置。")],
    },
    {
        "key": "logs",
        "label": "日志与运维",
        "fields": [
            field("timezone_offset", "GMT 时区", "GMT+08:00",
                  "支持 +8、0、-5、+05:30。改变日界将在两种时区均离开当前统计日后生效，历史日期不重算；固定时差，不自动切换夏令时。", widget="gmt_offset"),
            field(
                "level",
                "日志等级",
                "INFO",
                "独立日志记录决策原因、用量和异常类别，不包含 API Key 或完整提示词。",
                choices=["DEBUG", "INFO", "WARNING", "ERROR"],
            ),
            field("public_web_details", "公开查询诊断", False,
                  "按需记录群聊发出的公开搜索词、结果摘录及主模型收到的公开证据。建议复测后关闭。"),
            field(
                "retention_days",
                "日志保留天数",
                15,
                "每天清理过期的本插件日志文件，不动记忆/配置/AstrBot 日志。",
                low=1,
                high=90,
            ),
            field(
                "max_file_mb",
                "单日日志文件最大 MB",
                8,
                "超限轮转为同一天的追加分片。",
                low=1,
                high=50,
            ),
        ],
    },
    {
        "key": "billing", "label": "余额查询",
        "fields": [
            field("accounts","计费账户",[],
                  "只读 HTTPS 余额接口；与模型 Token 估算分开，按计费账户配置。",widget="billing_accounts"),
        ],
    },
]

# Retain old import compatibility; the new account list is authoritative.
for _group in SCHEMA:
    if _group["key"] == "budget":
        for _field in _group["fields"]:
            if _field["key"].startswith("balance_"):
                _field["legacy"] = True


def defaults() -> dict:
    return {
        g["key"]: {f["key"]: copy.deepcopy(f["default"]) for f in g["fields"]}
        for g in SCHEMA
    }


def bounded_strings(value, path, max_items=300, max_len=4000):
    if (
        not isinstance(value, list)
        or len(value) > max_items
        or any(
            not isinstance(v, str) or len(v) > max_len or not v.strip() for v in value
        )
    ):
        raise ConfigError(f"{path}：需要非空字符串数组（最多 {max_items} 项）")
    return list(dict.fromkeys(v.strip() for v in value))


def validate(raw: Any) -> dict:
    if not isinstance(raw, dict):
        raise ConfigError("配置根必须是 JSON 对象")
    # Accept old JSON imports and startup files without touching the original
    # on disk. The retired routes are not present in the new effective schema.
    raw = dict(raw)
    if isinstance(raw.get("memory"), dict):
        raw["memory"] = dict(raw["memory"])
        legacy_pause=raw["memory"].pop("pause_experimental_learning", None)
        if legacy_pause is not None and type(legacy_pause) is not bool:
            raise ConfigError("旧学习暂停开关不是布尔值")
        if legacy_pause is True:
            # The operator selected resuming expression learning only.
            # Preserve the effective pause of the other two experimental
            # features even when an older file retained latent true values.
            for module in ("habits","research"):
                previous=raw.get(module,{})
                if not isinstance(previous,dict):
                    raise ConfigError(module+" 必须是对象")
                raw[module]={**previous,"enabled":False}
    if isinstance(raw.get("models"), dict):
        raw["models"] = dict(raw["models"])
        for old in ("casual_provider", "casual_context_chars", "deep_provider", "deep_daily_calls"):
            raw["models"].pop(old, None)
        if type(raw["models"].get("timeout_seconds")) is int:
            for task in ("memory", "style", "vision", "ocr", "embedding"):
                raw["models"].setdefault(task + "_timeout_seconds", raw["models"]["timeout_seconds"])
    if isinstance(raw.get("budget"), dict) and "daily_tokens" in raw["budget"]:
        old_budget = dict(raw["budget"])
        total = old_budget.pop("daily_tokens")
        if type(total) is not int or not 0 <= total <= 100000000:
            raise ConfigError("旧 budget.daily_tokens 必须是 0～100000000 的整数")
        chat, auxiliary = legacy_split(total)
        old_budget.setdefault("chat_daily_tokens", chat)
        old_budget.setdefault("aux_daily_tokens", auxiliary)
        raw["budget"] = old_budget
    cfg = defaults()
    unknown = set(raw) - set(cfg)
    if unknown:
        raise ConfigError("未知配置模块: " + ", ".join(sorted(unknown)))
    for g in SCHEMA:
        section = raw.get(g["key"], {})
        if not isinstance(section, dict):
            raise ConfigError(f"{g['key']} 必须是对象")
        bad_keys = set(section) - {f["key"] for f in g["fields"]}
        if bad_keys:
            raise ConfigError(f"{g['key']} 未知字段: {', '.join(sorted(bad_keys))}")
        for f in g["fields"]:
            k = f["key"]
            if k not in section:
                continue
            v = section[k]
            path = f"{g['key']}.{k}"
            types = {
                "boolean": (bool,),
                "integer": (int,),
                "number": (int, float),
                "string": (str,),
                "array": (list,),
                "object": (dict,),
            }
            if type(v) not in types[f["type"]]:
                raise ConfigError(f"{path} 类型错误（需要 {f['type']}）")
            if "min" in f and not f["min"] <= v <= f["max"]:
                raise ConfigError(f"{path} 范围 {f['min']}～{f['max']}")
            if "choices" in f and v not in f["choices"]:
                raise ConfigError(f"{path} 必须为 {f['choices']} 之一")
            if isinstance(v, str) and len(v) > 16000:
                raise ConfigError(f"{path} 内容过长")
            if f.get("widget") in ("lines", "groups", "users", "platform_choices"):
                v = bounded_strings(v, path)
            cfg[g["key"]][k] = copy.deepcopy(v)
    a, d, r, m, b = [
        cfg[k] for k in ("access", "decision", "reply", "memory", "budget")
    ]
    a["group_labels"] = {
        str(umo): label.strip() for umo, label in a["group_labels"].items()
        if isinstance(umo, str) and isinstance(label, str)
    }
    if (len(a["group_labels"]) != len(raw.get("access", {}).get("group_labels", a["group_labels"]))
            or len(a["group_labels"]) > 1000
            or any(not re.fullmatch(r"[^:\s]{1,100}:GroupMessage:[^:\s]{1,200}", umo)
                   or not label or len(label) > 80 for umo, label in a["group_labels"].items())):
        raise ConfigError("群聊显示名称须以完整 GroupMessage UMO 为键，名称1～80字符，最多1000项")
    r["failure_replies"] = bounded_strings(r["failure_replies"], "reply.failure_replies", max_items=20, max_len=100)
    if any(contains_dsml(t) or unsafe_secret(t) for t in r["failure_replies"]):
        raise ConfigError("备用短句不能包含工具协议或密钥")
    embedding_limits = cfg["models"]["embedding_limits"]
    limits = {"max_texts": 256, "max_text_tokens": 250000,
              "max_batch_tokens": 1000000, "expected_dimension": 8192}
    if len(embedding_limits) > 40 or any(
        not isinstance(pid, str) or not pid.strip() or len(pid) > 160
        or not isinstance(values, dict) or not values or set(values) - set(limits)
        or any(type(value) is not int or not 1 <= value <= limits[setting]
               for setting, value in values.items())
        for pid, values in embedding_limits.items()
    ):
        raise ConfigError("models.embedding_limits 需要以 Provider ID 为键的有效能力上限")
    legacy_reply = raw.get("reply", {})
    if "split_on_newline" not in legacy_reply and legacy_reply.get("split_chars") == 150:
        r["split_chars"] = DEFAULT_SPLIT_CHARS
    if any(
        x not in {p[0] for p in PLATFORM_CHOICES}
        for x in a["allowed_platforms"]
    ):
        raise ConfigError("access.allowed_platforms 包含不支持的平台")
    if a["private_open"] and not a["private_enabled"]:
        raise ConfigError("开放私聊前需启用接管私聊")
    if len(a["private_user_overrides"]) > 2000 or any(
            not re.fullmatch(r"G[0-9a-f]{24}", key) or type(value) is not int or not 0 <= value <= 10000000
            for key, value in a["private_user_overrides"].items()):
        raise ConfigError("用户专属私聊 Token 上限需要统一身份 G ID 和 0～10000000 的整数")
    if (
        d["max_pending_messages"] < d["max_batch_messages"]
        or d["merge_max_wait_seconds"] < d["merge_wait_seconds"]
    ):
        raise ConfigError("消息队列和最大等待必须不小于单批数量及静默等待")
    if d["dynamic_short_seconds"] > d["dynamic_window_seconds"]:
        raise ConfigError("流量短窗口不能大于滚动窗口")
    if d["dynamic_min_probability"] > d["dynamic_max_probability"]:
        raise ConfigError("动态采样概率下限不能大于上限")
    if r["gap_min"] > r["gap_max"]:
        raise ConfigError("段间最短延迟不能超过最长延迟")
    if (
        not m["experience_clear_days"]
        < m["experience_fuzzy_days"]
        < m["experience_archive_days"]
    ):
        raise ConfigError("经历记忆天数须依次递增")
    if m["ordinary_archive_days"] and m["ordinary_archive_days"] < m["ordinary_days"]:
        raise ConfigError("琐事存档天数应不小于活跃天数，或者为0")
    social, habits, research, relay = (cfg[k] for k in ("social", "habits", "research", "relay"))
    for key in ("interests", "phrases"):
        social[key] = bounded_strings(social[key], "social." + key, max_items=50, max_len=80)
    research["interests"] = bounded_strings(research["interests"], "research.interests", max_items=20, max_len=120)
    if set(research["sources"]) - {"dota_news", "dota_pro", "dota_meta", "dota_pro_cache", "cs2_news"}:
        raise ConfigError("research.sources 存在未支持的数据来源")
    if habits["min_days"] > habits["window_days"] or habits["stale_days"] > habits["window_days"]:
        raise ConfigError("习惯日期阈值与有效期不能超过观察时间窗")
    if len(social["examples"]) > 80 or any(
        not isinstance(x, dict) or set(x) != {"scene", "user", "assistant"}
        or x["scene"] not in ("casual", "banter", "support", "question", "technical", "game", "correction", "coordination")
        or any(not isinstance(x[k], str) or not x[k].strip() or len(x[k]) > 350 for k in ("user", "assistant"))
        for x in social["examples"]
    ):
        raise ConfigError("social.examples 需要有效场景及简短 user/assistant 文本，最多80项")
    if len(social["style_prompt"]) > 1500:
        raise ConfigError("social.style_prompt 最多1500字符")
    if len(social["negative_examples"]) > 80 or any(
        not isinstance(x, dict) or set(x) != {"scene", "user", "avoid", "prefer"}
        or x["scene"] not in ("casual", "banter", "support", "question", "technical", "game", "correction", "coordination")
        or any(not isinstance(x[k], str) or not x[k].strip() or len(x[k]) > 250 for k in ("user", "avoid", "prefer"))
        for x in social["negative_examples"]
    ):
        raise ConfigError("social.negative_examples 需要有效 scene/user/avoid/prefer，最多80项")
    dota = cfg["dota"]
    if len(dota["skill_aliases"]) > 1600 or any(
        not isinstance(code,str) or not re.fullmatch(r"[a-zA-Z0-9_]{1,100}", code)
        for code in dota["skill_aliases"]
    ):
        raise ConfigError("dota.skill_aliases 需要技能内部代码，最多1600项")
    dota["skill_aliases"] = {
        code: bounded_strings(names, "dota.skill_aliases." + code, max_items=20, max_len=80)
        for code, names in dota["skill_aliases"].items()
    }
    if len(dota["skill_slots"]) > 200 or any(
        not isinstance(code,str) or not re.fullmatch(r"(?:npc_dota_hero_)?[a-zA-Z0-9_]{1,80}", code)
        or not isinstance(mapping, dict) or not mapping or set(mapping) - {"Q", "W", "E", "R", "D", "F"}
        or any(not isinstance(v, str) or not re.fullmatch(r"[a-zA-Z0-9_]{1,100}", v) for v in mapping.values())
        for code, mapping in dota["skill_slots"].items()
    ):
        raise ConfigError("dota.skill_slots 需要英雄内部代码及 Q/W/E/R/D/F 到技能代码的映射")
    if len(relay["group_aliases"]) > 30:
        raise ConfigError("跨会话群别名最多30项")
    normalized_aliases = {}
    for alias, umo in relay["group_aliases"].items():
        if not isinstance(alias,str) or not re.fullmatch(r"[\w\-·]{1,40}", alias) or alias.casefold() in normalized_aliases:
            raise ConfigError("群别名须唯一且为短名称")
        if not isinstance(umo, str) or not re.fullmatch(r"[^:\s]{1,100}:GroupMessage:[^:\s]{1,200}", umo):
            raise ConfigError("群别名必须映射至完整 GroupMessage UMO")
        normalized_aliases[alias.casefold()] = umo
    bindings = cfg["tools"]["kb_bindings"]
    if len(bindings) > 24:
        raise ConfigError("最多 24 个知识库映射")
    aliases = set()
    normalized_bindings = []
    for x in bindings:
        if not isinstance(x, dict) or set(x) - {
            "alias",
            "name",
            "description",
            "allowed_groups",
            "allow_private",
        }:
            raise ConfigError("知识库映射必须是指定字段的对象")
        alias = x.get("alias", "")
        if (
            not isinstance(alias, str)
            or not re.fullmatch(r"[\w-]{1,40}", alias)
            or alias in aliases
        ):
            raise ConfigError(
                "知识库 alias 必须唯一（字母、数字、汉字、下划线、连字符）"
            )
        aliases.add(alias)
        if (
            not isinstance(x.get("name"), str)
            or not x["name"].strip()
            or len(x["name"]) > 200
        ):
            raise ConfigError("知识库 name 不能为空")
        if (
            type(x.get("allow_private", False)) is not bool
            or not isinstance(x.get("description", ""), str)
            or len(x.get("description", "")) > 600
        ):
            raise ConfigError("知识库 description 或 allow_private 类型错误")
        groups = bounded_strings(
            x.get("allowed_groups", []), f"知识库 {alias} 群白名单"
        )
        normalized_bindings.append(
            dict(
                alias=alias,
                name=x["name"].strip(),
                description=x.get("description", ""),
                allowed_groups=groups,
                allow_private=x.get("allow_private", False),
            )
        )
    cfg["tools"]["kb_bindings"] = normalized_bindings
    allowed_modules = set(defaults()["budget"]["module_call_limits"])
    if set(b["module_call_limits"]) - allowed_modules or any(
        type(v) is not int or not 0 <= v <= 100000
        for v in b["module_call_limits"].values()
    ):
        raise ConfigError("module_call_limits 仅支持已列出的模块，值应为非负整数")
    b["module_call_limits"] = {
        x: b["module_call_limits"].get(x, 0) for x in sorted(allowed_modules)
    }
    try:
        accounts=validate_accounts(cfg["billing"]["accounts"])
        if (b["balance_provider"] and (b["balance_enabled"] or "billing" not in raw)
                and not any(x["id"]=="legacy-deepseek" for x in accounts)):
            accounts=validate_accounts([*accounts,legacy_account(b)])
        cfg["billing"]["accounts"]=accounts
        b["balance_enabled"]=False
    except BillingError as exc:
        raise ConfigError(str(exc)) from None
    if len(b["pricing"]) > 100:
        raise ConfigError("价格映射过多")
    for p, rates in b["pricing"].items():
        if (
            not p
            or not isinstance(rates, dict)
            or set(rates) != {"input", "cached", "output"}
            or any(
                type(x) not in (float, int) or not 0 <= x <= 100000
                for x in rates.values()
            )
        ):
            raise ConfigError("pricing 必须提供 input/cached/output 非负数字")
    for k, val in cfg["dota"]["rank_labels"].items():
        if (
            k not in [str(i) for i in range(7)]
            or not isinstance(val, str)
            or not val.strip()
            or len(val) > 60
        ):
            raise ConfigError("rank_labels 的键必须是 0..6，标签为短字符串")
    media = cfg["media"]
    if len(media["credential_provider"]) > 160 or unsafe_secret(media["credential_provider"]):
        raise ConfigError("media.credential_provider 须为有效 Provider ID，不填写密钥")
    if not valid_origin(media["api_origin"]):
        raise ConfigError("media.api_origin 需要已支持的百炼地域或工作空间地址")
    directory = media["ffmpeg_directory"].strip()
    if directory and (len(directory)>1024 or "\x00" in directory or "://" in directory
                      or directory.startswith(("\\\\", "//"))
                      or not (directory.startswith("/") or re.match(r"^[A-Za-z]:[\\/]", directory))):
        raise ConfigError("FFmpeg 目录必须是服务器本地绝对路径")
    for kind in MEDIA_LABELS:
        try:
            media[kind] = validate_media(kind, media[kind])
            media[kind]["allowed_groups"] = bounded_strings(media[kind]["allowed_groups"],
                f"media.{kind}.allowed_groups", max_items=200, max_len=200)
        except ValueError as exc:
            raise ConfigError(f"media.{kind} {exc}") from None
    overrides = cfg["sessions"]["overrides"]
    stickers=cfg["stickers"]
    for key in ("allowed_groups","send_groups","personas"):
        stickers[key]=bounded_strings(stickers[key],"stickers."+key,200,240)
    if len(stickers["provider"])>160 or unsafe_secret(stickers["provider"]):
        raise ConfigError("表情包评估 Provider 只填写已有 Provider ID")
    for key in ("likes","dislikes"):
        if len(stickers[key])>2000 or unsafe_secret(stickers[key]):
            raise ConfigError("表情包喜好说明最多2000字符且不能含凭据")
    by_section = {g["key"]: {f["key"]: f for f in g["fields"]} for g in SCHEMA}
    if len(overrides) > 250:
        raise ConfigError("会话覆盖最多 250 项")
    for scope, override in overrides.items():
        if not re.fullmatch(r"[a-f0-9]{24}", scope) or not isinstance(override, dict) or override.keys() - OVERRIDE_FIELDS.keys():
            raise ConfigError("会话覆盖需要有效 scope 与允许的行为字段")
        for section, values in override.items():
            if not isinstance(values, dict) or values.keys() - OVERRIDE_FIELDS[section]:
                raise ConfigError("会话覆盖包含禁止修改的设置")
            for key, value in values.items():
                spec = by_section[section].get(key)
                if (not spec
                    or (type(value) is not type(spec["default"])
                        and not (spec["type"] == "number" and type(value) is int))
                    or ("choices" in spec and value not in spec["choices"])
                    or ("min" in spec and not spec["min"] <= value <= spec["max"])):
                    raise ConfigError(f"会话覆盖 {section}.{key} 无效")
    try:
        cfg["logs"]["timezone_offset"] = offset_label(parse_offset(cfg["logs"]["timezone_offset"]))
        validate_web(cfg["web"])
    except ValueError as exc:
        raise ConfigError(str(exc)) from None
    if len(dump(cfg)) > 200000:
        raise ConfigError("配置体积超限")
    return cfg


def read_config_json(path):
    def unique_pairs(pairs):
        obj={}
        for k,v in pairs:
            if k in obj:
                raise ConfigError("配置 JSON 存在重复键")
            obj[k]=v
        return obj
    with path.open(encoding="utf-8-sig") as f:
        return json.load(f,object_pairs_hook=unique_pairs)


class ConfigStore:
    """Single authoritative configuration with revision checks and atomic saves."""

    def __init__(self, root: Path):
        self.credential_values = tuple
        self.path = root / "config.json"
        self.ui_path = root / "ui-preferences.json"
        self.instance_id = hashlib.sha256(str(root.resolve()).encode()).hexdigest()[:20]
        self.backup_dir = root / "config_backups"
        self.lock = threading.RLock()
        self.error = ""
        if self.path.exists():
            try:
                self.data = validate(read_config_json(self.path))
            except Exception:
                # Never overwrite a broken file at startup. Safe off mode.
                self.data = defaults()
                self.error = (
                    "原配置不可读取；插件已安全停用。请备份原文件后通过管理页重存。"
                )
        else:
            self.data = defaults()
            atomic_json(self.path, self.data)
        self.clock = Clock(root / "timezone-state.json")
        if not self.error:
            self.clock.set_target(parse_offset(self.data["logs"]["timezone_offset"]))

    def snapshot(self) -> dict:
        with self.lock:
            return copy.deepcopy(self.data)

    def revision(self) -> str:
        return hashlib.sha256(dump(self.data).encode()).hexdigest()[:20]

    def info(self) -> dict:
        with self.lock:
            return {
                "config": redact(self.data, self.credential_values()),
                "revision": self.revision(),
                "schema": SCHEMA,
                "error": self.error,
                "backups": self.backups(),
                "timezone": self.clock.status(),
                "platform_choices": PLATFORM_CHOICES,
                "ui_preferences": self.ui_preferences(),
                "instance_id": self.instance_id,
            }

    def ui_preferences(self):
        with self.lock:
            try:
                data=read_json(self.ui_path)
                return {k:v for k,v in data.items() if (k=="config_view" and v in ("form","flow")) or
                        (k=="users_view" and v in ("list","cards"))}
            except (OSError,ValueError,AttributeError):
                return {}

    def set_ui_preference(self, key, value):
        if not ((key=="config_view" and value in ("form","flow")) or
                (key=="users_view" and value in ("list","cards"))):
            raise ConfigError("无效界面偏好")
        with self.lock:
            result=self.ui_preferences()
            result[key]=value
            atomic_json(self.ui_path,result)
            return result

    def backups(self) -> list[str]:
        return [
            p.name
            for p in sorted(self.backup_dir.glob("config-*.json"), reverse=True)[:20]
        ]

    def share(self, raw):
        secrets = self.credential_values()
        # Arbitrary pasted JSON may use a credential as an object name.
        # Refuse to share it instead of renaming keys and risking collisions.
        pending = [raw]
        while pending:
            item = pending.pop()
            if isinstance(item, dict):
                if any(redact(key, secrets) != key for key in item):
                    raise ConfigError("配置字段名包含敏感信息，请检查后再分享")
                pending.extend(item.values())
            elif isinstance(item, list):
                pending.extend(item)
        return redact(raw, secrets)

    def _validated(self, raw, secrets, restoring=False):
        try:
            return validate(raw if restoring else preserve_hidden(raw, self.data, secrets))
        except ValueError as exc:
            raise ConfigError(redact(str(exc), secrets)) from None

    def validate_preview(self, raw):
        with self.lock:
            secrets = self.credential_values()
            return redact(self._validated(raw, secrets), secrets)

    def save(self, raw: Any, expected: str, *, restoring=False) -> dict:
        with self.lock:
            if expected != self.revision():
                raise ConfigError("配置已被修改，请刷新后重新编辑")
            cfg = self._validated(raw, self.credential_values(), restoring)
            self.backup_dir.mkdir(parents=True, exist_ok=True)
            tag = datetime.now(CN_TZ).strftime("%Y%m%d-%H%M%S-%f")
            if self.path.exists():
                # Preserve invalid prior bytes too, using an exact local copy.
                import shutil

                shutil.copy2(self.path, self.backup_dir / f"config-{tag}.json")
            atomic_json(self.path, cfg)
            self.clock.set_target(parse_offset(cfg["logs"]["timezone_offset"]))
            self.data = cfg
            self.error = ""
            for p in sorted(self.backup_dir.glob("config-*.json"), reverse=True)[20:]:
                p.unlink(missing_ok=True)
            return self.info()

    def restore(self, backup: str, expected: str) -> dict:
        if backup not in self.backups():
            raise ConfigError("配置备份不存在")
        return self.save(read_config_json(self.backup_dir / backup), expected, restoring=True)

    def save_web_provider(self, provider, changes, expected):
        with self.lock:
            fields=self.data["web"]["providers"]
            if (not isinstance(provider,str) or provider not in fields or not isinstance(changes,dict)
                    or not changes or set(changes)-set(fields[provider])):
                raise ConfigError("供应商局部配置无效")
            candidate=self.snapshot()
            candidate["web"]["providers"][provider].update(changes)
            p=candidate["web"]["providers"][provider]
            if p["quota_mode"]=="manual" and (
                    {"manual_total","manual_remaining","quota_mode"} & set(changes)):
                total,remaining=p["manual_total"],p["manual_remaining"]
                if (type(total) not in (int,float) or type(remaining) not in (int,float)
                        or not (0<=remaining<=total<=10**9) or total%1 or remaining%1):
                    raise ConfigError("手动额度须为整数次数，剩余次数不能超过总次数")
            result=self.save(candidate,expected)
            return {"revision":result["revision"],"backups":result["backups"],
                    "provider":result["config"]["web"]["providers"][provider]}
