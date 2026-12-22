"""Owner feedback at approval and acceptance (process v3.1, transitions 7 and 15)."""
import pytest

from change_orchestrator.sources import write_document

pytestmark = pytest.mark.no_ephemeris_autoinit


def prepare_approval(sandbox):
    sandbox.complete(sandbox.route_task("review:developer"))
    sandbox.complete(sandbox.route_task("review:tester"))
    step = sandbox.e.next(actor="operator")
    assert step["transitions"] == [{"number": 5, "from": "ALIGNMENT", "to": "APPROVAL"}]
    sandbox.e.next(actor="operator")
    sandbox.complete(sandbox.route_task("summary:approval"))
    sandbox.e.next(actor="operator")


def test_approval_scope_question_returns_to_analysis(sandbox):
    sandbox.alignment()
    previous_analysis = sandbox.route_task("analysis")
    prepare_approval(sandbox)
    approve = sandbox.route_task("approve")
    path = sandbox.e.store.directory / "dp/DP-M-01.md"
    assignment = sandbox.spec("owner", "approve", allow=[path.relative_to(sandbox.root).as_posix()])
    sandbox.e.revise(approve, assignment, actor="operator")
    run = sandbox.start(approve)
    path.parent.mkdir(exist_ok=True)
    path.write_text(write_document(
        {"id": "DP-M-01", "addressed_to": "owner", "blocking": True, "reqs": ["REQ-SAMPLE-01"]},
        "# Owner feedback\nShould the sample return two instead of one?\n",
    ), encoding="utf-8")
    sandbox.proofs(run)
    sandbox.e.finish(sandbox.payload(run, resolution="needs_decision", dp=["DP-M-01"]), actor="operator")

    step = sandbox.e.next(actor="operator")
    assert step["transitions"] == [{"number": 7, "from": "APPROVAL", "to": "ANALYSIS"}]
    sandbox.decision("DP-M-01", "ACCEPTED", changes_reqs=["REQ-SAMPLE-01"])
    sandbox.e.next(actor="operator")
    state = sandbox.e.status()
    assert state["status"] == "ANALYSIS" and state["approved_sha"] is None
    assert not any(item["card"]["kind"] == "implement" for item in state["tasks"].values())
    analysis = sandbox.route_task("analysis")
    assert analysis != previous_analysis
    assert state["tasks"][analysis]["card"]["status"] == "NEW"

    # A DP already incorporated into the approved revision must not trigger transition 17.
    sandbox.e.revise(analysis, sandbox.spec("analyst", "analysis", allow=["requirements.md"]), actor="operator")
    run = sandbox.start(analysis)
    requirements = sandbox.root / "requirements.md"
    requirements.write_text(requirements.read_text(encoding="utf-8").replace("one.", "two."), encoding="utf-8")
    sandbox.proofs(run)
    sandbox.e.finish(sandbox.payload(run), actor="operator")
    sandbox.commit()
    sandbox.bind_all()
    sandbox.e.next(actor="operator")
    sandbox.e.next(actor="operator")
    prepare_approval(sandbox)
    sandbox.decision("approve", "skip")
    step = sandbox.e.next(actor="operator")
    assert step["transitions"] == [{"number": 6, "from": "APPROVAL", "to": "READY_FOR_DEVELOPMENT"}]
    assert sandbox.e.status()["approved_sha"] == sandbox.sha
    run = sandbox.start(sandbox.route_task("implement:01"))
    (sandbox.root / "app.py").write_text("value = 2\n", encoding="utf-8")
    sandbox.proofs(run)
    sandbox.e.finish(sandbox.payload(run), actor="operator")
    sandbox.commit()
    sandbox.e.candidate(sandbox.sha, actor="operator")
    step = sandbox.e.next(actor="operator")
    assert step["transitions"] == [{"number": 10, "from": "IN_DEVELOPMENT", "to": "READY_FOR_TEST"}]


def test_acceptance_bug_routes_to_fix_and_fresh_verification(sandbox):
    app = sandbox.root / "app.py"
    app.write_text("value = 2\n", encoding="utf-8")
    sandbox.commit()
    sandbox.ready_for_test("skip")
    first_test = sandbox.route_task("test")
    sandbox.complete(first_test)
    sandbox.e.next(actor="operator")
    assert [(event["from"], event["to"]) for event in sandbox.e.store.events()
            if event["from"] != event["to"]] == [
        (None, "INTAKE"),
        ("INTAKE", "ANALYSIS"),
        ("ANALYSIS", "ALIGNMENT"),
        ("ALIGNMENT", "APPROVAL"),
        ("APPROVAL", "READY_FOR_DEVELOPMENT"),
        ("READY_FOR_DEVELOPMENT", "IN_DEVELOPMENT"),
        ("IN_DEVELOPMENT", "READY_FOR_TEST"),
        ("READY_FOR_TEST", "DONE"),
    ]
    sandbox.complete(sandbox.route_task("summary:delivery"))
    sandbox.e.next(actor="operator")

    accept = sandbox.route_task("accept")
    path = sandbox.e.store.directory / "bugs/BUG-001.md"
    relative = path.relative_to(sandbox.root).as_posix()
    sandbox.e.revise(accept, sandbox.spec("owner", "accept", allow=[relative]), actor="operator")
    run = sandbox.start(accept)
    path.parent.mkdir(exist_ok=True)
    path.write_text(write_document(
        {"id": "BUG-001", "severity": "major", "req": "REQ-SAMPLE-01", "fix_role": "developer"},
        "# Owner feedback\nRun the sample. Expected one value, observed two.\n",
    ), encoding="utf-8")
    sandbox.proofs(run)
    sandbox.e.finish(sandbox.payload(run, resolution="has_bugs", bugs=["BUG-001"]), actor="operator")

    sandbox.commit()
    fix = sandbox.spec("developer", "bug_fix", allow=["app.py"])
    fix["work_ref"] = {"type": "bug", "path": relative, "id": "BUG-001", "selector": "whole"}
    sandbox.e.bind({"fix:BUG-001:developer": fix}, actor="operator")
    step = sandbox.e.next(actor="operator")
    assert step["transitions"] == [{"number": 15, "from": "DONE", "to": "BUG_FIX"}]
    task = sandbox.route_task("fix:BUG-001:developer")
    assert task in step["created"]
    state = sandbox.e.status()
    assert state["tasks"][task]["card"]["origin"] == accept
    assert not any(item["card"]["kind"] == "integrate" for item in state["tasks"].values())

    run = sandbox.start(task)
    app.write_text("value = 1\n", encoding="utf-8")
    sandbox.proofs(run)
    sandbox.e.finish(sandbox.payload(run), actor="operator")
    sandbox.commit()
    sandbox.e.candidate(sandbox.sha, actor="operator")
    sandbox.e.bind({"test": sandbox.spec("tester", "test")}, actor="operator")
    step = sandbox.e.next(actor="operator")
    assert step["transitions"] == [{"number": 12, "from": "BUG_FIX", "to": "READY_FOR_TEST"}]
    retest = sandbox.route_task("test")
    assert retest != first_test and retest in step["created"]
    state = sandbox.e.status()
    assert state["tasks"][retest]["card"]["source_sha"] == sandbox.sha
    assert state["bugs"]["BUG-001"]["meta"]["status"] == "FIXED"
