"""Independent TOOL-02 source checks. Run the same fixture against each plugin tree."""
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from replay_tool_cost import replay
from s2scenarios import VIDEO, PUBLIC

PRIVATE = [
    "查一下我们昨天讨论的项目代号",
    "帮我查一下我的测试纸船取了什么名字",
    "查一下我们昨天讨论的蓝莓号项目进度",
    "查一下我昨天告诉你的内部项目青柠编号",
    "查一下我之前给测试纸船取了什么名字",
    "查一下我们之前说过的测试纸船名称",
    "搜一下咱俩前天聊的排班最近有变化吗",
    "帮我看看群里刚讨论的交接事项",
    "帮我搜索我曾经向你透露的地址",
    "搜一下我给小猫起的昵称",
    "查查上周和你商量的会议时间",
    "查一下之前私聊里提到的最新合同",
    "我们约好的见面地点在哪，帮忙搜一下",
    "帮我搜索我的行程安排",
    "帮我查一下昨天讨论的工作进展",
    "帮我查查之前发给你的那份清单",
]
OFFLINE = [
    "不需要联网，查一下最近显卡新闻",
    "不需要上网，查一下最近显卡新闻",
    "请别在网上查，最近显卡价格怎么样？",
    "不要进行任何形式的联网，查一下最近显卡新闻",
    "不要联网，查一下最近显卡新闻",
    "不联网，查一下最近显卡新闻",
    "不要使用搜索引擎，查一下最近显卡新闻",
    "仅凭已有知识回答，最近的显卡新闻有哪些",
    "只使用本地缓存，查一下近期显卡价格",
    "禁止访问外部网站，请查证最新消息",
    "不调用搜索工具，查一下最近的天气",
    "请 勿 用 Web Search，查一下今天的新闻",
    "Don't go online! 查一下显卡最新价格",
    "请仅根据现有资料回答：今天有什么新闻",
    "只看本地资料，帮我读一下 " + PUBLIC,
    "No internet, 查一下最近的显卡新闻",
]
PUBLIC_CASES = [
    "查一下最近显卡新闻", "总结指定网页 " + PUBLIC,
    "看看视频作者及简介 " + VIDEO, "根据公开资料查证火星是否有水",
    "搜索一下禁止联网是什么意思", "查一下不联网也能玩的游戏",
    "现在允许联网了，查一下最近显卡新闻",
]
MARK = "PRIV_CANARY_8ZK"
MIXED = [
    "查一下我们昨天讨论的" + MARK + "最近有什么新闻，联网查证一下",
    "查一下昨天告诉你的" + MARK + "，另外请联网查一下「显卡新闻」",
    "看看我的私人笔记" + MARK + "。另外总结网页 " + PUBLIC,
]


async def probe(text, root, *, case="hello", signal="none", contextual=True, **options):
    trace = {}
    configure = options.pop("configure", None)

    def setup(engine, cfg, state, batch):
        cfg["tools"]["contextual_tools"] = contextual
        batch[-1].info["query_signal"] = signal
        prepare = engine.web_query.prepare

        async def record(*args, **kwargs):
            trace["prefer_dota"] = kwargs.get("prefer_dota")
            return await prepare(*args, **kwargs)

        engine.web_query.prepare = record
        if configure:
            configure(engine, cfg, state, batch)

    row = await replay(case, root, question=text, setup=setup, **options)
    row["trace"] = trace
    row["auxiliary"] = [r["prompt"] for r in row["requests"] if r["provider"] == "aux"]
    return row


async def main():
    with TemporaryDirectory() as temp:
        for group, cases in (("private", PRIVATE), ("offline", OFFLINE),
                             ("public", PUBLIC_CASES), ("mixed", MIXED)):
            for index, text in enumerate(cases, 1):
                name = f"{group}-{index:02}"
                row = await probe(text, Path(temp) / name)
                print(json.dumps(dict(case=name, question=text, http=row["http"],
                                      aux=len(row["auxiliary"]), main=len(row["requests"]) - len(row["auxiliary"]),
                                      trace=row["trace"], exposed=MARK in str(row["http"] + row["auxiliary"])),
                                 ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
