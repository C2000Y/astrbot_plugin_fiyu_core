"""Offline cross-package acceptance. Run only with trusted local release ZIPs."""
from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import zipfile
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = "astrbot_plugin_fiyu_core"
AT = 1_795_600_000


def checks(db: sqlite3.Connection) -> None:
    for pragma in ("quick_check", "integrity_check"):
        assert [row[0] for row in db.execute(f"PRAGMA {pragma}")] == ["ok"]
    assert not db.execute("PRAGMA foreign_key_check").fetchall()


def hashes(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob("*") if p.is_file()}


def seed(engine, meta: dict) -> None:
    from astrbot_plugin_fiyu_core.core.util import day_key

    cfg = engine.config.snapshot()
    cfg["access"].update(mode="observe", allowed_groups=["g1"],
                         private_enabled=True, private_users=["anon"])
    engine.config.save(cfg, engine.config.revision())
    store = engine.store
    scope = meta["scope"]
    row = store.ingest(meta, dict(ext_id="first", uid="anon", name="Synthetic",
                                  text="hello", ts=AT, bot=False))
    store.event_count(scope, "received")
    store.add_usage(day_key(), "reply", "fixture", False, 123, 45, 67, False, 10)
    store.manual_memory(dict(
        scope=scope, subject=row["ref"], kind="core", topic_key="test", title="test",
        full_text="test", gist="hello", trace="test", importance=70, confidence=.92,
        pinned=True, participant_refs=[row["ref"]], source_ids=[row["seq"]],
        evidence=[{"n": row["seq"], "speaker": row["ref"], "text": "hello"}],
        created=AT, valid_until=None,
    ))
    ledger = engine.media.ledger
    key = ledger.reserve(day_key(), "image", "fixture", scope, 2, (2, 2))
    ledger.finish(day_key(), key, 2, "success", 1, False)
    item = SimpleNamespace(asset_id="img", message=row["seq"], sender="anon", timestamp=AT)
    engine.history.index(scope, item, "image")
    engine.history.directory.mkdir(exist_ok=True)
    (engine.history.directory / "fixture.bin").write_bytes(b"synthetic")
    engine.history.update(scope, "img", caption="书架", observation_type="vision")


async def dota_check(engine, mode: str) -> dict:
    from test_core import fixture, public_fixture, weekly_fixture
    from astrbot_plugin_fiyu_core.core.dota import (
        HERO_LIST_URL, PUBLIC_STATS_URL, STATS_URL, WEEKLY_STATS_URL,
    )

    service = engine._get_dota()
    cfg = engine.config.snapshot()["dota"]

    async def request(url, cfg):
        return {
            HERO_LIST_URL: {"result": {"data": {"heroes": fixture()["heroes"]}}},
            PUBLIC_STATS_URL: public_fixture(shift=20 if mode == "append" else 0)["hero_stats"],
            WEEKLY_STATS_URL: {"heroes": weekly_fixture()["hero_stats"]},
            STATS_URL: fixture(),
        }[url]

    manual_url = "https://example.invalid/synthetic-reservation"
    service._request = request
    if mode in ("seed", "append"):
        await service.sync(cfg, force=True)
        service.quota.reserve(cfg, manual_url)
    ranking = await service.stats(cfg, "ranking", limit=3)
    updated = mode in ("append", "read_new")
    assert ranking["ranking"][0]["win_rate_pct"] == (58 if updated else 56)
    with closing(sqlite3.connect(service.quota.path)) as db:
        checks(db)
        # A mocked sync still reserves a real local quota entry. Keep the
        # explicit synthetic reservation separate and verify both paths.
        entries = db.execute("SELECT * FROM requests ORDER BY rowid").fetchall()
        rows = [entry for entry in entries if entry[2] == PUBLIC_STATS_URL]
        assert entries == [(AT, 0, PUBLIC_STATS_URL), (AT, 0, manual_url)] * (2 if updated else 1)
        assert len(rows) == (2 if updated else 1)
    return dict(ranking=ranking, quota=entries)


async def inspect_data(data: Path, mode: str) -> dict:
    from test_core import FakeHost, LOGGER
    from astrbot_plugin_fiyu_core.core.engine import Engine
    from astrbot_plugin_fiyu_core.core.util import scope_key

    engine = Engine(data, FakeHost(), LOGGER)
    if mode == "fresh":
        for _ in range(3):
            await engine.start()
            tasks = set(engine.tasks)
            assert engine.running and len(tasks) == 4
            await engine.stop()
            assert all(t.done() for t in tasks)
            assert not (engine.tasks or engine.running or engine.states or engine.media_jobs.active)
        with engine.store.connection() as db:
            checks(db)
            assert db.execute("PRAGMA user_version").fetchone()[0] == 7
        return {}

    scope = scope_key("fixture", "group", "g1", "fixture")
    meta = dict(scope=scope, platform="qq_official", platform_id="fixture", kind="group",
                location="g1", persona="fixture", umo="fixture:GroupMessage:g1")
    store = engine.store
    if mode == "seed":
        seed(engine, meta)
    elif mode == "append":
        store.ingest(meta, dict(ext_id="next", uid="anon", name="Synthetic", text="next",
                                ts=AT + 1, bot=False), count_received=True)
    config = engine.config.snapshot()
    assert config["access"]["allowed_groups"] == ["g1"]
    assert store.person(scope, "anon")
    n = 2 if mode in ("append", "read_new") else 1
    assert len(store.context(scope, 10)) == n
    assert store.totals()["today"]["received"] == n
    result = dict(config=config, dota=await dota_check(engine, mode),
                  media=engine.media.ledger.overview(1))
    with store.connection() as db:
        checks(db)
        assert db.execute("PRAGMA user_version").fetchone()[0] == 7
        result["schema"] = list(map(tuple, db.execute(
            "SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name"
        )))
        for table in ("sessions", "messages", "people", "person_aliases", "person_identities",
                      "identity_memberships", "memories", "daily_events", "usage", "kv", "chat_assets"):
            result[table] = list(map(tuple, db.execute(f"SELECT * FROM {table} ORDER BY rowid")))
            assert result[table], table
    result["files"] = {k: v for k, v in hashes(data).items() if k.endswith((".json", ".bin"))}
    return result


def verify(old: Path, new: Path, root: Path, *, s1=False) -> None:
    for archive, name in ((old, "old"), (new, "rc")):
        with zipfile.ZipFile(archive) as z:
            assert z.testzip() is None
            z.extractall(root / name)

    def run(name, mode, data="data"):
        return subprocess.check_output(
            [sys.executable, "-I", "-B", __file__, "--inspect", str(root / data), mode, *(["--s1"] if s1 else [])],
            cwd=root / name,
        )

    run("rc", "fresh", "fresh")
    before = run("old", "seed")
    shutil.copytree(root / "data", root / "backup")
    assert before == run("rc", "read")
    after = run("rc", "append")
    assert before != after and after == run("old", "read_new")
    shutil.copytree(root / "backup", root / "restored")
    assert hashes(root / "backup") == hashes(root / "restored")
    assert before == run("old", "read", "restored")
    print("OK fresh x3, upgrade, append, old reader, full restore, SQLite checks")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Enable assertions")
    if sys.argv[1] == "--inspect":
        sys.path[:0] = [str(Path.cwd()), str(Path(__file__).resolve().parent)]
        import astrbot_plugin_fiyu_core as plugin

        assert Path(plugin.__file__).parent == Path.cwd() / PACKAGE
        versions = ("0.3.14", "0.3.15") if sys.argv[4:] == ["--s1"] else ("0.3.13", "0.3.14")
        assert plugin.__version__ == versions[0 if Path.cwd().name == "old" else 1]
        with patch("time.time", return_value=AT), patch(
            "aiohttp.ClientSession", side_effect=AssertionError("offline")
        ):
            print(json.dumps(asyncio.run(inspect_data(Path(sys.argv[2]), sys.argv[3])), sort_keys=True))
    else:
        with tempfile.TemporaryDirectory() as work:
            verify(Path(sys.argv[1]), Path(sys.argv[2]), Path(work), s1=sys.argv[3:] == ["--s1"])
