from copy import deepcopy
import json
from pathlib import Path
import shutil
import sys

import pytest

from change_orchestrator.contracts import ProcessError
from change_orchestrator.engine import Engine
from change_orchestrator import storage

pytestmark = pytest.mark.no_ephemeris_autoinit


def test_registration_visible_card_and_idempotent_result(sandbox):
    task = sandbox.create()
    path = sandbox.e.store.directory / "tasks" / (task + ".md")
    assert "**Статус:** NEW" in path.read_text(encoding="utf-8")
    run = sandbox.start(task)
    assert "**Статус:** IN_PROGRESS" in path.read_text(encoding="utf-8")
    sandbox.proofs(run)
    payload = sandbox.payload(run)
    first = sandbox.e.finish(payload, actor="operator")
    before = sandbox.e.store.journal.read_bytes()
    assert sandbox.e.finish(payload, actor="operator") == first
    assert sandbox.e.store.journal.read_bytes() == before
    assert "**Статус:** DONE" in path.read_text(encoding="utf-8")
    payload["summary"] += " changed"
    with pytest.raises(ProcessError, match="duplicate_conflict"):
        sandbox.e.finish(payload, actor="operator")


def test_intake_needs_explicit_confirmation_with_registered_human_lifecycle(sandbox):
    task = sandbox.create()
    run = sandbox.start(task)
    for spec in run["manifest"]["profile"]["checks"]:
        sandbox.e.attest(run["run_id"], spec["id"], {"type": "document", "path": "request.md", "selector": "whole"},
                         actor="recorder", detail="Inspected the criterion, with no Owner answer yet.")
    with pytest.raises(ProcessError, match="Owner must confirm intake"):
        sandbox.e.finish(sandbox.payload(run), actor="operator")
    ref = sandbox.decision("intake", "confirm")
    before = sandbox.e.store.journal.read_bytes()
    assert sandbox.decision("intake", "confirm") == ref
    assert sandbox.e.store.journal.read_bytes() == before
    events = sandbox.e.store.events()
    human = [r for r in events[-1]["state"]["runs"].values() if r["human"]][0]
    owner_task = human["task_id"]
    statuses = [event["state"]["tasks"][owner_task]["card"]["status"] for event in events if owner_task in event["state"]["tasks"]]
    assert statuses[0] == "NEW" and "IN_PROGRESS" in statuses and statuses[-1] == "DONE"
    assert human["provider"] is human["model"] is None and human["execution_kind"] == "decision-recording"
    sandbox.e.finish(sandbox.payload(run), actor="operator")


def test_stop_records_reason_and_resume_requires_a_new_run(sandbox):
    task = sandbox.create()
    first = sandbox.start(task)
    sandbox.e.stop(first["run_id"], actor="operator", code="tool_failure", detail="Tool unavailable")
    card = sandbox.e.status()["tasks"][task]["card"]
    assert card["status"] == "IN_PROGRESS" and card["resolution"] is None
    assert "Tool unavailable" in card["status_reason"]
    second = sandbox.start(task)
    assert first["run_id"] != second["run_id"]
    assert sandbox.e.status()["tasks"][task]["card"]["status_reason"] is None
    sandbox.proofs(second)
    sandbox.e.finish(sandbox.payload(second), actor="operator")


def test_unregistered_or_closed_run_cannot_execute(sandbox):
    task = sandbox.create()
    with pytest.raises(ProcessError, match="missing_input"):
        sandbox.e.start(task, actor="agent")
    sandbox.complete(task)
    with pytest.raises(ProcessError, match="stale_assignment"):
        sandbox.start(task)


def test_missing_status_and_projection_mismatch_block_before_execution(sandbox):
    task = sandbox.create()
    path = sandbox.e.store.directory / "tasks" / (task + ".md")
    original = path.read_text(encoding="utf-8")
    path.write_text(original.replace('"status": "NEW",', ""), encoding="utf-8")
    with pytest.raises(ProcessError, match="projection_mismatch"):
        sandbox.start(task)
    sandbox.e.recover()
    assert path.read_text(encoding="utf-8") == original
    sandbox.start(task)


def test_durable_event_recovers_after_projection_failure_without_duplicate(sandbox, monkeypatch):
    task = sandbox.create()
    run = sandbox.start(task)
    sandbox.proofs(run)
    payload = sandbox.payload(run)
    original = storage.atomic_write
    def fail(path, text):
        raise OSError("injected disk failure")
    monkeypatch.setattr(storage, "atomic_write", fail)
    with pytest.raises(OSError, match="injected disk"):
        sandbox.e.finish(payload, actor="operator")
    events = sandbox.e.store.journal.read_bytes()
    with pytest.raises(ProcessError, match="projection_mismatch"):
        sandbox.e.status()
    monkeypatch.setattr(storage, "atomic_write", original)
    result = sandbox.e.finish(payload, actor="operator")
    assert result["status"] == "DONE"
    assert sandbox.e.store.journal.read_bytes() == events
    assert sandbox.e.status()["tasks"][task]["card"]["status"] == "DONE"


def test_stale_revision_rejected_and_new_assignment_registered(sandbox):
    task = sandbox.create()
    run = sandbox.start(task)
    payload = sandbox.payload(run)
    sandbox.e.revise(task, sandbox.spec(), actor="operator")
    with pytest.raises(ProcessError, match="stale_assignment"):
        sandbox.e.finish(payload, actor="operator")
    second = sandbox.start(task)
    assert second["task_revision"] == 2


def test_actual_diff_and_role_boundaries_are_enforced(sandbox):
    spec = sandbox.spec(allow=["app.py"])
    task = sandbox.e.create(spec, actor="operator")
    run = sandbox.start(task)
    (sandbox.root / "app.py").write_text("value = 2\n", encoding="utf-8")
    payload = sandbox.payload(run)
    with pytest.raises(ProcessError, match="document role"):
        sandbox.e.finish(payload, actor="operator")
    payload["changed_paths"] = []
    with pytest.raises(ProcessError, match="invalid_diff"):
        sandbox.e.finish(payload, actor="operator")
    assert sandbox.e.status()["tasks"][task]["card"]["status"] == "IN_PROGRESS"


def test_forged_pass_and_missing_mandatory_check_are_rejected(sandbox):
    task = sandbox.create()
    run = sandbox.start(task)
    payload = sandbox.payload(run)
    with pytest.raises(ProcessError, match="missing_checks"):
        sandbox.e.finish(payload, actor="operator")
    payload["checks"] = [{"id": "manager-intake/criteria", "status": "PASS", "evidence_ref": "invented", "reason": None}]
    with pytest.raises(ProcessError, match="invalid_evidence"):
        sandbox.e.finish(payload, actor="operator")
    sandbox.proofs(run)
    sandbox.e.finish(sandbox.payload(run), actor="operator")


def test_real_command_failure_remains_fail(sandbox):
    spec = sandbox.spec(checks=[{"id": "manager-intake/criteria", "argv": ["{python}", "-c", "raise SystemExit(7)"]}])
    task = sandbox.e.create(spec, actor="operator")
    run = sandbox.start(task)
    outcome = sandbox.e.check(run["run_id"], "manager-intake/criteria", actor="operator")
    assert outcome["status"] == "FAIL"
    with pytest.raises(ProcessError, match="checks_not_passed"):
        sandbox.e.finish(sandbox.payload(run), actor="operator")


def test_evidence_file_tamper_is_detected(sandbox):
    task = sandbox.create()
    run = sandbox.start(task)
    sandbox.proofs(run)
    payload = sandbox.payload(run)
    evidence = sandbox.e.store.runtime / "evidence" / (payload["checks"][0]["evidence_ref"] + ".json")
    evidence.write_text("{}", encoding="utf-8")
    with pytest.raises(ProcessError, match="invalid_evidence"):
        sandbox.e.finish(payload, actor="operator")


def test_attempt_limit_and_changed_partial_work(sandbox):
    task = sandbox.create(max_attempts=1)
    run = sandbox.start(task)
    sandbox.e.stop(run["run_id"], actor="operator", code="other", detail="Checkpoint")
    with pytest.raises(ProcessError, match="attempt limit"):
        sandbox.start(task)


def test_journal_corruption_and_other_controller_are_blocked(sandbox, tmp_path):
    sandbox.create()
    other = tmp_path / "other"
    shutil.copytree(sandbox.root, other)
    with pytest.raises(ProcessError, match="wrong_controller"):
        Engine(other, sandbox.change, pilot=True).status()
    with sandbox.e.store.journal.open("a", encoding="utf-8") as stream:
        stream.write('{"partial":')
    with pytest.raises(ProcessError, match="corrupt_journal"):
        sandbox.e.status()


def test_lock_blocks_duplicate_step_without_partial_task(sandbox):
    sandbox.create()
    original = sandbox.e.store.journal.read_bytes()
    with sandbox.e.store.lock():
        with pytest.raises(ProcessError, match="busy"):
            sandbox.e.next(actor="other")
    assert sandbox.e.store.journal.read_bytes() == original


def test_registration_does_not_grant_workflow_control(sandbox):
    task = sandbox.create()
    sandbox.start(task)
    before = sandbox.e.store.journal.read_bytes()
    with pytest.raises(ProcessError, match="workflow control"):
        sandbox.e.next(actor="agent-manager")
    assert sandbox.e.store.journal.read_bytes() == before


def test_stop_records_unauthorized_partial_work_without_accepting_it(sandbox):
    task = sandbox.create()
    run = sandbox.start(task)
    (sandbox.root / "app.py").write_text("value = 8\n", encoding="utf-8")
    result = sandbox.e.stop(run["run_id"], actor="operator", code="tool_failure", detail="Unexpected command side effect")
    assert result["violations"] == ["app.py"]
    card = sandbox.e.status()["tasks"][task]["card"]
    assert card["status"] == "IN_PROGRESS" and card["resolution"] is None
    assert "unauthorized delta" in card["status_reason"]
    with pytest.raises(ProcessError, match="access_required"):
        sandbox.start(task)


def test_clean_windows_crlf_checkout_matches_the_git_candidate(sandbox):
    import subprocess
    subprocess.run(["git", "-C", str(sandbox.root), "config", "core.autocrlf", "true"], check=True)
    (sandbox.root / "app.py").write_bytes(b"value = 1\r\n")
    task = sandbox.create()
    run = sandbox.start(task)
    assert run["registered_delta"]["paths"] == []
    sandbox.proofs(run)
    sandbox.e.finish(sandbox.payload(run), actor="operator")
    sandbox.e.candidate(sandbox.sha, actor="operator")


def test_additional_evidence_requires_registration_in_the_current_run(sandbox):
    task = sandbox.create()
    first = sandbox.start(task)
    sandbox.proofs(first)
    other_ref = sandbox.payload(first)["checks"][0]["evidence_ref"]
    sandbox.e.stop(first["run_id"], actor="operator", code="tool_failure", detail="Restart required")
    run = sandbox.start(task)
    sandbox.proofs(run)
    payload = sandbox.payload(run)
    current_ref = payload["checks"][0]["evidence_ref"]
    for invalid in ("missing", other_ref):
        payload["evidence_refs"] = [current_ref, invalid]
        with pytest.raises(ProcessError, match="invalid_evidence"):
            sandbox.e.finish(payload, actor="operator")
    payload["evidence_refs"] = [current_ref]
    assert sandbox.e.finish(payload, actor="operator")["resolution"] == "done"


def test_additional_evidence_requires_current_snapshot_and_intact_file_even_if_blocked(sandbox):
    task = sandbox.e.create(sandbox.spec(allow=["notes.md"]), actor="operator")
    run = sandbox.start(task)
    sandbox.proofs(run)
    (sandbox.root / "notes.md").write_text("Updated after the check.\n", encoding="utf-8")
    payload = sandbox.payload(run, resolution=None, outcome="blocked")
    payload["blocker"] = {"code": "tool_failure", "detail": "Run interrupted"}
    payload["evidence_refs"] = [payload["checks"][0]["evidence_ref"]]
    payload["checks"] = []
    with pytest.raises(ProcessError, match="stale_evidence"):
        sandbox.e.finish(payload, actor="operator")

    sandbox.proofs(run)
    ref = sandbox.payload(run)["checks"][0]["evidence_ref"]
    payload["evidence_refs"] = [ref]
    evidence = sandbox.e.store.runtime / "evidence" / (ref + ".json")
    original = evidence.read_bytes()
    evidence.write_text("{}", encoding="utf-8")
    with pytest.raises(ProcessError, match="invalid_evidence"):
        sandbox.e.finish(payload, actor="operator")
    evidence.write_bytes(original)
    assert sandbox.e.finish(payload, actor="operator")["status"] == "IN_PROGRESS"
