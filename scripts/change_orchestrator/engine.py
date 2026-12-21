"""Registered v3.1 execution. No model calls, automatic Git mutations or activation."""
from __future__ import annotations

from copy import deepcopy
import fnmatch
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import uuid

from .contracts import Assignment, Blocker, Check, CheckSpec, HUMAN_CHECKS, ProcessError, Result, Task, require
from .sources import (KIT, Resolver, blob, commit, commit_inventory, delivery_diff, delivery_path, digest, finding_body,
                      git, has_increment, inventory, normalize_ref, read_document, safe_path, validate_transfer)
from .storage import Store, atomic_write, now
from .workflow import advance, completed_task, latest_task, require_delivery, transfer_outputs

CODE_ROOT = Path(__file__).resolve().parents[2]
LETTERS = {"owner": "O", "manager": "M", "analyst": "A", "developer": "D", "tester": "T", "reviewer": "R"}


def changed(before, after):
    return sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))


def permitted(card, path):
    require(any(fnmatch.fnmatchcase(path, pattern) for pattern in card.write_allow), "access_required", path)
    protected = (".git/", ".orchestrator/", f"docs/project_management/changes/{card.change}/tasks/")
    require(not path.startswith(protected) and not path.endswith("/events.jsonl"), "access_required", "generated state: " + path)
    if card.role in {"manager", "analyst"}:
        require(path.startswith("docs/") or ("/" not in path and path.endswith(".md")),
                "access_required", "document role: " + path)
    if card.role != "analyst":
        require(not path.startswith(("docs/requirements/", f"docs/project_management/changes/{card.change}/contracts/",
                                     f"docs/project_management/changes/{card.change}/sequences/"))
                and path != f"docs/project_management/changes/{card.change}/requirements.md", "access_required", "Analyst-owned document: " + path)
    elif path.startswith("docs/requirements/"):
        require(card.kind in {"transfer", "apply_decisions"}, "access_required", "normative target requires transfer")
    if card.role in {"reviewer", "owner"}:
        require(path.startswith(f"docs/project_management/changes/{card.change}/"), "access_required", "review/decision scope: " + path)
    if card.role == "tester":
        require(path.startswith(("tests/acceptance/", "tests/fixtures/", f"docs/project_management/changes/{card.change}/")),
                "access_required", "tester ownership: " + path)
    if card.role == "developer":
        require(not path.startswith(("tests/acceptance/", "docs/requirements/"))
                and path != f"docs/project_management/changes/{card.change}/requirements.md"
                and not path.startswith((f"docs/project_management/changes/{card.change}/contracts/",
                                         f"docs/project_management/changes/{card.change}/sequences/")),
                "access_required", "analyst/tester ownership: " + path)


class Engine:
    def __init__(self, root: Path, change: str, *, pilot=False):
        self.root = root.resolve()
        self.store = Store(self.root, change)
        self.change = change
        require(self.is_active(self.root) or (pilot and self.root != CODE_ROOT),
                "inactive_process", "v3.1 is not active; isolated --pilot requires another repository root")

    @staticmethod
    def is_active(root: Path) -> bool:
        config_path = root / ".orchestrator" / "config.json"
        config = json.loads(config_path.read_text(encoding="utf-8")) if config_path.exists() else {}
        return config.get("active_process") == "3.1"

    def _resolver(self):
        events = self.store.events()
        known = {}
        if events:
            state = events[-1]["state"]
            for item in state["tasks"].values():
                if item["round"] != state["round"]:
                    continue
                for source in item["manifest"]["sources"]:
                    for ref in [source["ref"], *source.get("aliases", [])]:
                        if ref.get("id") and ref.get("path"):
                            bucket = known.setdefault(ref["id"], [])
                            if ref not in bucket:
                                bucket.append(ref)
        return Resolver(self.root, {f"{self.change}/{e['event_id']}": e["details"] for e in events}, known)

    def _control(self, state, actor):
        require(bool(actor) and not any(r["actor"] == actor and not r["human"] for r in state["runs"].values()),
                "access_required", "registered agent execution does not grant workflow control")

    def _profile(self, spec):
        profiles = json.loads(blob(self.root, spec.source_sha, KIT + "/profiles.json"))
        require(profiles.get("contract_version") == "3.1", "invalid_profile", "version")
        profile = deepcopy(profiles["profiles"].get(spec.check_profile))
        require(profile is not None and [spec.role, spec.kind] in profile["task_pairs"], "invalid_profile", spec.check_profile)
        checks = {x["id"]: x for x in profile["checks"]}
        conditional = profile.get("conditional_checks", {})
        if conditional:
            source = self._resolver().resolve(spec.work_ref, spec.source_sha)
            meta, _ = read_document(source["text"])
            for flag, entries in conditional.items():
                if meta.get(flag) is True:
                    checks.update({x["id"]: x for x in entries})
        for ref in spec.acceptance_refs:
            if ref.id:
                checks.setdefault(ref.id, {"id": ref.id})
        for check in spec.checks:
            checks[check.id] = check.model_dump()
        require(bool(checks), "invalid_profile", "empty check set")
        profile["checks"] = [CheckSpec.model_validate(x).model_dump() for x in checks.values()]
        if spec.kind == "integrate":
            source = self._resolver().resolve(spec.work_ref, spec.source_sha)
            meta, _ = read_document(source["text"])
            target = meta.get("integration_target")
            require(isinstance(target, dict) and target.get("kind") in {"local", "remote"}
                    and isinstance(target.get("ref"), str) and target["ref"].startswith("refs/heads/")
                    and not any(c.isspace() for c in target["ref"]), "missing_input", "explicit integration_target in delivery source")
            require(target.get("method", "merge") in ("merge", "ff", "squash", "rebase"),
                    "invalid_assignment", "integration_target.method")
            if target["kind"] == "remote":
                require(bool(re.fullmatch(r"[a-zA-Z][\w.-]*", target.get("remote", ""))), "invalid_assignment", "remote name")
            profile["integration_target"] = target
        return profile

    @staticmethod
    def _require_approved_checks(previous, proposed):
        commands = {check["id"]: check["argv"] for check in proposed["checks"]}
        for check in previous["checks"]:
            check_id = check["id"]
            require(check_id in commands, "access_required", f"approved checks cannot be removed: {check_id}")
            if check["argv"] is not None:
                require(commands[check_id] == check["argv"], "access_required", f"approved command changed: {check_id}")

    def _execution_profile(self, spec, state):
        profile = self._profile(spec)
        if spec.role != "reviewer":
            return profile
        if state["status"] == "ALIGNMENT":
            profile["review"] = {"subject": "plan", "reviewed_sha": spec.source_sha, "review_base_sha": None}
        else:
            require(state.get("approved_sha") and state.get("candidate_sha"), "missing_input", "fixed review range required")
            previous = [t["manifest"]["profile"].get("review") for t in state["tasks"].values()
                        if t["round"] == state["round"] and t["card"]["role"] == "reviewer"
                        and t["card"]["resolution"] in {"done", "has_bugs"}]
            previous = [r for r in previous if r and r["subject"] == "code"]
            base = previous[-1]["reviewed_sha"] if previous else state["approved_sha"]
            head = state["candidate_sha"]
            commit(self.root, base)
            commit(self.root, head)
            profile["review"] = {"subject": "code", "review_base_sha": base, "reviewed_sha": head,
                                 "diff_paths": git(self.root, "diff", "--name-only", base, head, "--").splitlines()}
        return profile

    def _make_task(self, state, spec, key):
        spec = Assignment.model_validate(spec) if isinstance(spec, dict) else spec
        if any(t["key"] == key for t in state["tasks"].values()):
            return next(t["card"]["id"] for t in state["tasks"].values() if t["key"] == key)
        letter = LETTERS[spec.role]
        number = 1 + max([int(t.split("-")[-1]) for t in state["tasks"] if t.startswith("TASK-" + letter + "-")] or [0])
        task_id = f"TASK-{letter}-{number:02d}"
        data = spec.model_dump(exclude={"checks"})
        card = Task(id=task_id, change=self.change, gate=state["status"], cycle=state["cycle"],
                    updated_at=now(), last_event_id="pending", **data)
        profile = self._execution_profile(spec, state)
        origin_kind = None
        if card.origin:
            require(card.origin in state["tasks"], "invalid_assignment", card.origin)
            parent = state["tasks"][card.origin]
            if card.kind == "apply_decisions":
                require(parent["card"]["role"] == card.role, "invalid_assignment", "apply_decisions resumes the original role")
                origin_kind = parent.get("origin_kind") or parent["card"]["kind"]
        manifest = self._resolver().manifest(card, profile, origin_kind=origin_kind,
                                             budget=state["budget_bytes"])
        state["tasks"][task_id] = {"card": card.model_dump(), "manifest": manifest, "key": key,
                                   "round": state["round"], "wave": state["wave"], "origin_kind": origin_kind,
                                   "summary": "", "result": None}
        return task_id

    def create(self, spec: dict, *, actor: str, change_type="feature", budget_bytes=120000, max_attempts=3):
        require(change_type in {"feature", "refactor"}, "invalid_change", change_type)
        require(budget_bytes > 0 and max_attempts > 0, "invalid_budget", "positive limits required")
        with self.store.lock(global_scope=True), self.store.lock():
            require(not self.store.journal.exists() and not (self.store.directory / "change.md").exists(), "already_exists", self.change)
            changes_root = self.root / "docs/project_management/changes"
            for other in changes_root.glob("*/change.md"):
                if other.parent == self.store.directory:
                    continue
                meta, _ = read_document(other.read_text(encoding="utf-8"))
                require(meta.get("status") in {"ACCEPTED", "CANCELLED"}, "active_change", str(other.parent))
            require(spec["role"] == "manager" and spec["kind"] == "intake", "invalid_assignment", "initial manager/intake required")
            state = {"process_version": "3.1", "controller": str(self.root), "status": "INTAKE", "cycle": 0,
                     "round": 0, "wave": 0, "type": change_type, "tasks": {}, "runs": {}, "bindings": {},
                     "dps": {}, "bugs": {}, "decisions": {}, "receipts": {}, "external_review": "pending",
                     "approved_sha": None, "candidate_sha": None, "integrated_sha": None, "delivery_sha": spec["source_sha"],
                     "budget_bytes": budget_bytes, "max_attempts": max_attempts, "implementation_order": [], "last_event_id": "pending",
                     "change_body": f"# {self.change}\n\nОснование — {spec['work_ref'].get('id') or spec['work_ref'].get('path')}.\n"}
            task_id = self._make_task(state, spec, "0:0:intake")
            self.store.accept(state, "change_created", actor)
            return task_id

    def bind(self, bindings: dict, *, actor: str):
        """Register links/rights from existing artifacts, without rewriting their goal."""
        with self.store.lock():
            state = self.store.load()
            self._control(state, actor)
            validated = {}
            for key, value in bindings.items():
                spec = Assignment.model_validate(value)
                routes = {"analysis": ("analyst", "analysis"), "resolve_findings": ("analyst", "resolve_findings"),
                          "apply_requirements": ("analyst", "apply_decisions"), "review:developer": ("developer", "review"),
                          "review:tester": ("tester", "review"), "review_plan": ("reviewer", "code_review"),
                          "summary:approval": ("manager", "summary"), "summary:delivery": ("manager", "summary"),
                          "approve": ("owner", "approve"), "test": ("tester", "test"), "code_review": ("reviewer", "code_review"),
                          "transfer": ("analyst", "transfer"), "accept": ("owner", "accept"), "escalation": ("owner", "escalation")}
                if key in routes:
                    require((spec.role, spec.kind) == routes[key], "invalid_binding", key)
                elif key == "integrate":
                    require(spec.role in {"owner", "developer"} and spec.kind == "integrate", "invalid_binding", key)
                elif re.fullmatch(r"implement:[\w-]+", key):
                    require((spec.role, spec.kind) == ("developer", "implement"), "invalid_binding", key)
                elif re.fullmatch(r"dp:DP-[A-Z]-\d+", key):
                    require((spec.role, spec.kind) in {("owner", "answer_dp"), ("analyst", "resolve_findings")}
                            and spec.work_ref.id == key[3:], "invalid_binding", key)
                elif re.fullmatch(r"fix:BUG-\d+:(manager|analyst|developer|tester)", key):
                    _, bug_id, role = key.split(":")
                    require(spec.role == role and spec.kind == "bug_fix" and spec.work_ref.id == bug_id, "invalid_binding", key)
                else:
                    raise ProcessError("invalid_binding", key)
                profile = self._profile(spec)
                if state["approved_sha"] and key in state["bindings"]:
                    old = Assignment.model_validate(state["bindings"][key])
                    self._require_approved_checks(self._profile(old), profile)
                    if key.startswith("implement:"):
                        old_source = self._resolver().resolve(old.work_ref, old.source_sha)
                        new_source = self._resolver().resolve(spec.work_ref, spec.source_sha)
                        require(old_source["text"] == new_source["text"], "decision_required", "implementation step changed after approval")
                # Validate sources now; creating the actual task validates again.
                probe = Task(id="TASK-M-99", change=self.change, gate=state["status"], cycle=state["cycle"],
                             updated_at=now(), last_event_id="probe", **spec.model_dump(exclude={"checks"}))
                self._resolver().manifest(probe, profile, origin_kind="implement" if spec.kind == "apply_decisions" else None,
                                          budget=state["budget_bytes"])
                validated[key] = spec.model_dump()
            steps = [key for key in bindings if key.startswith("implement:")]
            order = state["implementation_order"]
            if state["approved_sha"]:
                require(steps == [key for key in order if key in steps], "decision_required", "approved implementation order")
            elif steps:
                if set(order) <= set(steps):
                    state["implementation_order"] = steps
                else:
                    state["implementation_order"] += [key for key in steps if key not in order]
            state["bindings"].update(validated)
            self.store.accept(state, "bindings_registered", actor, details={"keys": list(validated)})

    def _item(self, state, task_id):
        require(task_id in state["tasks"], "missing_input", task_id)
        return state["tasks"][task_id]

    def revise(self, task_id, assignment, *, actor):
        with self.store.lock():
            state = self.store.load()
            self._control(state, actor)
            item = self._item(state, task_id)
            require(item["card"]["status"] != "DONE", "stale_assignment", "closed tasks cannot be revised")
            for run in state["runs"].values():
                if run["task_id"] == task_id and run["outcome"] == "active":
                    run["outcome"] = "superseded"
                    run["ended_at"] = now()
            spec = Assignment.model_validate(assignment)
            old = Task.model_validate(item["card"])
            require((old.role, old.kind) == (spec.role, spec.kind), "invalid_assignment", "new role/kind requires a new task")
            profile = self._execution_profile(spec, state)
            if state["approved_sha"]:
                self._require_approved_checks(item["manifest"]["profile"], profile)
            replacement = Task(id=task_id, change=self.change, gate=old.gate, cycle=old.cycle,
                               task_revision=old.task_revision + 1, updated_at=now(), last_event_id=old.last_event_id,
                               **spec.model_dump(exclude={"checks"}))
            item["card"] = replacement.model_dump()
            item["manifest"] = self._resolver().manifest(replacement, profile, origin_kind=item["origin_kind"],
                                                         budget=state["budget_bytes"])
            for field in ("result", "summary", "checked_snapshot", "output_hashes", "accepted_seq"):
                item.pop(field, None)
            self.store.accept(state, "assignment_revised", actor)

    def start(self, task_id, **kwargs):
        try:
            return self._start(task_id, **kwargs)
        except ProcessError as exc:
            if exc.code not in {"busy", "projection_mismatch", "corrupt_journal", "wrong_controller"}:
                with self.store.lock():
                    state = self.store.load()
                    item = state["tasks"].get(task_id)
                    if item and item["card"]["status"] != "DONE":
                        item["card"]["status_reason"] = f"{exc.code}: {exc.detail}"
                        if exc.code == "budget_exceeded":
                            state["escalation_required_after"] = len(self.store.events()) + 1
                            state["escalation_reason"] = str(exc)
                        self.store.accept(state, "start_blocked", kwargs["actor"], details={"task_id": task_id, "reason": str(exc)})
            raise

    def _start(self, task_id, *, actor, provider=None, model=None, session_id=None,
              workspace=None, isolated_session=False, declared_snapshot=None):
        workspace = Path(workspace or self.root).resolve()
        with self.store.lock():
            state = self.store.load()
            item = self._item(state, task_id)
            card = Task.model_validate(item["card"])
            require(state["status"] not in {"ACCEPTED", "CANCELLED"} and item["round"] == state["round"], "stale_assignment", task_id)
            require(card.status != "DONE" and card.status_reason != "requirements changed", "stale_assignment", task_id)
            if card.kind in {"accept", "integrate"}:
                require(item["wave"] == state["wave"], "stale_assignment", task_id)
                require_delivery(self, state)
            active = [r for r in state["runs"].values() if r["outcome"] == "active"]
            require(not any(r["task_id"] == task_id or r["workspace"] == str(workspace) for r in active), "busy", "workspace/task already running")
            previous = [r for r in state["runs"].values() if r["task_id"] == task_id]
            require(len(previous) < state["max_attempts"], "budget_exceeded", "attempt limit")
            if previous and previous[-1].get("stopped_inventory") is not None:
                current = inventory(workspace, self.change)
                if current != previous[-1]["stopped_inventory"]:
                    require(declared_snapshot == digest(inventory(workspace, self.change, delivery=True)),
                            "stale_assignment", "partial work changed since stop; acknowledge the restored/revised snapshot")
                for path in changed(previous[-1]["baseline"], current):
                    permitted(card, path)
            require(git(workspace, "rev-parse", "HEAD").strip() == card.source_sha, "stale_assignment", "workspace HEAD differs from assignment")
            delivery = inventory(workspace, self.change, delivery=True)
            base_delivery = commit_inventory(workspace, card.source_sha, self.change)
            if delivery != base_delivery:
                require(declared_snapshot == digest(delivery), "stale_assignment", "dirty delivery requires explicit registered snapshot")
            human = card.role == "owner" and card.kind == "integrate"
            if not human:
                require(bool(provider and model and session_id), "missing_input", "actual provider, model and session required")
                unknown = {"unknown", "auto", "default", "pending", "n/a", "none", "?", "chatgpt", "codex", "claude"}
                require(model.lower() not in unknown and provider.lower() not in unknown and "<" not in model and ">" not in model,
                        "missing_input", "actual model/provider cannot be unknown, a placeholder or an application name")
            else:
                require(provider is None and model is None, "invalid_assignment", "human execution has no model")
            if card.role == "reviewer":
                review = item["manifest"]["profile"].get("review")
                require(review is not None, "missing_input", "exact review range")
                if review["subject"] == "code":
                    require(review["reviewed_sha"] == state["candidate_sha"]
                            and digest(delivery) == state.get("candidate_snapshot"), "stale_assignment", "review candidate changed")
                authors = [r for r in state["runs"].values()
                           if state["tasks"][r["task_id"]]["card"]["role"] in {"developer", "tester"}
                           and state["tasks"][r["task_id"]]["card"]["kind"] in {"implement", "test", "bug_fix", "review"}]
                require(state["external_review"] == "run" and bool(authors) and isolated_session,
                        "independence_required", "run choice and isolated reviewer session required")
                require(all(r.get("model") and r["model"] != model and r.get("session_id") != session_id for r in authors),
                        "independence_required", "model/session overlaps an author")
            origin_kind = item["origin_kind"]
            profile = item["manifest"]["profile"]
            if any(c["id"].endswith("/sensitivity") for c in profile["checks"]):
                require(card.actions.isolated_experiment, "access_required", "isolated sensitivity experiment permission")
                require(all(c["argv"] for c in profile["checks"] if c["id"].endswith("/sensitivity")),
                        "missing_input", "sensitivity requires a declared experiment command")
            refreshed = self._resolver().manifest(card, profile, origin_kind=origin_kind, budget=state["budget_bytes"])
            require(refreshed["sha256"] == item["manifest"]["sha256"], "stale_assignment", "input manifest changed")
            transfer_baseline = {}
            if card.kind == "transfer":
                text = refreshed["sources"][0]["text"]
                if previous:
                    transfer_baseline = previous[0]["transfer_baseline"]
                else:
                    validate_transfer(workspace, text, card.source_sha, preflight=True)
                # Store the pre-write target unit contents for later base comparison.
                from .sources import unit_meta, units
                for unit in units(text).values():
                    m = unit_meta(unit)
                    if "target" in m:
                        ref = normalize_ref(m["target"], card.source_sha)
                        p = safe_path(workspace, ref.path)
                        transfer_baseline.setdefault(ref.path, p.read_text(encoding="utf-8") if p.exists() else "")
            run_id = uuid.uuid4().hex
            card.status, card.status_reason = "IN_PROGRESS", None
            item["card"] = card.model_dump()
            if card.kind == "implement" and state["status"] == "READY_FOR_DEVELOPMENT":
                state["status"] = "IN_DEVELOPMENT"
            state["runs"][run_id] = {"run_id": run_id, "task_id": task_id, "actor": actor, "provider": provider,
                "model": model, "session_id": session_id, "workspace": str(workspace), "human": human,
                "revision": card.task_revision, "source_sha": card.source_sha, "manifest_sha256": refreshed["sha256"],
                "registered_delta": {"base_sha": card.source_sha, "snapshot_sha256": digest(delivery), "paths": changed(base_delivery, delivery)},
                "started_at": now(), "ended_at": None, "outcome": "active", "baseline": inventory(workspace, self.change),
                "checks": {}, "transfer_baseline": transfer_baseline, "usage": {"input_tokens": None, "output_tokens": None}}
            self.store.accept(state, "run_started", actor, details={"run_id": run_id, "task_id": task_id})
            return {"run_id": run_id, "task_id": task_id, "task_revision": card.task_revision, "source_sha": card.source_sha,
                    "manifest": refreshed, "card": item["card"], "registered_delta": state["runs"][run_id]["registered_delta"]}

    def _run(self, state, run_id):
        require(run_id in state["runs"], "stale_assignment", run_id)
        run = state["runs"][run_id]
        require(run["outcome"] == "active", "stale_assignment", "run is not active")
        return run, self._item(state, run["task_id"])

    def _proof(self, state, run, check_id, record):
        ref = "evidence-" + uuid.uuid4().hex
        record.update(run_id=run["run_id"], task_id=run["task_id"], id=check_id, recorded_at=now(),
                      snapshot=digest(inventory(Path(run["workspace"]), self.change, delivery=True)))
        path = self.store.runtime / "evidence" / (ref + ".json")
        text = json.dumps(record, ensure_ascii=False, sort_keys=True, indent=2)
        atomic_write(path, text)
        run["checks"][check_id] = {"ref": ref, "sha256": digest(text.encode()), "record": record}
        return ref

    def check(self, run_id, check_id, *, actor):
        with self.store.lock():
            state = self.store.load()
            run, item = self._run(state, run_id)
            specs = {c["id"]: c for c in item["manifest"]["profile"]["checks"]}
            require(check_id in specs and specs[check_id]["argv"], "missing_input", "declared command required")
            spec = specs[check_id]
            argv = [sys.executable if x == "{python}" else x for x in spec["argv"]]
            # Commands come from the pinned plan, never from result JSON.
            if Path(argv[0]).stem.lower() == "git" and len(argv) > 1 and argv[1] in {"push", "merge", "commit", "checkout", "switch", "reset", "revert", "tag"}:
                raise ProcessError("access_required", "Git mutations are separate authorized actions, not checks")
            before = inventory(Path(run["workspace"]), self.change, delivery=True)
            cwd, environment, experiment = Path(run["workspace"]), None, None
            if check_id.endswith("/sensitivity"):
                card = Task.model_validate(item["card"])
                require(card.actions.isolated_experiment, "access_required", "isolated experiment permission")
                experiment = self.store.runtime / "experiments" / uuid.uuid4().hex
                experiment.mkdir(parents=True)
                for relative in inventory(cwd, self.change):
                    source = safe_path(cwd, relative)
                    destination = safe_path(experiment, relative)
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(source, destination)
                for spelling in (str(cwd), cwd.as_posix()):
                    argv = [part.replace(spelling, str(experiment)) for part in argv]
                cwd = experiment
                environment = os.environ.copy()
                environment["PYTHONPATH"] = os.pathsep.join((str(cwd / "src"), str(cwd)))
            try:
                result = subprocess.run(argv, cwd=cwd, env=environment, capture_output=True, timeout=spec["timeout"])
                code = result.returncode
                output = (result.stdout + result.stderr).decode("utf-8", errors="replace")
                status, reason = ("PASS", None) if code == 0 else ("FAIL", "Command failed; classify in task evidence")
            except (OSError, subprocess.TimeoutExpired) as exc:
                code, output, status, reason = None, str(exc), "NOT_RUN", "Command did not complete"
            require(before == inventory(Path(run["workspace"]), self.change, delivery=True), "check_mutated_delivery", check_id)
            ref = self._proof(state, run, check_id, {"kind": "command", "actor": actor, "argv": argv,
                "cwd": str(cwd), "experiment_root": str(experiment) if experiment else None,
                "production_unchanged": True,
                "environment": {"platform": sys.platform, "python": sys.version}, "exit_code": code,
                "output": output, "status": status, "reason": reason})
            self.store.accept(state, "check_recorded", actor, details={"run_id": run_id, "check_id": check_id, "evidence_ref": ref})
            return {"id": check_id, "status": status, "reason": reason, "evidence_ref": ref}

    def attest(self, run_id, check_id, source_ref, *, actor, detail, status="PASS", reason=None):
        """Operator/environment recording of documentary or human evidence."""
        with self.store.lock():
            state = self.store.load()
            run, item = self._run(state, run_id)
            specs = {c["id"]: c for c in item["manifest"]["profile"]["checks"]}
            require(check_id in specs and specs[check_id]["argv"] is None, "invalid_check", "command checks must execute")
            require(actor != run["actor"] and bool(detail.strip()), "invalid_evidence", "independent recorder and detail required")
            source = self._resolver().resolve(source_ref, run["source_sha"])
            Check(id=check_id, status=status, evidence_ref="pending", reason=reason)
            ref = self._proof(state, run, check_id, {"kind": "attestation", "actor": actor, "detail": detail,
                       "source": source, "status": status, "reason": reason})
            self.store.accept(state, "attestation_recorded", actor, details={"run_id": run_id, "check_id": check_id})
            return {"id": check_id, "status": status, "reason": reason, "evidence_ref": ref}

    def _proof_valid(self, run, result, snapshot):
        refs = set(result.evidence_refs)
        for check in result.checks:
            if check.evidence_ref is None:
                require(check.status in {"SKIP", "NOT_RUN"}, "invalid_evidence", check.id)
                continue
            proof = run["checks"].get(check.id)
            require(proof is not None and proof["ref"] == check.evidence_ref, "invalid_evidence", check.id)
            record = proof["record"]
            require(record["status"] == check.status and record["reason"] == check.reason,
                    "invalid_evidence", "reported outcome differs from recorded outcome")
            refs.add(check.evidence_ref)

        by_ref = {proof["ref"]: proof for proof in run["checks"].values()}
        for ref in sorted(refs):
            proof = by_ref.get(ref)
            require(proof is not None and proof["record"]["run_id"] == run["run_id"], "invalid_evidence", ref)
            path = self.store.runtime / "evidence" / (ref + ".json")
            require(path.is_file() and digest(path.read_bytes()) == proof["sha256"], "invalid_evidence", "evidence modified")
            require(proof["record"]["snapshot"] == snapshot, "stale_evidence", "delivery changed after check")

    def _human_recording(self, state, scope, source, sha, author, actor):
        role = "analyst" if scope in state["dps"] and state["dps"][scope]["meta"]["addressed_to"] == "analyst" else "owner"
        kind = "resolve_findings" if role == "analyst" else scope if scope in {"approve", "accept", "escalation"} else "answer_dp"
        matches = [t for t in state["tasks"].values() if t["round"] == state["round"] and t["card"]["role"] == role
                   and t["card"]["kind"] == kind and t["card"]["status"] != "DONE"
                   and (scope in {"approve", "accept", "escalation"} or t["card"]["work_ref"].get("id") == scope)]
        if matches:
            item = matches[-1]
        else:
            request_event = self.store.accept(state, "decision_request_registered", actor,
                details={"scope": scope, "source_ref": source["ref"], "question": state["dps"].get(scope, {}).get("body")})
            profile = "analyst-resolve-findings" if role == "analyst" else "manager-" + kind.replace("_", "-")
            spec = {"role": role, "kind": kind, "source_sha": sha,
                    "work_ref": {"type": "request", "event_ref": self.change + "/" + request_event}, "check_profile": profile}
            task_id = self._make_task(state, spec, f"{state['round']}:{state['wave']}:decision:{scope}:{uuid.uuid4().hex}")
            item = state["tasks"][task_id]
            self.store.accept(state, "decision_task_created", actor, details={"task_id": task_id})
        active = [r for r in state["runs"].values() if r["task_id"] == item["card"]["id"] and r["outcome"] == "active"]
        if active:
            return item, active[-1], False
        run_id = uuid.uuid4().hex
        card = item["card"]
        card.update(status="IN_PROGRESS", status_reason=None)
        run = {"run_id": run_id, "task_id": card["id"], "actor": author, "provider": None, "model": None,
               "session_id": None, "workspace": str(self.root), "human": True, "execution_kind": "decision-recording",
               "revision": card["task_revision"], "source_sha": card["source_sha"], "manifest_sha256": item["manifest"]["sha256"],
               "started_at": now(), "ended_at": None, "outcome": "active", "baseline": inventory(self.root, self.change),
               "checks": {}, "usage": {"input_tokens": None, "output_tokens": None}, "transfer_baseline": {}}
        state["runs"][run_id] = run
        self.store.accept(state, "human_recording_started", actor, details={"run_id": run_id, "task_id": card["id"], "scope": scope})
        return item, run, role == "owner" and all(c["argv"] is None and c["id"] == card["check_profile"] + "/criteria"
                                                  for c in item["manifest"]["profile"]["checks"])

    def _finish_human_recording(self, state, item, run, source, record, actor):
        checks = []
        for spec in item["manifest"]["profile"]["checks"]:
            ref = self._proof(state, run, spec["id"], {"kind": "human-decision", "actor": actor, "source": source,
                              "decision": record, "status": "PASS", "reason": None})
            checks.append({"id": spec["id"], "status": "PASS", "evidence_ref": ref, "reason": None})
        card = item["card"]
        result = Result(contract_version="3.1", task_id=card["id"], run_id=run["run_id"], task_revision=card["task_revision"],
                        source_sha=card["source_sha"], outcome="completed", proposed_resolution="done", summary="Explicit human decision recorded.",
                        changed_paths=[], checks=checks, raised_dp=[], raised_bugs=[], evidence_refs=[], blocker=None)
        run.update(outcome="completed", ended_at=now(), stopped_inventory=inventory(self.root, self.change))
        card.update(status="DONE", resolution="done", status_reason=None)
        item.update(result=result.model_dump(), summary=result.summary, accepted_seq=len(self.store.events()) + 1,
                    checked_snapshot=digest(inventory(self.root, self.change, delivery=True)))
        receipt = {"result_hash": digest(result.model_dump()), "task_id": card["id"], "run_id": run["run_id"], "status": "DONE", "resolution": "done"}
        state["receipts"][run["run_id"]] = receipt
        self.store.accept(state, "human_result_accepted", actor, details=receipt)

    def _findings(self, state, run, result):
        for values, folder, target in ((result.raised_dp, "dp", "dps"), (result.raised_bugs, "bugs", "bugs")):
            for object_id in values:
                require(bool(re.fullmatch(r"DP-[A-Z]-\d+" if folder == "dp" else r"BUG-\d+", object_id)), "invalid_result", object_id)
                path = f"docs/project_management/changes/{self.change}/{folder}/{object_id}.md"
                card = Task.model_validate(state["tasks"][run["task_id"]]["card"])
                permitted(card, path)
                meta, body = read_document(safe_path(Path(run["workspace"]), path).read_text(encoding="utf-8"))
                require(meta.get("id") == object_id and bool(body.strip()), "invalid_finding", object_id)
                if target == "bugs":
                    require(meta.get("severity") in {"critical", "major", "minor"} and bool(meta.get("req")), "invalid_finding", object_id)
                    roles = meta.get("fix_roles", [meta.get("fix_role")])
                    require(isinstance(roles, list) and roles and set(roles) <= {"manager", "analyst", "developer", "tester"}, "invalid_finding", "fix roles")
                    require(len(roles) == 1 or meta.get("fix_role") in roles, "invalid_finding", "multi-role bug requires its responsible fix_role")
                    meta["fix_roles"] = list(dict.fromkeys(roles))
                    meta.setdefault("fix_role", roles[0])
                else:
                    require(meta.get("addressed_to") in {"owner", "analyst"}, "invalid_finding", object_id)
                if object_id not in state[target]:
                    meta["status"] = "OPEN"
                    state[target][object_id] = {"meta": meta, "body": body, "origin": run["task_id"], "decision": None}

    def finish(self, payload, *, actor):
        result = Result.model_validate(payload)
        with self.store.lock():
            state = self.store.load(coherent=False)
            receipt = state["receipts"].get(result.run_id)
            if receipt:
                require(receipt["result_hash"] == digest(payload), "duplicate_conflict", result.run_id)
                self.store.project(state)
                self.store.check_projections(state)
                return receipt
            self.store.check_projections(state)
            require(state["status"] not in {"ACCEPTED", "CANCELLED"}, "stale_assignment", "change is terminal")
            run, item = self._run(state, result.run_id)
            card = Task.model_validate(item["card"])
            require((result.task_id, result.task_revision, result.source_sha) == (card.id, card.task_revision, card.source_sha)
                    and run["revision"] == card.task_revision and item["round"] == state["round"]
                    and run["manifest_sha256"] == item["manifest"]["sha256"], "stale_assignment", card.id)
            workspace = Path(run["workspace"])
            actual = inventory(workspace, self.change)
            paths = changed(run["baseline"], actual)
            require(paths == sorted(result.changed_paths), "invalid_diff", f"actual changed paths: {paths}")
            for path in paths:
                permitted(card, path)
            expected = {c["id"] for c in item["manifest"]["profile"]["checks"]}
            reported = {c.id for c in result.checks}
            require(reported <= expected, "invalid_check", "unknown check IDs")
            snapshot = digest({path: value for path, value in actual.items() if delivery_path(path, self.change)})
            self._proof_valid(run, result, snapshot)
            if result.proposed_resolution == "done":
                require(reported == expected, "missing_checks", ",".join(sorted(expected - reported)))
                for check in result.checks:
                    exception = state["decisions"].get("exception:" + check.id)
                    require(check.status == "PASS" or (exception and exception["sha"] == card.source_sha
                            and exception["snapshot"] == snapshot), "checks_not_passed", check.id)
            self._findings(state, run, result)
            for path in paths:
                for collection, folder in (("bugs", "bugs"), ("dps", "dp")):
                    prefix = f"docs/project_management/changes/{self.change}/{folder}/"
                    object_id = Path(path).stem
                    if path.startswith(prefix) and object_id in state[collection]:
                        meta, body = read_document(safe_path(workspace, path).read_text(encoding="utf-8"))
                        saved = state[collection][object_id]
                        require(meta.get("id") == object_id, "invalid_finding", object_id)
                        if collection == "bugs" and "fix_roles" in meta:
                            require(meta["fix_roles"] == saved["meta"]["fix_roles"], "access_required", "fix group needs an explicit new assignment")
                        saved["body"] = finding_body(body)
                        saved["meta"].update({k: v for k, v in meta.items() if k not in {"status", "changes_reqs", "fixed_snapshot", "registered_decision", "verification_assignment"}})
            require(result.proposed_resolution != "done" or not any(state["dps"][d]["meta"].get("blocking", True) for d in result.raised_dp),
                    "decision_required", "blocking DP cannot be hidden under done")
            if card.role == "owner" and card.kind in {"approve", "accept", "escalation"} and result.proposed_resolution == "done":
                require(card.kind in state["decisions"], "decision_required", card.kind)
            if card.role == "manager" and card.kind == "intake" and result.proposed_resolution == "done":
                require("intake" in state["decisions"], "decision_required", "Owner must confirm intake")
            if card.kind in {"answer_dp", "resolve_findings"} and result.proposed_resolution == "done" and card.work_ref.id in state["dps"]:
                require(state["dps"][card.work_ref.id]["decision"] is not None, "decision_required", card.work_ref.id)
            if card.kind == "transfer" and result.proposed_resolution == "done":
                validate_transfer(workspace, item["manifest"]["sources"][0]["text"], card.source_sha, run["transfer_baseline"])
                for path in paths:
                    if path.endswith(".puml"):
                        png = path[:-5] + ".png"
                        if png in run["baseline"]:
                            require(png in paths, "invalid_transfer", "tracked PNG must be updated: " + png)
            if card.kind == "integrate" and result.proposed_resolution == "done":
                require(state["integrated_sha"] is not None, "integration_unconfirmed", card.id)
            run.update(outcome=result.outcome, ended_at=now(), stopped_inventory=actual)
            item["summary"] = result.summary
            item["result"] = result.model_dump()
            for check_id in sorted(expected - reported):
                item["result"]["checks"].append({"id": check_id, "status": "NOT_RUN", "evidence_ref": None,
                                                "reason": "Run stopped or findings prevented this check"})
            if result.outcome == "blocked":
                card.status_reason = f"{result.blocker.code}: {result.blocker.detail}"
            else:
                card.status, card.resolution, card.status_reason = "DONE", result.proposed_resolution, None
            item["card"] = card.model_dump()
            item["checked_snapshot"] = snapshot
            item["contributed_paths"] = sorted(set(item.get("contributed_paths", [])) | set(paths))
            item["output_hashes"] = {path: actual.get(path) for path in item["contributed_paths"]}
            item["accepted_seq"] = len(self.store.events()) + 1
            change_path = f"docs/project_management/changes/{self.change}/change.md"
            if change_path in paths:
                _, state["change_body"] = read_document(safe_path(workspace, change_path).read_text(encoding="utf-8"))
            self._mark_fixed(state, actual, item["checked_snapshot"])
            receipt = {"result_hash": digest(payload), "task_id": card.id, "run_id": result.run_id,
                       "status": card.status, "resolution": card.resolution}
            state["receipts"][result.run_id] = receipt
            self.store.accept(state, "result_accepted", actor, details=receipt)
            return receipt

    def stop(self, run_id, *, actor, code, detail):
        blocker = Blocker(code=code, detail=detail).model_dump()
        with self.store.lock():
            state = self.store.load()
            require(run_id in state["runs"], "stale_assignment", run_id)
            existing = state["runs"][run_id]
            if existing["outcome"] == "blocked" and existing.get("blocker") == blocker:
                return {"run_id": run_id, "status": "IN_PROGRESS", "blocker": blocker}
            run, item = self._run(state, run_id)
            card = Task.model_validate(item["card"])
            actual = inventory(Path(run["workspace"]), self.change)
            violations = []
            for path in changed(run["baseline"], actual):
                try:
                    permitted(card, path)
                except ProcessError:
                    violations.append(path)
            item["contributed_paths"] = sorted(set(item.get("contributed_paths", [])) |
                                               (set(changed(run["baseline"], actual)) - set(violations)))
            run.update(outcome="blocked", ended_at=now(), stopped_inventory=actual, blocker=blocker, stop_violations=violations)
            card.status_reason = f"{code}: {detail}" + ("; unauthorized delta: " + ",".join(violations) if violations else "")
            item["card"], item["summary"] = card.model_dump(), detail
            self.store.accept(state, "run_stopped", actor, details={"run_id": run_id, "blocker": blocker, "violations": violations})
            return {"run_id": run_id, "status": card.status, "blocker": blocker, "violations": violations}

    def decision(self, scope, *, actor, author, source_ref, sha, choice, detail, changes_reqs=None, temporary_rule=None, return_condition=None):
        with self.store.lock():
            original = self.store.load()
            state = deepcopy(original)
            self._control(state, actor)
            commit(self.root, sha)
            source = self._resolver().resolve(source_ref, sha)
            require(bool(author) and bool(detail) and actor != author, "invalid_decision", "author/recorder/detail required")
            record = {"author": author, "recorded_by": actor, "source": source, "sha": sha,
                      "choice": choice, "detail": detail, "recorded_at": now(), "changes_reqs": changes_reqs or [],
                      "temporary_rule": temporary_rule, "return_condition": return_condition}
            record["snapshot"] = digest(commit_inventory(self.root, sha, self.change))
            record["event_seq"] = len(self.store.events())
            old = state["decisions"].get(scope)
            if old and all(old.get(k) == v for k, v in record.items() if k not in {"recorded_at", "event_seq"}):
                event = next(e for e in reversed(self.store.events()) if e["type"] == "decision_registered" and e["details"]["scope"] == scope)
                return self.change + "/" + event["event_id"]
            require(state["status"] not in {"ACCEPTED", "CANCELLED"}, "stale_assignment", "change is terminal")
            if scope == "approve":
                require(state["status"] == "APPROVAL" and (choice in {"run", "skip"} or
                        (choice == "approve" and state["external_review"] in {"run", "skip"})), "invalid_decision", "approval needs run/skip")
                state["approved_sha"] = sha
                if choice != "approve":
                    state["external_review"] = choice
            elif scope == "external_review":
                require(choice in {"run", "skip"}, "invalid_decision", "review choice required")
                state["external_review"] = choice
            elif scope == "accept":
                require(state["status"] == "DONE" and choice == "accept" and sha == state["candidate_sha"], "invalid_decision", "accept candidate")
                require_delivery(self, state)
            elif scope in state["dps"]:
                require(choice in {"ACCEPTED", "DECLINED", "ON_HOLD"}, "invalid_decision", choice)
                require(choice != "ON_HOLD" or bool(return_condition and return_condition.strip()), "invalid_decision", "deferral needs a return condition")
                dp = state["dps"][scope]
                if dp["meta"]["addressed_to"] == "analyst":
                    require(not changes_reqs, "invalid_decision", "clarification cannot change behavior")
                dp["meta"].update(status=choice, changes_reqs=changes_reqs or [])
                dp["decision"] = record
                dp["applied"] = False
            elif scope in state["bugs"]:
                require(choice == "DEFERRED", "invalid_decision", "bug deferral requires explicit DEFERRED")
                require(bool(return_condition and return_condition.strip()), "invalid_decision", "deferral needs a return condition")
                state["bugs"][scope]["meta"]["status"] = "DEFERRED"
                state["bugs"][scope]["decision"] = record
            elif scope.startswith("verifier:"):
                bug_id = scope.split(":", 1)[1]
                require(bug_id in state["bugs"] and choice in {"tester", "reviewer", "tester+reviewer"},
                        "invalid_decision", "verification assignment")
                require(choice == "tester" or state["external_review"] == "run",
                        "invalid_decision", "Reviewer requires run choice")
                bug = state["bugs"][bug_id]
                bug["verification"] = record
                bug.pop("verified_runs", None)
            elif scope.startswith("exception:"):
                require(choice == "accept_risk", "invalid_decision", "exception needs explicit risk acceptance")
                require(bool(return_condition and return_condition.strip()), "invalid_decision", "exception needs a return condition")
            elif scope == "escalation":
                require(choice in {"accept_risk", "reduce_scope", "cancel"}, "invalid_decision", choice)
            elif scope == "intake":
                require(state["status"] == "INTAKE" and choice == "confirm", "invalid_decision", "intake confirmation")
            else:
                raise ProcessError("invalid_decision", scope)
            state["decisions"][scope] = record
            planned = state
            state = original
            item, run, automatic = self._human_recording(state, scope, source, sha, author, actor)
            for field in ("decisions", "dps", "bugs", "approved_sha", "external_review"):
                state[field] = planned[field]
            if scope in state["dps"]:
                previous_refs = {self.change + "/" + e["event_id"] for e in self.store.events()
                                 if e["type"] == "decision_registered" and e["details"]["scope"] == scope}
                for task in state["tasks"].values():
                    if task["card"]["kind"] == "apply_decisions" and task["card"]["work_ref"].get("event_ref") in previous_refs and task["card"]["status"] != "DONE":
                        task["card"].update(status="DONE", resolution="cancelled", status_reason="Decision superseded")
                        for attempt in state["runs"].values():
                            if attempt["task_id"] == task["card"]["id"] and attempt["outcome"] == "active":
                                attempt.update(outcome="superseded", ended_at=now())
            if scope == "external_review" and choice == "skip":
                for task in state["tasks"].values():
                    if task["card"]["role"] == "reviewer" and task["card"]["status"] != "DONE":
                        task["card"].update(status="DONE", resolution="cancelled", status_reason="Owner skipped review")
                        for attempt in state["runs"].values():
                            if attempt["task_id"] == task["card"]["id"] and attempt["outcome"] == "active":
                                attempt.update(outcome="cancelled", ended_at=now())
            record["event_seq"] = len(self.store.events()) + 1
            event = self.store.accept(state, "decision_registered", actor, details={"scope": scope, **record})
            if automatic:
                self._finish_human_recording(state, item, run, source, record, actor)
            return self.change + "/" + event

    def candidate(self, sha, *, actor):
        with self.store.lock():
            state = self.store.load()
            self._control(state, actor)
            require(state["status"] not in {"ACCEPTED", "CANCELLED"}, "stale_assignment", "change is terminal")
            expected = commit_inventory(self.root, sha, self.change)
            require(expected == inventory(self.root, self.change, delivery=True), "stale_candidate", "working delivery differs from commit")
            require(not any(r["outcome"] == "active" for r in state["runs"].values()), "busy", "active run")
            prefix = f"docs/project_management/changes/{self.change}/"
            completed = sorted((t for t in state["tasks"].values() if t["round"] == state["round"]
                                and t["card"]["resolution"] == "done"), key=lambda t: t.get("accepted_seq", 0))
            latest_outputs = {}
            for item in completed:
                for path, value in item.get("output_hashes", {}).items():
                    if delivery_path(path, self.change):
                        latest_outputs[path] = (value, item["card"]["id"])
            require(all(expected.get(path) == value for path, (value, _) in latest_outputs.items()),
                    "incomplete_candidate", "candidate omits accepted task outputs")
            for item in completed:
                paths = [p for p in item.get("output_hashes", {}) if p in latest_outputs]
                if paths:
                    item["result_commit"] = {"sha": sha, "basis": "aggregate accepted delivery", "superseded_paths":
                                             {p: latest_outputs[p][1] for p in paths if latest_outputs[p][1] != item["card"]["id"]}}
            old_sha, old_snapshot = state.get("candidate_sha"), state.get("candidate_snapshot")
            if old_sha and old_sha != sha:
                require(state["status"] != "DONE" or not state["integrated_sha"],
                        "integration_confirmed", "finish the confirmed integration before replacing its candidate")
                delta = delivery_diff(self.root, old_sha, sha, self.change)
                if not delta:
                    state.setdefault("reuse_evidence", []).append({"from_sha": old_sha, "to_sha": sha,
                        "basis": "identical delivery tree; process/report artifacts excluded", "changed_paths": []})
                elif state["status"] == "DONE":
                    outputs = transfer_outputs(state, self.change)
                    require(all(path in outputs and not path.startswith(prefix) and expected.get(path) == outputs[path]
                                for path in delta),
                            "stale_evidence", "delivery changed after DONE; register the defect and retest")
                    state.setdefault("equivalences", {})[old_snapshot] = digest(expected)
                    state.setdefault("reuse_evidence", []).append({"from_sha": old_sha, "to_sha": sha,
                        "basis": "validated transfer only; all other delivered files identical", "changed_paths": delta})
                state["integrated_sha"] = None
            state["candidate_sha"] = state["delivery_sha"] = sha
            state["candidate_snapshot"] = digest(expected)
            state["has_increment"] = has_increment(self.root, sha, self.change, expected)
            self._mark_fixed(state, inventory(self.root, self.change), state["candidate_snapshot"])
            self.store.accept(state, "candidate_registered", actor, details={"verified_sha": sha})

    def _mark_fixed(self, state, files, snapshot):
        for bug_id, bug in state["bugs"].items():
            if bug["meta"]["status"] not in {"OPEN", "FIXED"}:
                continue
            fixes = [t for t in state["tasks"].values() if t["card"]["kind"] == "bug_fix" and t["card"]["work_ref"].get("id") == bug_id
                     and t["round"] == state["round"] and t["wave"] == state["wave"]]
            if (fixes and {t["card"]["role"] for t in fixes} == set(bug["meta"]["fix_roles"])
                    and all(t["card"]["resolution"] == "done" for t in fixes)
                    and all(files.get(path) == value for t in fixes for path, value in t.get("output_hashes", {}).items())):
                bug["meta"].update(status="FIXED", fixed_snapshot=snapshot)

    def close_bug(self, bug_id, run_id, *, actor, passed=True):
        with self.store.lock():
            state = self.store.load()
            require(bug_id in state["bugs"] and run_id in state["runs"], "missing_input", bug_id)
            bug, run = state["bugs"][bug_id], state["runs"][run_id]
            role = state["tasks"][run["task_id"]]["card"]["role"]

            def verified(verifier, attempt, resolution):
                route = "test" if verifier == "tester" else "code_review"
                item = completed_task(state, latest_task(state, route))
                return (item is not None and item["card"]["status"] == "DONE"
                        and item["card"]["resolution"] == resolution and item["result"]["run_id"] == attempt
                        and item["checked_snapshot"] == state["candidate_snapshot"])

            require(state["status"] == "READY_FOR_TEST" and bug["meta"]["status"] == "FIXED"
                    and role in {"tester", "reviewer"} and run["outcome"] == "completed"
                    and verified(role, run_id, "done" if passed else "has_bugs"),
                    "independent_verification_required", bug_id)
            fix_runs = [r for r in state["runs"].values() if state["tasks"][r["task_id"]]["card"]["kind"] == "bug_fix"
                        and state["tasks"][r["task_id"]]["card"]["work_ref"].get("id") == bug_id]
            require(all(r["session_id"] != run["session_id"] for r in fix_runs), "independent_verification_required", "fix session")
            origin_role = state["tasks"][bug["origin"]]["card"]["role"]
            default = "reviewer" if origin_role == "reviewer" else "tester"
            required = bug.get("verification", {}).get("choice", default).split("+")
            require(role in required and ("reviewer" not in required or state["external_review"] == "run"),
                    "access_required", "explicit reassignment needed")
            if passed:
                confirmations = bug.setdefault("verified_runs", {})
                confirmations[role] = run_id
                if all(verified(r, confirmations.get(r), "done") for r in required):
                    bug["meta"]["status"] = "CLOSED"
            else:
                require(bug_id in state["tasks"][run["task_id"]]["result"]["raised_bugs"],
                        "independent_verification_required", "failed verification must identify the bug")
                bug.pop("verified_runs", None)
                bug["meta"]["status"] = "OPEN"
                bug["meta"]["reopens"] = bug["meta"].get("reopens", 0) + 1
                state["escalation_required_after"] = len(self.store.events()) + 1
                state["escalation_reason"] = "Repeated defect: " + bug_id
            self.store.accept(state, "bug_verified", actor, details={
                "bug": bug_id, "run_id": run_id, "verified_sha": state["candidate_sha"],
                "role": role, "passed": passed, "status": bug["meta"]["status"]})

    def integration(self, run_id, *, actor, target, sha):
        with self.store.lock():
            state = self.store.load()
            self._control(state, actor)
            run, item = self._run(state, run_id)
            require(item["card"]["kind"] == "integrate" and state["decisions"].get("accept")
                    and state["decisions"]["accept"]["sha"] == state["candidate_sha"], "decision_required", "accepted candidate required")
            card = Task.model_validate(item["card"])
            require_delivery(self, state)
            require(card.actions.merge, "access_required", "separate integration permission required")
            declared = item["manifest"]["profile"]["integration_target"]
            expected_target = declared["ref"] if declared["kind"] == "local" else declared["remote"] + ":" + declared["ref"]
            require(target == expected_target, "access_required", "target differs from assigned delivery source")
            if declared["kind"] == "remote":
                require(card.actions.network, "access_required", "remote verification permission")
                rows = git(self.root, "ls-remote", "--exit-code", declared["remote"], declared["ref"]).splitlines()
                require(len(rows) == 1 and rows[0].split()[1] == declared["ref"], "integration_unconfirmed", "remote ref not unique")
                target_sha = rows[0].split()[0]
            else:
                target_sha = git(self.root, "rev-parse", target + "^{commit}").strip()
            require(target_sha == sha, "integration_unconfirmed", "target ref does not point to stated SHA")
            commit(self.root, sha)
            candidate = state["candidate_sha"]
            method = declared.get("method", "merge")
            if method not in ("squash", "rebase"):
                # The candidate must be reachable from the target, even for identical trees.
                require(not git(self.root, "rev-list", "--max-count=1", f"{sha}..{candidate}"),
                        "integration_unconfirmed", "accepted candidate is not an ancestor of the target")
            require(not delivery_diff(self.root, candidate, sha, self.change),
                    "integration_changed_content", "new verification and acceptance required")
            state["integrated_sha"] = sha
            self.store.accept(state, "integration_confirmed", actor, details={
                "run_id": run_id, "target": target, "method": method, "candidate_sha": candidate, "integrated_sha": sha})

    def cancel(self, *, actor, decision_ref):
        with self.store.lock():
            state = self.store.load()
            self._control(state, actor)
            require(state["status"] != "ACCEPTED", "invalid_transition", "accepted changes require a new change")
            source = self._resolver().resolve(decision_ref, state["delivery_sha"])
            require(state["decisions"].get("escalation", {}).get("choice") == "cancel", "decision_required", "Owner cancellation")
            state["status"] = "CANCELLED"
            for item in state["tasks"].values():
                if item["card"]["status"] != "DONE":
                    item["card"].update(status="DONE", resolution="cancelled", status_reason="Owner cancelled")
            for run in state["runs"].values():
                if run["outcome"] == "active":
                    run.update(outcome="cancelled", ended_at=now())
            self.store.accept(state, "change_cancelled", actor, details={"decision_ref": source})

    def recover(self):
        with self.store.lock():
            state = self.store.load(coherent=False)
            self.store.project(state)
            self.store.check_projections(state)
            return state["last_event_id"]

    def status(self):
        with self.store.lock():
            return self.store.load()

    def next(self, *, actor):
        with self.store.lock():
            state = self.store.load()
            self._control(state, actor)
            before = digest(state)
            outcome = advance(self, state)
            if digest(state) != before:
                self.store.accept(state, "workflow_step", actor, details=outcome)
            return outcome
