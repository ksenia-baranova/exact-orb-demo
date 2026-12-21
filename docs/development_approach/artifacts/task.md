# Шаблон задачи v3.1

**Статус:** действует (v3.1).

Карточку создаёт `scripts/orchestrator.py v31` по Assignment и известным источникам. Она содержит YAML frontmatter (код сериализует его JSON-синтаксисом YAML 1.2), заголовок, видимый статус и результат. Машинные поля и читаемый блок обновляются только регистрацией.

Авторитетные поля и полный пример — [контракт задачи и результата](../process/task-result-contract-v3.1.md), разделы 2–3; вход Assignment — `docs/development_approach/process/schemas/assignment.schema.json`, карточка — `docs/development_approach/process/schemas/task.schema.json`. Cross-field ограничения и права дополнительно проверяются runtime-моделями, одним JSON Schema смысловую полноту не доказать.

Начальное назначение: `role`, `kind`, `source_sha`, `work_ref`, `acceptance_refs`, `check_profile`, дополнительные `inputs`, `write_allow`, `actions`; технические `checks` связывают существующие ID проверок с разрешёнными командами. Код назначает ID, gate/cycle, revision, статус, время и событие. Origin для продолжения ссылается на исходную задачу той же роли.

Порядок регистрации и команды — в `docs/development_approach/process/RUNTIME.md`.
