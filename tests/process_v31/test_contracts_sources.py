import json
from pathlib import Path
import subprocess
import sys

import pytest
from pydantic import ValidationError

from change_orchestrator.contracts import Check, ProcessError, Result, SourceRef, Task
from change_orchestrator.engine import CODE_ROOT, Engine
from change_orchestrator.sources import Resolver, normalize_ref, read_document, select

pytestmark = pytest.mark.no_ephemeris_autoinit


@pytest.mark.parametrize("ref", [
    {"type": "document", "path": "../escape", "selector": "whole"},
    {"type": "document", "path": "C:/escape", "selector": "whole"},
    {"type": "contract", "path": "requirements.md"},
    {"type": "document", "path": "request.md", "sha": "main", "selector": "whole"},
    {"type": "decision", "event_ref": "change/event", "path": "request.md"},
    {"type": "requirement", "path": "requirements.md", "selector": "whole"},
])
def test_invalid_sources_fail_closed(ref):
    with pytest.raises((ValidationError, ProcessError)):
        SourceRef.model_validate(ref)


def test_req_contract_and_scenario_selectors(sandbox):
    resolver = Resolver(sandbox.root)
    for kind, object_id in [("requirement", "REQ-SAMPLE-01"), ("contract", "CONTRACT-SAMPLE-01"), ("acceptance_scenario", "AS-SAMPLE-01")]:
        selected = resolver.resolve({"type": kind, "path": "requirements.md", "id": object_id}, sandbox.sha)
        assert object_id in selected["text"]
        assert selected["ref"]["sha"] == sandbox.sha
    assert "CONTRACT-SAMPLE" not in resolver.resolve({"type": "requirement", "path": "requirements.md", "id": "REQ-SAMPLE-01"}, sandbox.sha)["text"]


def test_exact_version_short_reference_and_duplicate_heading(sandbox):
    ref = normalize_ref("request.md#Request @ " + sandbox.sha, sandbox.sha)
    assert Resolver(sandbox.root).resolve(ref, sandbox.sha)["text"].startswith("# Request")
    (sandbox.root / "request.md").write_text("# Request\nChanged locally", encoding="utf-8")
    assert "Changed" not in Resolver(sandbox.root).resolve(ref, sandbox.sha)["text"]
    with pytest.raises(ProcessError, match="ambiguous"):
        select("## Same\na\n## Same\nb\n", "heading:Same")
    with pytest.raises(ProcessError):
        normalize_ref("CONTRACT-UNKNOWN", sandbox.sha)


def test_frontmatter_rejects_duplicate_keys():
    with pytest.raises(ProcessError, match="duplicate"):
        read_document("---\nstatus: NEW\nstatus: DONE\n---\nbody")


@pytest.mark.parametrize("status,reason,evidence", [("PASS", "because", "x"), ("FAIL", None, "x"), ("PASS", None, None), ("NOT_RUN", None, None)])
def test_checks_do_not_hide_missing_evidence(status, reason, evidence):
    with pytest.raises((ValidationError, ProcessError)):
        Check(id="check", status=status, reason=reason, evidence_ref=evidence)


def test_normal_runtime_is_inactive_and_implementation_validation_is_available(sandbox):
    with pytest.raises(ProcessError, match="inactive_process"):
        Engine(sandbox.root, sandbox.change)
    with pytest.raises(ProcessError, match="inactive_process"):
        Engine(CODE_ROOT, sandbox.change, pilot=True)
    path = sandbox.root / "assignment.json"
    path.write_text(json.dumps(sandbox.spec()), encoding="utf-8")
    script = Path(__file__).resolve().parents[2] / "scripts/orchestrator.py"
    p = subprocess.run([sys.executable, str(script), "v31", "validate", "assignment", str(path)], capture_output=True, text=True)
    assert p.returncode == 0, p.stderr


def test_input_budget_does_not_truncate(sandbox):
    with pytest.raises(ProcessError, match="budget_exceeded"):
        sandbox.e.create(sandbox.spec(), actor="operator", budget_bytes=100)
    assert not sandbox.e.store.journal.exists()


def test_selective_instructions_include_origin_quality_and_exceptions(sandbox):
    task_id = sandbox.create()
    manifest = sandbox.e.status()["tasks"][task_id]["manifest"]
    role_text = manifest["instructions"][0]["text"]
    assert "## intake" in role_text and "## Правила роли" in role_text
    assert "## summary" not in role_text
    assert len([i for i in manifest["instructions"] if i["path"].endswith("common.md")]) == 1
    assert all(i["sha"] == sandbox.sha for i in manifest["instructions"])


def test_machine_schema_files_are_generated_from_models():
    root = Path(__file__).resolve().parents[2] / "v3.1-draft/schemas"
    for name in ("task", "result", "source-ref", "assignment", "check"):
        schema = json.loads((root / (name + ".schema.json")).read_text(encoding="utf-8"))
        assert schema["additionalProperties"] is False
        assert schema["$schema"].endswith("2020-12/schema")


def test_malformed_yaml_has_a_typed_error():
    with pytest.raises(ProcessError, match="malformed YAML"):
        read_document("---\nkey: [unclosed\n---\nbody")


def test_id_aliases_resolve_one_location_and_inherit_source_version(sandbox):
    refs = [{"type": "requirement", "path": "requirements.md", "id": "REQ-SAMPLE-01", "selector": "req:REQ-SAMPLE-01", "sha": sandbox.sha},
            {"type": "document", "path": "requirements.md", "id": "REQ-SAMPLE-01", "selector": "heading:REQ-SAMPLE-01 — Sample", "sha": sandbox.sha}]
    resolved = normalize_ref("REQ-SAMPLE-01", sandbox.sha, {"REQ-SAMPLE-01": refs})
    assert resolved.path == "requirements.md" and resolved.sha == sandbox.sha
    assert Resolver(sandbox.root).resolve(resolved, sandbox.sha)["text"].startswith("## REQ-SAMPLE-01")


def test_equivalent_selectors_do_not_duplicate_source_text(sandbox):
    spec = sandbox.spec()
    spec["inputs"] = [{"type": "requirement", "path": "requirements.md", "id": "REQ-SAMPLE-01"},
                      {"type": "document", "path": "requirements.md", "selector": "heading:REQ-SAMPLE-01 — Sample"}]
    task = sandbox.e.create(spec, actor="operator")
    sources = sandbox.e.status()["tasks"][task]["manifest"]["sources"]
    assert len(sources) == 2  # request + one requirement, with both references retained
    assert any(source.get("aliases") for source in sources)
