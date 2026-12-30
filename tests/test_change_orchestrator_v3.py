import importlib.util
import sys
from pathlib import Path

import pytest


@pytest.fixture
def orchestrator():
    script = Path(__file__).resolve().parents[1] / "scripts/orchestrator.py"
    spec = importlib.util.spec_from_file_location("change_orchestrator_v3", script)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("raised_dp", [[], ["DP-M-01", "DP-M-02"]])
def test_intake_passes_change_and_decisions_to_analyst(orchestrator, tmp_path, raised_dp):
    (tmp_path / "change.md").write_text(
        "---\nstatus: INTAKE\n---\n"
        "## Цель\nЦель\n## Результат\nРезультат\n"
        "## Скоуп\nСкоуп\n## Вне скоупа\nИсключения\n"
        "## Источники\nЗапрос\n",
        encoding="utf-8",
    )
    task = orchestrator.Task(
        "TASK-M-01",
        {"role": "manager", "kind": "intake", "gate": "INTAKE",
         "status": "DONE", "resolution": "done", "raised_dp": raised_dp},
        tmp_path / "tasks/TASK-M-01.md",
    )
    change = orchestrator.Change(
        "sample", tmp_path, "INTAKE", 0, "feature",
        {task.id: task}, [task.id], [], {dp: {"status": "ACCEPTED"} for dp in raised_dp}, {},
    )
    plan = orchestrator.Plan(change, dry=True)
    assert orchestrator.advance(change, plan, skip_coverage=False)
    analyst = change.tasks[plan.created[0]]
    assert analyst.kind == "analysis"
    assert analyst.lst("inputs") == ["change.md", *(f"dp/{dp}.md" for dp in raised_dp)]
