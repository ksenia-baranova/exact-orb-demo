"""Verify the change-local DDL in disposable databases, never application data."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory


def main() -> None:
    ddl_path = Path(__file__).with_name("storage_schema.sql")
    ddl = ddl_path.read_bytes()
    checks: list[str] = []

    def insert(db: sqlite3.Connection, table: str, values: dict) -> None:
        columns = ",".join(values)
        placeholders = ",".join("?" for _ in values)
        db.execute(f"INSERT INTO {table} ({columns}) VALUES ({placeholders})", tuple(values.values()))

    with TemporaryDirectory(prefix="interpretation-schema-") as temporary:
        database_path = Path(temporary) / "schema.sqlite"
        db = sqlite3.connect(database_path)
        db.executescript("CREATE TABLE schema_migrations(component TEXT, version INTEGER, PRIMARY KEY(component,version)); INSERT INTO schema_migrations VALUES('session',1);")
        db.executescript(ddl.decode("utf-8"))

        def verify(name: str, condition: bool) -> None:
            if not condition:
                raise AssertionError(name)
            checks.append(name)

        def rejects(name: str, action, connection=None) -> None:
            target = db if connection is None else connection
            target.execute("SAVEPOINT negative_control")
            try:
                action()
            except sqlite3.IntegrityError:
                checks.append(name)
            else:
                raise AssertionError(name)
            finally:
                target.execute("ROLLBACK TO negative_control")
                target.execute("RELEASE negative_control")

        shape = [(row[1], row[2], row[3], row[5]) for row in db.execute("PRAGMA table_info(schema_migrations)")]
        verify("existing ledger shape", shape == [("component", "TEXT", 0, 1), ("version", "INTEGER", 0, 2)])
        verify("component versions preserve session", set(db.execute("SELECT component,version FROM schema_migrations")) == {("session", 1), ("prompt_registry", 1), ("interpretation", 1), ("admission", 1)})

        insert(db, "prompts", {"prompt_id": "aspect", "created_at_us": 1})
        texts = [f"id: aspect\nmax_tokens: 3000\n\nRecipe body {number}" for number in (1, 2, 3)]
        versions = [hashlib.sha256(text.encode("utf-8")).hexdigest() for text in texts]
        for version, text in zip(versions[:2], texts[:2]):
            insert(db, "prompt_versions", {"prompt_id": "aspect", "recipe_version": version, "recipe_text": text, "created_at_us": 2})
        verify("two published versions coexist", db.execute("SELECT count(*) FROM prompt_versions").fetchone()[0] == 2)
        rejects("published version cannot be updated", lambda: db.execute("UPDATE prompt_versions SET recipe_text='changed' WHERE recipe_version=?", (versions[0],)))
        rejects("unused published version cannot be deleted", lambda: db.execute("DELETE FROM prompt_versions WHERE recipe_version=?", (versions[1],)))
        rejects("REPLACE cannot overwrite version", lambda: db.execute("INSERT OR REPLACE INTO prompt_versions VALUES(?,?,?,?)", ("aspect", versions[0], "changed", 3)))
        rejects("duplicate version rejected", lambda: insert(db, "prompt_versions", {"prompt_id": "aspect", "recipe_version": versions[0], "recipe_text": texts[0], "created_at_us": 3}))
        rejects("orphan prompt version rejected", lambda: insert(db, "prompt_versions", {"prompt_id": "missing", "recipe_version": versions[0], "recipe_text": texts[0], "created_at_us": 3}))
        rejects("invalid hash identifier shape rejected", lambda: insert(db, "prompt_versions", {"prompt_id": "aspect", "recipe_version": "v1", "recipe_text": texts[0], "created_at_us": 3}))

        subject = '{"from":"jupiter","to":"sun","type":"trine"}'
        operation = dict(operation_id="o1", chart_id="chart1", request_type="natal_aspect", subject_ref=subject, initiator_request_id="r1", run_id="run1", state="active", created_at_us=10)
        insert(db, "interpretation_operations", operation)
        rejects("partial prompt binding rejected", lambda: db.execute("UPDATE interpretation_operations SET prompt_id='aspect' WHERE operation_id='o1'"))
        rejects("missing prompt version rejected", lambda: db.execute("UPDATE interpretation_operations SET prompt_id='aspect',recipe_version=? WHERE operation_id='o1'", ("f" * 64,)))
        db.execute("UPDATE interpretation_operations SET prompt_id='aspect',recipe_version=? WHERE operation_id='o1'", (versions[0],))
        checks.append("operation pins existing version")
        rejects("operation cannot change pinned version", lambda: db.execute("UPDATE interpretation_operations SET recipe_version=? WHERE operation_id='o1'", (versions[1],)))
        rejects("operation cannot clear pinned version", lambda: db.execute("UPDATE interpretation_operations SET prompt_id=NULL,recipe_version=NULL WHERE operation_id='o1'"))

        attempt = dict(operation_id="o1", attempt_no=1, prompt_id="aspect", recipe_version=versions[0], requested_model="model", response_model="model", max_tokens=3000, gateway_state="response", outcome="pending", created_at_us=10, dispatched_at_us=11, response_received_at_us=12, tokens_in=0, tokens_out=None, cost_usd="0.0001234567890123456789")
        insert(db, "interpretation_attempts", attempt)
        rejects("second attempt cannot switch version", lambda: insert(db, "interpretation_attempts", {**attempt, "attempt_no": 2, "recipe_version": versions[1]}))
        insert(db, "interpretation_attempts", {**attempt, "attempt_no": 2, "tokens_out": 0, "cost_usd": None})
        checks.append("both attempts retain one version with null and zero")
        rejects("third attempt rejected", lambda: insert(db, "interpretation_attempts", {**attempt, "attempt_no": 3}))
        rejects("orphan attempt rejected", lambda: insert(db, "interpretation_attempts", {**attempt, "operation_id": "missing"}))
        for price in ("-1", "NaN", "1e-3", "01", "1..2", "", " 1"):
            rejects(f"invalid decimal rejected: {price!r}", lambda price=price: db.execute("UPDATE interpretation_attempts SET cost_usd=? WHERE operation_id='o1' AND attempt_no=1", (price,)))
        rejects("negative tokens rejected", lambda: db.execute("UPDATE interpretation_attempts SET tokens_out=-1 WHERE operation_id='o1' AND attempt_no=1"))
        rejects("fractional tokens rejected", lambda: db.execute("UPDATE interpretation_attempts SET tokens_out=1.5 WHERE operation_id='o1' AND attempt_no=1"))
        rejects("wrong max_tokens rejected", lambda: db.execute("UPDATE interpretation_attempts SET max_tokens=2000 WHERE operation_id='o1' AND attempt_no=1"))

        ready = dict(chart_id="chart1", request_type="natal_aspect", subject_ref=subject, text="Original text", source_operation_id="o1", source_attempt_no=1, prompt_id="aspect", recipe_version=versions[0], model="model", generated_at_us=12, stored_at_us=13, tokens_in=0, tokens_out=None, cost_usd=attempt["cost_usd"])
        insert(db, "interpretations", ready)
        insert(db, "interpretation_operations", {**operation, "operation_id": "o2", "chart_id": "chart2", "initiator_request_id": "r2", "prompt_id": "aspect", "recipe_version": versions[1]})
        insert(db, "interpretation_attempts", {**attempt, "operation_id": "o2", "recipe_version": versions[1]})
        rejects("ready metadata must match source attempt version", lambda: insert(db, "interpretations", {**ready, "chart_id": "chart2", "source_operation_id": "o2"}))
        rejects("new version does not create second ready record for same key", lambda: insert(db, "interpretations", {**ready, "source_operation_id": "o2", "recipe_version": versions[1]}))
        insert(db, "interpretations", {**ready, "chart_id": "chart2", "source_operation_id": "o2", "recipe_version": versions[1]})
        checks.append("new operation and new subject may use new version")

        insert(db, "prompt_versions", {"prompt_id": "aspect", "recipe_version": versions[2], "recipe_text": texts[2], "created_at_us": 20})
        verify("publication preserves original ready snapshot", db.execute("SELECT text,recipe_version,tokens_out,cost_usd FROM interpretations WHERE chart_id='chart1'").fetchone() == (ready["text"], versions[0], None, attempt["cost_usd"]))
        reservation = dict(reservation_id="reserve1", operation_id="o1", attempt_no=1, budget_subject_id="budget1", reserved_cost_usd="0.1", state="committed", created_at_us=10, lease_expires_at_us=30, settled_at_us=13)
        insert(db, "admission_reservations", reservation)
        rejects("duplicate reservation rejected", lambda: insert(db, "admission_reservations", {**reservation, "reservation_id": "duplicate"}))
        rejects("invalid lease rejected", lambda: insert(db, "admission_reservations", {**reservation, "reservation_id": "bad-lease", "attempt_no": 2, "lease_expires_at_us": 10}))

        insert(db, "interpretation_operations", {**operation, "operation_id": "o3", "chart_id": "chart3", "prompt_id": "aspect", "recipe_version": versions[1]})
        insert(db, "interpretation_attempts", {**attempt, "operation_id": "o3", "recipe_version": versions[1]})
        db.commit()
        db.execute("BEGIN")
        insert(db, "interpretations", {**ready, "chart_id": "chart3", "source_operation_id": "o3", "recipe_version": versions[1]})
        db.rollback()
        verify("text rollback preserves accounted attempt", db.execute("SELECT cost_usd FROM interpretation_attempts WHERE operation_id='o3'").fetchone()[0] == attempt["cost_usd"] and db.execute("SELECT count(*) FROM interpretations WHERE chart_id='chart3'").fetchone()[0] == 0)
        db.execute("UPDATE interpretation_operations SET state='cancelled',finished_at_us=20 WHERE operation_id='o3'")
        db.execute("UPDATE interpretation_attempts SET outcome='cancelled' WHERE operation_id='o3'")
        verify("cancellation preserves prompt reference and cost", db.execute("SELECT recipe_version,cost_usd FROM interpretation_attempts WHERE operation_id='o3'").fetchone() == (versions[1], attempt["cost_usd"]))
        foreign_keys = [row for table in ("prompts", "prompt_versions", "interpretation_operations", "interpretation_attempts", "interpretations", "admission_reservations") for row in db.execute(f"PRAGMA foreign_key_list({table})")]
        verify("no chart/session FK or cascade", all(row[2] not in ("session_states", "session_charts") and row[6] != "CASCADE" for row in foreign_keys))
        verify("foreign key and integrity checks", not list(db.execute("PRAGMA foreign_key_check")) and db.execute("PRAGMA integrity_check").fetchone()[0] == "ok")
        db.commit()

        broken = sqlite3.connect(Path(temporary) / "guard-mutation.sqlite")
        db.backup(broken)
        broken.execute("DROP TRIGGER prompt_versions_no_update")
        try:
            rejects("published version cannot be updated", lambda: broken.execute("UPDATE prompt_versions SET recipe_text='changed' WHERE recipe_version=?", (versions[2],)), connection=broken)
        except AssertionError:
            checks.append("same immutability check fails after isolated guard removal")
        else:
            raise AssertionError("immutability check did not detect removed guard")
        broken.close()
        db.close()

        db = sqlite3.connect(database_path)
        verify("reopen preserves all version contents", list(db.execute("SELECT recipe_version,recipe_text FROM prompt_versions ORDER BY recipe_version")) == sorted(zip(versions, texts)))
        verify("reopen preserves exact original snapshot", db.execute("SELECT text,recipe_version,tokens_in,tokens_out,cost_usd FROM interpretations WHERE chart_id='chart1'").fetchone() == (ready["text"], versions[0], 0, None, attempt["cost_usd"]))
        verify("reopen distinguishes null from zero", db.execute("SELECT tokens_out,cost_usd FROM interpretation_attempts WHERE operation_id='o1' AND attempt_no=2").fetchone() == (0, None))
        db.close()

    print(json.dumps({"status": "PASS", "checks": len(checks), "python": sys.version.split()[0], "sqlite": sqlite3.sqlite_version, "ddl_sha256": hashlib.sha256(ddl).hexdigest(), "passed_checks": checks, "scope": "DDL only; registry loading, prompt parsing and service runtime NOT_RUN"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
