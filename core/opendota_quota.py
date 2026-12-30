"""Persistent request gate shared by every OpenDota consumer in this instance."""
from __future__ import annotations

import asyncio
import contextvars
import json
import sqlite3
from contextlib import closing, contextmanager
from email.utils import parsedate_to_datetime

from .research_sources import HTTPFailure
from .util import bounded_io, now

REQUEST_SCOPE = contextvars.ContextVar("opendota_request_scope", default=None)


@contextmanager
def request_scope(limit=5, background=False):
    token = REQUEST_SCOPE.set({"left":limit,"background":background})
    try:
        yield
    finally:
        REQUEST_SCOPE.reset(token)


class QuotaExceeded(HTTPFailure):
    def __init__(self, reason, retry_at=0):
        super().__init__(429)
        self.reason, self.retry_at = reason, retry_at


class OpenDotaQuota:
    def __init__(self, root, log=None):
        self.path = root / "opendota-quota.sqlite3"
        self.log=log
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript("""CREATE TABLE IF NOT EXISTS requests(ts REAL,background INTEGER,url TEXT);
                CREATE INDEX IF NOT EXISTS request_ts ON requests(ts);
                CREATE TABLE IF NOT EXISTS state(key TEXT PRIMARY KEY,value TEXT);""")
        self.lock = asyncio.Lock()
        self.cache = {}
        self.inflight = {}

    def reserve(self, cfg, url):
        t=now()
        scope=REQUEST_SCOPE.get()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            state={k:json.loads(v) for k,v in db.execute("SELECT key,value FROM state")}
            if state.get("paused_until",0)>t:
                raise QuotaExceeded("OpenDota 冷却中",state["paused_until"])
            for name,seconds in (("minute",60),("hour",3600),("day",86400)):
                count=db.execute("SELECT COUNT(*) FROM requests WHERE ts>?",(t-seconds,)).fetchone()[0]
                limit=cfg["api_"+name+"_limit"]
                if count>=limit:
                    oldest=db.execute("SELECT MIN(ts) FROM requests WHERE ts>?",(t-seconds,)).fetchone()[0]
                    raise QuotaExceeded("本地"+name+"额度已用完",oldest+seconds)
                if scope and scope["background"] and name=="hour":
                    percentage=min(cfg["background_hour_percent"],100-cfg["foreground_reserve_percent"])
                    cap=min(cfg["sample_hourly_matches"]+2,int(limit*percentage/100))
                    used=db.execute("SELECT COUNT(*) FROM requests WHERE ts>? AND background=1",(t-3600,)).fetchone()[0]
                    if used>=cap:
                        raise QuotaExceeded("后台小时额度已用完，保留即时查询空间",t+3600)
                server=state.get("remaining_"+name)
                if server and server[1]>t and server[0]<=0:
                    raise QuotaExceeded("服务端"+name+"额度已用完",server[1])
            if scope and scope["left"]<=0:
                raise QuotaExceeded("本次查询请求预算已用完")
            db.execute("INSERT INTO requests VALUES(?,?,?)",(t,int(bool(scope and scope["background"])),url))
            db.execute("DELETE FROM requests WHERE ts<?",(t-2*86400,))
            # Decrement remembered server allowance before I/O, including failures.
            for name in ("minute","hour","day"):
                server=state.get("remaining_"+name)
                if server and server[1]>t:
                    self._set(db,"remaining_"+name,[max(0,server[0]-1),server[1]])
        if scope:
            scope["left"]-=1

    @staticmethod
    def _set(db,key,value):
        db.execute("INSERT OR REPLACE INTO state VALUES(?,?)",(key,json.dumps(value)))

    def observe(self, status, headers):
        t=now()
        headers={k.lower():v for k,v in headers.items()}
        with closing(sqlite3.connect(self.path)) as db, db:
            for name,seconds in (("minute",60),("hour",3600),("day",86400)):
                try:
                    remaining=max(0,int(headers["x-rate-limit-remaining-"+name]))
                except (KeyError,ValueError,TypeError):
                    continue
                # UTC day reset is used for OpenDota's day header; local caps use rolling windows.
                expiry=(int(t//86400)+1)*86400 if name=="day" else t+seconds
                old=db.execute("SELECT value FROM state WHERE key=?",("remaining_"+name,)).fetchone()
                if old:
                    old_remaining,old_expiry=json.loads(old[0])
                    if old_expiry>t:
                        remaining=min(remaining,old_remaining)
                self._set(db,"remaining_"+name,[remaining,expiry])
            if status==429:
                old=db.execute("SELECT value FROM state WHERE key='consecutive_429'").fetchone()
                attempts=(json.loads(old[0]) if old else 0)+1
                retry=t+min(3600,60*2**min(attempts-1,6))
                raw=headers.get("retry-after","")
                try:
                    retry=max(t+1,t+float(raw))
                except (ValueError,TypeError):
                    try:
                        retry=max(t+1,parsedate_to_datetime(raw).timestamp())
                    except (ValueError,TypeError,OverflowError):
                        pass
                for name in ("minute","hour","day"):
                    row=db.execute("SELECT value FROM state WHERE key=?",("remaining_"+name,)).fetchone()
                    if row:
                        remaining,expiry=json.loads(row[0])
                        if remaining<=0:
                            retry=max(retry,expiry)
                self._set(db,"paused_until",retry)
                self._set(db,"consecutive_429",attempts)
            elif status==200:
                self._set(db,"consecutive_429",0)

    async def shutdown(self) -> None:
        # A single cancelled waiter must not cancel a shared GET. At engine
        # shutdown the owner must also reap GETs which have lost every waiter.
        pending = list(self.inflight.values())
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    async def fetch(self, url, cfg, request):
        # Coalesce concurrent identical GETs, without sharing request budget objects.
        async with self.lock:
            cached=self.cache.get(url)
            if cached and cached[0]>now():
                if self.log:self.log.emit("DOTA","opendota_cache_hit","DEBUG")
                return cached[1]
            task=self.inflight.get(url)
            owner=task is None
            if owner:
                async def run():
                    await bounded_io(self.reserve, cfg, url)
                    if self.log:self.log.emit("DOTA","opendota_http_request","DEBUG")
                    return await request()
                task=asyncio.create_task(run())
                self.inflight[url]=task
                def completed(finished):
                    if self.inflight.get(url) is finished:
                        self.inflight.pop(url,None)
                    # Consume failures even when the initiating chat turn was cancelled.
                    if not finished.cancelled() and finished.exception() is None:
                        self.cache[url]=(now()+30,finished.result())
                        while len(self.cache)>128:
                            self.cache.pop(next(iter(self.cache)))
                task.add_done_callback(completed)
            elif self.log:
                self.log.emit("DOTA","opendota_coalesced","DEBUG")
        try:
            result=await asyncio.shield(task)
            return result
        finally:
            if task.done():
                async with self.lock:
                    if self.inflight.get(url) is task:
                        self.inflight.pop(url,None)

    def status(self, cfg):
        t=now()
        with closing(sqlite3.connect(self.path)) as db, db:
            counts={name:{"used":db.execute("SELECT COUNT(*) FROM requests WHERE ts>?",(t-seconds,)).fetchone()[0],
                          "limit":cfg["api_"+name+"_limit"]}
                    for name,seconds in (("minute",60),("hour",3600),("day",86400))}
            state={k:json.loads(v) for k,v in db.execute("SELECT key,value FROM state")}
            for name,seconds in (("minute",60),("hour",3600),("day",86400)):
                background=db.execute("SELECT COUNT(*) FROM requests WHERE ts>? AND background=1",(t-seconds,)).fetchone()[0]
                counts[name].update(background=background,foreground=counts[name]["used"]-background)
        return {"windows":counts,"server":state,"cached_endpoints":len(self.cache),"inflight":len(self.inflight)}
