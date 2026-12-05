# ASA AI Server (H04): административный MCP

**Статус на 05.12.2026:** кандидат профиля `host-admin-only`. Из внешней сети
подтверждены HTTPS, OAuth discovery и HTTP 401 для `tools/list` без токена и с
неверным токеном. Порт панели из текущего окружения не ответил; живой preflight
и установка ещё не выполнены. Статус и ограничения зафиксированы
[в снимке](../snapshots/2026-12-05/ai-server-host-admin.json).

Эталон исполнения — [VM100](53-SCHOOL-HOST-ADMIN-MCP.md) и
[ASA Test](27-MCP-HOST-ADMIN-AND-CLOUD.md). Исторические исходники живого AI
gateway и маршрута: [PR 118](https://github.com/spikeal8-maker/Server-setings/pull/118)
и [PR 119](https://github.com/spikeal8-maker/Server-setings/pull/119). Отдельный
установщик AI gateway повторно не запускается.

## Профиль и граница полномочий

`https://ai-mcp.asa-lab.ru/mcp` → существующий OAuth Gateway `127.0.0.1:39450`
→ adapter `127.0.0.1:39446`. Adapter передаёт официальные вызовы существующей
службе 1Panel `127.0.0.1:39443` по Streamable HTTP с её Bearer и сохранением
схем; ключ 1Panel API остаётся у старой службы. Root executor доступен только
через `/run/asa-admin-executor/control.sock` (`0600`, проверка `SO_PEERCRED`).
У `asa-ai-mcp-admin` нет Docker-группы. Рабочий каталог команд по умолчанию —
`/var/lib/server-settings/asa-ai-host-admin`. Отдельная `host-identity.json`
с правами root `0600` связывает hostname, ID `asa-ai-server`, случайное поколение
и хеш локального machine ID. Executor сверяет связь при каждом запросе.

Каталог состоит из 11 официальных инструментов (`get_dashboard_info`,
`get_system_info`, `list_installed_apps`, `list_websites`, `create_website`,
`list_ssls`, `create_ssl`, `list_databases`, `create_database`, `install_mysql`,
`install_openresty`) и пяти ASA:

| Инструмент | Назначение |
|---|---|
| `asa_host_inventory` | Идентичность узла и метаданные Docker без environment, mounts и labels |
| `asa_admin_status` | Полномочия, идентичность, независимый root-аудит операции |
| `asa_admin_execute` | Авторизованная владельцем команда, durable operation ID |
| `asa_operation_get` | Статус, exit code, вывод и курсор журнала |
| `asa_operation_list` | История операций этой установки |

Профиль не требует установки ASA Lab. Lifecycle/cloud API отключены;
GPU/LLM-инструменты не входят в этот каталог. Существующий owner OAuth по
решению владельца получает полноценное администрирование: действующие OAuth
гранты этого endpoint сохраняются и получают тот же каталог из 16
инструментов. Перед переключением владелец должен убедиться, что все
действующие авторизации принадлежат ему. Учетные данные backend, 1Panel,
access token и пароль владельца остаются отдельными.

Команда возвращает ID сразу. Проверяйте `asa_operation_get`; при потере
ответа используйте тот же `idempotency_key` и те же аргументы. Когда статус
`recovery_required`, сначала запросите `asa_admin_status` с ID и проверьте
root-аудит. Не создавайте новый ключ для неопределённой операции. Сырой аудит
в `/var/lib/server-settings/asa-admin-executor` доступен только root.
Из ответа удаляются известные значения секретов; команды, которые читают
секреты либо могут вывести их преобразованными, не подходят для обычной
диагностики.

## Первый переход с официального MCP

На Ubuntu используйте существующий **локальный терминал 1Panel** для всех
операций на H04. Сначала подтвердите узел, сервисы и версии, не читая полных
конфигураций и не выводя Docker environment:

```bash
hostname; id; uname -a
systemctl is-active 1panel-agent.service server-settings-1panel-mcp.service asa-ai-mcp-oauth-gateway.service
grep '^MCP_ACCESS_LEVEL=' /etc/server-settings/mcp.env
runuser -u asa -- git -C /home/asa/Server-setings rev-parse HEAD
runuser -u asa -- git -C /home/asa/Server-setings status --short
docker version --format '{{.Server.Version}}'
docker compose version
docker ps --format '{{.ID}} {{.Names}} {{.Image}} {{.Status}}'
docker compose ls
ss -lntp
tailscale ip -4
ip -4 route
sha256sum /opt/server-settings/bin/{mcp-1panel,asa-ai-mcp-auth-proxy}
```

Из GitHub-проверенного коммита с успешным CI подготовьте source-only bundle
на рабочей станции (используется `git archive` конкретного SHA). Сверьте SHA
review и внешний SHA256 архива при доставке через панель. Manifest внутри
архива проверяет комплект и байты файлов, а не удостоверяет происхождение
сам по себе:

```bash
python3 scripts/install-ai-host-admin.py --bundle asa-ai-host-admin.tar.gz --source-sha "$reviewed_sha"
```

В root-терминале 1Panel после проверки SHA256 распакуйте архив в **новый**
root-only каталог, находящийся под `/root`, не запускайте его из checkout
`asa`. `source_sha` — полный SHA опубликованного и проверенного коммита:

```bash
umask 077
release="$(mktemp -d /root/asa-ai-host-admin.XXXXXXXX)"
tar -xzf /root/asa-ai-host-admin.tar.gz -C "$release"
cd "$release"
python3 -B scripts/install-ai-host-admin.py --source-sha "$source_sha"
```

План проверяет точный hostname, доверенных владельцев файлов, состояние
служб, loopback, свободный порт 39446, чистое административное состояние,
наличие `setfacl` и локальные авторизованные 11 tools / 1Panel API `code=200`.
При несовместимом unit, env или работающем backend установка останавливается.
`acl` — отдельная зависимость Ubuntu, установщик её не устанавливает.

Применение и локальная приёмка — отдельно от публикации:

```bash
python3 -B scripts/install-ai-host-admin.py --source-sha "$source_sha" \
  --expected-host asa-ai-server --enable-full-admin --apply
```

Для перехода требуется локальный PASS с 16 tools, проверенным UID0 и
авторизацией. Полученная запись закрепляет проверенный SHA и состояние
работающих контейнеров. Сбой останавливает новые службы и сохраняет
конфигурацию/аудит для разбора; установщик не перезаписывает их при повторном
запуске. Следующий шаг сначала подтверждает через действующий **публичный**
OAuth 11 tools. Затем сохраняет закрытые резервные копии под
`/var/lib/server-settings/asa-ai-host-admin/gateway-backup`, обновляет только
приватный Bearer и маршрут существующего gateway и снова подтверждает
публичный OAuth. Изменение контейнеров или провал proof запускают откат.

```bash
python3 -B scripts/install-ai-host-admin.py --source-sha "$source_sha" --switch-gateway
python3 -B scripts/install-ai-host-admin.py --source-sha "$source_sha" --switch-gateway \
  --expected-host asa-ai-server --enable-full-admin --apply
```

Публичный proof регистрирует тестовый OAuth client и выполняет операцию
на собственном приватном marker, проверяет повтор того же ключа, читает
и убирает marker отдельной операцией, проверяет журнал и историю.
Токен, пароль и тестовый OAuth client ID в отчёт не входят. Если H04 не
может открыть публичный URL с обычным DNS/TLS, переключение блокируется
на исходной проверке.

## Откат и повторная проверка

```bash
python3 -B scripts/install-ai-host-admin.py --source-sha "$source_sha" --rollback-gateway
python3 -B scripts/install-ai-host-admin.py --source-sha "$source_sha" --rollback-gateway \
  --expected-host asa-ai-server --apply
```

Откат возвращает исходные env и маршрут на `39443`, если они не изменены
вручную, проверяет действующий локальный baseline и повторяет публичный OAuth
proof для 11 tools. Сам backend, durable state и root-аудит сохраняются
для разбора. Для проверки живого отката в том же окне выполните цикл
11 → 16 → 11 → 16. Повторное переключение использует тот же пакет и требует
точного совпадения сохранённых конфигураций и контейнеров. Обновление уже
установленного backend на другой SHA требует отдельного релизного плана.
Не удаляйте store или root-аудит, чтобы обойти защиту от повторов. При
ротации Bearer официального MCP учитывайте копии credential в adapter и
baseline отката.

## Клиенты и живые критерии

* OpenCode **V2**: `opencode mcp add asa-ai-server --global --url https://ai-mcp.asa-lab.ru/mcp`,
  только если запись отсутствует. OAuth включён по умолчанию. В `/mcps`
  выбрать `asa-ai-server` и выполнить вход владельцем. `opencode mcp list`
  должен показать `connected`. На проверенной машине Windows локальная
  запись `hosts` направляет этот домен на недоступный `100.75.149.26`.
  Перед входом нужен разрешённый маршрут: публичный DNS возвращает
  `94.29.44.211`, и на нём тот же TLS hostname отвечает.
* ChatGPT: обновить список инструментов существующего приложения и открыть
  новый сеанс. При запросе OAuth владелец вводит пароль самостоятельно.
* В обоих клиентах подтвердить 16 инструментов и независимыми вызовами
  `asa_admin_status` и `get_system_info` проверить `asa-ai-server` / UID0
  и `code=200`. Серверный тест OAuth не заменяет эту приёмку клиентов.

## Отдельная диагностика NVIDIA

По сообщению владельца NVML `580.196` не совпадала с загруженным модулем
`580.178.04` и Ubuntu запрашивала перезагрузку. После появления доступа
снять `uname -r`, `modinfo -F version nvidia`, `/proc/driver/nvidia/version`,
список установленных `nvidia-*`, `libnvidia-*` и `linux-modules-nvidia-*`,
результат `nvidia-smi`. В запущенных AI-контейнерах проверить видимые GPU и
health без пересоздания. Если установлен модуль и библиотеки одной версии,
согласовать отдельное окно перезагрузки с проверкой исходного состояния
контейнеров, 1Panel, FRP и MCP, затем подтвердить CUDA и доступный VRAM под
нагрузкой. До чтения фактов ни версия исправления, ни привязка GPU не приняты.
