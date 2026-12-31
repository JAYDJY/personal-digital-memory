"""只在私有临时副本试迁移，不访问授权来源、版本仓或远端，仅输出汇总。"""
from contextlib import closing
from pathlib import Path
import argparse
import json
import sqlite3
import sys
import tempfile

sys.path.insert(0,str(Path(__file__).resolve().parents[1] / "Backend"))
import collector
import cloud_archive


def summarize(conn):
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    def count(table, predicate="1"):
        if table not in tables:
            return 0
        return conn.execute(f"SELECT count(*) FROM {table} WHERE {predicate}").fetchone()[0]
    return dict(index=count("events"), versions=count("file_versions"),copies=count("cloud_archives"),
                verified=count("cloud_archives","verified=1"),
                pending=count("cloud_archive_queue","status IN ('queued','uploading')"),
                exports_to_recheck=count("events","source IN ('wechat','documents') AND COALESCE(record_fingerprint,'') NOT LIKE 'v81:%'"))


def trial(source):
    with tempfile.TemporaryDirectory(prefix="upgrade-test-") as tmp:
        backup=Path(tmp)/"old.db"
        with closing(sqlite3.connect(source.resolve().as_uri()+"?mode=ro",uri=True)) as live, closing(sqlite3.connect(backup)) as old:
            live.backup(old)
            before=summarize(old)
            print(json.dumps({"before":before}),flush=True)
            with closing(sqlite3.connect(Path(tmp)/"test.db")) as copy:
                old.backup(copy)
                def migrate():
                    with copy:
                        collector._init_db(copy)
                        cloud_archive._init_cloud_db(copy)
                    assert copy.execute("PRAGMA quick_check").fetchone()[0]=="ok"
                    return summarize(copy)
                after=migrate()
                assert after==migrate()
                for key in ("index","versions","copies"):
                    assert before[key]==after[key]
                old.backup(copy)
                assert before==summarize(copy)
                assert after==migrate()
                print(json.dumps({"after":after,"idempotent":True,"rollback":True,"repeat":True}))


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database",type=Path)
    trial(parser.parse_args().database)
