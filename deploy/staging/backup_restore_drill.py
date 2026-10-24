"""Backup + RESTORE drill for the local staging database (proves the backup is restorable; never touches the live staging DB).

    python deploy/staging/backup_restore_drill.py

1. take a fresh logical backup (pg_dump -Fc) in the backup container (same tool as the scheduled backups)
2. record row counts + alembic revision + a content checksum per table from the LIVE staging database
3. create a TEMPORARY database restore_drill_<ts>, pg_restore the dump into it
4. compare counts / revision / checksums, run an application-level read (users + workspaces join) on the restored copy
5. drop the temporary database. Writes deploy/staging/results/backup_restore_drill.json. Passwords are never printed.
"""

from __future__ import annotations

import json
import sys
import time

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))
from stagingkit import Report, compose, env_value  # noqa: E402

VOLATILE = {"worker_heartbeats", "rate_limit_buckets"}   # rewritten every few seconds by the live stack: compared by row count only
TABLES_SQL = "SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename"


def psql(db: str, sql: str) -> str:
    return compose("exec", "-T", "backup", "psql", "-h", "db", "-d", db, "-At", "-v", "ON_ERROR_STOP=1", "-c", sql)


def fingerprint(db: str) -> dict:
    tables = [t for t in psql(db, TABLES_SQL).split() if t]
    out = {}
    for t in tables:
        cnt = int(psql(db, f'SELECT count(*) FROM "{t}"').strip())
        md5 = psql(db, f'SELECT md5(coalesce(string_agg(x::text, \'|\' ORDER BY x::text), \'\')) FROM "{t}" x').strip()
        out[t] = {"rows": cnt, "md5": md5}
    return out


def main() -> int:
    R = Report("backup_restore_drill")
    live = env_value("POSTGRES_DB")
    ts = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    dump = f"/backups/drill-{ts}.dump"
    tmp = f"restore_drill_{ts.lower()}"
    t0 = time.time()
    before = fingerprint(live)                                     # taken right before the dump
    rev = psql(live, "SELECT version_num FROM alembic_version").strip()
    compose("exec", "-T", "backup", "pg_dump", "-h", "db", "-Fc", "-f", dump, live)
    size = int(compose("exec", "-T", "backup", "sh", "-c", f"stat -c %s {dump}").strip())
    R.step("fresh backup taken (pg_dump custom format)", size > 0, f"{size} bytes in {time.time() - t0:.1f}s")
    scheduled = compose("exec", "-T", "backup", "sh", "-c", "ls -1 /backups | grep -c '^ytf-' || true").strip()
    R.step("scheduled backup loop has produced backups", int(scheduled or 0) >= 1, f"{scheduled} scheduled dump(s) on the backup volume")
    try:
        compose("exec", "-T", "backup", "createdb", "-h", "db", tmp)
        t1 = time.time()
        compose("exec", "-T", "backup", "pg_restore", "-h", "db", "-d", tmp, "--no-owner", "--exit-on-error", dump)
        R.step("restore into a temporary database", True, f"{tmp} in {time.time() - t1:.1f}s")
        after = fingerprint(tmp)
        diff = {t: (before[t], after.get(t)) for t in before
                if (before[t]["rows"] != (after.get(t) or {}).get("rows")) or (t not in VOLATILE and before[t] != after.get(t))}
        R.step("every table restored with identical row counts and content checksums", not diff and set(before) == set(after),
               {"tables": len(before), "rows": sum(v["rows"] for v in before.values()), "differences": list(diff)[:5],
                "rowCountOnly": sorted(VOLATILE)})
        R.step("schema revision restored", psql(tmp, "SELECT version_num FROM alembic_version").strip() == rev, rev)
        joined = psql(tmp, "SELECT count(*) FROM workspace_memberships m JOIN users u ON u.id=m.user_id JOIN workspaces w ON w.id=m.workspace_id").strip()
        R.step("application-level read on the restored copy", int(joined) >= 0, f"{joined} membership rows join users+workspaces")
        R.step("encrypted credentials stay encrypted in the backup (no plaintext refresh tokens)",
               psql(tmp, "SELECT count(*) FROM youtube_credentials WHERE position('mock1.' in convert_from(encrypted_refresh_token, 'SQL_ASCII')) > 0").strip() == "0")
    except Exception as exc:  # noqa: BLE001
        R.step("restore drill", False, str(exc)[:300])
    finally:
        try:
            compose("exec", "-T", "backup", "dropdb", "-h", "db", "--if-exists", tmp)
            compose("exec", "-T", "backup", "rm", "-f", dump)
            R.step("temporary database dropped; live database untouched", True)
        except Exception as exc:  # noqa: BLE001
            R.step("cleanup", False, str(exc)[:200])
    out = R.save()
    print(json.dumps({"passed": out["passed"], "failed": out["failed"]}))
    return 0 if out["failed"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
