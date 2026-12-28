#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
[[ $(hostname) == asa-school-test-01 ]]
echo 'VM101 maintenance, monitor and Actions poller'
[[ ${1:-} == --apply ]] || exit 0
install -m700 client /usr/local/sbin/asa-cycle-client
install -m644 maintain.py poll_ci.py /opt/asa-test/cycle/
for file in maintain poll_ci; do
  cat >/etc/systemd/system/asa-cycle-$file.service <<END
[Service]
Type=oneshot
ExecStart=/usr/bin/python3 -I /opt/asa-test/cycle/$file.py
NoNewPrivileges=yes
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=/var/lib/asa-cycle /var/backups
InaccessiblePaths=/etc/asa-test /etc/server-settings
TimeoutStartSec=90
MemoryMax=180M
UMask=0077
END
done
cat >/etc/systemd/system/asa-cycle-maintain.timer <<'END'
[Timer]
OnCalendar=daily
Persistent=true
[Install]
WantedBy=timers.target
END
cat >/etc/systemd/system/asa-cycle-poll_ci.timer <<'END'
[Timer]
OnBootSec=90
OnUnitInactiveSec=5min
[Install]
WantedBy=timers.target
END
systemctl daemon-reload
systemctl start asa-cycle-maintain.service
systemctl enable --now asa-cycle-maintain.timer
if [[ ${2:-} == --github ]];then systemctl enable --now asa-cycle-poll_ci.timer;fi
