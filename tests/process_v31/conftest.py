from pathlib import Path
import json
import shutil
import subprocess
import sys
import uuid

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from change_orchestrator.engine import Engine, changed
from change_orchestrator.sources import digest, inventory


def git(root, *args):
    p = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, encoding="utf-8")
    assert p.returncode == 0, p.stderr
    return p.stdout.strip()


class Sandbox:
    change = "pilot-change"

    def __init__(self, root):
        self.root = root
        root.mkdir()
        for folder in ("process", "skills"):
            relative = Path("docs/development_approach") / folder
            shutil.copytree(ROOT / relative, root / relative)
        (root / ".gitignore").write_text(".orchestrator/\n", encoding="utf-8")
        (root / ".gitattributes").write_text("* text=auto\ndocs/development_approach/process/** text eol=lf\n", encoding="utf-8")
        (root / "AGENTS.md").write_text("# Fixture rules\nOnly assigned changes.\n", encoding="utf-8")
        (root / "request.md").write_text("---\nintegration_target: {kind: local, ref: refs/heads/main}\n---\n# Request\nBuild the approved sample.\n", encoding="utf-8")
        (root / "app.py").write_text("value = 1\n", encoding="utf-8")
        (root / "requirements.md").write_text("## REQ-SAMPLE-01 — Sample\naction: ADD\nsource: Owner\ntarget: current.md#REQ-SAMPLE-01\n\nThe value is one.\n\n### Checks\nAS-SAMPLE-01: Given a request, then value is one.\n\n## CONTRACT-SAMPLE-01 — Sample boundary\naction: ADD\nsource: Owner\ntarget: current.md#CONTRACT-SAMPLE-01\n\nInput: no fields. Output: integer one.\n", encoding="utf-8")
        git(root, "init", "-b", "main")
        git(root, "config", "user.email", "fixture@example.invalid")
        git(root, "config", "user.name", "Isolated fixture")
        git(root, "config", "core.autocrlf", "false")
        self.sha = self.commit()
        self.e = Engine(root, self.change, pilot=True)

    def commit(self):
        git(self.root, "add", ".")
        git(self.root, "commit", "-m", "fixture snapshot", "--allow-empty")
        self.sha = git(self.root, "rev-parse", "HEAD")
        return self.sha

    def spec(self, role="manager", kind="intake", *, allow=None, checks=None, human=False):
        profile_role = "manager" if role == "owner" else role
        profile = "owner-integrate" if human else profile_role + "-" + kind.replace("_", "-")
        return {"role": role, "kind": kind, "source_sha": self.sha,
                "work_ref": {"type": "request", "path": "request.md", "selector": "whole"},
                "acceptance_refs": ([{"type": "requirement", "path": "requirements.md", "id": "REQ-SAMPLE-01"}]
                                    if role not in {"manager", "owner"} else []), "check_profile": profile, "inputs": [],
                "write_allow": allow or [], "actions": {"merge": human}, "checks": checks or []}

    def create(self, **kwargs):
        return self.e.create(self.spec(), actor="operator", **kwargs)

    def start(self, task_id, **kwargs):
        state = self.e.status()
        card = state["tasks"][task_id]["card"]
        if card["role"] == "owner" and card["kind"] == "integrate":
            return self.e.start(task_id, actor="Owner", **kwargs)
        return self.e.start(task_id, actor="agent-" + card["role"], provider="fixture", model=card["role"],
                            session_id="session-" + task_id, isolated_session=card["role"] == "reviewer", **kwargs)

    def proofs(self, run):
        card = self.e.status()["tasks"][run["task_id"]]["card"]
        if (card["role"], card["kind"]) == ("manager", "intake") and "intake" not in self.e.status()["decisions"]:
            self.decision("intake", "confirm")
        for spec in run["manifest"]["profile"]["checks"]:
            if spec["argv"]:
                self.e.check(run["run_id"], spec["id"], actor="operator")
            else:
                self.e.attest(run["run_id"], spec["id"], {"type": "document", "path": "request.md", "selector": "whole"},
                              actor="recorder", detail="Inspected the fixture request and recorded criterion outcome.")

    def payload(self, run, *, resolution="done", dp=None, bugs=None, outcome="completed"):
        state = self.e.status()
        r = state["runs"][run["run_id"]]
        card = state["tasks"][run["task_id"]]["card"]
        return {"contract_version": "3.1", "task_id": run["task_id"], "run_id": run["run_id"],
                "task_revision": run["task_revision"], "source_sha": run["source_sha"], "outcome": outcome,
                "proposed_resolution": resolution, "summary": "Fixture task completed.",
                "changed_paths": changed(r["baseline"], inventory(Path(r["workspace"]), self.change)),
                "checks": [{"id": key, "status": p["record"]["status"], "reason": p["record"]["reason"], "evidence_ref": p["ref"]}
                           for key, p in r["checks"].items()],
                "raised_dp": dp or [], "raised_bugs": bugs or [], "evidence_refs": [], "blocker": None}

    def complete(self, task_id):
        state = self.e.status()
        attempts = [r for r in state["runs"].values() if r["task_id"] == task_id]
        if state["tasks"][task_id]["card"]["status"] == "DONE":
            assert attempts[-1]["human"] and attempts[-1]["execution_kind"] == "decision-recording"
            return attempts[-1]
        active = [r for r in attempts if r["outcome"] == "active"]
        if active:
            run = dict(active[-1], manifest=state["tasks"][task_id]["manifest"], task_revision=state["tasks"][task_id]["card"]["task_revision"])
        else:
            run = self.start(task_id)
        self.proofs(run)
        self.e.finish(self.payload(run), actor="operator")
        return run

    def decision(self, scope, choice, **kwargs):
        if choice in {"ON_HOLD", "DEFERRED", "accept_risk"}:
            kwargs.setdefault("return_condition", "Revisit before the fixture's next release")
        return self.e.decision(scope, actor="recorder", author="Owner",
                source_ref={"type": "document", "path": "request.md", "selector": "whole"},
                sha=self.sha, choice=choice, detail="Explicit fixture Owner decision.", **kwargs)

    def bind_all(self, external="skip"):
        mapping = {"analysis": self.spec("analyst", "analysis"),
                   "review:developer": self.spec("developer", "review"), "review:tester": self.spec("tester", "review"),
                   "summary:approval": self.spec("manager", "summary"), "approve": self.spec("owner", "approve"),
                   "implement:01": self.spec("developer", "implement", allow=["app.py"]),
                   "test": self.spec("tester", "test"), "code_review": self.spec("reviewer", "code_review"),
                   "summary:delivery": self.spec("manager", "summary"), "accept": self.spec("owner", "accept"),
                   "integrate": self.spec("owner", "integrate", human=True)}
        self.e.bind(mapping, actor="operator")
        return mapping

    def route_task(self, route):
        state = self.e.status()
        matches = [i["card"]["id"] for i in state["tasks"].values() if i["key"].split(":", 2)[-1] == route]
        assert matches, (route, state["status"], state.get("waiting"))
        return matches[-1]

    def ready_for_test(self, external="skip"):
        intake = self.create()
        self.bind_all()
        self.complete(intake)
        self.decision("intake", "confirm")
        self.e.next(actor="operator")
        self.complete(self.route_task("analysis"))
        self.e.next(actor="operator")
        self.e.next(actor="operator")
        self.complete(self.route_task("review:developer"))
        self.complete(self.route_task("review:tester"))
        self.e.next(actor="operator")
        self.e.next(actor="operator")
        self.complete(self.route_task("summary:approval"))
        self.e.next(actor="operator")
        self.decision("approve", external)
        self.complete(self.route_task("approve"))
        self.e.next(actor="operator")
        self.complete(self.route_task("implement:01"))
        self.e.candidate(self.sha, actor="operator")
        self.e.next(actor="operator")
        assert self.e.status()["status"] == "READY_FOR_TEST"

    def alignment(self):
        task = self.create()
        self.bind_all()
        self.complete(task)
        self.decision("intake", "confirm")
        self.e.next(actor="operator")
        self.complete(self.route_task("analysis"))
        self.e.next(actor="operator")
        self.e.next(actor="operator")


@pytest.fixture
def sandbox(tmp_path):
    return Sandbox(tmp_path / "project")


@pytest.fixture
def tmp_path():
    # Keep the nested process/profile Git fixture below Windows MAX_PATH.
    base = (ROOT / "logs" / "v31").resolve()
    path = base / uuid.uuid4().hex[:8]
    path.mkdir(parents=True)
    try:
        yield path
    finally:
        assert path.resolve().is_relative_to(base)
        shutil.rmtree(path, ignore_errors=True)
