"""Gate routing over accepted results; bindings contain references, never prompts."""
from __future__ import annotations

from copy import deepcopy

from .contracts import ProcessError, require
from .sources import commit_inventory, delivery_path


def latest_task(state, route):
    items = [t for t in state["tasks"].values() if t["round"] == state["round"]
             and t["wave"] == state["wave"] and t["key"].split(":", 2)[-1] == route
             and (not (route.startswith("review:") or route == "resolve_findings") or t["card"]["cycle"] == state["cycle"])]
    if items:
        return items[-1]
    reused = state.get("review_reuse", {}).get(f"{state['round']}:{state['cycle']}:{route}")
    return state["tasks"].get(reused) if reused else None


def completed_task(state, item):
    """Use the outcome and checked snapshot of the same continuation."""
    if item is None:
        return None
    children = [t for t in state["tasks"].values() if t["card"]["origin"] == item["card"]["id"]
                and t["card"]["role"] == item["card"]["role"] and t["card"]["kind"] == "apply_decisions"]
    if children:
        return completed_task(state, children[-1])
    return item


def transfer_outputs(state, change):
    """Use only this delivery's transfer and its accepted continuations, in event order."""
    transfers = [t for t in state["tasks"].values()
                 if t["round"] == state["round"] and t["wave"] == state["wave"]
                 and (t["card"]["kind"] == "transfer" or t["origin_kind"] == "transfer")
                 and t.get("accepted_seq")]
    return {path: value for t in sorted(transfers, key=lambda task: task["accepted_seq"])
            for path, value in t.get("output_hashes", {}).items() if delivery_path(path, change)}


def transfer_required(state):
    return state.get("has_increment") or "transfer" in state["bindings"]


def require_transfer_candidate(engine, state):
    """A transfer in a separate workspace need not be in the registered commit yet."""
    if not transfer_required(state):
        return
    task = completed_task(state, latest_task(state, "transfer"))
    require(task and task["card"]["resolution"] == "done", "incomplete_candidate", "transfer has not completed")
    files = commit_inventory(engine.root, state["candidate_sha"], engine.change)
    for path, value in transfer_outputs(state, engine.change).items():
        require(files.get(path) == value, "incomplete_candidate", "candidate lacks transfer output: " + path)


def require_final_checks(state):
    """Recheck freshness at both gates and for direct decisions/integration."""
    def checked(route):
        item = completed_task(state, latest_task(state, route))
        if not item or item["card"]["resolution"] != "done":
            return False
        value = item.get("checked_snapshot")
        visited = set()
        while value in state.get("equivalences", {}) and value not in visited:
            visited.add(value)
            value = state["equivalences"][value]
        return bool(value) and value == state.get("candidate_snapshot")

    require(checked("test"), "stale_evidence", "final Tester candidate")
    if state["external_review"] != "skip":
        require(state["external_review"] == "run" and checked("code_review"),
                "review_required", "current candidate needs independent review")


def require_delivery(engine, state):
    require(state["status"] == "DONE", "stale_assignment", "delivery is not ready")
    require_final_checks(state)
    require_transfer_candidate(engine, state)
    summary = completed_task(state, latest_task(state, "summary:delivery"))
    require(summary and summary["card"]["resolution"] == "done", "missing_input", "delivery summary required")
    require(not any(b["meta"]["status"] in {"OPEN", "FIXED"} for b in state["bugs"].values()),
            "decision_required", "unresolved defects")
    require(not blocking_questions(state), "decision_required", "unresolved questions")


def blocking_questions(state):
    return [d for d in state["dps"].values() if d["meta"].get("blocking", True)
            and (not d["decision"] or (d["meta"]["status"] == "ON_HOLD" and not d["decision"]["temporary_rule"]))]


def advance(engine, state):
    actions = {"created": [], "transitions": [], "waiting": []}

    def latest(route):
        return latest_task(state, route)

    def effective(item):
        result = completed_task(state, item)
        return result["card"]["resolution"] if result else None

    def ensure(route, role, kind, *, origin=None, spec=None, optional=False):
        existing = latest(route)
        if existing and not (route == "code_review" and effective(existing) == "cancelled"):
            return existing
        binding = deepcopy(spec or state["bindings"].get(route))
        if not binding:
            actions["waiting"].append("missing_binding:" + route)
            return None
        require((binding["role"], binding["kind"]) == (role, kind), "invalid_binding", route)
        if origin:
            binding["origin"] = origin
        phase = f"{state['round']}-{state['cycle']}" if route.startswith("review:") or route == "resolve_findings" else str(state["round"])
        if existing:
            # A new run decision must not resurrect a cancelled Reviewer card.
            phase += "-" + str(state["decisions"]["external_review"]["event_seq"])
        task_id = engine._make_task(state, binding, f"{phase}:{state['wave']}:{route}")
        actions["created"].append(task_id)
        return state["tasks"][task_id]

    def go(number, gate):
        actions["transitions"].append({"number": number, "from": state["status"], "to": gate})
        state["status"] = gate

    if state["status"] in {"ACCEPTED", "CANCELLED"}:
        return actions

    def cancel_state():
        from .storage import now
        go(8, "CANCELLED")
        for item in state["tasks"].values():
            if item["card"]["status"] != "DONE":
                item["card"].update(status="DONE", resolution="cancelled", status_reason="Owner cancelled")
        for run in state["runs"].values():
            if run["outcome"] == "active":
                run.update(outcome="cancelled", ended_at=now())

    if state.get("escalation_required_after"):
        escalation = ensure("escalation", "owner", "escalation")
        decision = state["decisions"].get("escalation")
        if not decision or decision["event_seq"] < state["escalation_required_after"] or effective(escalation) != "done":
            actions["waiting"].append(state["escalation_reason"])
            state["waiting"] = actions["waiting"]
            return actions
        if decision["choice"] == "cancel":
            cancel_state()
            return actions
        if decision["choice"] == "reduce_scope":
            state["round"] += 1
            state["cycle"], state["wave"] = 0, 0
            state["analysis_route"] = "analysis"
            go(17, "ANALYSIS")
            return actions
        state["escalation_required_after"] = None

    # Requirement-changing decisions invalidate dependent assignments before any
    # continuation. Unaffected tasks keep their recorded manifests and progress.
    changing = [d for d in state["dps"].values() if d["decision"] and d["decision"]["changes_reqs"]
                and not d.get("applied")]
    if changing and state["status"] in {"IN_DEVELOPMENT", "READY_FOR_TEST", "BUG_FIX", "DONE"}:
        ids = {x for d in changing for x in d["decision"]["changes_reqs"]}
        old_round = state["round"]
        state["round"] += 1
        state["wave"], state["cycle"] = 0, 0
        for item in state["tasks"].values():
            if item["round"] != old_round or item["card"]["status"] == "DONE":
                continue
            refs = {s["ref"].get("id") for s in item["manifest"]["sources"]} - {None}
            if not refs or refs & ids:
                item["card"]["status_reason"] = "requirements changed"
                for run in state["runs"].values():
                    if run["task_id"] == item["card"]["id"] and run["outcome"] == "active":
                        run["outcome"] = "superseded"
            else:
                item["round"] = state["round"]
        for d in changing:
            d["applied"] = True
        state["approved_sha"], state["candidate_sha"] = None, None
        state["external_review"] = "pending"
        go(17, "ANALYSIS")
        state["analysis_route"] = "apply_requirements"
        analyst = next((t for t in reversed(list(state["tasks"].values())) if t["card"]["role"] == "analyst"
                        and t["card"]["kind"] in {"analysis", "resolve_findings"}), None)
        ensure("apply_requirements", "analyst", "apply_decisions", origin=analyst["card"]["id"] if analyst else None)
        return actions

    # Both result lists are processed. A blocking DP holds only its dependent fixes.
    for dp_id, dp in state["dps"].items():
        decision = dp["decision"]
        unresolved = decision is None or (dp["meta"]["status"] == "ON_HOLD" and dp["meta"].get("blocking", True) and not decision["temporary_rule"])
        if unresolved:
            role, kind = ("owner", "answer_dp") if dp["meta"]["addressed_to"] == "owner" else ("analyst", "resolve_findings")
            if role == "analyst" and state["status"] == "ALIGNMENT":
                continue  # Transition 4 creates the Analyst's findings task once.
            route = "resolve_findings" if role == "analyst" and state["status"] == "ANALYSIS" else "dp:" + dp_id
            ensure(route, role, kind, origin=dp["origin"], optional=True)
        elif not dp.get("applied"):
            original = state["tasks"][dp["origin"]]
            if original["card"]["kind"] == "review" and original["card"]["gate"] == "ALIGNMENT":
                if effective(latest("resolve_findings")) == "done":
                    dp["applied"] = True
                continue
            event = next(e for e in reversed(engine.store.events()) if e["type"] == "decision_registered" and e["details"]["scope"] == dp_id)
            role = original["card"]["role"]
            if role == "owner":
                continue
            executor = role
            spec = {k: deepcopy(v) for k, v in original["card"].items()
                    if k in {"role", "source_sha", "acceptance_refs", "inputs", "write_allow", "actions"}}
            for ref in spec["acceptance_refs"] + spec["inputs"]:
                if ref.get("path") and not ref.get("sha"):
                    ref["sha"] = original["card"]["source_sha"]
            spec.update(kind="apply_decisions", source_sha=state["delivery_sha"], origin=original["card"]["id"],
                        work_ref={"type": "decision", "event_ref": engine.change + "/" + event["event_id"]},
                        check_profile=executor + "-apply-decisions", checks=original["manifest"]["profile"]["checks"])
            continuation = ensure("apply:" + dp_id + ":" + event["event_id"], role, "apply_decisions", spec=spec)
            if effective(continuation) == "done":
                dp["applied"] = True

    open_bugs = [b for b in state["bugs"].values() if b["meta"]["status"] == "OPEN"]
    if open_bugs and state["status"] in {"READY_FOR_TEST", "DONE"}:
        go(15 if state["status"] == "DONE" else 11, "BUG_FIX")
    for bug_id, bug in state["bugs"].items():
        if bug["meta"]["status"] != "OPEN":
            continue
        dependencies = bug["meta"].get("depends_on", [])
        unresolved = [d for d in dependencies if d not in state["dps"] or state["dps"][d]["decision"] is None
                      or (state["dps"][d]["meta"]["status"] == "ON_HOLD" and not state["dps"][d]["decision"]["temporary_rule"])]
        if unresolved:
            actions["waiting"].append(bug_id + " depends on " + ",".join(unresolved))
            continue
        for role in bug["meta"]["fix_roles"]:
            item = ensure(f"fix:{bug_id}:{role}", role, "bug_fix", origin=bug["origin"], optional=True)
            if item:
                require(item["card"]["work_ref"].get("id") == bug_id, "invalid_binding", "fix must reference its BUG")

    gate = state["status"]
    unresolved_dp = blocking_questions(state)
    if gate == "INTAKE":
        if effective(latest("intake")) == "done" and "intake" in state["decisions"] and not unresolved_dp:
            if state["type"] == "refactor":
                state["cycle"] += 1
                go(16, "ALIGNMENT")
            else:
                go(2, "ANALYSIS")
                state["analysis_route"] = "analysis"
                ensure("analysis", "analyst", "analysis")
    elif gate == "ANALYSIS":
        route = state.get("analysis_route", "analysis")
        task = latest(route)
        if effective(task) == "done" and not unresolved_dp:
            # Transition 7 has already routed these Owner questions through fresh analysis.
            analysis_seq = completed_task(state, task)["accepted_seq"]
            for dp in state["dps"].values():
                origin = state["tasks"][dp["origin"]]
                if (origin["card"]["kind"] == "approve" and origin["round"] == state["round"] - 1
                        and dp["decision"] and dp["decision"]["event_seq"] <= analysis_seq):
                    dp["applied"] = True
            previous_cycle = state["cycle"]
            state["cycle"] += 1
            changed_ids = {object_id for d in state["dps"].values() for object_id in
                           d["meta"].get("changes_reqs", []) + d["meta"].get("reqs", [])}
            if previous_cycle and changed_ids:
                for route_key in ("review:developer", "review:tester"):
                    previous = [t for t in state["tasks"].values() if t["round"] == state["round"]
                                and t["key"].split(":", 2)[-1] == route_key and t["card"]["cycle"] == previous_cycle]
                    if previous:
                        item = previous[-1]
                        reviewed = {s["ref"].get("id") for s in item["manifest"]["sources"]} - {None}
                        if item["card"]["resolution"] == "done" and reviewed and not reviewed & changed_ids:
                            state.setdefault("review_reuse", {})[f"{state['round']}:{state['cycle']}:{route_key}"] = item["card"]["id"]
            go(3, "ALIGNMENT")
        elif not task:
            ensure(route, "analyst", "apply_decisions" if route == "apply_requirements" else "resolve_findings" if route == "resolve_findings" else "analysis")
    elif gate == "ALIGNMENT":
        dev = ensure("review:developer", "developer", "review")
        tester = ensure("review:tester", "tester", "review")
        plan_ok = True
        if "review_plan" in state["bindings"] and effective(dev) == "done":
            if state["external_review"] == "run":
                plan_ok = effective(ensure("review_plan", "reviewer", "code_review")) == "done"
            elif state["external_review"] == "pending":
                plan_ok = False
                actions["waiting"].append("Owner decision required for assigned plan review")
        if plan_ok and dev and tester and all(t["card"]["status"] == "DONE" for t in (dev, tester)):
            if unresolved_dp or any(effective(t) == "needs_decision" for t in (dev, tester)):
                if state["cycle"] >= 2:
                    ensure("escalation", "owner", "escalation")
                    decision = state["decisions"].get("escalation")
                    escalation_done = effective(latest("escalation")) == "done"
                    if escalation_done and decision and decision["choice"] == "reduce_scope":
                        state["round"] += 1
                        state["cycle"] = 0
                        state["analysis_route"] = "analysis"
                        go(4, "ANALYSIS")
                    elif escalation_done and decision and decision["choice"] == "accept_risk" and not unresolved_dp:
                        go(5, "APPROVAL")
                    elif escalation_done and decision and decision["choice"] == "cancel":
                        cancel_state()
                else:
                    go(4, "ANALYSIS")
                    state["analysis_route"] = "resolve_findings"
                    ensure("resolve_findings", "analyst", "resolve_findings")
            elif all(effective(t) == "done" for t in (dev, tester)):
                go(5, "APPROVAL")
    elif gate == "APPROVAL":
        summary = ensure("summary:approval", "manager", "summary")
        if effective(summary) == "done":
            approval = ensure("approve", "owner", "approve")
            if effective(approval) == "done" and state["external_review"] in {"run", "skip"} and state["approved_sha"] and not unresolved_dp:
                go(6, "READY_FOR_DEVELOPMENT")
                steps = state["implementation_order"]
                require(bool(steps), "missing_binding", "implementation plan steps")
                ensure(steps[0], "developer", "implement")
            elif effective(approval) == "needs_decision":
                state["round"] += 1
                state["cycle"] = 0
                state["analysis_route"] = "analysis"
                go(7, "ANALYSIS")
    elif gate in {"READY_FOR_DEVELOPMENT", "IN_DEVELOPMENT"}:
        steps = state["implementation_order"]
        require(bool(steps), "missing_binding", "implementation steps")
        for key in steps:
            if effective(latest(key)) != "done":
                ensure(key, "developer", "implement")
                break
        else:
            require(state["candidate_sha"], "missing_input", "fixed candidate required")
            go(10, "READY_FOR_TEST")
            ensure("test", "tester", "test")
    elif gate == "BUG_FIX":
        fixes = [t for t in state["tasks"].values() if t["round"] == state["round"] and t["wave"] == state["wave"] and t["card"]["kind"] == "bug_fix"]
        if fixes and all(effective(t) == "done" for t in fixes) and not any(b["meta"]["status"] == "OPEN" for b in state["bugs"].values()):
            require(state.get("candidate_snapshot") and all(b["meta"].get("fixed_snapshot") == state["candidate_snapshot"]
                    for b in state["bugs"].values() if b["meta"]["status"] == "FIXED"),
                    "stale_evidence", "all fix outputs must be present in the registered candidate; final tests follow")
            state["wave"] += 1
            go(12, "READY_FOR_TEST")
            ensure("test", "tester", "test")
    elif gate == "READY_FOR_TEST":
        tester = ensure("test", "tester", "test")
        reviewer = None
        if effective(tester) == "done" and not open_bugs and state["external_review"] == "run":
            reviewer = ensure("code_review", "reviewer", "code_review")
        review_ok = state["external_review"] == "skip" or effective(reviewer) == "done"
        if effective(tester) == "done" and review_ok and not unresolved_dp and not any(b["meta"]["status"] in {"OPEN", "FIXED"} for b in state["bugs"].values()):
            require_final_checks(state)
            state["final_test"] = tester["card"]["id"]
            go(13, "DONE")
            ensure("summary:delivery", "manager", "summary")
            if transfer_required(state):
                ensure("transfer", "analyst", "transfer")
    elif gate == "DONE":
        summary = ensure("summary:delivery", "manager", "summary")
        transferred = not transfer_required(state) or effective(ensure("transfer", "analyst", "transfer")) == "done"
        review_ready = state["external_review"] == "skip"
        if state["external_review"] == "run":
            review_ready = effective(ensure("code_review", "reviewer", "code_review")) == "done"
        if review_ready and not unresolved_dp and effective(summary) == "done" and transferred:
            require_delivery(engine, state)
            acceptance = ensure("accept", "owner", "accept")
            if effective(acceptance) == "done" and state["decisions"].get("accept", {}).get("sha") == state["candidate_sha"]:
                integration = ensure("integrate", state["bindings"].get("integrate", {}).get("role", "owner"), "integrate")
                if effective(integration) == "done" and state["integrated_sha"] and not any(r["outcome"] == "active" for r in state["runs"].values()):
                    go(14, "ACCEPTED")
    # A missing binding is a visible preparation blocker, never a fabricated task.
    state["waiting"] = actions["waiting"]
    return actions
