from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import shutil
import threading

import pytest

from change_orchestrator.contracts import ProcessError

pytestmark = pytest.mark.no_ephemeris_autoinit


def test_concurrent_role_results_are_not_lost_or_duplicated(sandbox, tmp_path):
    sandbox.alignment()
    workspaces = [tmp_path / "w1", tmp_path / "w2"]
    for path in workspaces:
        shutil.copytree(sandbox.root, path)
    runs = [sandbox.start(sandbox.route_task(route), workspace=workspace)
            for route, workspace in zip(("review:developer", "review:tester"), workspaces)]
    for run in runs:
        sandbox.proofs(run)
    payloads = [sandbox.payload(run) for run in runs]
    barrier = threading.Barrier(2)

    def finish(payload):
        barrier.wait(timeout=30)
        try:
            return sandbox.e.finish(payload, actor="operator")
        except ProcessError as exc:
            assert exc.code == "busy"
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(finish, p) for p in payloads]
        results = [f.result(timeout=30) for f in futures]
    for result, payload in zip(results, payloads):
        if result is None:
            sandbox.e.finish(payload, actor="operator")
    state = sandbox.e.status()
    assert all(state["tasks"][r["task_id"]]["card"]["status"] == "DONE" for r in runs)
    accepted = [e for e in sandbox.e.store.events() if e["type"] == "result_accepted"]
    assert all(sum(e["details"]["run_id"] == r["run_id"] for e in accepted) == 1 for r in runs)
    sandbox.e.next(actor="operator")
    assert sandbox.e.status()["status"] == "APPROVAL"
