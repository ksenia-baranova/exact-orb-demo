import importlib.util
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from change_orchestrator.contracts import ProcessError
from change_orchestrator.sources import Resolver, git, normative, read_document, unit_meta, validate_transfer, write_document
from tests.process_v31.test_workflow import finish_delivery

pytestmark = pytest.mark.no_ephemeris_autoinit
ROOT = Path(__file__).resolve().parents[2]
TARGET = "docs/requirements/current/sample.md"
OLD = "## REQ-SAMPLE-02 — Existing\n\nThe existing value is one.\n"


def increment(sandbox, action="MODIFY", *, deferred=False):
    path = sandbox.root / TARGET
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(OLD, encoding="utf-8")
    base = sandbox.commit()
    text = ("## REQ-SAMPLE-02 — Existing\naction: " + action + "\nsource: Owner\nbase: " + TARGET + "#REQ-SAMPLE-02 @ " + base
            + "\ntarget: " + TARGET + "#REQ-SAMPLE-02\n" + ("deferred: true\n" if deferred else "")
            + "\nThe existing value is two.\n")
    (sandbox.root / "increment.md").write_text(text, encoding="utf-8")
    sandbox.commit()
    return text


def test_full_modify_transfer_preserves_id_and_rejects_incomplete_target(sandbox):
    text = increment(sandbox)
    validate_transfer(sandbox.root, text, sandbox.sha, preflight=True)
    baseline = {TARGET: OLD}
    with pytest.raises(ProcessError, match="incomplete target"):
        validate_transfer(sandbox.root, text, sandbox.sha, baseline)
    (sandbox.root / TARGET).write_text(normative(text) + "\n", encoding="utf-8")
    validate_transfer(sandbox.root, text, sandbox.sha, baseline)


def test_transfer_conflict_blocks_before_overwrite(sandbox):
    text = increment(sandbox)
    path = sandbox.root / TARGET
    path.write_text(OLD + "A conflicting normative amendment.\n", encoding="utf-8")
    before = path.read_bytes()
    with pytest.raises(ProcessError, match="target base differs"):
        validate_transfer(sandbox.root, text, sandbox.sha, preflight=True)
    assert path.read_bytes() == before


def test_remove_checks_only_normative_target_and_keeps_history(sandbox):
    text = increment(sandbox, "REMOVE")
    validate_transfer(sandbox.root, text, sandbox.sha, preflight=True)
    (sandbox.root / TARGET).write_text("# Remaining normative requirements\n", encoding="utf-8")
    validate_transfer(sandbox.root, text, sandbox.sha, {TARGET: OLD})
    assert "REQ-SAMPLE-02" in (sandbox.root / "increment.md").read_text(encoding="utf-8")


def test_deferred_requirement_is_not_transferred(sandbox):
    text = increment(sandbox, deferred=True)
    with pytest.raises(ProcessError, match="not delivered"):
        validate_transfer(sandbox.root, text, sandbox.sha, preflight=True)


def test_contract_add_is_full_and_unchanged_contract_resolves_by_reference(sandbox):
    text = ("## CONTRACT-NEW-01 — New\naction: ADD\nsource: Owner\n"
            "target: docs/requirements/current/new.md#CONTRACT-NEW-01\n\n"
            "### Request\nNo fields.\n### Response\nInteger one.\n### Errors\nNo additional errors.\n")
    validate_transfer(sandbox.root, text, sandbox.sha, preflight=True)
    path = sandbox.root / "docs/requirements/current/new.md"
    path.parent.mkdir(parents=True)
    path.write_text(normative(text) + "\n", encoding="utf-8")
    validate_transfer(sandbox.root, text, sandbox.sha, {})
    old = Resolver(sandbox.root).resolve("requirements.md#CONTRACT-SAMPLE-01 @ " + sandbox.sha, sandbox.sha)
    assert "Output: integer one" in old["text"]


def test_transfer_preserves_payload_fields_that_share_control_names(sandbox):
    text = ("## CONTRACT-NEW-01 — Message\naction: ADD\nsource: Owner\n"
            "target: docs/requirements/current/message.md#CONTRACT-NEW-01\n\n"
            "### Required payload\n```yaml\nsource: client\naction: REMOVE\npriority: urgent\n```\n")
    assert unit_meta(text)["action"] == "ADD" and unit_meta(text)["source"] == "Owner"
    complete = normative(text)
    assert "source: client" in complete and "action: REMOVE" in complete and "priority: urgent" in complete
    target = sandbox.root / "docs/requirements/current/message.md"
    target.parent.mkdir(parents=True)
    target.write_text(complete.replace("source: client\n", "") + "\n", encoding="utf-8")
    with pytest.raises(ProcessError, match="incomplete target"):
        validate_transfer(sandbox.root, text, sandbox.sha, {})
    target.write_text(complete + "\n", encoding="utf-8")
    validate_transfer(sandbox.root, text, sandbox.sha, {})


def prepare_transfer(sandbox):
    sandbox.ready_for_test("skip")
    spec = sandbox.spec("analyst", "transfer", allow=[TARGET, "docs/sequence_diagrams/*"])
    spec["work_ref"] = {"type": "document", "path": "increment.md", "selector": "whole"}
    sandbox.e.bind({"transfer": spec}, actor="operator")
    sandbox.complete(sandbox.route_task("test"))
    sandbox.e.next(actor="operator")
    sandbox.complete(sandbox.route_task("summary:delivery"))


def test_registered_transfer_updates_png_and_allows_mechanical_evidence_reuse(sandbox):
    text = increment(sandbox)
    diagram = sandbox.root / "docs/sequence_diagrams/sample.puml"
    diagram.parent.mkdir(parents=True)
    diagram.write_text("@startuml\nA -> B\n@enduml\n", encoding="utf-8")
    png = diagram.with_suffix(".png")
    png.write_bytes(b"fixture old render")
    sandbox.commit()
    prepare_transfer(sandbox)
    run = sandbox.start(sandbox.route_task("transfer"))
    (sandbox.root / TARGET).write_text(normative(text) + "\n", encoding="utf-8")
    diagram.write_text("@startuml\nA -> C\n@enduml\n", encoding="utf-8")
    sandbox.proofs(run)
    with pytest.raises(ProcessError, match="PNG"):
        sandbox.e.finish(sandbox.payload(run), actor="operator")
    png.write_bytes(b"fixture new render")
    sandbox.proofs(run)
    sandbox.e.finish(sandbox.payload(run), actor="operator")
    previous = sandbox.sha
    sandbox.commit()
    sandbox.e.candidate(sandbox.sha, actor="operator")
    state = sandbox.e.status()
    assert state["reuse_evidence"][-1]["from_sha"] == previous
    assert state["reuse_evidence"][-1]["to_sha"] == sandbox.sha
    assert state["status"] == "DONE"


def test_increment_requires_transfer_binding_before_acceptance(sandbox):
    increment(sandbox)
    source = sandbox.e.store.directory / "requirements.md"
    source.parent.mkdir(parents=True)
    shutil.copyfile(sandbox.root / "increment.md", source)
    sandbox.commit()
    sandbox.ready_for_test()
    sandbox.complete(sandbox.route_task("test"))
    step = sandbox.e.next(actor="operator")
    assert "missing_binding:transfer" in step["waiting"]
    sandbox.complete(sandbox.route_task("summary:delivery"))
    with pytest.raises(ProcessError, match="incomplete_candidate"):
        sandbox.decision("accept", "accept")
    sandbox.e.next(actor="operator")
    assert not any(t["card"]["kind"] == "accept" for t in sandbox.e.status()["tasks"].values())

    spec = sandbox.spec("analyst", "transfer", allow=[TARGET])
    spec["work_ref"] = {"type": "document", "path": source.relative_to(sandbox.root).as_posix(), "selector": "whole"}
    sandbox.e.bind({"transfer": spec}, actor="operator")
    step = sandbox.e.next(actor="operator")
    assert sandbox.route_task("transfer") in step["created"]


def test_accept_waits_for_transfer_outputs_from_another_workspace(sandbox, tmp_path):
    text = increment(sandbox)
    prepare_transfer(sandbox)
    workspace = tmp_path / "analyst"
    shutil.copytree(sandbox.root, workspace)
    run = sandbox.start(sandbox.route_task("transfer"), workspace=workspace)
    (workspace / TARGET).write_text(normative(text) + "\n", encoding="utf-8")
    sandbox.proofs(run)
    sandbox.e.finish(sandbox.payload(run), actor="operator")

    with pytest.raises(ProcessError, match="incomplete_candidate"):
        sandbox.e.next(actor="operator")
    with pytest.raises(ProcessError, match="incomplete_candidate"):
        sandbox.decision("accept", "accept")
    state = sandbox.e.status()
    assert state["status"] == "DONE" and "accept" not in state["decisions"]
    assert not any(t["card"]["kind"] == "accept" for t in state["tasks"].values())

    shutil.copyfile(workspace / TARGET, sandbox.root / TARGET)
    sandbox.commit()
    sandbox.e.candidate(sandbox.sha, actor="operator")
    sandbox.e.next(actor="operator")
    assert sandbox.route_task("accept")
    sandbox.decision("accept", "accept")
    assert sandbox.e.status()["decisions"]["accept"]["sha"] == sandbox.sha


def set_integration_method(sandbox, method):
    request = sandbox.root / "request.md"
    meta, body = read_document(request.read_text(encoding="utf-8"))
    meta["integration_target"]["method"] = method
    request.write_text(write_document(meta, body), encoding="utf-8")
    sandbox.commit()


def test_integration_checks_reject_unknown_method(sandbox):
    set_integration_method(sandbox, "unspecified")
    sandbox.create()
    with pytest.raises(ProcessError, match="integration_target.method"):
        sandbox.e.bind({"integrate": sandbox.spec("owner", "integrate", human=True)}, actor="operator")


@pytest.mark.parametrize("method", [None, "ff", "squash", "rebase"])
def test_integration_checks_ancestry_and_executable_bit(sandbox, method):
    if method:
        set_integration_method(sandbox, method)
    finish_delivery(sandbox)
    run = sandbox.start(sandbox.route_task("integrate"))
    target = "refs/heads/main"
    candidate = sandbox.sha
    tree = git(sandbox.root, "rev-parse", candidate + "^{tree}").strip()

    def confirm(tree_id, *parents):
        sha = git(sandbox.root, "commit-tree", tree_id, *parents, "-m", "fixture integration").strip()
        git(sandbox.root, "update-ref", target, sha)
        sandbox.e.integration(run["run_id"], actor="operator", target=target, sha=sha)
        return sha

    # Identical delivery, but no relationship to the accepted commit.
    if method in (None, "ff"):
        with pytest.raises(ProcessError, match="integration_unconfirmed"):
            confirm(tree)

    # An executable bit is part of the delivery, even on a Windows checkout.
    git(sandbox.root, "update-index", "--chmod=+x", "app.py")
    executable = git(sandbox.root, "write-tree").strip()
    assert executable != tree
    with pytest.raises(ProcessError, match="integration_changed_content"):
        confirm(executable, "-p", candidate)
    assert sandbox.e.status()["integrated_sha"] is None

    parents = () if method in ("squash", "rebase") else ("-p", candidate)
    integrated = confirm(tree, *parents)
    assert sandbox.e.status()["integrated_sha"] == integrated


def test_legacy_v3_still_works_and_cannot_mutate_a_v31_card(sandbox, monkeypatch):
    spec = importlib.util.spec_from_file_location("legacy_process_fixture", ROOT / "scripts/orchestrator.py")
    legacy = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, legacy)
    spec.loader.exec_module(legacy)
    monkeypatch.setattr(legacy, "CHANGES", sandbox.root / "docs/project_management/changes")
    sandbox.create()
    before = sandbox.e.store.journal.read_bytes()
    with pytest.raises(SystemExit, match="registered"):
        legacy.load(sandbox.change)
    from argparse import Namespace
    with pytest.raises(SystemExit, match="registered"):
        legacy.cmd_log(Namespace(change=sandbox.change))
    assert sandbox.e.store.journal.read_bytes() == before
    assert not (sandbox.e.store.directory / "debug_log.md").exists()
    other = legacy.CHANGES / "old-change"
    (other / "tasks").mkdir(parents=True)
    (other / "change.md").write_text("---\nstatus: INTAKE\ncycle: 0\n---\n# Existing v3\n", encoding="utf-8")
    assert legacy.load("old-change").status == "INTAKE"


def test_prepare_switch_is_read_only_and_does_not_install_skills():
    before = (ROOT / "AGENTS.md").read_bytes()
    p = subprocess.run([sys.executable, str(ROOT / "scripts/orchestrator.py"), "v31", "prepare-switch"], capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    assert '"activation_performed": false' in p.stdout
    assert (ROOT / "AGENTS.md").read_bytes() == before
