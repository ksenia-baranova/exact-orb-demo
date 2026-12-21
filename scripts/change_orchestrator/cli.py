"""Operator CLI. Registration is explicit and separate from workflow advancement."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from pydantic import ValidationError

from .contracts import Assignment, Check, ProcessError, Result, SourceRef, Task
from .engine import CODE_ROOT, Engine, changed
from .sources import digest, inventory


def load(path):
    def unique(pairs):
        out = {}
        for key, value in pairs:
            if key in out:
                raise ProcessError("invalid_json", "duplicate key: " + key)
            out[key] = value
        return out
    return json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=unique)


def human_result(engine, run_id, actor, summary):
    state = engine.status()
    run = state["runs"][run_id]
    item = state["tasks"][run["task_id"]]
    card = item["card"]
    if not run["human"]:
        raise ProcessError("invalid_assignment", "human-result requires owner/integrate")
    checks = [{"id": key, "status": proof["record"]["status"], "reason": proof["record"]["reason"], "evidence_ref": proof["ref"]}
              for key, proof in run["checks"].items()]
    return engine.finish({"contract_version": "3.1", "task_id": card["id"], "run_id": run_id,
            "task_revision": card["task_revision"], "source_sha": card["source_sha"], "outcome": "completed",
            "proposed_resolution": "done", "summary": summary,
            "changed_paths": changed(run["baseline"], inventory(Path(run["workspace"]), engine.change)),
            "checks": checks, "raised_dp": [], "raised_bugs": [], "evidence_refs": [], "blocker": None}, actor=actor)


def main(argv=None):
    parser = argparse.ArgumentParser(description="v3.1 change lifecycle (explicit opt-in)")
    parser.add_argument("--root", type=Path, default=CODE_ROOT)
    parser.add_argument("--pilot", action="store_true", help="isolated repository only; never activates this checkout")
    sub = parser.add_subparsers(dest="command", required=True)
    validate = sub.add_parser("validate")
    validate.add_argument("kind", choices=["task", "result", "assignment", "source"])
    validate.add_argument("file")
    schema = sub.add_parser("schema")
    schema.add_argument("kind", choices=["task", "result", "assignment", "source", "check"])
    sub.add_parser("prepare-switch")
    for command in ("new", "bind", "start", "result", "stop", "check", "attest", "next", "status", "context",
                    "recover", "decision", "candidate", "integration", "human-result", "close-bug", "cancel", "revise", "snapshot"):
        p = sub.add_parser(command)
        p.add_argument("change")
        if command not in {"status", "context", "recover", "snapshot"}:
            p.add_argument("--actor", required=True)
        if command in {"new", "bind", "result", "revise"}:
            p.add_argument("--file", required=True)
        if command in {"start", "context", "revise"}:
            p.add_argument("--task", required=True)
        if command in {"stop", "check", "attest", "integration", "human-result", "close-bug"}:
            p.add_argument("--run", required=True)
        if command in {"check", "attest"}:
            p.add_argument("--check-id", required=True)
        if command in {"attest", "decision", "cancel"}:
            p.add_argument("--source", required=True, help="JSON SourceRef file")
        if command in {"attest", "decision", "stop"}:
            p.add_argument("--detail", required=True)
        if command in {"candidate", "integration", "decision"}:
            p.add_argument("--sha", required=True)
        if command == "new":
            p.add_argument("--type", choices=["feature", "refactor"], default="feature")
        if command == "start":
            p.add_argument("--provider")
            p.add_argument("--model")
            p.add_argument("--session-id")
            p.add_argument("--workspace", type=Path)
            p.add_argument("--isolated-session", action="store_true")
            p.add_argument("--declared-snapshot")
        if command == "stop":
            p.add_argument("--code", required=True)
        if command == "decision":
            p.add_argument("--scope", required=True)
            p.add_argument("--author", required=True)
            p.add_argument("--choice", required=True)
            p.add_argument("--changes-reqs", nargs="*", default=[])
            p.add_argument("--temporary-rule")
            p.add_argument("--return-condition")
        if command == "integration":
            p.add_argument("--target", required=True, help="verified local/remote-tracking ref; fetch separately")
        if command == "human-result":
            p.add_argument("--summary", required=True)
        if command == "close-bug":
            p.add_argument("--bug", required=True)
            p.add_argument("--failed", action="store_true", help="record failed independent recheck and reopen")
    args = parser.parse_args(argv)
    try:
        if args.command == "schema":
            model = {"task": Task, "result": Result, "assignment": Assignment, "source": SourceRef, "check": Check}[args.kind]
            result = model.model_json_schema()
            result["$schema"] = "https://json-schema.org/draft/2020-12/schema"
        elif args.command == "validate":
            model = {"task": Task, "result": Result, "assignment": Assignment, "source": SourceRef}[args.kind]
            result = model.model_validate(load(args.file)).model_dump()
        elif args.command == "prepare-switch":
            base = args.root / "docs/development_approach"
            files = [args.root / name for name in ("AGENTS.md", ".orchestrator/config.json", "docs/requirements/README.md")]
            files.extend(sorted(p for p in base.rglob("*") if "experiments" not in p.parts))
            result = {"activation_performed": False, "owner_decision_required": not Engine.is_active(args.root),
                      "candidate_files": {p.relative_to(args.root).as_posix(): digest(p.read_bytes()) for p in files if p.is_file()},
                      "instructions": "Read-only inventory. No migration is automatic."}
        else:
            e = Engine(args.root, args.change, pilot=args.pilot)
            actor = getattr(args, "actor", None)
            if args.command == "new":
                result = e.create(load(args.file), actor=actor, change_type=args.type)
            elif args.command == "bind":
                result = e.bind(load(args.file), actor=actor)
            elif args.command == "start":
                result = e.start(args.task, actor=actor, provider=args.provider, model=args.model, session_id=args.session_id,
                                 workspace=args.workspace, isolated_session=args.isolated_session, declared_snapshot=args.declared_snapshot)
            elif args.command == "result":
                result = e.finish(load(args.file), actor=actor)
            elif args.command == "stop":
                result = e.stop(args.run, actor=actor, code=args.code, detail=args.detail)
            elif args.command == "check":
                result = e.check(args.run, args.check_id, actor=actor)
            elif args.command == "attest":
                result = e.attest(args.run, args.check_id, load(args.source), actor=actor, detail=args.detail)
            elif args.command == "decision":
                result = e.decision(args.scope, actor=actor, author=args.author, source_ref=load(args.source), sha=args.sha,
                                    choice=args.choice, detail=args.detail, changes_reqs=args.changes_reqs,
                                    temporary_rule=args.temporary_rule, return_condition=args.return_condition)
            elif args.command == "candidate":
                result = e.candidate(args.sha, actor=actor)
            elif args.command == "integration":
                result = e.integration(args.run, actor=actor, target=args.target, sha=args.sha)
            elif args.command == "human-result":
                result = human_result(e, args.run, actor, args.summary)
            elif args.command == "close-bug":
                result = e.close_bug(args.bug, args.run, actor=actor, passed=not args.failed)
            elif args.command == "cancel":
                result = e.cancel(actor=actor, decision_ref=load(args.source))
            elif args.command == "revise":
                result = e.revise(args.task, load(args.file), actor=actor)
            elif args.command == "recover":
                result = e.recover()
            elif args.command == "next":
                result = e.next(actor=actor)
            elif args.command == "snapshot":
                result = {"delivery_snapshot": digest(inventory(args.root, args.change, delivery=True))}
            else:
                state = e.status()
                if args.command == "context":
                    result = state["tasks"][args.task]["manifest"]
                else:
                    result = {"status": state["status"], "process_version": "3.1", "external_review": state["external_review"],
                              "candidate_sha": state["candidate_sha"], "integrated_sha": state["integrated_sha"],
                              "exceptions": {k: v for k, v in state["decisions"].items() if k.startswith("exception:")},
                              "bugs": {k: v["meta"]["status"] for k, v in state["bugs"].items()},
                              "dps": {k: v["meta"]["status"] for k, v in state["dps"].items()},
                              "waiting": state.get("waiting", []), "tasks": {k: {field: v["card"][field] for field in
                              ("role", "kind", "status", "resolution", "status_reason", "updated_at")} for k, v in state["tasks"].items()}}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (ProcessError, ValidationError, OSError, ValueError, KeyError) as exc:
        print(json.dumps({"error": getattr(exc, "code", "invalid_input"), "detail": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
