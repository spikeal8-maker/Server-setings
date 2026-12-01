# H04 — подготовка к физическому переносу 02.12.2026

Срез 01.12.2026 21:32–21:38 МСК. Цель: сохранить текущую работоспособность и подготовить восстановление, а не утверждать независимый failover без испытания.

## Выполнено и проверено

- H04 Ubuntu 24.04.5, DHCP на Ethernet, текущее соединение и DNS работают. UFW остаётся активным, текущие LAN/TS правила сохранены. Tailscale Running/Online, Health [], node expiry 2027-05-29. Новый pinned SSH сеанс по Tailnet PASS.
- Docker, containerd, 1Panel core/agent, SSH socket, tailscaled, networkd/resolved, UFW и MCP units enabled/active. Пять контейнеров запущены, все restart=unless-stopped, RestartCount=0. Existing FRPC loginFailExit=false. Прежние DHCP journal events показывают восстановление после потери carrier; это не свежий failover test.
- В H04 установлен только age 1.1.1-1ubuntu0.24.04.3, simulation 0 upgrade / 1 install / 0 remove, docker/tailscaled/1Panel-agent PID unchanged. 37 других обновлений не выполнялись; no reboot-required. Операция c6807394b3804781ba6adef3afd9791b.
- Создан независимый **конфигурационный checkpoint** на H03. Шифрование на источнике; отдельный root-only age recovery identity на H03, не передан в Git/Sheets/чат; root-private архив. Не изменены службы H03 или школа.
- Первый checkpoint 2b80e32109cf43d2ab2a0bd281062620: STOP на SQLite deserialize WAL. Источник исправлен; проверка exact backup bytes в приватном tmpfs с immutable read-only SQLite, cleanup, authenticated age decrypt. Точный blob fc5f48d4725cc1f93edb9d00578070c14e0921bd.
- Accepted checkpoint d2cbabd1927e4ab2838d13a1d619ecab: h04-config-20261201T183652Z.tar.gz.age, 820050 bytes, 108 archive members, 5/5 SQLite integrity_check PASS. 4 optional sources отсутствовали, не обязательные. SHA256 b60b130075d8c0a31fd70f92376875165e50da607e532d9146b312c78072b991. Архив и recovery identity root:root0600; проверено повторно.
- Конфигурация сети/firewall, SSH, Tailscale state, MCP, действующий и подготовленный FRP, AI Compose, OpenClaw config и online SQLite copies. Не копировались веса, пользовательский workspace/output, история сессий или полный образ ОС. Не выполнять восстановление состояния Tailscale на параллельно работающий узел. Полный bare-metal restore, независимая offline custody ключа и периодический backup NOT_ACCEPTED. Ключ и архив находятся на одном независимом от H04 узле H03; отдельный второй внешний экземпляр нужен позже.
- Последний post-check 1b2d6112cf034753beaecc0474e89594: локальные llama/Comfy/OpenClaw HTTP200, MCP401 local/public, fresh TS SSH PASS, zero failed units, test/ASA200. Группа 1Panel 13 «ASA · 05 Сеть и FRP» — семь команд, сохранена. Отдельная локальная read-only команда asa-ai-move-check подготовлена в Git, install BLOCKED; post-check подтверждает NOT_INSTALLED. Не обходить блокировку и не считать установленной.

## Перенос / аварийный доступ

1. Перед перевозкой дождаться завершения inference/сохранения работы. Штатное выключение Ubuntu, не отключать питание на работающем ПК. При переносе оставить GPU/SSD надёжно закреплёнными. BIOS AC recovery ранее подтверждён владельцем, свежий тест не выполнен.
2. Взять монитор, клавиатуру и Ethernet. При первом запуске на новом месте сохранить физический доступ до полной сетевой приёмки. Не назначать старый домашний IP вручную. DHCP должен выдать действительные IP/gateway/DNS в разрешённой школьной сети. Ранее S02 в школе успешно разрешал публичные домены и подключался к Selectel:7000/443 и H03:443; это не proof нового H04 MAC/VLAN/ACL.
3. Текущий DNS workaround действует только на существующей LAN link и не является постоянным глобальным DNS. После переезда использовать школьный DHCP DNS; при отказе согласовать с IT, не обходить школьные сетевые правила. Wi-Fi виден, но не настроен, запасной физический uplink не принят.
4. После boot, с доверенного рабочего ПК проверить доступ 1Panel через привычный private HTTPS shortcut, затем Tailscale IPv4/SSH, MCP OAuth, llama/Comfy API и OpenClaw. В 1Panel группа 05: интерфейсы/шлюзы, DNS, Tailnet, FRP, HTTP и автозапуск. Учитывать время загрузки модели; только HTTP200/авторизованный вход доказывают readiness.
5. Если Tailnet не поднялся, H03 FRP также может не работать. H04 не открывает raw AI API в school LAN, firewall LAN allowlist сейчас домашний /24; не считать школьский emergency LAN доступ принятым. При физической консоли проверить DHCP и штатные службы, использовать только согласованные school DNS/ACL. Не отключать UFW, не менять SSH host-key verification. 
6. Независимый H03 FRP: PR123, private material ready, apply blocked; Selectel independent route NOT_DEPLOYED. Health cron PR122 not installed. Domain failover, second physical uplink, reboot after last config, independent FRP fault injection NOT_RUN. Не менять существующие туннели или школьские сервисы до отдельной приёмки.

Итог: текущий H04 operational, конфигурационная копия проверена, перенос с физической приёмкой возможен условно; unattended move / full autonomy NO_GO. Независимое review pending. 
