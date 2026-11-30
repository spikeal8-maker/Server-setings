# ASA AI Server: управление через 1Panel

## Состояние 2026-11-30
- H04 asa-ai-server: Ubuntu 24.04.5, 6.8.0-151-generic, 1Panel 2.5.1, Docker 29.10.1, Compose 5.8.1.
- Установлены подписанные Canonical модули NVIDIA 580-server-open, драйвер 580.178.04 и NVIDIA Container Toolkit 1.20.2-1. Secure Boot оставлен включенным. До перезагрузки загружен nouveau, nvidia-smi не проходит. Перезагрузка удаленным инструментом не выполнена.
- Docker daemon.json не изменялся, CDI refresh service/path включены. После перезагрузки проверить nvidia-smi, реальные UUID обоих GPU, CDI и доступность MCP/FRP.
- 1Panel H03: создан сайт ai-panel.asa-lab.ru ID 14 с заглушкой http://127.0.0.1:1. DNS/TLS/рабочий upstream не активированы. Нужна A-запись ai-panel -> 94.29.44.211 TTL 300. Перед публичным включением проверить TLS, MFA, защиту входа, политику доступа, отсутствие публичного прямого порта 19192. Не менять существующий ai-mcp маршрут.
- Прямой MCP H04 работает, однако его девять инструментов не включают reboot, управление Compose и GPU. H03 MCP использован для установки системных пакетов на строго идентифицированном H04.

## Целевой runtime
В первую очередь проверить штатные приложения App Store 1Panel: llama-cpp и comfyui существуют в официальном репозитории каталога. Подтвердить локальную доступность, параметры запуска, выбор GPU по UUID, ограничение портов и постоянные каталоги данных. Если штатный каталог не позволяет закрепить MTP и GPU, использовать native Compose 1Panel (не запускать независимую копию через CLI). API контейнеров/шаблонов проверять по документации текущей версии; действующие полномочия MCP недостаточны.

RTX 3090: llama.cpp, Qwen3.8 27B Q4_K_M, MTP, начальный контекст 120000, Vision projector. Публичный тег весов сопоставлен с хешами в profiles/ai-server-1panel.json; точная идентичность ранее тестированным весам не доказана. Точный CUDA-образ требует проверки; ранее использованная сборка b12651 не найдена под ожидаемым тегом. RTX 3060: ComfyUI, SDXL base 1.0, отдельное хранилище. Шаблоны deploy/ai-server и скрипт загрузки — исходные кандидаты, не запущенные приложения. Не подставлять произвольные GPU UUID и digest. 

## Приёмка
1. Перезагрузить H04 вручную через собственную 1Panel; проверить восстановление SSH/Tailscale/FRP/MCP и драйвера.
2. Проверить CDI, раздельную видимость GPU из контейнеров, отсутствие CPU fallback.
3. Создать приложения именно в 1Panel, загрузить и верифицировать веса, проверить логи/перезапуск/персистентные данные.
4. Замерить llama.cpp с MTP и без при одинаковом контексте, проверить Vision, генерацию ComfyUI, одновременную нагрузку. Старые Windows-замеры не являются Linux-результатами.
5. Довести HTTPS панели и политику доступа, не публикуя AI API без авторизации. Проверить работу после перезагрузки.
6. Независимое ревью и PR перед слиянием в main.

Фактические доказательства: snapshots/2026-11-30/ai-server-gpu-host-staging.json.

## Фактическое развёртывание 30.11.2026 (20:30–20:50 МСК)
С предыдущего среза: H04 перезагружен; подписанный NVIDIA 580.178.04 активирован, Secure Boot включён. CDI refresh доступен; отдельные native Compose probes на RTX3090/RTX3060, оба exit0, каждый видит только назначенную карту. 1Panel v2.5.1, Docker 29.10.1/Compose5.8.1. GPU UUID и хеши зафиксированы в profiles/ai-server-1panel.json.

### Где управлять
- 1Panel H04 → Контейнеры → Compose: asa-llama и asa-comfyui созданы штатным 1Panel API (createdBy=1Panel), точные YAML /opt/1panel/docker/compose/<project>/docker-compose.yml; конфигурации в deploy/ai-server. В разделе Images — asa-comfyui:0.46.0-cu128-a277b5b (native build image ID sha256:95b1e86107d14c9a24b9586937e978df93190c642f3a811103bdfe976071bfe4). Проекты asa-gpu-check/asa-llama-check/asa-ai-models — законченные одноразовые диагностические/загрузочные задачи, не должны постоянно работать. FRPC прежнего MCP продолжает работать.
- /srv/asa-ai/models/llm, /srv/asa-ai/models/comfyui/checkpoints — веса (три файла verified SHA256, ALL_MODEL_FILES_VERIFIED); /srv/asa-ai/comfyui/input, output, user, temp — постоянные данные. /srv/asa-ai/config — source copies. Не удалять данные при пересоздании контейнера.
- llama.cpp: Qwen3.8 27B Q4_K_M (model meta 27.32B params), Vision mmproj, ctx slot 120064, parallel1, KV q4_0, MTP draft4. HEALTH ok. Text answer 42; synthetic image red correct. Один короткий /completion n_predict128: 98.9043 tok/s, 91/142 draft accepted. Не выдавать за sustained/120k-filled или многопользовательский benchmark.
- ComfyUI v0.46.0, PyTorch 2.9.1+cu128, SDXL base 1.0, RTX3060 only. Native image build required separately because 1Panel pre-pulls local image tag; initial --normalvram deprecated, removed. Generation 1024x1024, 12 steps, 16.13s, PNG906934 bytes, /srv/asa-ai/comfyui/output/ASA_AI_acceptance/SDXL_smoke_00001_.png. During generation GPU3060 reached100% at 7080MiB; simultaneous llama answer Москва PASS. Comfy warns CUDA13 recommended; performance optimization is a follow-up, not a startup blocker.
- App ports Docker loopback only; Tailscale Serve TCP forwarding 8080/8188, no Funnel. D2-R2 returned200 for llama health/models, Comfy UI/system_stats, H04 1Panel HTTP200. OpenAI API base http://100.107.107.119:8080/v1, alias qwen3.8:27b; Comfy http://100.107.107.119:8188. No API key within trusted Tailnet by existing owner requirement; do not make public. Access policy of Tailnet must remain trusted. 
- UFW H04 active/enabled, deny incoming/allow outgoing/deny routed, SSH22 and panel19192 allowed on LAN enp3s0 from 192.168.1.0/24 and tailscale0 only. Old global 19192 allow removed. Root-only backup /var/lib/asa-ai-host-baseline/ufw-before.tar.gz; fresh H03 LAN/Tailnet SSH+panel and direct MCP PASS, rollback timer cancelled. H03/school firewall untouched.
- MCP https://ai-mcp.asa-lab.ru/mcp remains operational; H03 FRP dependency remains. ai-panel.asa-lab.ru H03 site14 remains unavailable upstream until DNS A ai-panel ->94.29.44.211 TTL300, TLS and owner login/MFA. No Selectel write connector; DNS not modified. Private HTTPS asa-ai-server.tail605710.ts.net/asaadmin was attempted but Tailscale requires owner enable Serve/HTTPS; no HTTPS route created. Existing http://100.107.107.119:19192/asaadmin is protected in transit by Tailnet; public panel not exposed.

### Remaining
Native Compose applications launched and tested. Full-context multi-user benchmarks, independent external route without Tailscale, native 1Panel host-admin MCP extension, backups/restoration, public custom panel domain and interactive MFA/login are not accepted. Review exact source and PR #120 before merge. No school or H03 application changes. 

## Итоговая проверка 20:55 МСК
- Второй reboot H-04: оба native Compose проекта и FRPC восстановились автоматически; llama healthy; /health и ComfyUI /system_stats HTTP200 по Tailscale. Одноразовые GPU/model probes exited(0). Доказательство: 0137450bb52e47798884c4a2005326ed.
- Обнаружено восстановление широких разрешений UFW самой 1Panel при reboot. Причина — FirewallPortWhiteList. Через штатный API /hosts/firewall/settings/whitelist/update и /delete ограничены SSH22 и panel19192 источниками LAN 192.168.1.0/24, Tailscale 100.64.0.0/10 и fd7a:115c:a1e0::/48; из whitelist удалены 80/443 TCP и 443 UDP. Старые глобальные UFW rules с 1panel-rule tag удалены отдельно, interface-specific rules сохранены. UFW active/default deny. После restart 1panel-agent широкие правила не появились, SSH, panel/llama/comfy HTTP200, прямой MCP code200. Полный reboot после финального исправления whitelist не повторялся. Ops e55b947c4b6748f391428af7cdfee27d и 9dfbf327e6f046c9ace5e18711ff9118.
- Итоговый снимок: snapshots/2026-11-30/ai-server-runtime-acceptance.json. Таблица сетевой конфигурации обновлена на 5 вкладках: Обзор, AI Server, Сеть и доступ, Домены и DNS, Схема серверов. https://docs.google.com/spreadsheets/d/12VHlK1sko6g8T_xn_13jjQd_USFkW7tlV73yMRhAjwE/edit#gid=518
