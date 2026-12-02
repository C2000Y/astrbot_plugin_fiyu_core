"""Bounded, restart-safe parsed normal-ranked samples (not positional MMR statistics)."""
from __future__ import annotations

import asyncio
import math
from collections import Counter

from .dota_matches import normalize_match, int_between, API
from .dota_items import recommendable, purchase_phase
from .opendota_quota import request_scope, REQUEST_SCOPE, QuotaExceeded
from .util import atomic_json, now, read_json, stamp

PUBLIC_MATCHES = API+"publicMatches"
LANES={1:"优势路",2:"中路",3:"劣势路",4:"野区"}
GAME_MODES={1,22}
RANKED_LOBBY=7


def coverage(match):
    lineup=match.get("lineup",[])
    return (sum(p.get("lane_role") in LANES for p in lineup),
            sum(bool(p.get("purchases")) for p in lineup))


def ranked(match):
    return match.get("game_mode") in GAME_MODES and match.get("lobby_type")==RANKED_LOBBY


def known_other(row):
    return (type(row.get("game_mode")) is int and row["game_mode"] not in GAME_MODES
            or type(row.get("lobby_type")) is int and row["lobby_type"]!=RANKED_LOBBY)


def valid_rank(rank, cfg):
    return type(rank) in (int,float) and math.isfinite(rank) and cfg["sample_min_rank"]<=rank<=85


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
            self.data={"matches":[],"checked_at":0,"last_error":""}
        # Keep older details but queue verification rather than trusting unknown modes.
        if "candidates" not in self.data:
            t=now()
            self.data["candidates"]={}
            for m in self.data["matches"]:
                if not isinstance(m,dict) or not int_between(m.get("match_id"),1,10**15):
                    continue
                self.data["candidates"][str(m["match_id"])]={
                    "match_id":m["match_id"],"start_time":m.get("start_time",0),
                    "avg_rank_tier":m.get("avg_rank_tier"),"first_seen":t,
                    "next_at":t,"attempts":0,"last_at":0,"state":"pending",
                    "reason":"旧缓存待核验","legacy":True}
        self.data.pop("attempted",None)
        self.data["format"]=2

    def due(self):
        return now()-self.data.get("checked_at",0)>=3600

    def _save(self):
        return asyncio.to_thread(atomic_json,self.path,self.data)

    def _eligible(self, match, cfg=None):
        if not (match.get("ranked_verified") and ranked(match) and len(match.get("lineup",[]))==10
                and type(match.get("patch_id")) is int):
            return False
        return cfg is None or (valid_rank(match.get("avg_rank_tier"),cfg)
                and now()-cfg["sample_days"]*86400<=match.get("start_time",0)<=now()+300)

    def _register(self, rows, cfg, t):
        if not isinstance(rows,list) or len(rows)>100:
            raise ValueError("公开样本列表格式异常")
        candidates=self.data["candidates"]
        present={m["match_id"] for m in self.data["matches"] if self._eligible(m,cfg)}
        for row in rows:
            if not isinstance(row,dict):
                continue
            mid,ts,rank=(row.get(k) for k in ("match_id","start_time","avg_rank_tier"))
            if not int_between(mid,1,10**15) or not int_between(ts,int(t-cfg["sample_days"]*86400),int(t+300)):
                continue
            if str(mid) in candidates or mid in present:
                continue
            c={"match_id":mid,"start_time":ts,"avg_rank_tier":rank,"first_seen":t,
               "attempts":0,"last_at":0,"state":"candidate","reason":""}
            for k in ("game_mode","lobby_type","duration"):
                if type(row.get(k)) is int:
                    c[k]=row[k]
            end=ts+c.get("duration",0) if int_between(c.get("duration"),1,14400) else t
            c.update(end_time=end,next_at=end+cfg["sample_delay_minutes"]*60)
            if known_other(row):
                c.update(state="excluded",reason="非普通天梯",mode_excluded=True)
            elif not valid_rank(rank,cfg):
                c.update(state="excluded",reason="不符合平均段位")
            candidates[str(mid)]=c

    def _prune(self,cfg,t):
        cutoff=t-cfg["sample_days"]*86400
        candidates=self.data["candidates"]
        self.data["matches"]=[m for m in self.data["matches"] if m.get("start_time",0)>=cutoff][-10000:]
        for key,c in list(candidates.items()):
            if c.get("start_time",0)<cutoff:
                candidates.pop(key)
                continue
            if c["state"] in ("candidate","pending","failed") and (
                    c["attempts"]>=cfg["sample_max_attempts"] or t-c["first_seen"]>=cfg["sample_wait_hours"]*3600):
                c.update(state="expired",reason="回补期/次数耗尽："+c.get("reason",""))
        if len(candidates)>20000:
            ordered=sorted(candidates.items(),key=lambda v:(
                v[1]["state"] in ("candidate","pending","failed"),v[1]["first_seen"]),reverse=True)
            self.data["candidates"]=dict(ordered[:20000])

    async def _detail(self,c,cfg):
        t=now()
        c["last_at"]=t
        c["attempts"]+=1
        c["next_at"]=t+cfg["sample_retry_minutes"]*60
        await self._save()
        try:
            raw=await self.fetch(API+f"matches/{c['match_id']}",cfg)
        except QuotaExceeded as exc:
            c["attempts"]-=1
            c["next_at"]=max(t,exc.retry_at)
            raise
        except Exception as exc:
            c.update(state="failed",reason=getattr(exc,"reason",str(getattr(exc,"status",type(exc).__name__))))
            raise
        c["fetched"]=True
        try:
            match=normalize_match(raw,c["match_id"])
            # Public-list rank is the match-level estimate; validate detail rank if present.
            match["avg_rank_tier"]=raw["avg_rank_tier"] if raw.get("avg_rank_tier") is not None else c.get("avg_rank_tier")
            for k in ("game_mode","lobby_type","duration"):
                if k in match:
                    c[k]=match[k]
            end=match["start_time"]+match.get("duration",0)
            c["end_time"]=end
            prior=next((m for m in self.data["matches"] if m["match_id"]==c["match_id"]),None)
            if known_other(match) or not valid_rank(match["avg_rank_tier"],cfg):
                other=known_other(match)
                c.update(state="excluded",reason="详情确认非普通天梯" if other else "详情平均段位不符",mode_excluded=other)
                if prior:
                    prior["ranked_verified"]=False
                return False
            verified=(ranked(match) and int_between(match.get("duration"),1,14400)
                and now()-cfg["sample_days"]*86400<=match["start_time"]<=now()+300
                and end<=now()+300 and type(match.get("patch_id")) is int and len(match["lineup"])==10)
            match.update(ranked_verified=bool(verified),collected_at=t,ended_at=end)
            lane,buy=coverage(match)
            c.update(lane_players=lane,purchase_players=buy)
            # Never replace better verified data with a transient incomplete response.
            if verified and prior and self._eligible(prior) and prior["patch_id"]==match["patch_id"]:
                if [p["hero_id"] for p in prior["lineup"]]==[p["hero_id"] for p in match["lineup"]]:
                    for p,old in zip(match["lineup"],prior["lineup"]):
                        for k in ("lane_role","purchases"):
                            if not p[k] and old.get(k):
                                p[k]=old[k]
                    lane,buy=coverage(match)
                    c.update(lane_players=lane,purchase_players=buy)
            if verified or not prior or not self._eligible(prior):
                self.data["matches"]=[m for m in self.data["matches"] if m["match_id"]!=c["match_id"]]
                self.data["matches"].append(match)
            complete=verified and lane==10 and buy==10
            c.update(state="valid" if complete else "pending",
                     reason="" if complete else "分路/购买解析不足" if verified else "模式、时间、版本或阵容待确认")
            return complete and not (prior and self._eligible(prior) and coverage(prior)==(10,10))
        except (ValueError,TypeError,KeyError,IndexError):
            c.update(state="pending",reason="明细尚不完整或字段异常")
            return False

    async def collect(self,cfg):
        async with self.lock:
            if not cfg["sample_enabled"] or not cfg["sample_hourly_matches"]:
                return {"state":"已关闭"}
            if not self.due():
                return {"state":"本小时已采样"}
            self.data["checked_at"]=t=now()
            self._prune(cfg,t)
            await self._save()
            added=detail_attempts=0
            budget=cfg["sample_hourly_matches"]
            self.data["last_error"]=""
            with request_scope(budget+1,background=True):
                try:
                    # Only documented list parameters; type filtering is local.
                    rows=await self.fetch(PUBLIC_MATCHES+"?min_rank="+str(cfg["sample_min_rank"]),cfg)
                    self._register(rows,cfg,t)
                    self._prune(cfg,t)
                    await self._save()
                    due=[c for c in self.data["candidates"].values() if c["state"] in
                         ("candidate","pending","failed") and c["next_at"]<=t]
                    backfill=sorted((c for c in due if c["state"]!="candidate"),key=lambda c:c["next_at"])
                    fresh=sorted((c for c in due if c["state"]=="candidate"),key=lambda c:c["end_time"],reverse=True)
                    reserved=min(len(backfill),math.ceil(budget*cfg["sample_backfill_percent"]/100))
                    for c in (backfill[:reserved]+fresh+backfill[reserved:])[:budget]:
                        try:
                            added+=int(await self._detail(c,cfg))
                            detail_attempts+=1
                        except QuotaExceeded:
                            raise
                        except Exception:
                            detail_attempts+=1
                            raise
                        finally:
                            await self._save()
                except Exception as exc:
                    self.data["last_error"]=getattr(exc,"reason",str(getattr(exc,"status",type(exc).__name__)))
                    self.log.emit("DOTA","public_sample_paused","WARNING",reason=self.data["last_error"])
                self.data["last_requests"]=budget+1-REQUEST_SCOPE.get()["left"]
            self._prune(cfg,now())
            self.data["last_note"]=f"本轮明细尝试 {detail_attempts}/{budget}，新增完整解析 {added} 场；含列表实际预约 {self.data['last_requests']} 次。"
            await self._save()
            return {"state":"已采样","added":added,**self.status(cfg)}

    def status(self,cfg=None):
        matches=self.data["matches"]
        verified=[m for m in matches if self._eligible(m,cfg)]
        counts=Counter(c["state"] for c in self.data["candidates"].values())
        cv=[coverage(m) for m in verified]
        fetched={m["match_id"] for m in matches}|{c["match_id"] for c in self.data["candidates"].values() if c.get("fetched")}
        return {"count":len(verified),"fetched_count":len(fetched),"candidate_count":sum(counts.values()),
            "valid_count":sum(v==(10,10) for v in cv),
            "parsed_lane_matches":sum(l==10 for l,b in cv),"purchase_matches":sum(b==10 for l,b in cv),
            "lane_players":sum(l for l,b in cv),"purchase_players":sum(b for l,b in cv),
            "total_players":len(verified)*10,"pending_count":counts["candidate"]+counts["pending"]+counts["failed"],
            "excluded_count":counts["excluded"],"mode_excluded_count":sum(
                c["state"]=="excluded" and c.get("mode_excluded",False) for c in self.data["candidates"].values()),
            "expired_count":counts["expired"],"failed_count":counts["failed"],"states":dict(counts),
            "patch_id":max((m["patch_id"] for m in verified),default=None),
            "last_requests":self.data.get("last_requests",0),
            "checked_at":stamp(self.data["checked_at"]) if self.data.get("checked_at") else "尚未采样",
            "last_error":self.data.get("last_error",""),"last_note":self.data.get("last_note","")}

    def query(self,cfg,index,*,lane=None,hero_id=0,min_games=5,limit=None,patch_id=None,items=False,
              phase="all",sort_by="purchase_rate",raw=False,item_catalog=None,item_aliases=None):
        limit=limit or (5 if items else 10)
        item_catalog=item_catalog or {}
        item_aliases=item_aliases or {}
        phases=("start","early","mid","late") if raw else ("early","mid","late")
        if phase!="all":
            phases=(phase,)
        lane=(0 if items else 2) if lane is None else lane
        rows=[m for m in self.data["matches"] if self._eligible(m,cfg)]
        chosen_patch=patch_id if patch_id is not None else max((m["patch_id"] for m in rows),default=None)
        rows=[m for m in rows if m["patch_id"]==chosen_patch]
        counts,wins=Counter(),Counter()
        missing_lane=missing_purchase=players=eligible_matches=0
        missing_lane_matches=missing_purchase_matches=0
        for match in rows:
            l,b=coverage(match)
            missing_lane+=10-l
            missing_purchase+=10-b
            missing_lane_matches+=int(l!=10)
            missing_purchase_matches+=int(b!=10)
            # Avoid ranking from selectively missing players in partially parsed matches.
            if (lane and l!=10) or (items and b!=10):
                continue
            qualified=[p for p in match["lineup"] if (not hero_id or p["hero_id"]==hero_id)
                       and (not lane or p["lane_role"]==lane)]
            eligible_matches+=int(bool(qualified))
            for player in qualified:
                players+=1
                won=match["radiant_win"]==(player["side"]=="radiant")
                if items:
                    keys=set()
                    for p in player["purchases"]:
                        item=p["item_key"]
                        stage=purchase_phase(p["time_seconds"])
                        if phase=="overall" or stage in phases:
                            if recommendable(item,item_catalog.get(item),stage,raw=raw):
                                keys.add(("overall" if phase=="overall" else stage,item))
                else:
                    keys={player["hero_id"]}
                for key in keys:
                    counts[key]+=1
                    wins[key]+=int(won)
        out=[]
        for key,games in counts.items():
            if games<min_games:
                continue
            if items:
                stage,item=key
                aliases=item_aliases.get(item,[])
                name=next((n for n in aliases if any("\u3400"<=c<="\u9fff" for c in n)),None)
                label={"phase":stage,"item_key":item,"name":name or item_catalog.get(item,{}).get("name") or item,
                       "purchase_rate_pct":round(games/max(1,players)*100,2),"denominator":players}
            else:
                label=index.label(key)
            out.append({**label,"games":games,"wins":wins[key],"win_rate":round(wins[key]/games*100,2),
                        "pick_share":round(games/max(1,players)*100,2)})
        out.sort(key=lambda r:(r["games"],r["win_rate"]) if items and sort_by!="win_rate" else
                 (r["win_rate"],r["games"]),reverse=True)
        if items:
            out=[r for stage in phases for r in [v for v in out if v["phase"]==stage][:limit]]
        else:
            out=out[:limit]
        result={"source":"opendota_public_local_sample","lane":LANES.get(lane,"全部分路"),"patch_id":chosen_patch,
            "matches":len(rows),"eligible_matches":eligible_matches,"eligible_players":players,
            "missing_lane_players":missing_lane,"missing_purchase_players":missing_purchase,
            "missing_lane_matches":missing_lane_matches,"missing_purchase_matches":missing_purchase_matches,
            "min_games":min_games,"rows":out,"updated":self.status(cfg)["checked_at"],
            "limitations":"高分普通排位且同补丁，排除Turbo/未核验旧局。分路/购买查询仅用对应字段10人齐全比赛。missing_*_players为玩家条数，missing_*_matches为比赛场数。分路非1至5号位；物品关联胜率不是完整出装路线或因果推荐。小样本需谨慎。"}
        if items:
            result.update(phases=list(phases),sort_by=sort_by,raw=raw,
                purchase_note="按玩家及阶段去重；分母为全部符合条件并有完整购买日志的英雄玩家（含未打到该阶段者），不是购买事件次数。默认过滤未核实物品类型。")
        return result
