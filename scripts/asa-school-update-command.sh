#!/bin/sh
set -eu
if [ "$(/usr/bin/hostname)" != asa-school-01 ]; then
  printf '%s\n' 'Откройте терминал школьного сервера.' >&2
  exit 2
fi
unit=asa-school-update.service
log=/var/log/asa-school-update/current.log
case "${1:-}" in
  check|--launcher-verify) exec /usr/local/bin/asa "$@" ;;
  status)
    if ! running=$(/usr/bin/systemctl list-units --plain --no-legend --all "$unit"); then
      printf '%s\n' 'Не удалось прочитать состояние systemd. Не запускайте обновление повторно.' >&2
      exit 2
    fi
    if [ -n "$running" ]; then
      printf '%s\n' "$running"
    else
      printf '%s\n' 'Активного задания нет. Проверьте итог последнего запуска.'
    fi
    if [ -f "$log" ]; then
      /usr/bin/tail -n 40 "$log"
    else
      printf '%s\n' 'Журнал ещё не создан.'
    fi
    printf '%s\n' 'Сверьте номер и время задания. При расхождении или отсутствии итога проверьте sudo journalctl -u asa-school-update.service и sudo asa repair-plan.'
    ;;
  update)
    # Keep a fixed unit name. PID 1 accepts only one job for this name, even
    # when two terminals submit at once. Never fall back to the terminal.
    case "$#:${2:-}" in
      1:|2:--verbose) ;;
      3:--deployment-digest)
        digest=${3#sha256:}
        case "$digest" in ''|*[!0-9a-f]*) exit 2 ;; esac
        [ "$digest" != "$3" ] && [ "${#digest}" -eq 64 ] || exit 2 ;;
      *) printf '%s\n' 'Запустите sudo asa-school update без дополнительных параметров.' >&2; exit 2 ;;
    esac
    job=$(/usr/bin/cat /proc/sys/kernel/random/uuid)
    if ! /usr/bin/systemd-run --unit="$unit" --collect --service-type=exec \
      --description="ASA Lab VM100 update $job" --expand-environment=no \
      --property=LogsDirectory=asa-school-update --property=LogsDirectoryMode=0700 \
      --property=StandardInput=null --property=Restart=no \
      --setenv=HOME=/root --setenv=LANG=C.UTF-8 --working-directory=/root \
      /bin/sh -eu -c '
        log=$1
        job=$2
        shift 2
        previous_mask=$(umask)
        umask 077
        if [ -f "$log" ]; then /usr/bin/mv -f -- "$log" "$log.previous"; fi
        exec >"$log" 2>&1
        umask "$previous_mask"
        echo "ASA_UPDATE_START $job $(/usr/bin/date -Iseconds)"
        rc=0
        /usr/local/bin/asa "$@" || rc=$?
        echo "ASA_UPDATE_END exit=$rc $job $(/usr/bin/date -Iseconds)"
        exit "$rc"
      ' asa-school "$log" "$job" "$@"; then
      printf '%s\n' 'Новое задание не подтверждено. Возможно, обновление уже идёт. Проверьте sudo asa-school status.' >&2
      exit 2
    fi
    printf '%s\n' "Задание $job принято, установка ещё не подтверждена. Терминал можно закрыть." \
      "Проверьте sudo asa-school status и строку ASA_UPDATE_END exit=0 $job."
    ;;
  *) printf '%s\n' 'Используйте sudo asa-school check, update или status.' >&2; exit 2 ;;
esac
