# Проверки и ручная выкладка закрытого стенда

Workflow `.github/workflows/ci-deploy.yml` запускает проверки Python и UI на Linux. При ручном запуске из `main` он проверяет тот же коммит, из которого собирает пакет выкладки. В пакет входят wheel приложения, зафиксированные зависимости, каталог мест и файлы эфемерид. Job выкладки получает этот пакет после успешных проверок.

Стенд использует один пользовательский сервис systemd на `127.0.0.1:8000`. База сессий хранится в `~/exact-orb-stage/state/sessions.sqlite3` отдельно от релизов. Профиль требует уровень логирования `INFO` и файлы эфемерид. Loopback используется для проверки готовности процесса. Для доступа из браузера нужен HTTPS-прокси согласно [ADR-0039](../requirements/decisions/0039-https-in-all-environments.md). Пределы закрытого стенда определены в [ADR-0034](../requirements/decisions/0034-birth-data-and-terms-of-use.md#5-удалённый-стенд-и-публичный-трафик).

## Подготовка VPS

Используйте подготовленный каталог `/home/deploy/exact-orb-stage` с Python 3.13, `bin/uv`, `bin/run-local`, `bin/serve.py` и `config/stage.env`. Установите `scripts/deploy_stage.py` в `bin/deploy_stage.py`, а `scripts/run_stage_release.sh` в `bin/run-stage-release`. Оба файла должны быть исполняемыми и принадлежать `deploy`.

Переопределите точку запуска `exact-orb-stage.service` в `~/.config/systemd/user/exact-orb-stage.service.d/release.conf`.

```ini
[Service]
ExecStart=
ExecStart=%h/exact-orb-stage/bin/run-stage-release
```

После `systemctl --user daemon-reload` сервис берёт релиз по ссылке `current`. До первой выкладки он запускает первоначально проверенную сборку через `run-local`.

Один раз выполните `loginctl enable-linger deploy`, чтобы сервис жил после выхода SSH-сессии CI. Если политика VPS требует повышенных прав, выполните команду от администратора. Для запуска после перезагрузки пользователь `deploy` отдельно выполняет `systemctl --user enable exact-orb-stage.service`.

Для pipeline заведите отдельный ключ. В `~deploy/.ssh/authorized_keys` добавьте его публичную часть в следующем формате.

```text
restrict,command="/home/deploy/exact-orb-stage/bin/deploy_stage.py" ssh-ed25519 <PUBLIC_KEY> exact-orb-staging-actions
```

Команда `probe` по этому ключу подтверждает доступность SSH. Команда `deploy <SHA>` принимает пакет через stdin. При выкладке приёмник проверяет SHA удалённого `main`, целостность пакета и готовность нового процесса. При неудачной проверке восстанавливает предыдущий релиз и состояние сервиса. Выкладывайте таким способом только релизы с совместимым форматом базы сессий.

## Подготовка GitHub и запуск

В `Settings → Environments` создайте `staging`, а в правилах веток разрешите выкладку из `main`. В этом окружении задайте переменные `STAGING_HOST` и `STAGING_KNOWN_HOSTS`, а закрытую часть отдельного ключа CI загрузите в секрет `STAGING_SSH_KEY`. Строка `STAGING_KNOWN_HOSTS` должна содержать адрес VPS и его публичный SSH-ключ, сверенный через доверенный доступ к серверу.

После появления workflow в `main` откройте `Actions → Linux CI and staging deploy → Run workflow`, выберите `main` и запустите. При первом запуске проверьте в логе этап SSH и результат `/health/ready`. На сервере текущий релиз виден через `readlink -f ~/exact-orb-stage/current`, а журналы через `journalctl --user -u exact-orb-stage.service`.
