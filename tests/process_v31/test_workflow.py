from pathlib import Path

import pytest

from change_orchestrator.cli import human_result
from change_orchestrator.contracts import ProcessError
from change_orchestrator.sources import write_document

pytestmark = pytest.mark.no_ephemeris_autoinit


def finish_delivery(sandbox, external="skip"):
    sandbox.ready_for_test(external)
    sandbox.complete(sandbox.route_task("test"))
    sandbox.e.next(actor="operator")
    if external == "run":
        sandbox.complete(sandbox.route_task("code_review"))
        sandbox.e.next(actor="operator")
    assert sandbox.e.status()["status"] == "DONE"
    sandbox.complete(sandbox.route_task("summary:delivery"))
    sandbox.e.next(actor="operator")
    sandbox.decision("accept", "accept")
    sandbox.complete(sandbox.route_task("accept"))
    sandbox.e.next(actor="operator")


@pytest.mark.parametrize("external", ["run", "skip"])
def test_complete_route_waits_for_actual_integration(sandbox, external):
    finish_delivery(sandbox, external)
    assert sandbox.e.status()["status"] == "DONE"
    assert bool([t for t in sandbox.e.status()["tasks"].values() if t["card"]["role"] == "reviewer"]) == (external == "run")
    run = sandbox.start(sandbox.route_task("integrate"))
    assert sandbox.e.status()["runs"][run["run_id"]]["model"] is None
    sandbox.proofs(run)
    with pytest.raises(ProcessError, match="integration_unconfirmed"):
        human_result(sandbox.e, run["run_id"], "operator", "Human integration")
    sandbox.e.integration(run["run_id"], actor="operator", target="refs/heads/main", sha=sandbox.sha)
    human_result(sandbox.e, run["run_id"], "operator", "Human integration confirmed")
    sandbox.e.next(actor="operator")
    assert sandbox.e.status()["status"] == "ACCEPTED"


def test_reviewer_requires_other_model_and_separate_session(sandbox):
    sandbox.ready_for_test("run")
    sandbox.complete(sandbox.route_task("test"))
    sandbox.e.next(actor="operator")
    task = sandbox.route_task("code_review")
    with pytest.raises(ProcessError, match="independence_required"):
        sandbox.e.start(task, actor="reviewer", provider="fixture", model="developer", session_id="new", isolated_session=True)
    with pytest.raises(ProcessError, match="independence_required"):
        sandbox.e.start(task, actor="reviewer", provider="fixture", model="other", session_id="new", isolated_session=False)
    sandbox.complete(task)
    sandbox.e.next(actor="operator")
    assert sandbox.e.status()["status"] == "DONE"


def test_changed_candidate_cannot_reuse_older_pass(sandbox):
    sandbox.ready_for_test("skip")
    sandbox.complete(sandbox.route_task("test"))
    (sandbox.root / "app.py").write_text("value = 2\n", encoding="utf-8")
    sandbox.commit()
    sandbox.e.candidate(sandbox.sha, actor="operator")
    with pytest.raises(ProcessError, match="stale_evidence"):
        sandbox.e.next(actor="operator")
    assert sandbox.e.status()["status"] == "READY_FOR_TEST"


def raise_findings(sandbox, *, bug_roles=None, dependent=False):
    sandbox.ready_for_test("skip")
    task = sandbox.route_task("test")
    spec = sandbox.spec("tester", "test", allow=[f"docs/project_management/changes/{sandbox.change}/dp/*",
                                                 f"docs/project_management/changes/{sandbox.change}/bugs/*"])
    sandbox.e.revise(task, spec, actor="operator")
    run = sandbox.start(task)
    for folder, name, meta in [
        ("dp", "DP-T-01", {"addressed_to": "owner", "blocking": True}),
        ("bugs", "BUG-001", {"severity": "major", "req": "REQ-SAMPLE-01", "fix_role": (bug_roles or ["developer"])[0], "fix_roles": bug_roles or ["developer"],
                                "depends_on": ["DP-T-01"] if dependent else []})]:
        path = sandbox.e.store.directory / folder / (name + ".md")
        path.parent.mkdir(exist_ok=True)
        path.write_text(write_document({"id": name, "status": "OPEN", **meta}, "# Finding\nFixture scenario, normative source and observed result.\n"), encoding="utf-8")
    sandbox.proofs(run)
    sandbox.e.finish(sandbox.payload(run, resolution="needs_decision", dp=["DP-T-01"], bugs=["BUG-001"]), actor="operator")
    sandbox.commit()
    sandbox.e.candidate(sandbox.sha, actor="operator")
    bindings = {}
    dp = sandbox.spec("owner", "answer_dp")
    dp["work_ref"] = {"type": "dp", "path": f"docs/project_management/changes/{sandbox.change}/dp/DP-T-01.md", "id": "DP-T-01", "selector": "whole"}
    bindings["dp:DP-T-01"] = dp
    for role in bug_roles or ["developer"]:
        fix = sandbox.spec(role, "bug_fix")
        fix["work_ref"] = {"type": "bug", "path": f"docs/project_management/changes/{sandbox.change}/bugs/BUG-001.md", "id": "BUG-001", "selector": "whole"}
        bindings["fix:BUG-001:" + role] = fix
    sandbox.e.bind(bindings, actor="operator")
    return bindings


def test_simultaneous_dp_and_independent_bug_have_both_routes(sandbox):
    raise_findings(sandbox)
    result = sandbox.e.next(actor="operator")
    tasks = sandbox.e.status()["tasks"]
    created = [tasks[t]["card"] for t in result["created"]]
    assert {(t["role"], t["kind"]) for t in created} == {("owner", "answer_dp"), ("developer", "bug_fix")}
    assert sandbox.e.status()["status"] == "BUG_FIX"


def test_revised_dp_answer_requires_a_new_continuation(sandbox):
    raise_findings(sandbox)
    sandbox.decision("DP-T-01", "ACCEPTED")
    sandbox.e.next(actor="operator")
    first = next(t for t in sandbox.e.status()["tasks"].values() if t["card"]["kind"] == "apply_decisions")
    run = sandbox.start(first["card"]["id"])
    sandbox.decision("DP-T-01", "DECLINED")
    with pytest.raises(ProcessError, match="stale_assignment"):
        sandbox.e.finish(sandbox.payload(run), actor="operator")
    sandbox.e.next(actor="operator")
    state = sandbox.e.status()
    continuations = [t for t in state["tasks"].values() if t["card"]["kind"] == "apply_decisions"]
    assert len(continuations) == 2
    assert continuations[0]["card"]["resolution"] == "cancelled" and continuations[1]["card"]["status"] == "NEW"
    assert continuations[0]["card"]["work_ref"] != continuations[1]["card"]["work_ref"]


def test_dependent_bug_waits_for_dp_but_not_unrelated_work(sandbox):
    raise_findings(sandbox, dependent=True)
    result = sandbox.e.next(actor="operator")
    created = [sandbox.e.status()["tasks"][t]["card"] for t in result["created"]]
    assert all(t["kind"] != "bug_fix" for t in created)
    assert any("depends on" in x for x in result["waiting"])
    sandbox.decision("DP-T-01", "ON_HOLD")
    text = (sandbox.e.store.directory / "dp/DP-T-01.md").read_text(encoding="utf-8")
    assert "Зарегистрированное решение" in text and "Revisit before" in text
    result = sandbox.e.next(actor="operator")
    assert all(sandbox.e.status()["tasks"][t]["card"]["kind"] != "bug_fix" for t in result["created"])


def test_reviewer_bug_reassigned_explicitly_then_closed_on_final_candidate(sandbox):
    sandbox.ready_for_test("run")
    sandbox.complete(sandbox.route_task("test"))
    sandbox.e.next(actor="operator")
    review = sandbox.route_task("code_review")
    sandbox.e.revise(review, sandbox.spec("reviewer", "code_review", allow=[f"docs/project_management/changes/{sandbox.change}/bugs/*"]), actor="operator")
    run = sandbox.start(review)
    path = sandbox.e.store.directory / "bugs/BUG-001.md"
    path.parent.mkdir(exist_ok=True)
    path.write_text(write_document({"id": "BUG-001", "severity": "major", "req": "REQ-SAMPLE-01", "fix_role": "developer"},
                                  "# Bug\nReproduce the sample; expected one, observed two.\n"), encoding="utf-8")
    sandbox.proofs(run)
    sandbox.e.finish(sandbox.payload(run, resolution="has_bugs", bugs=["BUG-001"]), actor="operator")
    sandbox.commit()
    sandbox.e.candidate(sandbox.sha, actor="operator")
    fix = sandbox.spec("developer", "bug_fix")
    fix["work_ref"] = {"type": "bug", "path": f"docs/project_management/changes/{sandbox.change}/bugs/BUG-001.md", "id": "BUG-001", "selector": "whole"}
    sandbox.e.bind({"fix:BUG-001:developer": fix, "test": sandbox.spec("tester", "test")}, actor="operator")
    sandbox.decision("external_review", "skip")
    sandbox.e.next(actor="operator")
    sandbox.complete(sandbox.route_task("fix:BUG-001:developer"))
    sandbox.e.candidate(sandbox.sha, actor="operator")
    sandbox.e.next(actor="operator")
    final = sandbox.complete(sandbox.route_task("test"))
    with pytest.raises(ProcessError, match="explicit reassignment"):
        sandbox.e.close_bug("BUG-001", final["run_id"], actor="operator")
    sandbox.decision("verifier:BUG-001", "tester")
    sandbox.e.close_bug("BUG-001", final["run_id"], actor="operator")
    assert sandbox.e.status()["bugs"]["BUG-001"]["meta"]["status"] == "CLOSED"
    sandbox.e.next(actor="operator")
    assert sandbox.e.status()["status"] == "DONE"


def test_shared_bug_stays_open_until_whole_fix_group(sandbox):
    raise_findings(sandbox, bug_roles=["developer", "tester"])
    sandbox.e.next(actor="operator")
    sandbox.complete(sandbox.route_task("fix:BUG-001:developer"))
    assert sandbox.e.status()["bugs"]["BUG-001"]["meta"]["status"] == "OPEN"
    sandbox.complete(sandbox.route_task("fix:BUG-001:tester"))
    assert sandbox.e.status()["bugs"]["BUG-001"]["meta"]["status"] == "FIXED"
    assert sandbox.e.status()["status"] == "BUG_FIX"


def test_requirement_change_returns_to_analysis_and_blocks_old_assignment(sandbox):
    raise_findings(sandbox, dependent=True)
    sandbox.e.next(actor="operator")
    sandbox.decision("DP-T-01", "ACCEPTED", changes_reqs=["REQ-SAMPLE-01"])
    result = sandbox.e.next(actor="operator")
    assert result["transitions"][0]["number"] == 17
    assert sandbox.e.status()["status"] == "ANALYSIS"
    assert sandbox.e.status()["approved_sha"] is None


def test_merge_content_change_requires_fresh_acceptance(sandbox):
    finish_delivery(sandbox)
    run = sandbox.start(sandbox.route_task("integrate"))
    (sandbox.root / "app.py").write_text("value = 9\n", encoding="utf-8")
    sandbox.commit()
    with pytest.raises(ProcessError, match="integration_changed_content"):
        sandbox.e.integration(run["run_id"], actor="operator", target="refs/heads/main", sha=sandbox.sha)
    assert sandbox.e.status()["status"] == "DONE"


def test_cancellation_never_reverts_git(sandbox):
    task = sandbox.create()
    sandbox.start(task)
    sandbox.decision("escalation", "cancel")
    before = (sandbox.root / "app.py").read_bytes()
    sandbox.e.cancel(actor="operator", decision_ref={"type": "document", "path": "request.md", "selector": "whole"})
    state = sandbox.e.status()
    assert state["status"] == "CANCELLED"
    assert state["tasks"][task]["card"]["resolution"] == "cancelled"
    assert (sandbox.root / "app.py").read_bytes() == before


def test_refactor_uses_developer_and_tester_alignment(sandbox):
    task = sandbox.create(change_type="refactor")
    sandbox.bind_all()
    sandbox.complete(task)
    sandbox.decision("intake", "confirm")
    result = sandbox.e.next(actor="operator")
    assert result["transitions"] == [{"number": 16, "from": "INTAKE", "to": "ALIGNMENT"}]
    sandbox.e.next(actor="operator")
    assert sandbox.route_task("review:developer")
    assert sandbox.route_task("review:tester")
