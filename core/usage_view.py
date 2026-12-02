"""Dashboard projections over existing persistent ledgers; no new accounting."""
from .budget import budget_pool
from .media_policy import MEDIA_UNITS, media_target


def priced(rows,cfg,labels=None):
    labels=labels or {};prices=cfg["budget"]["pricing"]
    result=[]
    for original in rows:
        r=dict(original);pid=r["provider"]
        rates=prices.get(pid)
        r.update(provider_label=labels.get(pid,pid),budget_pool=budget_pool(r["module"]))
        r["cost_cny_estimate"]=round((r["input_other"]*rates["input"]+r["input_cached"]*rates["cached"]+
                                     r["output"]*rates["output"])/1000000,6) if rates else None
        result.append(r)
    return result


def today_models(cfg,rows,day,labels=None):
    labels=labels or {};m=cfg["models"];r=cfg["reply"];mem=cfg["memory"]
    active=cfg["access"]["mode"]=="active";running=cfg["access"]["mode"]!="off"
    paused=mem["pause_experimental_learning"]
    catalog={
        "reply":(active,m["chat_provider"],"会话当前聊天模型"),
        "decision":(running and cfg["decision"]["enabled"],m["decision_provider"] or m["chat_provider"],"会话当前聊天模型"),
        "memory":(active and mem["enabled"],m["memory_provider"] or m["chat_provider"],"会话当前聊天模型"),
        "style":(active and cfg["learning"]["enabled"] and not paused,
                 m["style_provider"] or m["memory_provider"] or m["chat_provider"],"会话当前聊天模型"),
        "vision":(active and r["image_enabled"],m["vision_provider"],"未配置"),
        "vision_observe":(active and r["image_enabled"] and r["vision_strategy"]=="full" and bool(r["vision_observe_daily_calls"]),
                          m["vision_provider"],"未配置"),
        "ocr":(active and r["image_enabled"] and bool(m["ocr_provider"]),m["ocr_provider"],"未独立配置（视觉账本）"),
        "embedding":(active and mem["enabled"],m["embedding_provider"],"未配置（词法回查）"),
        "research":(active and cfg["research"]["enabled"] and not paused and bool(cfg["research"]["daily_topics"]),
                    m["research_provider"] or m["memory_provider"] or m["chat_provider"],"会话当前聊天模型"),
        "sticker_collect":(active and cfg["stickers"]["collect_enabled"],
                           cfg["stickers"]["provider"] or m["vision_provider"],"未配置"),
    }
    res=priced(rows,cfg,labels)
    for row in res:
        enabled,pid,_=catalog.get(row["module"],(False,"",""))
        current=enabled and (not pid or row["provider"]==pid)
        row["enabled"]=enabled
        row["route_state"]="当前路由" if current else "当天曾用（当前未启用/路由已变更）"
    for module,(enabled,pid,fallback) in catalog.items():
        if not enabled or any(r["module"]==module and (not pid or r["provider"]==pid) for r in res):
            continue
        res.append(dict(day=day,module=module,provider=pid,provider_label=labels.get(pid,pid) if pid else fallback,
                        budget_pool=budget_pool(module),enabled=True,route_state="尚未调用" if pid or fallback.startswith("会话") else fallback,
                        calls=0,failures=0,input_other=0,input_cached=0,output=0,estimated=0,
                        cost_cny_estimate=0 if pid in cfg["budget"]["pricing"] else None))
    # A configured experimental function can be paused without being erased
    # from the administrator's view of today's configured capabilities.
    for module,configured in (("style",cfg["learning"]["enabled"]),("research",cfg["research"]["enabled"])):
        if not (running and paused and configured):
            continue
        found=[r for r in res if r["module"]==module]
        if found:
            for r in found:r["route_state"]="当天曾用 · 当前实验功能暂停"
        else:
            _,pid,fallback=catalog[module]
            res.append(dict(day=day,module=module,provider=pid,provider_label=labels.get(pid,pid) if pid else fallback,
                            budget_pool=budget_pool(module),enabled=False,route_state="实验功能暂停",
                            calls=0,failures=0,input_other=0,input_cached=0,output=0,estimated=0,
                            cost_cny_estimate=0 if pid in cfg["budget"]["pricing"] else None))
    return sorted(res,key=lambda r:(r["module"],r["provider"]))


def today_media(cfg,rows,day,labels=None):
    labels=labels or {}
    result=[dict(r) for r in rows]
    active=cfg["access"]["mode"]=="active"
    for row in result:
        settings=cfg["media"][row["kind"]]
        row["route_state"]="当前路由" if active and settings["enabled"] and media_target(row["kind"],settings)==row["provider"] else "当天曾用（当前未启用/路由已变更）"
        row["provider_label"]=labels.get(row["provider"],row["provider"])
    for kind,unit in MEDIA_UNITS.items():
        settings=cfg["media"][kind];pid=media_target(kind,settings)
        if not settings["enabled"] or any(r["kind"]==kind and r["provider"]==pid for r in result):
            continue
        result.append(dict(day=day,kind=kind,provider=pid,provider_label=labels.get(pid,pid) or "未配置",
            route_state=("当前运行模式停用" if not active else ("尚未调用" if pid else "未配置")),unit=unit,used=0,pending_units=0,estimated_units=0,
            pending=0,success=0,failed=0,unknown=0,cancelled=0,cost_cny_estimate=0 if settings["price_per_unit"] else None))
    return sorted(result,key=lambda r:(r["kind"],r["provider"]))
