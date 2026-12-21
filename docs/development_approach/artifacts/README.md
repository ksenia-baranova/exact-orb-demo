# Шаблоны артефактов процесса v3.1

Создавайте только те артефакты, которые нужны для изменения. В компактном формате
планы можно разместить в задачах Developer и Tester. Условия выбора формата описаны
в [разделе 10 процесса v3.1](../process/change-process-v3.1.md).

Все пути артефактов даны относительно папки изменения `docs/project_management/changes/<change-id>/`.

| Шаблон | Артефакт | Кто пишет | Когда |
| --- | --- | --- | --- |
| [change.md](change.md) | `change.md` | Manager | intake |
| [roadmap.md](roadmap.md) | `roadmap.md` | Manager | intake, summary |
| [task.md](task.md) | `tasks/TASK-<R>-<nn>.md` | оркестратор по зарегистрированным событиям | каждый шаг |
| [dp.md](dp.md) | `dp/DP-<R>-<nn>.md` | автор вопроса, решение записывает Manager или Analyst по теме вопроса | когда появился вопрос |
| [requirements.md](requirements.md) | `requirements.md`, при необходимости `contracts/*.md` и `sequences/*.puml` | Analyst | analysis, apply_decisions, resolve_findings, transfer |
| [implementation-plan.md](implementation-plan.md) | `plans/implementation_plan.md` | Developer | review |
| [prompt.md](prompt.md) | `plans/prompts/<NN>-<тема>.md` | Developer | только если нужны существенные инструкции сверх задания |
| [test-plan.md](test-plan.md) | `plans/test_plan.md` | Tester | review, test |
| [bug.md](bug.md) | `bugs/BUG-<NNN>.md` | Tester, Reviewer, Manager | test, code_review, accept |
| [risks.md](risks.md) | `risks.md` | Manager | когда DP в ON_HOLD, баг в DEFERRED или owner принял риск |
| Журнал событий | `events.jsonl` | только оркестратор | при регистрации принятых событий |
| [debug-log.md](debug-log.md) | `debug_log.md` | оркестратор | только для исключений и диагностики процесса |

Примеры в шаблонах иллюстрируют формат, а не требования проекта.
