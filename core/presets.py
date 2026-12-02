"""Local scenario snapshots. Saving a template never writes runtime config."""
from __future__ import annotations

import copy
import hashlib
import json
import threading
import uuid

from .config import SCHEMA, validate
from .session_config import PRESETS, OVERRIDE_FIELDS, effective_config
from .util import atomic_json, clean, dump, now, read_json, unsafe_secret

# Explicit reusable fields, not whole arbitrary config sections. In particular,
# credentials, access lists, identity/provider secrets, bindings, per-person
# budgets, retention and automatic research/learning authorization are omitted.
REUSABLE={
    "decision":{f["key"] for g in SCHEMA if g["key"]=="decision" for f in g["fields"]},
    "reply":{f["key"] for g in SCHEMA if g["key"]=="reply" for f in g["fields"]},
    "persona":{"context_messages","context_chars"},
    "models":{"chat_provider","decision_provider","memory_provider","style_provider","vision_provider",
              "ocr_provider","research_provider","embedding_provider","timeout_seconds","memory_timeout_seconds",
              "style_timeout_seconds","vision_timeout_seconds","ocr_timeout_seconds","embedding_timeout_seconds",
              "max_parallel_requests"},
    "memory":{"enabled","batch_messages","batch_chars","flush_minutes","explicit_immediate","auto_recall_count",
              "auto_recall_chars","recall_top_k","minimum_confidence","semantic_similarity"},
    "social":{f["key"] for g in SCHEMA if g["key"]=="social" for f in g["fields"]},
    "tools":{"contextual_tools","kb_top_k","web_cache_minutes"},
    "media":{"max_parallel_jobs","acknowledge_long_tasks","reference_seconds","task_wait_seconds"},
    "interrupt":{"enabled","supplement_enabled"},
    "stickers":{"likes","dislikes","minimum_score","send_gap_minutes"},
    "dota":{"default_rank"},
}
LABELS={"quiet":"安静熟人群","normal":"普通聊天群","busy":"高流量群","questions":"问答为主"}


def filter_values(values,allowed):
    out={};skipped=[]
    for section,fields in values.items():
        if section not in allowed or not isinstance(fields,dict):
            skipped.append(section);continue
        for key,value in fields.items():
            if key not in allowed[section] or unsafe_secret(dump(value)):
                skipped.append(section+"."+key);continue
            out.setdefault(section,{})[key]=copy.deepcopy(value)
    return out,skipped


def snapshot(draft,modules,scope=""):
    cfg=validate(draft)
    allowed=OVERRIDE_FIELDS if scope else REUSABLE
    if not isinstance(modules,list) or not modules or any(x not in allowed for x in modules):
        raise ValueError("请选择可保存的模块")
    if scope:
        cfg=effective_config(cfg,scope)
    return filter_values({k:{f:cfg[k][f] for f in allowed[k]} for k in modules},allowed)


class PresetStore:
    def __init__(self,root):
        self.path=root/"scenario-presets.json"
        self.lock=threading.RLock()
        self.items=[];self.error="";self.skipped=[]
        if self.path.is_file():
            try:
                data=read_json(self.path)
                if not isinstance(data,dict) or not isinstance(data.get("items"),list) or len(data["items"])>60:
                    raise ValueError("预设格式错误")
                seen=set();names=set()
                for item in data["items"]:
                    if not isinstance(item,dict) or item.get("kind") not in ("global","session"):
                        raise ValueError("预设格式错误")
                    ident,name=item["id"],item["name"]
                    if (not isinstance(ident,str) or len(ident)>50 or not isinstance(name,str) or not name.strip()
                            or len(name)>60 or ident in seen or name.casefold() in names):
                        raise ValueError("预设标识或名称无效")
                    seen.add(ident);names.add(name.casefold())
                    values,skipped=filter_values(item["values"],OVERRIDE_FIELDS if item["kind"]=="session" else REUSABLE)
                    validate(values)
                    self.items.append({"id":ident,"name":name,"kind":item["kind"],"note":clean(item.get("note",""),500),
                                       "updated":item.get("updated",0),"values":values,"skipped":skipped})
                    self.skipped.extend(skipped)
            except (OSError,ValueError,KeyError,TypeError,AttributeError):
                self.items=[];self.error="预设文件无效，保留原文件，暂停写入"

    def revision(self):
        return hashlib.sha256(json.dumps(self.items,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()).hexdigest()[:20]

    def info(self):
        with self.lock:
            return {"revision":self.revision(),"error":self.error,"items":copy.deepcopy(self.items),
                    "templates":[{"id":k,"name":LABELS[k],"kind":"template","note":"内置起始模板",
                                  "values":v} for k,v in PRESETS.items()],
                    "modules":{k:sorted(v) for k,v in REUSABLE.items()},
                    "session_modules":{k:sorted(v) for k,v in OVERRIDE_FIELDS.items()}}

    def action(self,obj):
        with self.lock:
            if self.error:
                raise ValueError(self.error)
            if obj.get("revision")!=self.revision():
                raise ValueError("场景预设已变更，请刷新")
            action=obj.get("action")
            ident=obj.get("id","")
            items=copy.deepcopy(self.items)
            existing=next((x for x in items if x["id"]==ident),None)
            if action=="delete":
                if not existing:
                    raise ValueError("只能删除自建预设")
                items.remove(existing)
            else:
                name=clean(obj.get("name"),61)
                note=clean(obj.get("note"),501)
                if not name or len(name)>60 or len(note)>500 or unsafe_secret(name+note):
                    raise ValueError("名称1～60字，备注最多500字")
                updating=action in ("update","rename")
                if updating and not existing:
                    raise ValueError("要更新的自建预设不存在")
                if any(x["name"].casefold()==name.casefold() and (not updating or x["id"]!=ident) for x in items):
                    raise ValueError("名称已存在；请选择该预设并明确更新")
                if action in ("save","update"):
                    scope=obj.get("scope","")
                    values,skipped=snapshot(obj.get("draft"),obj.get("modules"),scope)
                    if not values:
                        raise ValueError("没有可保存的安全行为字段")
                    kind="session" if scope else "global"
                elif action=="copy":
                    source=existing or next((x for x in self.info()["templates"] if x["id"]==ident),None)
                    if not source:
                        raise ValueError("要复制的预设不存在")
                    values=copy.deepcopy(source["values"]);skipped=source.get("skipped",[])
                    kind="session" if source["kind"] in ("session","template") else "global"
                elif action=="rename":
                    values=existing["values"];skipped=existing.get("skipped",[])
                    kind=existing["kind"]
                else:
                    raise ValueError("未知预设操作")
                item={"id":ident if updating else "P"+uuid.uuid4().hex[:16],"name":name,"note":note,
                      "kind":kind,"values":values,"updated":now(),"skipped":skipped}
                if updating:
                    items[items.index(existing)]=item
                else:
                    if len(items)>=60:
                        raise ValueError("最多60个自建预设")
                    items.append(item)
            if len(dump(items))>300000:
                raise ValueError("预设文件超过容量")
            atomic_json(self.path,{"version":1,"items":items})
            self.items=items
            return self.info()
