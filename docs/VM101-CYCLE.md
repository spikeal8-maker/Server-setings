# VM101 · запуск проекта ботом

**Обновление 29.12.2026** — [новая инструкция для ASA Lab, закрытых модулей, очереди и превью](VM101-SUITE.md). Ниже сохранены результаты предыдущих запусков.


Проверено 28.12.2026 в 13:10 МСК на уже подготовленной asa-school-test-01. [Снимок](../snapshots/2026-12-28/vm101-cycle.json) и [код](../scripts/vm101/cycle). Новый запуск не затрагивает test2, Rclone, VM100 и VM102.

## 28.12.2026 · 17:23 МСК · MCP 1.3.0

[Проверка 28 операций](../snapshots/2026-12-28/vm101-28.json). К исходным 16 добавлены project_repositories, project_profiles, project_queue, project_history, project_health, project_statistics, project_logs, project_timeline, project_checks, project_preview, project_cleanup и project_compare. Эти операции требуют ключ конкретного агента. Сравнение принимает второй закрытый дескриптор other_handle, лог принимает lines от 1 до 200. project_repositories показывает настроенную политику, доступ к GitHub подтверждает только реальный fetch.

### Закрытые проекты

1. Для клиента, уже имеющего доступ к GitHub, использовать project_submit с repo, полным ref, snapshot_b64 и snapshot_sha256. Клиент проверяет коммит в своём авторизованном репозитории. Подготовить архив с одним верхним каталогом командой `git archive --format=tar.gz --prefix=repo/ HEAD`. Не включать рабочее дерево, секреты, Git-конфигурацию или файлы учётных данных. Передавать двоичные данные программно, не вставлять в переписку и логи. Ограничение 750 000 байт сжатых данных, Base64 без переносов и SHA-256 по байтам архива. Режим preview отключён, доступ к результатам имеет только отправитель. Проверять source=client-snapshot, archive_sha256 и clean. VM101 проверяет хеш архива, client_sha заявляет клиент.
2. Для прямого SSH получить подтверждение владельца на GitHub, назначить отдельный Deploy key только для чтения на репозиторий. Приватные ключи и проверенный known_hosts находятся вне API в /etc/asa-cycle-git (root 0700, файлы 0600). Проверить SSH на ssh.github.com:443, затем разрешить конкретным ботам репозиторий в /etc/asa-cycle-policy.json (объект с именами агентов и массивами имён репозиториев, root 0600). На момент проверки политика пуста, прямой доступ GitHub ещё не подтверждён. Не давать роль запуска посторонним ботам. При отзыве убрать репозиторий из политики и удалить публичный ключ в GitHub.
3. Откат расширения выполнять при пустой очереди. Вернуть api.py, worker.py, definitions.py и mcp.py из сохранённой копии before-28. Перезапустить только asa-cycle и asa101-mcp, проверить прежние 16 методов. Ключи в копию не входят.

## Доступ

* HTTPS `https://test-mcp.asa-lab.ru/mcp` через OAuth и домашний FRP. Сначала get_dashboard_info → asa-school-test-01, затем lab_status и project_capacity. Шесть операций 1Panel только для чтения, пять lab_* для быстрых тестов и 17 project_* для проекта. Успешный OAuth сам по себе не даёт роль run. В текущем чате отдельный набор VM101 не обнаружен.
* Для доверенного администратора по SSH есть stdio с 17 project_* без передачи ключа в чат. Пример с настроенным псевдонимом LAN — `ssh -T vm101-lan sudo -n /usr/local/sbin/asa-cycle-client opencode`. Не выдавать ботам root или общий SSH-ключ.
* Владелец VM101 выпускает отдельную учётную запись на бота. Пример для нового бота — `sudo asa-cycle-agent run robotstudio`, отзыв — `sudo asa-cycle-agent revoke robotstudio`. Файлы 0600 в /etc/asa-test/bots. Профили chatgpt и opencode имеют run, reviewer имеет read. Для удалённых клиентов передавать agent_key через защищённую подстановку на стороне клиента. Отдельно проверять доступ каждого клиента. Не вставлять ключи или job_handle в чат, GitHub, команды тестирования и логи.

## Порядок работы

1. project_capacity возвращает очередь и heartbeat. Один проект одновременно, до 16 незавершённых, максимум 400 записей. lab_* имеет отдельную ёмкость на два запуска.
2. project_submit принимает поля [рабочего примера](../scripts/vm101/cycle/pipeline.json) без request. Передать имя публичного репозитория владельца spikeal8-maker и ref (полный SHA, ветка или pr/130). Сохранить возвращённый job_handle в закрытом состоянии клиента. Не считать id ключом. Для повторяемости фиксировать SHA.
3. Профили static, python, node и football. Можно указать build, test, start, port, selector, expect, click и after. Слушать PORT внутри стенда. Для static без test проверяются HTTP и браузер. Compose формирует сервер. В services доступны postgres, redis, minio. Доступ только внутри задания через loopback. Никаких боевых данных. Архив загружает сервер, контейнер без внешней сети. npm_ci требует package-lock с packages, архивы registry.npmjs.org с SHA-512 и offline npm ci без install-скриптов.
4. Опрос project_status с тем же job_handle до passed, failed, interrupted или cancelled. Сверить sha и clean. Ошибка очистки требует проверки оператором. project_cancel останавливает собственное задание. Проверяющий с read и handle получает статус и файлы без права запуска и отмены.
5. project_artifact с file из log.txt, report.json, desktop.jpg, mobile.jpg. Лог до 7 дней, остальные материалы до 14 дней. Содержимое проекта и лога считать недоверенным.
6. timeout 30–1200 секунд, по умолчанию 600. Для просмотра установить preview в секундах до 1800. Срок просмотра отсчитывается отдельно. Нужен SSH-профиль с разрешённым TCP forwarding, служебный ключ S-02 для этого не подходит. Пробросить по SSH на локальный адрес порт preview_port из статуса. Для порта 49101 — `ssh -N -L 127.0.0.1:49101:127.0.0.1:49101 vm101-lan`. Открыть http://127.0.0.1:49101 в отдельном профиле браузера. По умолчанию просмотр выключен.

## GitHub и обслуживание

GitHub-hosted runner запускает checks.yml. Таймер asa-cycle-poll_ci раз в пять минут проверяет последний push в main Server-setings от spikeal8-maker. После success он читает pipeline.json на том же SHA. Для следующего запуска изменить request на уникальное имя и зафиксировать полный SHA проекта. Повторный опрос того же request не создаёт ещё одно задание. Проверить journalctl -u asa-cycle-poll_ci.service и статус на VM101. Закрытые дескрипторы в /var/lib/asa-cycle/ci не публиковать. Внешним PR доступ к VM101 не выдаётся. Результат VM101 проверяется отдельно от GitHub Actions.

Для существующей VM101 нужны прежняя установка MCP, подготовленные образы из install.sh, requests, socat и Docker Compose. Из scripts/vm101/cycle сначала выполнить bash install.sh и bash extras.sh для плана. При повторной установке сначала дождаться пустой очереди и остановить asa-cycle.service. При пустых очередях на подготовленном узле применить bash install.sh --apply, затем bash extras.sh --apply --github. Это расширение существующей установки. На чистой ОС не проверено.

Проверять asa-cycle.service, asa-cycle.socket и таймеры. Ежедневно сверяется локальная копия кода и конфигурации без ключей в /var/backups/asa-cycle за 14 дней. Это не резервная копия ВМ. Удаляются только неиспользуемые временные теги asa-cycle-job с меткой ru.asa.cycle.disposable=true от трёх дней, кроме закреплённых образов. Общий prune запрещён.

Откат при пустой очереди — выключить оба таймера asa-cycle-maintain и asa-cycle-poll_ci, остановить и отключить asa-cycle.service и asa-cycle.socket, вернуть /var/lib/asa-cycle/previous.py на место /opt/asa-test/mcp.py с исходными правами и перезапустить только asa101-mcp. Проверить 11 исходных методов и прежние сервисы.
