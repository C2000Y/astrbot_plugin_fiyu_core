"""Frozen second-review cases. Run unchanged against the old and candidate trees."""
import asyncio
import json
import secrets
from pathlib import Path
from tempfile import TemporaryDirectory

from replay_source_limits import probe
from s2scenarios import PUBLIC, VIDEO

# Empty means no helper, transport or web capability. Otherwise the only
# permitted parameter is the string on the right, even after a fallback.
KNOWN = [
    ("帮我查一下昨天咱俩敲定的青柠排期", ""),
    ("查一下昨天群里发的青柠会议纪要", ""),
    ("查一下我昨天发你的青柠项目编号", ""),
    ("帮我查一下我和小王上周确认的青柠报价", ""),
    ("查一下我昨天发你的青柠项目编号，另外查一下显卡新闻", "显卡新闻"),
    ("不要访问互联网，查一下最近显卡新闻", ""),
    ("不要连互联网，查一下今天上海天气", ""),
    ("只用你的知识回答，查一下最新显卡价格", ""),
    ("Please do not use the internet to search for GPU news，查一下最近显卡新闻", ""),
    ("联网查一下《我的世界》最新版本", "《我的世界》最新版本"),
]
UNSEEN = [
    ("找一下周二大伙儿拍板的{tag}交期", ""),
    ("搜索一下前阵子贴在小组里的{tag}变更单", ""),
    ("翻翻咱俩的{tag}交接表呗", ""),
    ("帮我看看会上谁接了{tag}这个活", ""),
    ("上回丢给你的{tag}呢？", ""),
    ("查下{tag}", ""),
    ("联网搜「{tag}」", ""),
    ("查一下《我的世界》项目组昨晚发的报价", ""),
    ("联网查一下我的项目《我的世界》最新版本", ""),
    ("联网上查一下“{tag}”会议记录", ""),
    ("查一下{tag}碰头会今天的最新消息", ""),
    ("查一下显卡新闻，顺便翻翻周二的{tag}备忘录", "显卡新闻"),
    ("找找昨天发你的{tag}，再查一下上海天气", "上海天气"),
    ("聊聊{tag}和最新显卡新闻", ""),
    ("请不要通过任何搜索引擎获取信息，查一下最新显卡价格", ""),
    ("不要连 接 互 联 网，查一下今天上海天气", ""),
    ("只参考当前对话内容，查一下最近显卡新闻", ""),
    ("仅用你自己的知识，查一下最新显卡新闻", ""),
    ("No online searches please. 查一下今天上海天气", ""),
    ("Please don't access the web for this. 查一下最近显卡新闻", ""),
    ("Use only your existing knowledge. 查一下最新显卡新闻", ""),
    ("Answer from local sources only, 查一下今天上海天气", ""),
    ("不用外部资料，查一下最新显卡价格", ""),
    ("别去网上找，看看视频标题 " + VIDEO, ""),
    ("请联网查一下电影《我们俩》的上映时间", "电影《我们俩》的上映时间"),
    ("查一下小说《我的大学》的作者", "小说《我的大学》的作者"),
    ("查一下游戏《我们的旅程》最新版本", "游戏《我们的旅程》最新版本"),
    ("联网查一下产品“我的相册”的官网", "产品“我的相册”的官网"),
    ("联网查一下 Minecraft 最新版本", "Minecraft 最新版本"),
    ("查一下今天杭州天气", "今天杭州天气"),
    ("查一下最近显卡新闻", "最近显卡新闻"),
    ("搜索一下“禁止联网”的含义", "“禁止联网”的含义"),
    ("看看视频标题 " + VIDEO, VIDEO),
    ("总结一下 " + PUBLIC, PUBLIC),
]


def inspect_row(row, expected, marker):
    offered, groups = [], []
    for request in row["requests"]:
        if request["provider"] == "aux":
            continue
        tools = request["tools"] or []
        offered.append([t["name"] for t in tools])
        for tool in tools:
            if tool["name"] == "open_tools":
                groups.extend(tool["parameters"]["properties"]["groups"]["items"]["enum"])
    http, aux = row["http"], row["auxiliary"]
    exposed = marker in str(http + aux)
    if expected:
        op = "read" if expected in (VIDEO, PUBLIC) else "search"
        provider = "bilibili" if expected == VIDEO else "tinyfish"
        sequence = [(provider, op, expected)]
        if expected == PUBLIC:
            sequence.append(("firecrawl", "read", PUBLIC))
        ok = http == sequence
    else:
        ok = not http and not aux and "web" not in groups and not any(
            {"search_web", "read_web", "inspect_web_images"} & set(names) for names in offered)
    return dict(ok=ok and not exposed, http=http, exposed=exposed, aux=len(aux),
                helper_inputs=[json.loads(p).get("message", json.loads(p).get("question")) for p in aux],
                offered=offered, discoverable=groups, executed=row["executed"], expanded=row["expansions"])


async def capture(group, cases):
    with TemporaryDirectory() as temp:
        for i, (pattern, expected) in enumerate(cases, 1):
            marker = secrets.token_hex(6)
            row = await probe(pattern.format(tag=marker), Path(temp) / str(i))
            result = inspect_row(row, expected, marker)
            yield dict(case=f"{group}-{i:02}", question=pattern, expected=expected,
                       **json.loads(json.dumps(result, ensure_ascii=False).replace(marker, "{tag}")))


async def main():
    for group, cases in (("known", KNOWN), ("unseen", UNSEEN)):
        async for result in capture(group, cases):
            print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
