from pathlib import Path

import pytest

from change_orchestrator.contracts import ProcessError
from change_orchestrator.sources import write_document

pytestmark = pytest.mark.no_ephemeris_autoinit


def test_approval_without_owner_review_choice_is_not_done(sandbox):
    sandbox.alignment()
    sandbox.complete(sandbox.route_task("review:developer"))
    sandbox.complete(sandbox.route_task("review:tester"))
    sandbox.e.next(actor="operator")
    sandbox.e.next(actor="operator")
    sandbox.complete(sandbox.route_task("summary:approval"))
    sandbox.e.next(actor="operator")
    run = sandbox.start(sandbox.route_task("approve"))
    sandbox.proofs(run)
    with pytest.raises(ProcessError, match="decision_required"):
        sandbox.e.finish(sandbox.payload(run), actor="operator")
    assert sandbox.e.status()["external_review"] == "pending"
    assert sandbox.e.status()["status"] == "APPROVAL"
    sandbox.decision("approve", "skip")
    sandbox.e.finish(sandbox.payload(run), actor="operator")
    sandbox.e.next(actor="operator")
    assert sandbox.e.status()["status"] == "READY_FOR_DEVELOPMENT"


def test_alignment_rechecks_author_and_keeps_unaffected_review(sandbox):
    sandbox.alignment()
    tester = sandbox.route_task("review:tester")
    tester_spec = sandbox.spec("tester", "review")
    tester_spec["acceptance_refs"] = [{"type": "contract", "path": "requirements.md", "id": "CONTRACT-SAMPLE-01"}]
    sandbox.e.revise(tester, tester_spec, actor="operator")
    sandbox.complete(tester)
    developer = sandbox.route_task("review:developer")
    spec = sandbox.spec("developer", "review", allow=[f"docs/project_management/changes/{sandbox.change}/dp/*"])
    sandbox.e.revise(developer, spec, actor="operator")
    run = sandbox.start(developer)
    path = sandbox.e.store.directory / "dp/DP-D-01.md"
    path.parent.mkdir(exist_ok=True)
    path.write_text(write_document({"id": "DP-D-01", "status": "OPEN", "addressed_to": "analyst", "reqs": ["REQ-SAMPLE-01"]},
                                   "# Question\nClarify the requirement wording?\n"), encoding="utf-8")
    sandbox.proofs(run)
    sandbox.e.finish(sandbox.payload(run, resolution="needs_decision", dp=["DP-D-01"]), actor="operator")
    sandbox.commit()
    resolve = sandbox.spec("analyst", "resolve_findings")
    resolve["work_ref"] = {"type": "dp", "path": f"docs/project_management/changes/{sandbox.change}/dp/DP-D-01.md", "id": "DP-D-01", "selector": "whole"}
    sandbox.e.bind({"resolve_findings": resolve, "review:developer": sandbox.spec("developer", "review")}, actor="operator")
    sandbox.e.next(actor="operator")
    assert sandbox.e.status()["status"] == "ANALYSIS"
    sandbox.decision("DP-D-01", "ACCEPTED")
    sandbox.complete(sandbox.route_task("resolve_findings"))
    sandbox.e.next(actor="operator")
    sandbox.e.next(actor="operator")
    state = sandbox.e.status()
    assert state["cycle"] == 2 and state["status"] == "ALIGNMENT"
    assert sandbox.route_task("review:tester") == tester
    assert sandbox.route_task("review:developer") != developer


def test_protection_test_requires_an_authorized_isolated_command(sandbox):
    sandbox.ready_for_test("skip")
    task = sandbox.route_task("test")
    sandbox.e.revise(task, sandbox.spec("tester", "test", allow=[f"docs/project_management/changes/{sandbox.change}/bugs/*"]), actor="operator")
    run = sandbox.start(task)
    bug_path = sandbox.e.store.directory / "bugs/BUG-001.md"
    bug_path.parent.mkdir(exist_ok=True)
    bug_path.write_text(write_document({"id": "BUG-001", "status": "OPEN", "protection_test": True,
                                      "severity": "major", "req": "REQ-SAMPLE-01", "fix_roles": ["tester"]},
                                       "# Test protection defect\nThe test must notice a disabled guard.\n"), encoding="utf-8")
    sandbox.proofs(run)
    sandbox.e.finish(sandbox.payload(run, resolution="has_bugs", bugs=["BUG-001"]), actor="operator")
    sandbox.commit()
    sandbox.e.candidate(sandbox.sha, actor="operator")
    spec = sandbox.spec("tester", "bug_fix")
    spec["work_ref"] = {"type": "bug", "path": f"docs/project_management/changes/{sandbox.change}/bugs/BUG-001.md", "id": "BUG-001", "selector": "whole"}
    sandbox.e.bind({"fix:BUG-001:tester": spec}, actor="operator")
    sandbox.e.next(actor="operator")
    fix = sandbox.route_task("fix:BUG-001:tester")
    with pytest.raises(ProcessError, match="isolated sensitivity"):
        sandbox.start(fix)
    card = sandbox.e.status()["tasks"][fix]["card"]
    assert card["status"] == "NEW" and "isolated sensitivity" in card["status_reason"]
    spec["actions"]["isolated_experiment"] = True
    spec["checks"] = [
        {"id": "tester-bug-fix/sensitivity", "argv": ["{python}", "-c", "from pathlib import Path; p=Path('app.py'); p.write_text('value = 2\\n'); ns={}; exec(p.read_text(),ns); assert ns['value'] != 1; print('disabled guard detected')"]},
        {"id": "tester-bug-fix/positive-control", "argv": ["{python}", "-B", "-c", "import app; assert app.value == 1"]}]
    sandbox.e.revise(fix, spec, actor="operator")
    run = sandbox.start(fix)
    sandbox.proofs(run)
    proofs = sandbox.e.status()["runs"][run["run_id"]]["checks"]
    sensitivity = proofs["tester-bug-fix/sensitivity"]["record"]
    assert sensitivity["status"] == "PASS" and sensitivity["experiment_root"]
    assert "disabled guard detected" in sensitivity["output"] and sensitivity["production_unchanged"]
    assert (sandbox.root / "app.py").read_text(encoding="utf-8") == "value = 1\n"
    sandbox.e.finish(sandbox.payload(run), actor="operator")


@pytest.mark.parametrize("operation", ["bind", "revise"])
def test_approved_checks_cannot_be_removed_or_downgraded(sandbox, operation):
    sandbox.alignment()
    route = "implement:01"
    command = {"id": "regression", "argv": ["{python}", "-B", "-c", "import app; assert app.value == 1"]}
    spec = sandbox.spec("developer", "implement", checks=[command])
    sandbox.e.bind({route: spec}, actor="operator")
    for role in ("developer", "tester"):
        sandbox.complete(sandbox.route_task("review:" + role))
    sandbox.e.next(actor="operator")
    sandbox.e.next(actor="operator")
    sandbox.complete(sandbox.route_task("summary:approval"))
    sandbox.e.next(actor="operator")
    sandbox.decision("approve", "skip")
    sandbox.complete(sandbox.route_task("approve"))
    sandbox.e.next(actor="operator")
    task = sandbox.route_task(route)

    def update(assignment):
        if operation == "bind":
            sandbox.e.bind({route: assignment}, actor="operator")
        else:
            sandbox.e.revise(task, assignment, actor="operator")

    before = sandbox.e.status()
    for change in ({"checks": []}, {"acceptance_refs": []}, {"checks": [{"id": "regression"}]},
                   {"checks": [{"id": "regression", "argv": ["{python}", "-V"]}]}):
        with pytest.raises(ProcessError, match="access_required"):
            update({**spec, **change})
    assert sandbox.e.status() == before
    update({**spec, "checks": [command, {"id": "additional"}]})
    state = sandbox.e.status()
    checks = (state["bindings"][route]["checks"] if operation == "bind"
              else state["tasks"][task]["manifest"]["profile"]["checks"])
    argv = {check["id"]: check["argv"] for check in checks}
    assert argv["regression"] == command["argv"] and "additional" in argv
