from __future__ import annotations

import asyncio

import jsonschema

from .dota import fit_stats_payload
from .dota_details import EFFECTS, fit_knowledge_payload
from .dota_query import RANK_METRICS, TREND_METRICS
from .diagnostics import traced_call
from .memory import fit_recall_payload, normalize_proposals
from .routing import GROUPS
from .chat_history import ChatHistory
from .vision import image_irrelevant
from .opendota_quota import request_scope
from .tool_contracts import DeferredAction
from .util import clean, dump, unsafe_secret
from .web_content import fit_web_payload


def prop(desc, kind="string", **kwargs):
    return {"type": kind, "description": desc, **kwargs}


def tool(name, desc, props, required=()):
    return {
        "name": name,
        "description": desc,
        "parameters": {
            "type": "object",
            "properties": props,
            "required": list(required),
            "additionalProperties": False,
        },
    }


QUERY = prop(
    "结合完整聊天上下文生成具体搜索词，不要用'帮我看看'", maxLength=240, minLength=1
)
HERO = prop("英雄名称、英文名或别名，如紫猫", maxLength=80, minLength=1)
RANK = prop(
    "Valve 对抗原始 rank=0..6，非总体胜率；省略使用配置默认对抗分组",
    "integer",
    minimum=0,
    maximum=6,
)
WEEK = prop(
    "Valve 原始周索引1..8；默认1（推定最近），起止日期未核实",
    "integer",
    minimum=1,
    maximum=8,
)
RATE_SCOPE = {
    "bracket": prop(
        "OpenDota 段位：1先锋、2卫士、3中军、4统帅、5传奇、6万古流芳、7超凡入圣、8冠绝一世（可能无样本）；与 rank_chunk 互斥",
        "integer", minimum=1, maximum=8,
    ),
    "rank_chunk": prop(
        "仅明确查询 Valve 周统计原始分组时填写0..6，段位映射未核实；与 bracket 互斥",
        "integer", minimum=0, maximum=6,
    ),
    "week": WEEK,
}
LIMIT = prop("最多返回条数", "integer", minimum=1, maximum=30)
DATE = prop("可选日快照日期 YYYY-MM-DD，省略为最新已校验快照", maxLength=10)
ORDER = prop("desc 从高到低；asc 从低到高", enum=["desc", "asc"])
STAT_FILTERS = {
    "heroes": {"type":"array", "items":HERO, "maxItems":30, "description":"可选英雄名单；空为全部有效样本"},
    "min_picks": prop("最低绝对选取次数；仅 OpenDota 支持，趋势要求两份快照都满足", "integer", minimum=0, maximum=10**12),
    "min_win_rate": prop("最新快照最低胜率（百分比）", "number", minimum=0, maximum=100),
    "max_win_rate": prop("最新快照最高胜率（百分比）", "number", minimum=0, maximum=100),
}
PATCH = prop("具体补丁（如7.42a）；省略查询当前可用资料。历史详情要求对应完整快照。", maxLength=12)
VIEW = prop("full=完整，effects=效果及说明，numbers=数值，upgrades=升级", enum=["full","effects","numbers","upgrades"])
OFFSET = prop("从第几条继续（从0开始，使用上次返回的 next_offset）", "integer", minimum=0, maximum=10000)


class ToolRouter:
    def __init__(self, host, store, memory, dota, log, config, research=None, actions=None, image_inspector=None, web=None):
        self.host, self.store, self.memory, self._dota, self.log, self.config = (
            host,
            store,
            memory,
            dota,
            log,
            config,
        )
        self.web = web
        self.research = research
        self.actions = actions
        self.image_inspector = image_inspector
        self.history = ChatHistory(store)

    @property
    def dota(self):
        return self._dota() if callable(self._dota) else self._dota

    def bindings(self, meta, cfg):
        out = {}
        if not cfg["tools"]["kb_enabled"]:
            return out
        for b in cfg["tools"]["kb_bindings"]:
            if (meta["kind"] == "private" and b["allow_private"]) or (
                meta["kind"] == "group"
                and (
                    meta["location"] in b["allowed_groups"]
                    or meta["umo"] in b["allowed_groups"]
                )
            ):
                out[b["alias"]] = b
        return out

    def specs(self, meta, cfg, explicit=False):
        from .access import trusted_features
        if not trusted_features(meta,cfg):
            return []
        specs = []
        if cfg["persona"]["history_enabled"]:
            specs.append(tool("search_chat_history", "按需要回查当前会话保留的原始聊天，默认7天。可查共同交流、私聊本会话和图片编号；不跨群或跨平台泄露原文。先搜索，需原文时用 message_id 展开；before 翻页。",
                {"query":prop("关键词，空为最近消息",maxLength=240),
                 "who":prop("稳定 speaker 代号、昵称或 current；空为全会话",maxLength=80),
                 "from_time":prop("ISO 起始日期时间",maxLength=32),"to_time":prop("ISO 截止日期时间",maxLength=32),
                 "before":prop("只返回该消息编号之前的记录","integer",minimum=1),
                 "message_id":prop("展开指定消息原文与附件","integer",minimum=1),
                 "asset_id":prop("展开指定附件的历史转写或观察，如aud-12-1；不触发模型理解",pattern="^(img|aud|vid)-[1-9][0-9]*-[1-9][0-9]*$",maxLength=48),
                 "text_offset":prop("按next_text_offset续读正文或指定附件观察，从0开始","integer",minimum=0,maximum=40000),
                 "limit":prop("每页条数","integer",minimum=1,maximum=20)}))
        if cfg["memory"]["enabled"]:
            specs.append(
                tool(
                    "recall_memory",
                    "主动回忆此会话内群友的事实、共同经历、约定，按稳定人物代号关联个人及多人记忆。普通搜索只返回仍有效、可见的活跃记忆；精确旧细节才用 deep，历史变化才用 historical。",
                    {
                        "query": prop("要回忆的关键词或明确问题", maxLength=240),
                        "who": prop(
                            "current=发言者，group=本群公共记忆；优先使用 speaker 代号，也可用当前或历史昵称/别名；空=本会话。重名需要确定代号",
                            maxLength=80,
                        ),
                        "kind": prop(
                            "记忆类型",
                            enum=[
                                "core",
                                "profile",
                                "experience",
                                "ordinary",
                                "temporary",
                                "habit",
                            ],
                        ),
                        "deep": prop("必要时查深层存档及完整细节", "boolean"),
                        "historical": prop(
                            "仅历史问题使用，可能返回已失效记录", "boolean"
                        ),
                        "from_time": prop("ISO 起始日期", maxLength=32),
                        "to_time": prop("ISO 结束日期", maxLength=32),
                        "limit": prop("结果条数", "integer", minimum=1, maximum=20),
                    },
                )
            )
            if explicit and (
                meta["kind"] != "private" or cfg["memory"]["capture_private"]
            ):
                specs.append(
                    tool(
                        "remember_memory",
                        "仅本轮明确要求记住的本人稳定事实或临时约定。必须有本轮本人实际消息支持，不保存敏感标识/指令。成功后才能说已记住。",
                        {
                            "key": prop(
                                "稳定主题键，如 birthday", maxLength=80, minLength=1
                            ),
                            "kind": prop(
                                "记忆类型", enum=["core", "profile", "temporary"]
                            ),
                            "title": prop("标题", maxLength=100, minLength=1),
                            "full": prop(
                                "本人明确给出的事实", maxLength=450, minLength=1
                            ),
                            "gist": prop(
                                "语义要旨（日期可只保留月份）",
                                maxLength=300,
                                minLength=1,
                            ),
                            "trace": prop("最短印象", maxLength=120, minLength=1),
                            "valid_until": prop(
                                "临时约定截止 ISO 日期时间", maxLength=32
                            ),
                        },
                        ("key", "kind", "title", "full", "gist", "trace"),
                    )
                )
        if self.research and cfg["research"]["enabled"]:
            specs.append(tool(
                "recall_research",
                "回忆自身主动阅读过的公开游戏资料和主观看法。仅当前人格，非个人聊天记忆；不能自行检索外部网页。recent 可查询近期实际阅读内容。",
                {"query":prop("相关公开游戏主题",maxLength=200),"recent":prop("查询近期阅读记录","boolean")}
            ))
        bindings = self.bindings(meta, cfg)
        if bindings:
            description = "检索指定的文档知识库而不是混合全部库。" + "；".join(
                f"{k}: {clean(v['description'], 160) or v['name']}"
                for k, v in bindings.items()
            )
            specs.append(
                tool(
                    "search_knowledge",
                    description,
                    {
                        "source": prop("选择正确的知识库", enum=list(bindings)),
                        "query": QUERY,
                    },
                    ("source", "query"),
                )
            )
        if cfg["dota"]["enabled"]:
            specs.append(tool("query_dota_lane_sample", "查询本地经模式核验的高分普通排位：分路胜率/选取占比，或指定英雄分阶段物品购买率及关联胜率。中单先查lane=2。仅有效样本；missing_*_players为玩家条数而非场数。分路不等于位置1至5，装备不是完整路线或因果。此工具只读缓存。",
                {"hero":prop("可选英雄名称或别名",maxLength=80),
                 "lane":prop("0全部分路、1优势路、2中路、3劣势路、4野区；英雄默认中路，装备默认全部","integer",minimum=0,maximum=4),
                 "items":prop("查该英雄的物品关联胜率；需要提供hero","boolean"),
                 "phase":prop("装备阶段，all=前中后期，start=出门，overall=全局曾购买",enum=["all","start","early","mid","late","overall"]),
                 "sort_by":prop("装备默认购买率，明确问胜率用win_rate",enum=["purchase_rate","win_rate"]),
                 "raw":prop("明确要求原始数据时保留小件","boolean"),
                 "min_games":prop("最少有效对局数，默认5","integer",minimum=1,maximum=10000),
                 "patch_id":prop("具体OpenDota补丁编号，省略为样本内最新补丁","integer",minimum=0,maximum=10000),
                 "limit":LIMIT}))
            specs.extend(
                [
                    tool(
                        "query_dota_hero",
                        "Dota官方英雄、技能、天赋、神杖/魔晶。支持俗称、Q/W/E/R、大招及一至四技能。历史补丁需对应快照。按需要用 view 缩小结果。",
                        {
                            "hero": HERO,
                            "skill": prop(
                                "技能名、别名、按键、天赋/10级天赋、神杖、魔晶、先天；空则按 section 查询", maxLength=100
                            ),
                            "section":prop("查询栏目", enum=["summary","abilities","talents","innate","scepter","shard"]),
                            "view":VIEW,
                            "patch":PATCH,
                            "offset":OFFSET,
                            "limit":LIMIT,
                        },
                        ("hero",),
                    ),
                    tool(
                        "query_dota_item",
                        "查 Dota 2 装备、消耗品、中立物品、附魔、图纸及数值，支持俗称。",
                        {"item": prop("物品名或俗称", minLength=1, maxLength=100), "patch":PATCH, "view":VIEW},
                        ("item",),
                    ),
                    tool(
                        "search_dota_mechanics",
                        "从同一已验收补丁的完整目录筛选所有匹配技能/物品。条件为 AND；结构化字段可精确筛选，效果文字只给有依据的候选。至少一项条件。",
                        {
                            "kind":prop("英雄技能（默认）/物品/两类",enum=["hero_ability","item","any"]),
                            "hero":HERO,
                            "patch":PATCH,
                            "damage_type":prop("官方伤害归类",enum=["physical","magical","pure","hp_removal"]),
                            "ability_type":prop("技能类别",enum=["basic","ultimate","innate","scepter_granted","shard_granted"]),
                            "behavior":prop("技能行为",enum=["passive","no_target","unit_target","point","aoe","channelled"]),
                            "pierces_debuff_immunity":prop("官方对敌免疫标记：true穿透，false不穿透；未知不匹配","boolean"),
                            "dispellability":prop("效果能否被驱散，非技能执行驱散",enum=["strong_only","basic","not_dispellable"]),
                            "target_team":prop("官方目标队伍",enum=["ally","enemy","both"]),
                            "cooldown_max":prop("最高提供基础等级冷却不超过此秒数", "number",minimum=0,maximum=10000),
                            "cast_range_min":prop("最高提供基础等级施法距离不少于此值", "number",minimum=0,maximum=10000),
                            "effect":prop("描述/注释中的机制候选（非完整机制证明）",enum=list(EFFECTS)),
                            "include_upgrades":prop("效果文字匹配是否含神杖/魔晶（默认不含）","boolean"),
                            "limit":LIMIT,
                            "offset":OFFSET,
                        }
                    ),
                    tool(
                        "query_dota_patch",
                        "查指定补丁官方公告。默认全局综述同时列通用公告及受影响英雄/物品；按 view/offset 翻页或指定实体。"
                        "from_patch 为精确补丁或 previous（官方目录核实的前一版）；需要两份完整快照，勿猜历史。",
                        {"patch":PATCH,"hero":HERO,"item":prop("物品名/别名",maxLength=100),"from_patch":PATCH,
                         "view":prop("overview 综述（默认）、general 通用、heroes 英雄、items 物品、all 全部",enum=["overview","general","heroes","items","all"]),
                         "offset":OFFSET,"limit":LIMIT},
                    ),
                    tool(
                        "query_dota_pro_matches",
                        "查询 OpenDota 职业比赛、阵容与BP；指定战队优先战队比赛接口。可按队名/已核实team_id、联赛、英雄、最近天数过滤或查比赛ID。include_draft 最多查最新三份明细，补丁按实际明细核实。",
                        {"hero": HERO, "team": prop("公开战队完整名称", maxLength=100),
                         "team_id":prop("已核实的公开战队 ID","integer",minimum=1,maximum=10**10),
                         "league": prop("公开联赛名称", maxLength=100),
                         "days": prop("最近天数", "integer", minimum=1, maximum=90),
                         "patch": PATCH, "match_id": prop("OpenDota 比赛 ID", "integer", minimum=1, maximum=10**15),
                         "include_draft": prop("查阵容和 BP 样本", "boolean"),
                         "limit": prop("返回记录数", "integer", minimum=1, maximum=10)},
                    ),
                    tool(
                        "query_dota_item_builds",
                        "查询指定英雄的 OpenDota 聚合购买次数；默认一次all返回前中后期各5件代表装备。非购买率或完整路线。明确出门装用start；比赛ID查实际事件。位置、段位、补丁、日期交叉分层不可用。",
                        {"hero": HERO, "phase": prop("all=前中后期，start=出门装", enum=["all","start","early","mid","late"]),
                         "raw":prop("明确要求原始完整购买频次时保留全部物品","boolean"),
                         "match_id": prop("指定比赛 ID，只查这一场", "integer", minimum=1, maximum=10**15),
                         "position": prop("如被要求核对的数据维度", "integer", minimum=1, maximum=5),
                         "bracket": prop("如被要求核对的数据维度", "integer", minimum=1, maximum=8),
                         "patch": PATCH, "days": prop("如被要求核对的数据维度", "integer", minimum=1, maximum=90),
                         "limit": LIMIT, "offset": OFFSET},
                        ("hero",),
                    ),
                    tool(
                        "get_hero_stats",
                        "查英雄自身胜率。未指定范围时用 OpenDota 公开比赛总体样本（未指定历史日期时前台在线刷新，失败用快照）；指定段位用 bracket，明确 Valve 原始周分组才用 rank_chunk。切勿用对抗统计替代。",
                        {"hero": HERO, **RATE_SCOPE, "observed_date": DATE},
                        ("hero",),
                    ),
                    tool(
                        "rank_hero_stats",
                        "对全部已校验英雄筛选、排序并返回Top N。默认按胜率；也可按选取次数/获胜次数/选取占比（OpenDota，前台默认在线刷新），或登场及禁用率（Valve周数据）。不混用来源。",
                        {
                            **RATE_SCOPE,
                            "limit": LIMIT,
                            "order": ORDER,
                            "sort_by": prop("排序列；win_rate 胜率，picks/wins/pick_share 公开样本，pick_rate/ban_rate Valve周统计",enum=list(RANK_METRICS)),
                            **STAT_FILTERS,
                            "observed_date": DATE,
                        },
                    ),
                    tool(
                        "compare_hero_stats",
                        "比较两个英雄同口径的自身胜率。默认 OpenDota 公开总体样本。明确需要对阵/配合时可 include_matchup；对抗结果来源和分组单列，不能与自身胜率混同。",
                        {
                            "hero": HERO,
                            "other": HERO,
                            **RATE_SCOPE,
                            "include_matchup": prop("是否额外返回对阵、同队胜率（独立 Valve 数据）", "boolean"),
                            "matchup_rank": RANK,
                            "observed_date": DATE,
                        },
                        ("hero", "other"),
                    ),
                    tool(
                        "get_dota_matchups",
                        "独立 Valve 对抗工具。查克制/被克制/配合：counters=该英雄对阵最低，favored=最高，allies=同队最高；other 指定某个对手/队友。不是自身胜率，不自动映射段位。",
                        {
                            "hero": HERO,
                            "other": prop("可选第二英雄，指定时查询具体对阵和同队胜率", maxLength=80, minLength=1),
                            "mode": prop(
                                "关系排序方式", enum=["counters", "favored", "allies"]
                            ),
                            "rank": RANK,
                            "limit": LIMIT,
                            "observed_date": DATE,
                        },
                        ("hero",),
                    ),
                    tool(
                        "get_dota_trends",
                        "统计全部或指定英雄的涨跌，精确排序；版本影响优先使用本工具。order=both 一次返回上涨及下跌Top N。"
                        "OpenDota比较同口径两份日快照，days 或 previous_date；Valve用 rank_chunk/week/previous_week。滚动快照差不等于严格补丁因果。",
                        {
                            "hero": prop("可选英雄；空表示所有英雄", maxLength=80),
                            "days": prop("仅 OpenDota 日快照：回看天数（默认7）", "integer", minimum=1, maximum=180),
                            **RATE_SCOPE,
                            "previous_week": prop("仅 Valve：对比周索引1..8，默认 week+1", "integer", minimum=1, maximum=8),
                            "previous_date": prop("仅 OpenDota 指定旧快照日期；与 days 二选一",maxLength=10),
                            "limit": LIMIT,
                            "order": prop("desc 最大上涨；asc 最大下跌；both 各列Top N（有方向字段）",enum=["desc","asc","both"]),
                            "sort_by": prop("变化列；win_rate_change 胜率涨跌；abs_win_rate_change 绝对变化；其余依数据源",enum=list(TREND_METRICS)),
                            "min_abs_change": prop("指定字段最小绝对变化；百分比以百分点计","number",minimum=0,maximum=10**12),
                            **STAT_FILTERS,
                            "observed_date": DATE,
                        },
                    ),
                ]
            )
        if cfg["tools"]["web_enabled"] and self.web:
            specs.append(
                tool(
                    "search_web",
                    "按需搜索公开网页或近期信息。由已配置的供应商有界降级。优先使用足够的摘要；需要全文才读网页。禁止提交聊天隐私、用户ID、密钥、非公开业务信息。",
                    {"query": QUERY, "site": prop("auto=自动，reddit=仅 Reddit，general=通用", enum=["auto","reddit","general"])},
                    ("query",),
                )
            )
            specs.append(tool("read_web",
                "读取当前会话实际分享或本轮 search_web 返回的公开 URL/BV。B站视频默认基础信息；确需置顶评论、普通评论用 comments/full，图文用 full/images。未获取的视频、字幕和评论不得猜测。禁止登录、内网、带凭据的链接。",
                {"url":prop("已分享/搜索结果的 URL 或已分享的 BV 号",maxLength=2048,minLength=1),
                 "mode":prop("auto=自动；basic=基础；body=正文；comments=评论；images=正文图片列表；full=尽可能完整",
                     enum=["auto","basic","body","comments","images","full"])},("url",)))
            if cfg["web"]["bili_images_enabled"] and cfg["reply"]["image_enabled"] and cfg["models"]["vision_provider"]:
                specs.append(tool("inspect_web_images",
                    "仅在确需看 B 站图文画面时观察 read_web 实际取得的正文图片编号。不能传 URL、头像、推荐或任意文件；视觉模型按真实读取的图片描述。",
                    {"image_ids":{"type":"array","items":{"type":"string","pattern":"^webimg-[a-f0-9]{16}$"},
                        "minItems":1,"maxItems":cfg["web"]["bili_max_images"],"uniqueItems":True}},("image_ids",)))
        available_images = meta.get("available_image_assets") or ()
        if (self.image_inspector and (available_images or cfg["persona"]["history_enabled"]) and cfg["reply"]["image_enabled"]
                and cfg["models"]["vision_provider"] and not image_irrelevant(meta.get("media_user_text", ""))):
            specs.append(
                tool(
                    "inspect_image",
                    "按 recent_assets 或 search_chat_history 返回的真实图片编号回看当前会话图片。历史图片受保留时间、容量和权限限制，缺失不得猜测；仅在当前问题需要图片时调用。禁止传入 URL 或文件路径。",
                    {
                        "asset_ids": {
                            "type": "array",
                            "items": {"type": "string", "pattern": "^img-[1-9][0-9]*-[1-9][0-9]*$", "maxLength":48},
                            "minItems": 1,
                            "maxItems": min(4, max(1, cfg["reply"]["images_per_reply"])),
                            "uniqueItems": True,
                            "description": "要查看的本会话图片编号（来自 recent_assets）",
                        },
                        "mode": prop("normal=常规描述（优先复用缓存）；detail=针对细节追问；ocr=抄录图中文字",
                                     enum=["normal", "detail", "ocr"]),
                        "focus": prop("仅 mode=detail 时可填具体关注问题，如‘截图里的对话内容是什么’", maxLength=200),
                    },
                    ("asset_ids",),
                )
            )
        if self.actions:
            specs.extend(self.actions.specs(meta, cfg))
        return specs

    async def _call(self, name, args, meta, cfg, event, current, batch):
        if name == "query_dota_lane_sample":
            if args.get("items") and not args.get("hero"):
                return {"error":"查询装备关联胜率需要指定英雄"}
            return await self.dota.public_lane_stats(cfg["dota"], **args)
        if name == "search_chat_history":
            options = dict(args)
            if options.get("who") == "current":
                options["who"] = current
            return await asyncio.to_thread(self.history.search, meta["scope"], cfg, **options)
        if name=="recall_research" and self.research:
            return await self.research.recall(meta,cfg,args.get("query",""),args.get("recent",False),explicit=True)
        if name == "recall_memory":
            if not args.get("query") and not args.get("who"):
                return {"error": "请提供查询词或人物"}
            return await self.memory.recall(meta, cfg, current, **args)
        if name == "remember_memory":
            evidence = [
                r
                for r in batch
                if r["explicit"] and r["ref"] == current and not r["bot"]
            ]
            if (
                not evidence
                or not cfg["memory"]["explicit_immediate"]
                or not cfg["memory"]["enabled"]
                or (meta["kind"] == "private" and not cfg["memory"]["capture_private"])
            ):
                return {
                    "error": "本轮不允许保存持久记忆，或没有可验证的本人明确记住请求"
                }
            item = {
                **args,
                "subject": current,
                "importance": 85,
                "confidence": 0.96,
                "source_ids": [r["seq"] for r in evidence],
                "confirmed_update": True,
            }
            proposals, _ = normalize_proposals(
                {"memories": [item]}, meta["scope"], evidence, cfg["memory"]
            )
            if not proposals:
                return {"error": "记忆没有通过证据及隐私校验"}
            result = await self.store.call("remember_explicit", proposals[0])
            if not result["saved"]:
                return {
                    "saved": False,
                    "error": "未保存新事实：现有记忆受保护或已失效，请由管理员核对。",
                }
            return {
                "saved": True,
                "kind": args["kind"],
                "note": "该事实已进入本会话记忆。",
            }
        if name == "search_knowledge":
            b = self.bindings(meta, cfg).get(args["source"])
            if not b:
                return {"error": "当前会话不可访问这个知识库"}
            return await self.host.kb(
                b["name"], args["query"], cfg["tools"]["kb_top_k"]
            )
        if name == "query_dota_hero":
            options={k:v for k,v in args.items() if k in ("patch","section","view","offset","limit")}
            return await self.dota.hero(
                cfg["dota"], args["hero"], args.get("skill", ""), **options
            )
        if name == "query_dota_item":
            return await self.dota.item(cfg["dota"], args["item"], **{k:v for k,v in args.items() if k in ("patch","view")})
        if name == "search_dota_mechanics":
            return await self.dota.mechanics(cfg["dota"], **args)
        if name == "query_dota_patch":
            return await self.dota.patch_changes(cfg["dota"], **args)
        if name == "query_dota_pro_matches":
            return await self.dota.pro_matches(cfg["dota"], **args)
        if name == "query_dota_item_builds":
            return await self.dota.item_builds(cfg["dota"], **args)
        actions = {
            "get_hero_stats": "hero",
            "rank_hero_stats": "ranking",
            "compare_hero_stats": "compare",
            "get_dota_matchups": "matchups",
            "get_dota_trends": "trends",
        }
        if name in actions:
            return await self.dota.stats(cfg["dota"], actions[name], **args,
                foreground=True, turn_cache=meta.get("_public_stats_turn"))
        if name == "inspect_image" and self.image_inspector:
            return await self.image_inspector(
                meta, cfg, args["asset_ids"],
                mode=args.get("mode", "normal"),
                focus=args.get("focus", ""),
            )
        if name in ("search_web","read_web","inspect_web_images"):
            async with self.web.query(meta):
                if name == "search_web":
                    return await self.web.search(meta,cfg,event,args["query"],args.get("site","auto"))
                if name == "read_web":
                    return await self.web.read(meta,cfg,args["url"],args.get("mode","auto"))
                return await self.web.inspect_images(meta,cfg,args["image_ids"])
        return {"error": "该工具不可用"}

    @traced_call
    async def expand(self, plan, ready, args, meta, current, batch, *, is_open, used, rounds):
        spec = next((s for s in ready if s["name"] == "open_tools"), None)
        live = self.config.snapshot()
        from .access import allowed
        if not spec or live["access"]["mode"] != "active" or not allowed(meta, live):
            return dump({"error": "该工具未授权"})
        try:
            jsonschema.validate(args, spec["parameters"])
        except jsonschema.ValidationError:
            return dump({"error": "请选择本轮允许展开的类别"})
        person = await self.store.call("person", meta["scope"], meta["uid"])
        if person and person["blocked"]:
            return dump({"error": "该用户已被屏蔽"})
        # The person lookup yielded. Recheck access, capacity for a real call,
        # and bindings from the same snapshot before mutating the turn plan.
        from .access import private_whitelisted

        live = self.config.snapshot()
        if (not is_open() or live["access"]["mode"] != "active" or not allowed(meta, live)
                or meta.get("trusted_private") and not private_whitelisted(meta, live)):
            return dump({"error": "该工具未授权"})
        if (not live["tools"]["contextual_tools"] or used >= live["reply"]["max_tool_calls"]
                or rounds >= live["reply"]["max_tool_rounds"]):
            return dump({"error": "本轮无法继续展开工具"})
        explicit = any(r["explicit"] and r["ref"] == current for r in batch)
        latest = self.specs(meta, live, explicit)
        result = plan.expand(args["groups"], latest)
        if result["expanded"]:
            self.log.emit("TOOL", "expanded", scope=meta["scope"], groups=",".join(result["expanded"]))
        return dump(result)

    @traced_call
    async def execute(self, specs, name, args, meta, cfg, event, current, batch):
        spec = next((s for s in specs if s["name"] == name), None)
        # Re-check currently configured access before running any tool in a long conversation.
        live = self.config.snapshot()
        latest_specs = self.specs(
            meta, live, any(r["explicit"] and r["ref"] == current for r in batch)
        )
        latest = next((s for s in latest_specs if s["name"] == name), None)
        if not spec or not latest:
            self.log.emit("TOOL", "rejected", scope=meta["scope"], status="unauthorized")
            return dump({"error": "该工具未授权"})
        self.log.emit("TOOL", "invoked", "DEBUG", scope=meta["scope"], tool=spec["name"])
        if not isinstance(args, dict):
            return dump({"error": "参数必须为 JSON 对象"})
        try:
            jsonschema.validate(args, spec["parameters"])
            jsonschema.validate(args, latest["parameters"])
        except jsonschema.ValidationError:
            return dump({"error": "参数与工具定义不符，请检查工具字段与类型"})
        if live["access"]["mode"] != "active":
            return dump({"error": "插件非正式运行模式"})
        from .access import allowed

        if not allowed(meta, live):
            return dump({"error": "该会话已被停用"})
        person = await self.store.call("person", meta["scope"], meta["uid"])
        if person and person["blocked"]:
            return dump({"error": "该用户已被屏蔽"})
        if name == "search_web" and "_web_context" in meta:
            from .web_query import model_query_allowed

            if not model_query_allowed(args["query"], meta.pop("_web_context")):
                return dump({"error": "请只查询明确的公开对象，不要提交私人上下文"})
        if self.actions and self.actions.handles(name):
            outcome = self.actions.action(name, args, meta, live)
            self.log.emit("TOOL", "action_planned" if isinstance(outcome, DeferredAction) else "action_rejected",
                          scope=meta["scope"], tool=name)
            return outcome if isinstance(outcome, DeferredAction) else dump(outcome)
        try:
            # No arbitrary functions, filesystem paths or network endpoints are accepted from the model.
            async def invoke():
                # The person check and task scheduling both yield before dispatch.
                if name in GROUPS["web"] | GROUPS["dota_info"] | GROUPS["dota_stats"]:
                    current_cfg = self.config.snapshot()
                    active = meta.get("_web_live")
                    source = meta.get("_web_turn")
                    if (active and not active() or not allowed(meta, current_cfg)
                            or current_cfg["access"]["mode"] != "active"
                            or source and (source.offline or source.private_context)
                            and name != "query_dota_lane_sample"
                            or not any(s["name"] == name for s in self.specs(meta, current_cfg))):
                        return {"error": "本轮不允许该查询"}
                with request_scope(live["dota"]["query_request_limit"]):
                    return await self._call(name, args, meta, live, event, current, batch)
            data = await asyncio.wait_for(
                invoke(),
                timeout=live["web"]["total_timeout_seconds"]+5 + (
                    live["models"]["vision_timeout_seconds"] if name=="inspect_web_images" else 0)
                if name in ("search_web","read_web","inspect_web_images")
                else 6 * live["dota"]["network_timeout"] + 8
                if name in ("query_dota_patch", "query_dota_pro_matches", "query_dota_item_builds")
                else 2 * live["dota"]["network_timeout"] + 8
                if name in ("query_dota_hero", "query_dota_item", "search_dota_mechanics")
                else 32,
            )
            maximum = cfg["reply"]["tool_result_chars"]
            if name in ("search_web","read_web","inspect_web_images") and isinstance(data,dict):
                from .web_query import evidence
                tokens=self.web.turn(meta).limits.get("evidence_tokens")
                data=fit_web_payload(data,maximum)
                result=dump(evidence(data,tokens) if tokens else data)
            elif name == "search_chat_history" and isinstance(data, dict):
                # Keep complete JSON and the cursor for any rows omitted by the result budget.
                while len(dump(data)) > maximum and data.get("messages"):
                    removed = data["messages"].pop(0)
                    data["next_before"] = data["messages"][0]["message"] if data["messages"] else removed["message"]+1
                result = dump(data)
            elif name == "recall_memory" and isinstance(data, dict):
                # Identity refs have already been validated. A generic digit/redaction regex
                # must never mutate a short ref or cut through a participant's JSON object.
                result = dump(fit_recall_payload(data, maximum))
            elif name=="recall_research" and isinstance(data,dict):
                result=dump(data)
                if len(result)>maximum:
                    result=dump({"notes":[],"note":"见闻结果预算不足，请提高工具结果字符预算。"})
            elif name in ("get_hero_stats", "rank_hero_stats", "compare_hero_stats", "get_dota_matchups",
                          "get_dota_trends", "query_dota_pro_matches", "query_dota_item_builds", "query_dota_lane_sample") and isinstance(data, dict):
                result = dump(fit_stats_payload(data, maximum))
            elif name in ("query_dota_hero","query_dota_item","search_dota_mechanics","query_dota_patch") and isinstance(data,dict):
                # Scrub strings separately; preserve actual numeric objects and complete JSON.
                def scrub(value, field=""):
                    if isinstance(value,str):
                        if field == "behavior" and value.isascii() and value.isdecimal() and len(value)<=20:
                            return value
                        return clean(value, len(value), urls=True)
                    if isinstance(value,list):
                        return [scrub(v) for v in value]
                    if isinstance(value,dict):
                        return {k:scrub(v,k) for k,v in value.items()}
                    return value
                result = dump(fit_knowledge_payload(scrub(data),maximum))
            else:
                result = data if isinstance(data, str) else dump(data)
                # Redact sensitive values without stripping reference URLs; tool output remains untrusted data.
                result = clean(result, maximum + 1, urls=True)
                if len(result) > maximum:
                    result = result[:maximum] + "\n[工具结果已裁剪，可缩小查询范围重试]"
            self.log.emit(
                "TOOL",
                "completed",
                scope=meta["scope"],
                tool=name,
                status="error" if isinstance(data, dict) and data.get("error") else "ok",
                result_chars=len(result),
            )
            return result or "无结果"
        except Exception as e:
            self.log.emit(
                "TOOL",
                "failed",
                "WARNING",
                scope=meta["scope"],
                tool=name,
                exception=type(e).__name__,
            )
            return dump({"error": "工具暂时不可用，请勿假称查到数据。"})
