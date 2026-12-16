"""Exercise synthetic legacy structures with the R5-A test fixture against either tree."""
import json
import sqlite3
from contextlib import closing

from test_store_replay import StoreTests, Store, message, fact, digest


def verify_upgrade(version: int) -> None:
    case = StoreTests()
    case.setUp()
    try:
        store = case.store
        row = store.ingest(case.meta, message(), count_received=True)
        store.manual_memory(fact(row))
        with store.connection() as db:
            db.execute("DROP TABLE chat_assets")
            if version < 6:
                for col in ("card_json", "first_impression", "history_json", "pending_json",
                            "processed_sources", "last_auto_at", "last_attempt_at", "versions_json"):
                    db.execute("ALTER TABLE identity_profiles DROP COLUMN " + col)
            if version < 5:
                db.execute("DROP TABLE observed_group_names")
            if version < 4:
                for t in ("identity_bindings", "identity_memberships", "identity_profiles",
                          "identity_relationships", "person_identities"):
                    db.execute("DROP TABLE " + t)
            if version < 3:
                for col in ("interactions", "last_interaction", "familiarity_override",
                            "habit_opt_in", "habit_since"):
                    db.execute("ALTER TABLE people DROP COLUMN " + col)
            if version < 2:
                db.execute("ALTER TABLE messages DROP COLUMN identity_refs")
                db.execute("DROP TABLE person_aliases")
                db.execute("DROP TABLE memory_people")
                db.execute("DROP INDEX mem_scoped_id")
            db.execute(f"PRAGMA user_version={version}")
        before = case.state(version=version)
        upgraded = Store(case.path)
        case.assertEqual(upgraded.context(case.scope, 10)[0]["text"], row["text"])
        case.assertEqual(upgraded.list_memories(case.scope)[0]["participant_refs"], [row["ref"]])
        after = case.state()
        with upgraded.connection() as db:
            case.assertEqual([r[0] for r in db.execute("PRAGMA integrity_check")], ["ok"])
        snapshot, = case.path.parent.glob("upgrade_backups/*/*.sqlite3")
        case.assertEqual(case.state(snapshot, version), before)
        with closing(sqlite3.connect(snapshot)) as src, closing(sqlite3.connect(case.path)) as dst:
            src.backup(dst)
            for database in (src, dst):
                case.assertEqual(database.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
        case.assertEqual(case.state(version=version), before)
        Store(case.path)
        case.assertEqual(case.state(), after)
        print(json.dumps([version, digest(before), digest(after), after["schema"]]))
    finally:
        case.doCleanups()


if __name__ == "__main__":
    for version in range(1, 7):
        verify_upgrade(version)
