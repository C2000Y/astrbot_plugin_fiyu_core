"""Daily events, decisions, token usage and totals. Ingress passes its open db to _count_event."""

from __future__ import annotations

from datetime import date, timedelta

from .util import day_key, now


class UsageMixin:
    """Stateless Store methods. Only Store.connection owns commit and rollback."""

    def private_usage_today(self, day, canonical):
        with self.connection() as db:
            result = db.execute("""SELECT COALESCE(SUM(tokens),0),
                COALESCE(SUM(CASE WHEN COALESCE(b.canonical_id,u.account_id)=? THEN tokens ELSE 0 END),0)
                FROM private_usage u LEFT JOIN identity_bindings b ON b.account_id=u.account_id WHERE u.day=?""",
                (canonical,day)).fetchone()
            return tuple(result)

    def private_usage_rows(self, day):
        with self.connection() as db:
            return [dict(row) for row in db.execute("""SELECT COALESCE(b.canonical_id,u.account_id) identity_id,
                SUM(u.tokens) tokens,SUM(u.calls) calls FROM private_usage u
                LEFT JOIN identity_bindings b ON b.account_id=u.account_id WHERE u.day=? GROUP BY 1""", (day,))]

    def add_private_usage(self, day, account, tokens):
        with self.connection() as db:
            db.execute("""INSERT INTO private_usage VALUES(?,?,?,1) ON CONFLICT(day,account_id)
                 DO UPDATE SET tokens=tokens+excluded.tokens,calls=calls+1""",(day,account,tokens))
            db.execute("DELETE FROM private_usage WHERE day<?", (day_key(now()-90*86400),))

    def record_decision_usage(self,scope,mode,*,input_other=0,input_cached=0,output=0,estimated=False,failed=False):
        with self.connection() as db:
            for key,value in {"calls":1,"input_other":input_other,"input_cached":input_cached,
                              "output":output,"estimated_calls":int(estimated),"failed":int(failed)}.items():
                if value:
                    self._count_event(db,scope,"decision_"+mode+"_"+key,int(value))

    def decision_usage(self):
        with self.connection() as db:
            result={}
            for r in db.execute("SELECT kind,SUM(n) n FROM daily_events WHERE day=? AND kind LIKE 'decision_%' GROUP BY kind",(day_key(),)):
                mode,key=r["kind"].removeprefix("decision_").split("_",1)
                result.setdefault(mode,{})[key]=r["n"]
        return result

    def event_count(self, scope: str, kind: str, n=1):
        with self.connection() as db:
            self._count_event(db, scope, kind, n)

    @staticmethod
    def _count_event(db, scope, kind, n):
        db.execute(
            "INSERT INTO daily_events VALUES(?,?,?,?) ON CONFLICT(day,scope,kind) DO UPDATE SET n=n+excluded.n",
            (day_key(), scope, kind, n),
        )

    def add_usage(
        self,
        day: str,
        module: str,
        provider: str,
        failed: bool,
        other: int,
        cached: int,
        output: int,
        estimated: bool,
        ms: int,
        private_account="",
    ):
        with self.connection() as db:
            db.execute(
                """INSERT INTO usage(day,module,provider,calls,failures,input_other,input_cached,output,estimated,elapsed_ms) VALUES(?,?,?,1,?,?,?,?,?,?)
              ON CONFLICT(day,module,provider) DO UPDATE SET calls=calls+1,failures=failures+excluded.failures,input_other=input_other+excluded.input_other,input_cached=input_cached+excluded.input_cached,output=output+excluded.output,estimated=estimated+excluded.estimated,elapsed_ms=elapsed_ms+excluded.elapsed_ms""",
                (
                    day,
                    module,
                    provider,
                    int(failed),
                    other,
                    cached,
                    output,
                    int(estimated),
                    ms,
                ),
            )
            if private_account:
                db.execute("""INSERT INTO private_usage VALUES(?,?,?,1)
                    ON CONFLICT(day,account_id) DO UPDATE SET tokens=tokens+excluded.tokens,calls=calls+1""",
                    (day,private_account,other+cached+output))

    def usage_today(self, day: str) -> dict:
        with self.connection() as db:
            rows = [
                dict(r)
                for r in db.execute(
                    "SELECT module,SUM(calls) calls,SUM(input_other+input_cached+output) tokens FROM usage WHERE day=? GROUP BY module",
                    (day,),
                )
            ]
            return {
                "tokens": sum(r["tokens"] for r in rows),
                "modules": {r["module"]: r["calls"] for r in rows},
                "module_tokens": {r["module"]: r["tokens"] for r in rows},
            }

    def usage_rows(self, days=15) -> list[dict]:
        today=day_key()
        since=(date.fromisoformat(today)-timedelta(days=days-1)).isoformat()
        with self.connection() as db:
            return [
                dict(r)
                for r in db.execute(
                    "SELECT * FROM usage WHERE day>=? AND day<=? ORDER BY day DESC,module,provider",
                    (since,today),
                )
            ]

    def totals(self) -> dict:
        with self.connection() as db:
            return {
                "sessions": db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0],
                "people": db.execute("SELECT COUNT(DISTINCT identity_id) FROM identity_memberships").fetchone()[0],
                "memberships": db.execute("SELECT COUNT(*) FROM people").fetchone()[0],
                "memories": {
                    r[0]: r[1]
                    for r in db.execute(
                        "SELECT state,COUNT(*) FROM memories GROUP BY state"
                    )
                },
                "styles": {
                    r[0]: r[1]
                    for r in db.execute(
                        "SELECT status,COUNT(*) FROM styles GROUP BY status"
                    )
                },
                "today": {
                    r[0]: r[1]
                    for r in db.execute(
                        "SELECT kind,SUM(n) FROM daily_events WHERE day=? GROUP BY kind",
                        (day_key(),),
                    )
                },
                "pending_memory": db.execute(
                    "SELECT COUNT(*) FROM messages WHERE memory_done=0"
                ).fetchone()[0],
                "pending_style": db.execute(
                    "SELECT COUNT(*) FROM messages WHERE style_done=0 AND bot=0"
                ).fetchone()[0],
            }
