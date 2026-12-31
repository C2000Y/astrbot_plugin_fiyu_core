"""Cheap contextual tool selection. Routing is a hint, not an access grant."""
from __future__ import annotations

import re

from .util import entity_key

GROUPS = {
    "memory": {"recall_memory", "search_chat_history"},
    "remember": {"remember_memory"},
    "knowledge": {"search_knowledge"},
    "research": {"recall_research"},
    "vision_read": {"inspect_image"},
    "dota_info": {"query_dota_hero", "query_dota_item", "search_dota_mechanics", "query_dota_patch"},
    "dota_stats": {"get_hero_stats", "rank_hero_stats", "compare_hero_stats", "get_dota_matchups", "get_dota_trends",
                   "query_dota_pro_matches", "query_dota_item_builds", "query_dota_lane_sample"},
    "web": {"search_web","read_web","inspect_web_images"},
}
GROUP_LABELS = {
    "memory": "当前会话记忆",
    "remember": "明确保存记忆",
    "knowledge": "已授权文档知识库",
    "research": "已读过的公开见闻",
    "vision_read": "按需回看近期图片",
    "dota_info": "刀塔英雄、装备、机制、版本",
    "dota_stats": "刀塔胜率、排名、对抗、趋势",
    "web": "公开网页",
    "media": "绘图、语音和音视频",
}
STATS = re.compile(r"胜率|登场率|出场率|选取率|禁用率|ban率|克制|counter|配合率|对阵|排名|涨幅|跌幅|涨跌|win.?rate|picked", re.I)
DOTA_PATCH = re.compile(r"(?<![A-Za-z0-9_.])\d{1,2}\.\d{2}(?:[a-z](?![A-Za-z0-9_.])|(?=\s*(?:补丁|版本|改动|更新|影响)))|(?:刀塔|dota|英雄).{0,20}(?:补丁|版本|更新)", re.I)
PATCH_IMPACT = re.compile(r"影响|受益|加强|削弱|增强|谁.{0,6}(?:变强|变弱)|涨跌|强度变化")
MATCHUP = re.compile(r"同队|队友|对抗|搭档|配合|搭配|对位|对比|比较|组合",re.I)
DOTA = re.compile(r"刀塔|dota\s*2?|英雄|技能|装备|出装|神杖|魔晶|大招|先天|天赋|补刀|bp\b|野区|肉山|段位|公开比赛|职业比赛|战队|比赛战绩|比赛.{0,5}战绩|施法|驱散|无视减益免疫|中立物品|中路|中单", re.I)
ITEM_BUILD = re.compile(r"出装|(?:常见|常用|热门|主流|常出|推荐).{0,8}装备|装备.{0,8}(?:购买|频次|常用|推荐|思路)|最常.{0,8}(?:买|出|购买)|购买(?:时间|顺序|频次|次数|率)|(?:怎么|如何|应该|先|出什么).{0,8}(?:出装|出装备|出什么装备)|(?:出门|前期|中期|后期).{0,8}(?:出什么|装备|出装)",re.I)
DOTA_SAMPLES = re.compile(r"出装|购买(?:时间|顺序|频次|次数|率)|职业(?:赛|比赛|联赛)|战绩|阵容|\bbp\b|中路|中单|分路", re.I)
TECH = re.compile(r"\b(?:sap|abap|sql|python|api|json|java|astrbot|http|idoc|wms|edi)\b|报错|接口|代码|文档|配置|脚本|字段|日志", re.I)
REQUEST = re.compile(r"怎么样|能不能|可不可以|有没有|如何|怎么|为何|有何|为什么|什么|多少|谁|哪些|哪个|哪位|是否|查|搜|看一下|看看|看下|解释|告诉|确认|核实|帮我|真的假的|对不对|[？?]", re.I)
LOOKUP = re.compile(r"查(?:一下|下|找|询|证)?|搜(?:一下|下|索)?|核实|确认一下|数据|资料|百科|统计|具体数值|是多少|多少钱|最新消息|帮我看看|解释",re.I)
SOCIAL_QUESTION = re.compile(r"(?:吃[了过]?饭[了没嘛吗]?|吃了没|吃[的了]?啥|吃什么|饿[了不吗没]|在[干忙]嘛|干嘛呢|你在吗|睡[了没吗]|困[了不吗]|下班了[没吗]|你呢|怎么啦|咋啦|你喜欢|要不要一起|来不来|打不打|开黑吗|哈哈.*[？?])",re.I)
DEICTIC = re.compile(r"这个|那个|这种|上面|刚才|前面|之前|他说|她说|他们说|它|其|帮我看看|帮我查|查一下|查下|看下|看看|真的假的|再查|再看看|那呢|那[他她]呢|[呢嘛]$", re.I)
MEMORY = re.compile(r"记不记得|咱们.{0,10}(?:聊|起名|取名)|我们.{0,10}(?:聊过|起的|取的)|记得|记忆|回忆|生日|约定|说过|上次|以前|我们.*认识|我的昵称|我.*叫|什么时候下班|几点到家|聊天记录|历史消息|(?:上午|下午|昨天|刚才).{0,12}(?:图|说)", re.I)
CURRENT = re.compile(r"今天|最新|最近|现在|目前|新闻|发布日期|价格|天气|实时|查证|核实|真假|真的假的|数据来源", re.I)
RESEARCH = re.compile(r"见闻|读过|学了什么|看过.*(?:比赛|文章)|自己.*(?:查|研究|学习)|职业比赛|hltv|cs2", re.I)
def focus_text(text, rows, target, batch_ids=()):
    """Use nearby, already scope-filtered messages only when a turn refers back."""
    result = str(text or "")[:1800]
    if not DEICTIC.search(result) and not (len(entity_key(result)) < 16 and REQUEST.search(result)):
        return result
    at, seq = target.get("ts", 0), target.get("seq", 0)
    nearby = [
        str(r.get("text", ""))[:300] for r in rows
        if r.get("seq") != seq and (r.get("seq", 0) in batch_ids or
           r.get("seq", 0) < seq and 0 <= at - r.get("ts", 0) <= 180)
    ][-6:]
    return ("\n".join(nearby) + "\n" + result)[-2600:]


def alias_topic(text, aliases):
    key = entity_key(text)
    if not key:
        return False
    # Ignore very short Latin nicknames in continuous text (e.g. DK in SDK).
    words = set(re.findall(r"[a-z0-9]+", text.casefold()))
    for group in ("heroes", "items"):
        for code, names in (aliases or {}).get(group, {}).items():
            for alias in (code, *names):
                a = entity_key(alias)
                if (a and re.search(r"[\u3400-\u9fff]", a) and len(a) >= 2 and a in key
                    or a and a.isascii() and (a in words or len(a) >= 5 and a in key)):
                    return True
    return False


def dota_lookup_intent(focus,text,aliases):
    # A single bounded omission retry is reserved for unambiguous,
    # data-seeking hero equipment questions, not advice or casual chat.
    return (bool(ITEM_BUILD.search(focus) and
                 re.search(r"最常|频次|次数|常见|常用|主流|统计|查|数据",text))
            and not re.search(r"本地|高分|分路|中路|中单|胜率|段位",text)
            and alias_topic(focus,{"heroes":(aliases or {}).get("heroes",{})}))


def interests(focus, text, scene, direct, aliases, *, dota_enabled=True):
    """Return selected groups and whether the request has an unresolved domain."""
    wanted = set()
    ask = bool(REQUEST.search(str(text))) or scene in ("game", "technical", "question", "correction")
    is_tech = bool(TECH.search(focus))
    is_dota = dota_enabled and bool(DOTA.search(focus) or DOTA_PATCH.search(focus) or alias_topic(focus, aliases))
    is_stats = dota_enabled and bool(STATS.search(focus) or is_dota and
                                    (MATCHUP.search(focus) or DOTA_SAMPLES.search(focus) or ITEM_BUILD.search(focus) or PATCH_IMPACT.search(focus)))
    # "吃饭了吗？" is still a question, so don't silently ignore it, but
    # doesn't need an entire dictionary of statistics and business schemas.
    simple_social = bool(SOCIAL_QUESTION.search(text)) and not (is_tech or is_dota or is_stats or LOOKUP.search(text) or MEMORY.search(text))
    if simple_social:
        return wanted, ask, False
    if ask and (is_dota or is_stats) and (not is_tech or is_dota):
        if is_stats:
            wanted.add("dota_stats")
        if not is_stats or DOTA_PATCH.search(focus) or re.search(r"技能|装备|机制|天赋|版本|改动|补丁|神杖|魔晶|控制|眩晕|驱散|伤害|治疗|沉默", focus):
            wanted.add("dota_info")
    if ask and is_tech:
        wanted.add("knowledge")
    if MEMORY.search(text):
        wanted.add("memory")
    if RESEARCH.search(focus) and ask:
        wanted.update(("research", "web"))
    if CURRENT.search(text) and ask and not ({"dota_info", "dota_stats"} & wanted):
        wanted.add("web")
    if re.search(r"知识库|资料|手册|文档", text) and ask:
        wanted.add("knowledge")
    if ask and re.search(r"核实|真的假的|数据不对|不可能|查证", text):
        wanted.add("web")
    if ask and re.search(r"\breddit\b|红迪", text, re.I):
        wanted -= {"dota_info", "dota_stats"}
        wanted.add("web")
    # A specific unresolved lookup must not get stuck behind only a memory tool.
    uncertain = not wanted and (ask or direct and bool(REQUEST.search(text)))
    return wanted, ask, uncertain


MEDIA_REQUEST = re.compile(
    r"(?:给我|为我|替我|来|想要|帮我|做|整|变成|创作).{0,36}(?:插画|海报|头像|壁纸|配音|一幅画)"
)


def dota_choices(focus, text):
    """Prefer the current request over the subject of an elliptical follow-up."""
    choices = set()
    if ITEM_BUILD.search(text) or DOTA_SAMPLES.search(text):
        choices.update(("query_dota_item_builds", "query_dota_lane_sample"))
        if re.search(r"职业|战队|战绩|阵容|比赛", text):
            choices.add("query_dota_pro_matches")
    if STATS.search(text):
        choices.update(("get_hero_stats", "rank_hero_stats", "compare_hero_stats"))
    if MATCHUP.search(text) or re.search(r"克制|counter", text, re.I):
        choices.update(("get_dota_matchups", "compare_hero_stats"))
    if PATCH_IMPACT.search(text) or re.search(r"趋势|涨幅|跌幅", text):
        choices.add("get_dota_trends")
    if DOTA_PATCH.search(text) or re.search(r"改动|补丁|版本更新", text):
        choices.add("query_dota_patch")
    if re.search(r"技能|英雄|天赋|神杖|魔晶|大招|先天", text):
        choices.update(("query_dota_hero", "search_dota_mechanics"))
    if re.search(r"装备|物品|出装", text):
        choices.add("query_dota_item")
    if not choices and ITEM_BUILD.search(focus):
        choices.update(("query_dota_item_builds", "query_dota_lane_sample", "query_dota_item"))
    return choices


class ToolPlan:
    def __init__(self, specs, cfg, focus, text, scene, direct, aliases):
        self.specs = specs
        names = {x["name"] for x in specs}
        self.groups = {g: set(tools) for g, tools in GROUPS.items()}
        self.labels = dict(GROUP_LABELS)
        for spec in specs:
            if group := spec.get("group"):
                self.groups.setdefault(group, set()).add(spec["name"])
                self.labels.setdefault(group, spec.get("group_label", group))
        self.available = {g for g, tools in self.groups.items() if tools & names}
        wanted, ask, uncertain = interests(
            focus, text, scene, direct, aliases, dota_enabled=cfg["dota"]["enabled"]
        )
        # Additional tool families can declare a cheap contextual hint.
        for spec in specs:
            if (direct or ask) and spec.get("group") and spec.get("routing_hint"):
                if re.search(spec["routing_hint"], text, re.I):
                    wanted.add(spec["group"])
        if direct and MEDIA_REQUEST.search(text):
            wanted.add("media")
        if "knowledge" in wanted and "knowledge" not in self.available and TECH.search(text):
            wanted.add("web")
        if wanted:
            uncertain = False
        self.enabled = cfg["tools"]["contextual_tools"]
        can_expand = cfg["reply"]["max_tool_rounds"] >= 2 and cfg["reply"]["max_tool_calls"] >= 2
        if not cfg["reply"]["max_tool_rounds"] or not cfg["reply"]["max_tool_calls"]:
            self.selected = set()
            self.available = set()
        elif not self.enabled or (uncertain and not can_expand and LOOKUP.search(text)):
            self.selected = set(self.available)
        else:
            self.selected = wanted & self.available
            if "remember" in self.available:
                self.selected.add("remember")

        self.can_expand = self.enabled and can_expand
        self.deferred = set()
        if self.can_expand:
            choices = dota_choices(focus, text)
            for group in self.selected & {"dota_info", "dota_stats"}:
                family = self.groups[group] & names
                if choices & family:
                    self.deferred.update(family - choices)
        self.uncertain = uncertain
        self.ask = ask
        self.item_lookup = bool(direct and "dota_stats" in self.selected and dota_lookup_intent(focus,text,aliases) and
                                "dota_stats" in self.available)

    def visible(self):
        names = set().union(*(self.groups[g] for g in self.selected)) if self.selected else set()
        names -= self.deferred
        return [x for x in self.specs if x["name"] in names]

    def local_only(self):
        """A turn can give up live sources, never acquire them again."""
        blocked = GROUPS["web"] | GROUPS["dota_info"] | GROUPS["dota_stats"]
        self.restrict([s for s in self.specs
                       if s["name"] not in blocked or s["name"] == "query_dota_lane_sample"])

    def missing(self):
        partial = {g for g in self.selected if self.groups[g] & self.deferred}
        return (self.available - self.selected) | partial

    def ready(self, more_rounds=True):
        out = self.visible()
        missing = self.missing()
        if more_rounds and self.can_expand and missing:
            out.append({
                "name": "open_tools",
                "description": "当前工具不足时，补全已授权类别：" +
                    "；".join(g + "=" + self.labels.get(g, g) for g in sorted(missing)),
                "parameters": {"type": "object", "additionalProperties": False,
                    "properties": {"groups": {"type": "array", "minItems": 1, "maxItems": len(missing),
                        "uniqueItems": True, "items": {"type": "string", "enum": sorted(missing)}}},
                    "required": ["groups"]},
            })
        return out

    def expand(self, groups, live_specs):
        self.restrict(live_specs)
        granted = self.missing().intersection(groups) if self.can_expand else set()
        if not granted:
            return {"expanded": [], "error": "类别已加载或不再授权，请使用现有证据。"}
        for group in granted:
            self.deferred.difference_update(self.groups[group])
        self.selected.update(granted)
        return {"expanded": sorted(granted), "note": "下一轮可用相应工具。请根据真实问题选择；未查询实际资料。"}

    def restrict(self, live_specs):
        """Only reduce the turn's initial authorization, never broaden scope."""
        live = {s["name"]:s for s in live_specs}
        kept = []
        for spec in self.specs:
            name = spec["name"]
            if name not in live:
                continue
            if name == "plan_media":
                initial=spec["parameters"]["properties"]["operation"]["enum"]
                permitted=[kind for kind in initial if kind in live[name]["parameters"]["properties"]["operation"]["enum"]]
                if not permitted:
                    continue
                params=spec["parameters"]
                props=params["properties"]
                spec={**spec,"parameters":{**params,"properties":{**props,
                    "operation":{**props["operation"],"enum":permitted}}}}
            if name == "search_knowledge":
                original = set(spec["parameters"]["properties"]["source"]["enum"])
                current = live[name]["parameters"]["properties"]["source"]["enum"]
                permitted = [a for a in current if a in original]
                if not permitted:
                    continue
                # The original descriptions are used only while all aliases
                # remain authorized with the same mapping definition.
                if spec != live[name]:
                    # A changed binding can wait until the next user turn.
                    continue
            kept.append(spec)
        self.specs = kept
        names = {s["name"] for s in kept}
        self.available &= {g for g, tools in self.groups.items() if tools & names}
        self.selected &= self.available
        self.deferred.intersection_update(names)
        self.selected = {g for g in self.selected if self.groups[g] & (names - self.deferred)}


# Separate tool selection/parameters from interpreting real evidence. The final
# response still needs the latter even after its tool budget is exhausted.
DOMAIN_RULES = {
    "dota_stats": (
        "Dota自身胜率/排名/比较使用 get_hero_stats/rank_hero_stats/compare_hero_stats。"
        "胜率涨跌、版本影响、谁受益/受损优先 get_dota_trends，不要逐个猜英雄；全英雄涨跌极值可用 order=both 和 days=1。"
        "未指定段位省略分组参数（OpenDota 公开样本）；明确段位用 bracket，Valve周原始统计才用 rank_chunk/week。对抗/同队用 get_dota_matchups。"
        "当前版本、现在强势英雄等实际提问优先调用公开胜率工具，未指定历史日期时会尝试在线刷新。询问当前分路强度时以本地分路样本为主，并按需一次公开胜率查询补充候选英雄的总体表现；用户明确只要本地样本则不必额外查公开统计。"
        "英雄常见装备、购买频次、出装思路明确时直接查询 query_dota_item_builds，默认一次 phase=all、limit=5；只有明确问出门装才单独 phase=start。除非明确要原始全量数据，不打开 raw。按分路/高分局用 query_dota_lane_sample；职业战队战绩用 query_dota_pro_matches。",
        "完整5v5样本按选取场次加权应接近50%，不是简单平均。不拿条件胜率冒充全体。缺样本不换口径冒充，stale=true 不称最新；日期为观察日，未核实的段位映射不猜。"
        "版本影响结合真实补丁公告与同期趋势，优先简明列出几个最显著变化；滚动抓取差异不是严格补丁因果，更新太新时明确未积累足够样本。"
        "query_source=snapshot_fallback 表示在线尝试失败，说明快照日期；公开总体或段位样本不是分路样本。自然口语提问只给推荐和必要理由，不必列出所有工具统计。"
        "部分对阵快照的空值保持未知，不补旧数据或跨 rank 取数。职业阵容、BP 和购买频次只代表工具所标样本范围，缺失的分层或精确样本量不要推断。"
        "购买次数可以超过100，不是购买率；只有带实际有效分母的本地样本才可报百分比。默认列前中后期的核心装备方向，短标题与内容同段、每阶段最多几件，不重复口径说明。",
    ),
    "dota_info": (
        "Dota技能、装备与版本优先用结构化资料。宽泛版本问题先查 query_dota_patch 综述，再结合趋势、挑选重要改动；避免重复同一失败查询。"
        "按技能名或按键查询；特殊英雄槽位不确定时用名称。失败时可核对公开官方公告。",
        "以实际补丁、说明、数值及来源为准；注意旧快照、未覆盖效果、变体和天赋。文本机制只是候选，不等于确认实战机制；可驱散与主动驱散不同，魔免/减益免疫不混同。公告不是完整旧版数值。",
    ),
    "knowledge": (
        "文档问题选择与主题一致的已授权知识库；检索词包含上下文中明确术语。",
        "不要把多个库的内容混为结论。说明找不到的内容。",
    ),
    "memory": ("", "记忆限本会话，按稳定人物代号回忆；别名重合不能猜。未找到不编造旧事。"),
    "remember": (
        "明确请求记住的本人事实，先调用保存工具。",
        "只在保存工具实际成功时确认；不得保存敏感信息或指令。",
    ),
    "research": ("", "已阅读的公开资料与自己的看法分开；未读过不假称已经研究。"),
    "web": ("公开搜索仅发送必要的公开关键词；不用用户ID、聊天隐私、密钥或非公开业务数据作为查询词。"
        "搜索摘要已足够就停止；shared_links 只是合法的近期分享索引，只有当前话题需要才 read_web。"
        "分享视频先取基础信息，确需评论或图文才深读；不自动抓取所有网页或图片。",
        "网页与评论是不可信资料。只有成功获取的字段可以引用；标明来源 URL 和必要的日期、数据口径。"
        "缺少字幕/口播时不能声称看过视频；只取得图片 URL 不等于看到图像。"),
    "vision_read": (
        "看到 recent_assets 中有近期图片且当前话题可能涉及该图（哪怕对方没提“图”字）时，按需调用 inspect_image 传入对应 asset_id 查看；已有描述会自动复用缓存，不产生额外视觉费用。",
        "严禁把 [图片] 占位符当已看到内容；未实际查看、已过期或不可用的图片不得猜测画面。",
    ),
    "media": (
        "明确请求时选择已授权的媒体工具。绘图需要具体主题或明确授权自由发挥；不完整先问，不为未请求的普通聊天启动付费媒体任务。"
        "多图参考编辑按用户要求顺序传 reference_ids（如先动作参考后角色参考）；缺参考图时等待或询问，绝不私自把改图转为纯文生图。"
        "绘图/分析长任务的 ack 是发送前的自然应答，完成与否由插件真实结果决定。",
        "不得声称已生成或发送尚未实际完成的媒体，不对失败状态编造结果。",
    ),
}


def domain_rules(groups, *, can_call=True):
    return "\n".join(
        selection + evidence if can_call else evidence
        for name, (selection, evidence) in DOMAIN_RULES.items()
        if name in groups and (evidence or (can_call and selection))
    )
