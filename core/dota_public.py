"""Small persistent high-rank match sample; lane statistics are not five-position statistics."""
from __future__ import annotations

import asyncio
from collections import Counter

from .dota_matches import normalize_match, int_between, API
from .opendota_quota import request_scope
from .util import atomic_json, now, read_json, stamp

PUBLIC_MATCHES = API+"publicMatches"
LANES={1:"优势路",2:"中路",3:"劣势路",4:"野区"}


class PublicSamples:
    def __init__(self, root, fetch, log):
        self.path=root/"public-samples.json"
        self.fetch,self.log=fetch,log
        self.lock=asyncio.Lock()
        try:
            self.data=read_json(self.path)
            if not isinstance(self.data,dict) or not isinstance(self.data.get("matches"),list):
                raise ValueError("invalid sample index")
        except (ValueError,OSError):
            self.data={"matches":[],"attempted":[],"checked_at":0,"last_error":""}

    def due(self):
        return now()-self.data.get("checked_at",0)>=3600

    async def collect(self,cfg):
        async with self.lock:
            if not cfg["sample_enabled"] or not cfg["sample_hourly_matches"]:
                return {"state":"已关闭"}
            if not self.due():
                return {"state":"本小时已采样"}
            self.data["checked_at"]=now()
            # Persist attempt time before networking: restarts must not replay a whole batch.
            await asyncio.to_thread(atomic_json,self.path,self.data)
            added=0
            try:
                with request_scope(cfg["sample_hourly_matches"]+1,background=True):
                    rows=await self.fetch(PUBLIC_MATCHES,cfg)
                    attempted=set(self.data.get("attempted",[]))
                    candidates=[r for r in rows if isinstance(r,dict) and int_between(r.get("match_id"),1,10**15)
                        and isinstance(r.get("avg_rank_tier"),(int,float))
                        and cfg["sample_min_rank"]<=r["avg_rank_tier"]<=85
                        and int_between(r.get("start_time"),int(now()-cfg["sample_days"]*86400),int(now()+300))
                        and r["match_id"] not in attempted]
                    for row in candidates[:cfg["sample_hourly_matches"]]:
                        attempted.add(row["match_id"])
                        self.data["attempted"]=list(sorted(attempted))[-10000:]
                        await asyncio.to_thread(atomic_json,self.path,self.data)
                        raw=await self.fetch(API+f"matches/{row['match_id']}",cfg)
                        match=normalize_match(raw,row["match_id"])
                        match["avg_rank_tier"]=row["avg_rank_tier"]
                        if len(match["lineup"])!=10:
                            continue
                        self.data["matches"].append(match)
                        added+=1
                        # Save each completed match independently; no loss on a later 429.
                        await asyncio.to_thread(atomic_json,self.path,self.data)
                self.data["last_error"]=""
            except Exception as exc:
                self.data["last_error"]=getattr(exc,"reason",type(exc).__name__)
                self.log.emit("DOTA","public_sample_paused","WARNING",reason=self.data["last_error"])
            self.data["matches"]=[m for m in self.data["matches"]
                if m["start_time"]>=now()-cfg["sample_days"]*86400][-10000:]
            self.data["last_note"]=f"本小时新增 {added} / 目标 {cfg['sample_hourly_matches']} 场；候选或已解析字段不足时允许少于目标。"
            await asyncio.to_thread(atomic_json,self.path,self.data)
            return {"state":"已采样","added":added,**self.status()}

    def status(self):
        matches=self.data.get("matches",[])
        return {"count":len(matches),"parsed_lane_matches":sum(any(p["lane_role"] for p in m["lineup"]) for m in matches),
            "purchase_matches":sum(any(p["purchases"] for p in m["lineup"]) for m in matches),
            "checked_at":stamp(self.data["checked_at"]) if self.data.get("checked_at") else "尚未采样",
            "last_error":self.data.get("last_error",""),"last_note":self.data.get("last_note","")}

    def query(self,cfg,index,*,lane=None,hero_id=0,min_games=5,limit=10,patch_id=None,items=False):
        lane = (0 if items else 2) if lane is None else lane
        rows=[m for m in self.data["matches"] if m["start_time"]>=now()-cfg["sample_days"]*86400
              and m["avg_rank_tier"]>=cfg["sample_min_rank"] and type(m.get("patch_id")) is int]
        chosen_patch=patch_id if patch_id is not None else max((m["patch_id"] for m in rows),default=None)
        rows=[m for m in rows if m["patch_id"]==chosen_patch]
        counts,wins=Counter(),Counter()
        missing_lane=missing_purchase=players=0
        for match in rows:
            for player in match["lineup"]:
                if hero_id and player["hero_id"]!=hero_id:
                    continue
                if lane and player["lane_role"] is None:
                    missing_lane+=1
                    continue
                if lane and player["lane_role"]!=lane:
                    continue
                players+=1
                won=match["radiant_win"]==(player["side"]=="radiant")
                if items:
                    if not player["purchases"]:
                        missing_purchase+=1
                        continue
                    keys={p["item_key"] for p in player["purchases"]}
                else:
                    keys={player["hero_id"]}
                for key in keys:
                    counts[key]+=1
                    wins[key]+=int(won)
        out=[]
        for key,games in counts.items():
            if games<min_games:
                continue
            label={"item_key":key} if items else index.label(key)
            out.append({**label,"games":games,"wins":wins[key],"win_rate":round(wins[key]/games*100,2),
                        "pick_share":round(games/max(1,players-missing_purchase if items else players)*100,2)})
        out.sort(key=lambda r:(r["win_rate"],r["games"]),reverse=True)
        return {"source":"opendota_public_local_sample","lane":LANES.get(lane,"全部分路"),"patch_id":chosen_patch,
            "matches":len(rows),"eligible_players":players,"missing_lane":missing_lane,"missing_purchase":missing_purchase,
            "min_games":min_games,"rows":out[:limit],"updated":self.status()["checked_at"],
            "limitations":"高分公开抽样，非全量胜率；lane_role是分路，不能等同1至5号位。只统计同一patch_id，未知版本排除。装备为曾购买该物品的对局关联胜率，不是完整出装路线或因果推荐；缺少解析字段不推测。小样本需谨慎。"}
