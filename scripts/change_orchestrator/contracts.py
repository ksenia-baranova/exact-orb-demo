"""Versioned wire contracts, shared by the CLI and generated JSON Schemas."""
from __future__ import annotations

from pathlib import PurePosixPath
from datetime import datetime
from typing import Literal
import re

from pydantic import BaseModel, ConfigDict, Field, model_validator

VERSION = "3.1"
ROLES = {
    "manager": {"intake", "summary", "apply_decisions", "bug_fix"},
    "analyst": {"analysis", "resolve_findings", "apply_decisions", "transfer", "bug_fix"},
    "developer": {"review", "implement", "bug_fix", "apply_decisions", "integrate"},
    "tester": {"review", "test", "bug_fix", "apply_decisions"},
    "reviewer": {"code_review", "apply_decisions"},
    "owner": {"answer_dp", "escalation", "approve", "accept", "integrate"},
}
GATES = ("INTAKE", "ANALYSIS", "ALIGNMENT", "APPROVAL", "READY_FOR_DEVELOPMENT",
         "IN_DEVELOPMENT", "READY_FOR_TEST", "BUG_FIX", "DONE", "ACCEPTED", "CANCELLED")
HUMAN_CHECKS = [f"owner-integrate/{name}" for name in ("authorization", "target", "content", "checks")]


class ProcessError(ValueError):
    def __init__(self, code: str, detail: str):
        self.code, self.detail = code, detail
        super().__init__(f"{code}: {detail}")


def require(condition, code, detail):
    if not condition:
        raise ProcessError(code, detail)


def relative_path(value: str) -> str:
    p = PurePosixPath(value)
    require(bool(value) and "\\" not in value and not p.is_absolute()
            and ".." not in p.parts and ":" not in value and "\x00" not in value,
            "invalid_path", value)
    return p.as_posix()


def fixed_sha(value: str) -> str:
    require(bool(re.fullmatch(r"[0-9a-f]{40}", value)), "invalid_sha", value)
    return value


class Wire(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class SourceRef(Wire):
    type: Literal["request", "change", "plan_step", "requirement", "contract", "acceptance_scenario",
                  "test_case", "bug", "dp", "decision", "delivery", "document", "code"]
    path: str | None = None
    event_ref: str | None = None
    sha: str | None = None
    id: str | None = None
    selector: str | None = None

    @model_validator(mode="after")
    def coherent(self):
        require(bool(self.path) != bool(self.event_ref), "invalid_ref", "exactly one path/event_ref")
        if self.event_ref:
            require(self.type in {"request", "decision", "delivery"} and not self.sha and not self.selector,
                    "invalid_ref", "event reference fields")
            require(bool(re.fullmatch(r"[a-z][a-z0-9-]*/[\w-]+", self.event_ref)), "invalid_ref", self.event_ref)
        else:
            relative_path(self.path)
            require("#" not in self.path and " @ " not in self.path, "invalid_ref", self.path)
            if self.sha:
                fixed_sha(self.sha)
            defaults = {"requirement": "req", "contract": "contract", "acceptance_scenario": "as", "test_case": "test"}
            if self.id and not self.selector and self.type in defaults:
                self.selector = defaults[self.type] + ":" + self.id
            require(bool(self.selector), "invalid_ref", "selector is required")
            require(self.selector == "whole" or bool(re.fullmatch(r"(?:req|contract|as|test|heading):.+|lines:[1-9]\d*-[1-9]\d*", self.selector)),
                    "invalid_ref", self.selector)
            if self.type in {"plan_step", "requirement", "acceptance_scenario", "test_case", "bug", "dp"}:
                require(bool(self.id), "invalid_ref", "object id required")
            if self.type == "contract":
                require(bool(self.id) or self.selector.startswith("heading:"), "invalid_ref", "legacy contract needs heading")
        return self


class Actions(Wire):
    commit: bool = False
    push: bool = False
    create_pr: bool = False
    merge: bool = False
    network: bool = False
    branch: bool = False
    revert: bool = False
    publish: bool = False
    isolated_experiment: bool = False


class Task(Wire):
    contract_version: Literal["3.1"] = "3.1"
    id: str
    change: str
    role: str
    kind: str
    gate: str
    cycle: int = Field(ge=0)
    origin: str | None = None
    task_revision: int = Field(default=1, ge=1)
    source_sha: str
    status: Literal["NEW", "IN_PROGRESS", "DONE"] = "NEW"
    resolution: Literal["done", "needs_decision", "has_bugs", "cancelled"] | None = None
    status_reason: str | None = None
    updated_at: str
    last_event_id: str
    work_ref: SourceRef
    acceptance_refs: list[SourceRef] = Field(default_factory=list)
    check_profile: str
    inputs: list[SourceRef] = Field(default_factory=list)
    write_allow: list[str] = Field(default_factory=list)
    actions: Actions = Field(default_factory=Actions)

    @model_validator(mode="after")
    def coherent(self):
        require(self.role in ROLES and self.kind in ROLES[self.role], "invalid_assignment", f"{self.role}/{self.kind}")
        require(self.gate in GATES, "invalid_gate", self.gate)
        require(bool(re.fullmatch(r"TASK-[OMADTR]-\d{2,}", self.id)), "invalid_task", self.id)
        require(bool(re.fullmatch(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)+", self.change)), "invalid_change", self.change)
        fixed_sha(self.source_sha)
        require((self.status == "DONE") == (self.resolution is not None), "invalid_state", "status/resolution")
        try:
            timestamp = datetime.fromisoformat(self.updated_at.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ProcessError("invalid_time", self.updated_at) from exc
        require(timestamp.tzinfo is not None, "invalid_time", self.updated_at)
        require(bool(self.last_event_id) and bool(self.check_profile), "invalid_task", "event/profile required")
        for path in self.write_allow:
            relative_path(path)
        return self


class Check(Wire):
    id: str = Field(min_length=1)
    status: Literal["PASS", "FAIL", "SKIP", "NOT_RUN"]
    evidence_ref: str | None
    reason: str | None

    @model_validator(mode="after")
    def coherent(self):
        require((self.status == "PASS" and self.reason is None)
                or (self.status != "PASS" and bool(self.reason and self.reason.strip())),
                "invalid_check", "reason/status")
        require(self.status not in {"PASS", "FAIL"} or bool(self.evidence_ref), "invalid_check", "evidence required")
        return self


class Blocker(Wire):
    code: Literal["missing_input", "access_required", "tool_failure", "budget_exceeded", "stale_assignment", "other"]
    detail: str = Field(min_length=1)
    ref: str | None = None


class Result(Wire):
    contract_version: Literal["3.1"]
    task_id: str
    run_id: str
    task_revision: int = Field(ge=1)
    source_sha: str
    outcome: Literal["completed", "blocked"]
    proposed_resolution: Literal["done", "needs_decision", "has_bugs"] | None
    summary: str = Field(min_length=1)
    changed_paths: list[str]
    checks: list[Check]
    raised_dp: list[str]
    raised_bugs: list[str]
    evidence_refs: list[str]
    blocker: Blocker | None

    @model_validator(mode="after")
    def coherent(self):
        fixed_sha(self.source_sha)
        require((self.outcome == "blocked" and self.proposed_resolution is None and self.blocker is not None)
                or (self.outcome == "completed" and self.proposed_resolution is not None and self.blocker is None),
                "invalid_result", "outcome/resolution/blocker")
        require(self.proposed_resolution != "needs_decision" or bool(self.raised_dp), "invalid_result", "DP required")
        require(self.proposed_resolution != "has_bugs" or bool(self.raised_bugs), "invalid_result", "BUG required")
        for values in (self.changed_paths, self.raised_dp, self.raised_bugs, [x.id for x in self.checks]):
            require(len(values) == len(set(values)), "invalid_result", "duplicate item")
        for path in self.changed_paths:
            relative_path(path)
        return self


class CheckSpec(Wire):
    id: str = Field(min_length=1)
    argv: list[str] | None = None
    timeout: int = Field(default=120, ge=1, le=3600)


class Assignment(Wire):
    role: str
    kind: str
    source_sha: str
    work_ref: SourceRef
    acceptance_refs: list[SourceRef] = Field(default_factory=list)
    check_profile: str
    inputs: list[SourceRef] = Field(default_factory=list)
    write_allow: list[str] = Field(default_factory=list)
    actions: Actions = Field(default_factory=Actions)
    checks: list[CheckSpec] = Field(default_factory=list)
    origin: str | None = None

    @model_validator(mode="after")
    def coherent(self):
        require(self.role in ROLES and self.kind in ROLES[self.role], "invalid_assignment", f"{self.role}/{self.kind}")
        fixed_sha(self.source_sha)
        for path in self.write_allow:
            relative_path(path)
        require(len({x.id for x in self.checks}) == len(self.checks), "invalid_assignment", "duplicate check")
        return self
