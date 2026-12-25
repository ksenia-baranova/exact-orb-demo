---
{
  "addressed_to": "owner",
  "blocking": true,
  "changes_reqs": [
    "REQ-INTERP-04",
    "REQ-INTERP-05"
  ],
  "id": "DP-T-01",
  "raised_by": "TASK-T-01",
  "reqs": [
    "REQ-INTERP-04",
    "REQ-INTERP-05"
  ],
  "status": "ACCEPTED",
  "registered_decision": {
    "author": "owner",
    "recorded_by": "operator",
    "recorded_at": "2026-12-25T11:48:26.522658+00:00",
    "sha": "9965ee1ca7640aafec916d152ca89214ecb14292",
    "choice": "ACCEPTED",
    "detail": "Ответ Owner по DP-T-01: «max_tokens обязателен в контракте с Gateway, для аспекта — 3000. Если tokens_out не пришёл, сохраняем null. 180–250 слов — цель, за отклонение повторно не генерируем».",
    "changes_reqs": [
      "REQ-INTERP-04",
      "REQ-INTERP-05"
    ],
    "temporary_rule": null,
    "return_condition": null,
    "source_ref": {
      "id": "REQ-INTERP-04",
      "path": "docs/project_management/changes/interpretation-service/requirements.md",
      "selector": "req:REQ-INTERP-04",
      "sha": "9965ee1ca7640aafec916d152ca89214ecb14292",
      "type": "requirement"
    }
  }
}
---
## Вопрос

Какие нарушения требований к объёму делают ответ неприемлемым для AS-INTERP-09 и как проверять предел 3000 токенов при неизвестном `tokens_out`?

## Основание

На `9965ee1ca7640aafec916d152ca89214ecb14292` REQ-INTERP-04 называет 180–250 слов целевым объёмом и 3000 токенов верхним пределом. AS-INTERP-08 ожидает текст в целевом диапазоне, AS-INTERP-09 предусматривает повтор после отклонения текста, AS-INTERP-07 допускает неизвестный `tokens_out`. Контракт не определяет, требуется ли отклонить содержательно корректный текст на 179 или 251 слово, и каким источником считать число токенов при `null`. Эти варианты меняют число платных попыток и ожидаемый результат проверки.

## Предлагаемое разрешение

Уточнить в REQ-INTERP-04 и AS-INTERP-08/09 правило отклонения за пределами целевого диапазона и способ проверки жёсткого лимита при неизвестной метрике. Сохранить возможность сохранения корректного текста при неизвестной метрике по AS-INTERP-07. До решения оставить исход для этих границ открытым.

<!-- v31:registered-decision -->
## Зарегистрированное решение
- author: "owner"
- recorded_by: "operator"
- recorded_at: "2026-12-25T11:48:26.522658+00:00"
- sha: "9965ee1ca7640aafec916d152ca89214ecb14292"
- choice: "ACCEPTED"
- detail: "Ответ Owner по DP-T-01: «max_tokens обязателен в контракте с Gateway, для аспекта — 3000. Если tokens_out не пришёл, сохраняем null. 180–250 слов — цель, за отклонение повторно не генерируем»."
- changes_reqs: ["REQ-INTERP-04", "REQ-INTERP-05"]
- temporary_rule: null
- return_condition: null
- source_ref: {"id": "REQ-INTERP-04", "path": "docs/project_management/changes/interpretation-service/requirements.md", "selector": "req:REQ-INTERP-04", "sha": "9965ee1ca7640aafec916d152ca89214ecb14292", "type": "requirement"}
<!-- /v31:registered-decision -->
