"""Scope-bound retained chat and attachments. Archiving never invokes a model."""
from __future__ import annotations

import asyncio
import hashlib
import time
from dataclasses import dataclass
from pathlib import Path

from .dashscope_media import read_media
from .local_media import checked_path
from .diagnostics import emit_ingress
from .util import clean, now, parse_time, stamp


@dataclass(frozen=True)
class LocalImage:
    path: str

    async def convert_to_file_path(self):
        return self.path


class ChatHistory:
    def __init__(self, store, log=None):
        self.store = store
        self.log = log
        self.directory = store.path.parent / "chat_media"
        self.slots = asyncio.Semaphore(2)

    def index(self, scope, item, kind):
        with self.store.connection() as db:
            db.execute("""INSERT OR IGNORE INTO chat_assets
                (scope,asset_id,message,uid,source,kind,ts) VALUES(?,?,?,?,?,?,?)""",
                (scope, item.asset_id, item.message, item.sender,
                 getattr(item, "source", item.sender), kind, item.timestamp))

    async def index_for_chat(self, scope: str, item, kind: str, *,
                             caption: str | None = None, observation_type: str | None = None) -> bool:
        """Project one authorized attachment into history without gating the live turn."""
        stage = "ingress" if caption is None else "reply"
        try:
            await asyncio.to_thread(self.index, scope, item, kind)
        except Exception as exc:
            self._write_failed("asset_index_failed", scope, item.asset_id, item.message, kind, stage, exc)
            return False
        if caption is None:
            return True
        return await self._save_caption(scope, item.asset_id, item.message, kind, stage, caption,
                                        observation_type, status="understood")

    async def save_vision(self, scope: str, descriptions: list[dict], *, stage: str) -> None:
        """Update existing rows only. An individual failure must not hide other results."""
        for item in descriptions:
            await self._save_caption(scope, item["asset_id"], item["message"], "image", stage,
                                     item["description"], "vision")

    async def _save_caption(self, scope, asset_id, message, kind, stage, caption,
                            observation_type, *, status=None):
        try:
            # Image availability is owned by the archive task, independently of recognition.
            await asyncio.to_thread(self.update, scope, asset_id, caption=caption,
                                    status=status, observation_type=observation_type)
        except Exception as exc:
            self._write_failed("asset_caption_failed", scope, asset_id, message, kind, stage, exc)
            return False
        return True

    def _write_failed(self, code, scope, asset_id, message, kind, stage, exc):
        if self.log:
            emit_ingress(self.log, "MEDIA", code, "WARNING", scope=scope, stage=stage,
                         media_type=kind, asset_ids=[asset_id], turn_id=message,
                         exception=type(exc).__name__)

    def update(self, scope, asset_id, *, caption=None, path=None, size=0, status=None, observation_type=None):
        with self.store.connection() as db:
            db.execute("""UPDATE chat_assets SET caption=COALESCE(?,caption),path=COALESCE(?,path),
                size=CASE WHEN ? IS NULL THEN size ELSE ? END,status=COALESCE(?,status),
                observation_type=COALESCE(?,observation_type)
                WHERE scope=? AND asset_id=?""",
                (clean(caption, 4000) if caption else None, path, path, size, status, observation_type, scope, asset_id))

    async def capture_image(self, host, scope, item, cfg, *, eligible=None):
        await asyncio.to_thread(self.index, scope, item, "image")
        started = time.monotonic()
        download_start = None
        status = "failed"
        def record(code, outcome, **metrics):
            if self.log:
                self.log.emit("VISION", code, scope=scope, stage="ingress", source="archive",
                              status=outcome, asset_ids=[item.asset_id], **metrics)
        try:
            async with self.slots:
                if eligible and not await eligible():
                    status = "access_changed"
                    await asyncio.to_thread(self.update,scope,item.asset_id,status="unavailable")
                    return
                download_start = time.monotonic()
                path = await asyncio.wait_for(host.image_file(item.component), 12)
                record("image_download", "ok", elapsed_ms=round((time.monotonic() - download_start) * 1000))
                download_start = None
                data, mime = await asyncio.to_thread(read_media, path,
                    {"image/png", "image/jpeg", "image/webp", "image/gif"})
                if len(data) > 12 * 1024 * 1024:
                    raise ValueError("image too large")
                if eligible and not await eligible():
                    status = "access_changed"
                    await asyncio.to_thread(self.update,scope,item.asset_id,status="unavailable")
                    return
                def save():
                    with self.store.lock:
                        self.directory.mkdir(parents=True, exist_ok=True)
                        key = hashlib.sha256(data).hexdigest()
                        dest = self.directory / (key + {"image/png":".png", "image/jpeg":".jpg",
                            "image/webp":".webp", "image/gif":".gif"}[mime])
                        if not dest.is_file():
                            dest.write_bytes(data)
                        self.update(scope, item.asset_id, path=dest.name, size=len(data), status="available")
                await asyncio.to_thread(save)
                status = "available"
        except asyncio.CancelledError:
            status = "cancelled"
            raise
        except Exception as exc:
            status = "timeout" if isinstance(exc, asyncio.TimeoutError) else "failed"
            if download_start is not None:
                record("image_download", status, elapsed_ms=round((time.monotonic() - download_start) * 1000))
            await asyncio.to_thread(self.update, scope, item.asset_id, status="unavailable")
        finally:
            record("image_archive", status, elapsed_ms=round((time.monotonic() - started) * 1000))
        # Enforce the shared byte cap even during a burst of incoming images.
        await asyncio.to_thread(self.cleanup, cfg)

    def lookup(self, scope, asset_id, cfg):
        cutoff = now() - cfg["persona"]["raw_retention_days"] * 86400
        with self.store.connection() as db:
            row = db.execute("SELECT * FROM chat_assets WHERE scope=? AND asset_id=? AND ts>=?",
                             (scope, asset_id, cutoff)).fetchone()
        if not row:
            return None
        row = dict(row)
        path = self.directory / row["path"]
        row["file"] = ""
        if row["status"] == "available" and row["path"]:
            try:
                row["file"] = str(checked_path(path, (self.directory,)))
            except (OSError, ValueError):
                pass
        return row

    def search(self, scope, cfg, *, query="", who="", from_time="", to_time="",
               before=0, message_id=0, asset_id="", text_offset=0, limit=12):
        if not cfg["persona"]["history_enabled"]:
            return {"error": "聊天档案回查已关闭"}
        start, end = parse_time(from_time), parse_time(to_time)
        if (from_time and start is None) or (to_time and end is None):
            return {"error": "时间格式错误，请用 ISO 日期时间"}
        clauses, args = ["m.scope=?", "m.ts>=?", "COALESCE(p.blocked,0)=0"], [scope,
            max(start or 0, now() - cfg["persona"]["raw_retention_days"] * 86400)]
        if end is not None:
            clauses.append("m.ts<=?"); args.append(end)
        if query:
            clauses.append("instr(lower(m.text),lower(?))>0"); args.append(query)
        if who:
            clauses.append("(m.ref=? OR m.uid=? OR m.name=? OR p.display_name=?)")
            args.extend([who]*4)
        if before:
            clauses.append("m.seq<?"); args.append(before)
        if message_id:
            clauses.append("m.seq=?"); args.append(message_id)
        if asset_id:
            clauses.append("EXISTS (SELECT 1 FROM chat_assets a WHERE a.scope=m.scope AND a.message=m.seq AND a.asset_id=?)")
            args.append(asset_id)
        blocked = cfg["access"]["blocked_users"]
        if blocked:
            clauses.append("m.uid NOT IN (" + ",".join("?" for _ in blocked) + ")")
            args.extend(blocked)
        with self.store.connection() as db:
            rows = db.execute("""SELECT m.*,COALESCE(NULLIF(p.display_name,''),NULLIF(p.name,''),m.name) display
                FROM messages m LEFT JOIN people p ON p.scope=m.scope AND p.uid=m.uid WHERE """
                + " AND ".join(clauses) + " ORDER BY m.seq DESC LIMIT ?", (*args, min(20,limit)+1)).fetchall()
            more = len(rows)>limit
            rows=rows[:limit]
            output=[]
            for row in rows:
                assets=[]
                for a in db.execute("SELECT * FROM chat_assets WHERE scope=? AND message=?",(scope,row["seq"])):
                    if asset_id and a["asset_id"]!=asset_id:
                        continue
                    if a["source"] in blocked:
                        continue
                    denied=db.execute("SELECT blocked FROM people WHERE scope=? AND uid=?",(scope,a["source"])).fetchone()
                    if denied and denied[0]:
                        continue
                    width=800 if asset_id else 240
                    offset=text_offset if asset_id else 0
                    status = a["status"]
                    if a["kind"]=="image" and status=="available" and not (self.directory/a["path"]).is_file():
                        status="unavailable"
                    assets.append({"asset_id":a["asset_id"],"type":a["kind"],"status":status,
                                   "observation_type":a["observation_type"],
                                   "next_text_offset":offset+width if len(a["caption"])>offset+width else None,
                                   "observation":a["caption"][offset:offset+width] or {"audio":"[语音，未转写/未理解]","video":"[视频，未分析]"}.get(a["kind"],"[图片，未理解]")})
                width=800 if message_id and not asset_id else 400
                offset=text_offset if message_id and not asset_id else 0
                output.append({"message":row["seq"],"speaker":row["ref"],"name":row["display"],
                    "time":stamp(row["ts"]),"text":row["text"][offset:offset+width],
                    "next_text_offset":offset+width if len(row["text"])>offset+width else None,"assets":assets})
        return {"messages":list(reversed(output)),"next_before":rows[-1]["seq"] if more else None,
                "note":"仅当前会话保留档案。message_id展开正文，asset_id展开转写/观察，text_offset续读。图片按编号inspect_image，占位符不代表已理解；容量可能提前清理。"}

    def status(self, cfg):
        with self.store.connection() as db:
            r=db.execute("SELECT COUNT(*) FROM chat_assets").fetchone()
            size=db.execute("SELECT COALESCE(SUM(size),0) FROM (SELECT MAX(size) size FROM chat_assets WHERE path!='' GROUP BY path)").fetchone()[0]
            pending=[dict(r) for r in db.execute("""SELECT s.scope,s.kind,COUNT(m.seq) pending,MIN(m.ts) oldest
                FROM sessions s JOIN messages m ON m.scope=s.scope AND m.memory_done=0 AND m.bot=0
                GROUP BY s.scope""")]
            records=[dict(r) for r in db.execute("""SELECT s.scope,s.kind,COUNT(m.seq) records,MIN(m.ts) oldest
                FROM sessions s LEFT JOIN messages m ON m.scope=s.scope GROUP BY s.scope
                ORDER BY COUNT(m.seq) DESC,s.scope""")]
        return {"enabled":cfg["persona"]["history_enabled"],"days":cfg["persona"]["raw_retention_days"],
            "assets":r[0],"bytes":size,"cap_mb":cfg["persona"]["history_cache_mb"],"memory_pending":pending,"records":records}

    def cleanup(self, cfg):
        with self.store.lock:
            with self.store.connection() as db:
                total=db.execute("SELECT COALESCE(SUM(size),0) FROM (SELECT MAX(size) size FROM chat_assets WHERE path!='' GROUP BY path)").fetchone()[0]
                cap=cfg["persona"]["history_cache_mb"]*1024*1024
                for row in db.execute("SELECT path,MAX(size) size FROM chat_assets WHERE path!='' GROUP BY path ORDER BY MAX(ts)").fetchall():
                    if total<=cap:
                        break
                    (self.directory/row["path"]).unlink(missing_ok=True)
                    db.execute("UPDATE chat_assets SET path='',size=0,status='evicted' WHERE path=?",(row["path"],))
                    total-=row["size"]
                keep={r[0] for r in db.execute("SELECT path FROM chat_assets WHERE path!=''")}
            if self.directory.is_dir():
                for path in self.directory.iterdir():
                    if path.is_file() and path.name not in keep:
                        path.unlink(missing_ok=True)
