# Development approach

Эта директория описывает текущий AI-assisted подход к разработке `exact-orb`, рабочий процесс change, роли, шаблоны
артефактов и эксперименты, на которых основаны правила.

## Действующие документы

| Документ | Назначение |
|---|---|
| [Development approach](development-approach.md) | Стабильные принципы и границы метода |
| [Change development process](process/change-process-v3.1.md) | Текущий рабочий цикл от запроса owner'а до ACCEPTED: статусы, переходы, задачи, DP, баги |
| [Roles and ownership](roles.md) | Роли v3.1 и их зоны: кто что пишет и чего не трогает |
| [Artifact templates](artifacts/README.md) | Шаблоны артефактов изменения: change, roadmap, задача, DP, требования, план, промт, тест-план, баг, риски, журнал отладки |
| [Role skills](skills/README.md) | Инструкции для агентов, реализующих роли |

## Запуск v3.1

Для новых изменений используйте [команды оркестратора](process/RUNTIME.md), [правила контекста](process/task-context-v3.1.md) и [контракт задачи и результата](process/task-result-contract-v3.1.md).
Открытые изменения сохраняют прежнюю версию до отдельного решения Owner.

## Evidence и история метода

| Раздел | Назначение |
|---|---|
| [Experiments](experiments/) | Проверяемые организационные и инженерные гипотезы |
| [Problems detected by human](../project_management/problems_detected_by_human/) | Разборы дефектов, которые повлияли на метод |

Эксперименты объясняют происхождение правил, но не переопределяют действующий процесс. При расхождении используются
`development-approach.md`, `process/change-process-v3.1.md` и `roles.md`.

## Изменение структуры 2026-09-30

Документ `spec-driven-development.md` был переименован в `development-approach.md` и сокращён до основных утверждений.
Название `spec-driven-development` стало узким: фактический метод охватывает обсуждение намерения, принятие решений,
role ownership, реализацию, тестирование и приёмку. Вариант `sdlc-process-approach` не выбран, потому что процесс вынесен
в отдельный документ, а `SDLC process` дублирует смысл lifecycle.

Детальные процессные правила вынесены в [процесс](process/change-process-v3.1.md), роли — в [roles.md](roles.md). Историческое развитие
role-based модели сохранено в [Experiment 002](experiments/experiment-002-role-based-change-development.md).

## Карта переноса содержания

| Содержание прежнего документа | Текущий источник |
|---|---|
| Граница между предложением и решением, источники истины, переносимый контекст, executable evidence, observability, bounded prompts, review и критерии успеха | [Development approach](development-approach.md) |
| Decision gates, lifecycle change, возвраты между ролями, branching и финальная приёмка | [Change development process](process/change-process-v3.1.md) |
| Распределение полномочий, запреты и handoff | [Roles and ownership](roles.md) |
| Решения (DP), оценки, план реализации, тест-план и баги | [Artifact templates](artifacts/README.md) |
| Ограниченные инструкции агенту для конкретной роли | [Role skills](skills/README.md) |
| Примеры, хронология формирования и проверяемые гипотезы | [Experiments](experiments/) |

Такое разделение сохраняет основные утверждения прежнего документа, но не смешивает стабильные принципы с текущим
workflow, role instructions и историей экспериментов.

## Изменение структуры 2026-10-21: процесс v3

Прежний процесс v2 — `process/process.md`, его схемы и ролевые шаблоны артефактов заменены [процессом v3](process/change-process-v3.md), [схемами](process/process_diagram/) и [шаблонами](artifacts/README.md). Причины — в разборе прогона `ui-chart-wheel`: учёт статусов вручную вытеснял работу ролей. Прежние документы доступны в истории Git.

## Структура change и перенос общих документов

Новые изменения используют папку `docs/project_management/changes/<change-id>/`; её дерево — в процессе, разделы 8 и 9. Изменённые требования и sequences переносятся в общие каталоги задачей transfer до приёмки owner'ом; правила — в [README требований](../requirements/README.md). Папки прежних изменений в `docs/project_management/change_plans/` сохраняются как история.
