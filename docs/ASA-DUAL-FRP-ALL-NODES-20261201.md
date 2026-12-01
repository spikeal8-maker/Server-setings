# Общий контур автономного доступа ASA — H04, VM100, S02

Дата 2026-12-01, H03 / H04. Статус: **PARTIAL / NOT_ACCEPTED**. Предыдущий аудит PR122.

## Реальный срез и остановка этапа 1

- H03: действующие FRPS 7000/7001 привязаны к Tailnet, прежний AI MCP loopback 39460. H04: существующий FRPC -> H03 Tailnet 7001. Рабочие AI API 200, публичный MCP без авторизации 401, test и основной ASA ready 200.
- 20:22–20:29 МСК, предыдущий аудит: из H04 и школьного S02 доступен публичный H03 TCP443 и Selectel TCP7000/443; H03 публичный TCP7001 не принят. Никакой новый DNS/NAT не нужен для **кандидата** H03 с явным публичным IP и отдельным SNI; имя frp-h03.asa-lab.ru пока не опубликовано в DNS.
- FRP 0.71.1 WSS использует внешний TLS, а не второй независимый внутренний mTLS. Код точного тега client/connector.go и pkg/util/net/websocket.go проверен. Не отключать проверку сертификатов. У кандидата mTLS расположен на выделенном native 1Panel HTTPS сайте, FRPS принимает поток только на 127.0.0.1:7002, отдельный token и allowPorts 39461; TLS на этом локальном участке не заявляется. Новые удостоверения не используются существующими службами.
- Исходный preflight точного blob edfc96ab3947dc9bddd9029bc73c0ac2ef2e0692 PASS, операция fae8b679e748477a944bea5a9a49838a. Первый apply a8345ce9526243f28c9805e4565df7b5 завершился STOP до создания сайта/Compose: непривилегированное раскрытие shell wildcard при chmod. Подготовленные приватные материалы и конфиги сохранены; исправление source, не пересоздание ключей.
- Reconcile 817e7423dff340059d85aa22e39d616a: H03/H04 private directories 0700, файлы 0600, runtime 65532, отсутствует новый сайт и новый Compose, свободны новые порты. Точный corrected blob 1dfe024cbdca22ef8860f22d0daa3d038793518c, resume plan 8bd809911cc8432690399c90feab986b: сертификаты проверены, назначение и имена, соответствие ключам, сравнение переданного материала и конфигурации, scope. Значения токенов и private keys не выводились. Повторный apply заблокирован инструментом до подтверждённого исполнения; не обходить блокировку.
- Post-check 3bc4bf64ff274efa8ce952033792938d, 21:08 MSK: нового сайта/Compose нет. Старый FRP 7000/7001, MCP loopback и публичный HTTP401, llama/Comfy200, test/ASA200. Материалы только на H03/H04; без публикации секретов. Автозапуск, новая WSS-сессия, mTLS negative test, новый прокси и failover **NOT_RUN**. Независимое review pending. Не считать candidate готовым или выданным TLS сертификатом публичной службы.
- VM100 MCP снова возвращает internal error; никаких операций на VM100/Leticia. Existing school tunnels, domain, DNS, Coolify and school network preserved.

## Целевая схема для всех узлов

| Узел | Канал A | Канал B | Частный / локальный доступ |
|---|---|---|---|
| H04 | новый независимый H03 WSS mTLS | отдельный FRPS/FRPC через Selectel | действующий Tailscale, далее отдельный WireGuard и разрешённая школьная LAN |
| VM100 | сохранить существующий Selectel FRP | новый отдельный H03 FRP | действующий Tailscale, отдельный private reserve, согласованная LAN |
| S02 | собственный H03 FRP | собственный Selectel FRP | действующий Tailscale, не объявлять всю школьную сеть |
| H03/Leticia | независимые публичные edge | взаимный failover при наличии health routing | штатная 1Panel / существующий Coolify |

Каждая пара имеет отдельные identity, сертификаты и token, собственные project names, proxy allowlist и ограниченные локальные upstream. Не делить ключи школы/AI. FRPC A и B одновременно активны, их restart/reconnect работает независимо; не выключать один по таймеру вместо резервирования. Для H03 WSS каждому будущему узлу отдельный SNI/FRPS или отдельно проверенная политика изоляции (фиксированный path WSS); не использовать единственный общий token. Для Selectel — после подтверждения authorized admin identity и инвентаризации, не менять existing Coolify/FRPS/Traefik, не ставить вторую панель поверх Coolify. Native 1Panel Compose, HTTPS/sites/certs и журналы для H03/H04/VM100; OS uplink policy управляется средствами ОС и отображается в 1Panel.

Публикация доменов: сначала параллельный тестовый route на каждом edge. Сохранить публичные hostnames, TLS и issuer/resource OAuth. Для отказа одного туннеля внутри живого edge — health-aware upstream failover с проверкой реальной readiness/identity, а не просто TCP. Для отказа edge — независимый внешний health-aware DNS/LB с малым TTL и проверенным возвратом; две A-записи без health проверки не являются автоматическим failover. Дизайн исключает прокси-петли; резервные edge endpoints отдельны от основного домена. Не повторять неидемпотентные запросы MCP, генерации или записи автоматически после частичного исполнения; streaming/WS reconnect проверять отдельно.

Школьный LAN доступ: подтвердить DHCP reservation или выданный IT адрес, VLAN/ACL, школьный DNS, маршрутизацию H04<->VM100/S02. Не публиковать raw 8080/8188/19192/22 во внешней сети; приватный доступ только разрешённым клиентам. Стабильный публичный IP школы сам по себе не даёт NAT или входящего порта. При недоступности обоих WAN и без физического резервного интернета внешняя связность невозможна; local access должен функционировать независимо от Tailscale control plane.

## Гейты приёмки (последовательно)

1. H04/H03: review исправленного source, подтверждение native project/site/cert + live WSS mTLS accept и missing/invalid cert/token deny; новый loopback MCP correct identity, старые routes unaffected.
2. Selectel: authorized access, existing port and route inventory, separate native managed project, verified independent H04->VPS session and scoped negative auth. До этого не трогать production.
3. End-to-end: fail one NEW tunnel at a time (not old working tunnel); prove reconnect/health and client path switching; then simulate one edge unavailable under approved recovery access, verify DNS/LB failover and failback with measurement. Cold boot and DHCP change at destination, authorized secondary uplink and DNS.
4. VM100 then S02: read-only live inventory and backup/restore acceptance first; separate per-host configs and isolated test endpoints, do not switch school domains until independent review and acceptance. Direct AI API on authorized school LAN acceptance.
5. Native 1Panel visibility: Compose createdBy=1Panel, route/cert and bounded health logs; old monitoring group unchanged; verify scheduled jobs if separately authorized. Health cron from PR122 not installed. Verify backups including private configuration separately encrypted, cert expiry monitoring and renewal procedure; no secret values in Git/Sheets.

Overall autonomous operation: NOT_ACCEPTED. No changes to existing public routes or school infrastructure.
