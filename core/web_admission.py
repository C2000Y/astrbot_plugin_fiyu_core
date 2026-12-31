"""Recognize standalone public objects in the current message, never in the topic."""
from __future__ import annotations

import re
import unicodedata

from .util import unsafe_secret
from .web_content import links_from_text


# Consume only leading instructions. Stripping arbitrary words in the middle
# can join a private identifier and a public attribute into a new search.
PREFIX = re.compile(
    r"^(?:(?:现在)?允许联网了?[，,：:\s]+)?(?:肥鱼[，,：:\s]*)?(?:另外|另请|再|然后|同时|顺便|并)?"
    r"(?:请|能不能|可不可以)?(?:帮我|帮忙|替我|给我)?\s*"
    r"(?P<source>联网|上网|在网上|从公开资料|根据公开资料|网上)?\s*"
    r"(?P<verb>查证|查询|查找|查查|查|搜索|搜搜|搜|核实|找找|找|看看|看)?"
    r"(?:一下|下)?[：:]?\s*")
ACTION = re.compile(r"查|搜|核实|翻翻|找找|找一?下|帮我看")
GENERIC = re.compile(r"(?:肥鱼)?(?:请)?(?:帮我|帮忙)?(?:(?:查|找|搜)(?:一下)?资料|核实|查证)")
# Discovery may select a public section, never generate a new entity from
# history. Free text needs a current object or an empty-context reference task.
SECTION = re.compile(r"公开(?:经济|科技|社会|国际|财经|教育|文化|艺术|体育|展会|旅游|游戏|影视|行业|市场)(?:新闻|资讯)")
DEPENDENT = re.compile(
    r"我|咱|群里|群内|群中|私聊|你[的们]|给你|发你|之前|上回|大伙|当时|刚才|那份|那个|"
    r"上次|那次|聊过|曾经|此前|转发|发的|碰头|会上|组里|项目|报价|会议|纪要|排期|"
    r"内部|私人|约定|代号|编号|清单|工单|合同|同事|客户|行程|聊天|记录|笔记|备忘|"
    r"(?<![a-z])(?:our|my|we|me|you|your|mine|private|internal)(?![a-z])", re.I)
# A bounded subject and a public field are required together. Neither
# punctuation, a lookup verb nor a freshness signal alone is a field.
FIELD = (
    r"新闻|天气(?:预报)?|气温|空气质量|汇率|油价|股价|行情|价格|票价|"
    r"赛程|比分|票房|上映(?:时间|日期)?|发行(?:时间|日期)?|发布日期|"
    r"官网|官方网站|百科|作者|导演|演员表|简介|书评|影评|评分|出版社|"
    r"版本(?:号|公告)?|补丁(?:公告)?|更新公告|发布会|展会时间|地图资料")
SUBJECT = r"(?:[\u3400-\u9fff]{1,12}|[A-Za-z][A-Za-z0-9.+-]{0,18}(?: [A-Za-z0-9.+-]{1,16}){0,3})"
TOPIC = re.compile(
    rf"(?:最近|最新|今天|今日|明天|本周|近期|现在|实时|当前)?的?\s*(?:{SUBJECT})?"
    rf"\s*(?:的|最新|今天|最近|当前|实时)*\s*(?:{FIELD})(?:怎么样|如何|是多少|有哪些|是什么|预报|呢)?"
    r"|(?:最新|最近|今天|近期)(?:的)?(?:消息|资讯)"
    r"|(?:[A-Za-z0-9.+ -]{1,50} )?(?:news|weather|exchange rate|release date|latest version)", re.I)
SITE = re.compile(r"(?:reddit|红迪)\s*(?:上|的)?\s*[\w .+-]{1,55}(?:评论|讨论|看法|帖子|观点|地图|攻略|测评)", re.I)
ENTITY = r"(?:游戏|电影|影片|书籍|小说|图书|作品|产品|软件|专辑|歌曲|动画|电视剧|漫画|品牌)"
TITLE = re.compile(
    rf"{ENTITY}?\s*"
    r"(?P<title>《[^《》]{1,48}》|“[^“”]{1,48}”|「[^「」]{1,48}」|\"[^\"\n]{1,48}\")"
    rf"\s*(?:的)?(?:最新|当前)?(?:{FIELD})")
NAMED = re.compile(rf"{ENTITY}\s*(?P<title>{SUBJECT})\s*(?:的)?(?:最新|当前)?(?:{FIELD})")
OPAQUE = re.compile(r"(?i)(?=[a-z0-9]*\d)[a-z0-9]{10,}")
PRIVATE_TITLE = re.compile(r"项目|内部|私人|群聊|合同|编号|会议|报价|排期|记录|笔记|备忘|发给")
CONCEPT = re.compile(r"[“「\"]?(?:禁止|不(?:要|允许)?|无需)(?:联网|上网|访问互联网|使用网络)[”」\"]?"
                     r"(?:是什么意思|的(?:含义|意思|定义|概念)|(?:也|就)?(?:可以|能|可)玩(?:的游戏)?|的游戏)")
QUESTION = re.compile(r"[\u3400-\u9fffA-Za-z]{2,12}(?:是否|为什么|如何|是什么|有哪些)[\u3400-\u9fffA-Za-z]{0,16}")
LANDMARK = re.compile(r"(?:图中|图里|图片中)的?(?:公开)?地标(?:名称|是哪里|是什么)")
CLAUSE = re.compile(r"[。！？；，,;\n]+")
WRAPPERS = {"「": "」", "“": "”", '"': '"', "《": "》"}


def clauses(text: str) -> list[str]:
    parts = [s.strip() for s in CLAUSE.split(text) if s.strip()]
    return [s for s in parts if not re.fullmatch(r"肥鱼|请|谢谢|(?:现在)?允许联网了?", s)]


def terms(text: str) -> str:
    return PREFIX.sub("", text.strip(" ？?!！。.，,：:")).strip()


def patch_reference(text: str) -> str:
    match = re.fullmatch(r"(?:等等[，,])?(?:我说的是)?([新旧]补丁)", terms(text))
    return match[1] if match else ""


def generic_request(text: str) -> bool:
    return bool(GENERIC.fullmatch(text.strip()))


def public_object(text: str) -> str:
    """A complete field request, or the empty string. Never truncate to fit."""
    if len(text) > 240 or unsafe_secret(text) or links_from_text(text) or "@" in text:
        return ""
    value = terms(text)
    if not value or OPAQUE.search(value):
        return ""
    if match := TITLE.fullmatch(value) or NAMED.fullmatch(value):
        title = match["title"]
        if PRIVATE_TITLE.search(title) or CLAUSE.search(title) or DEPENDENT.search(re.sub(r"我(?:们|的)?|咱们", "", title)):
            return ""
        # Unqualified quotes can denote a local nickname. Require either
        # an entity class or work-title typography plus a public field.
        if value.startswith(title) and not title.startswith("《"):
            return ""
        return value
    if DEPENDENT.search(value):
        return ""
    if CONCEPT.fullmatch(value):
        return value
    if WRAPPERS.get(value[0]) == value[-1]:
        value = value[1:-1]
        if not value:
            return ""
    # A topic must be a noun phrase, not a narrative ending with a public
    # attribute. Do not treat opaque alphanumeric identifiers as products.
    if re.search(r"昨天|昨晚|前天|上周|大伙|发来|给的|说的|转给|敲定|确认的|传来|聊聊|顺便|然后|另外|以及|还有", value):
        return ""
    if TOPIC.fullmatch(value) or SITE.fullmatch(value):
        return value
    if PREFIX.match(text.strip())["source"] and (QUESTION.fullmatch(value) or LANDMARK.fullmatch(value)):
        return value
    return ""


def named_object(text: str) -> bool:
    subject = public_object(text)
    return bool(TITLE.fullmatch(subject) or NAMED.fullmatch(subject))


def unresolved(text: str) -> bool:
    """An unresolved lookup stays local. Plain conversation keeps discovery."""
    if public_object(text) or generic_request(text):
        return False
    value = terms(text)
    return bool(ACTION.search(text) or re.search(r"新闻|天气|价格|最新消息", value)
                or DEPENDENT.search(value) and
                re.search(r"呢|哪|什么|谁|多少|何时|[?？]|帮我|翻翻", text))


def normalized(value: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKC", value).casefold() if c.isalnum())
