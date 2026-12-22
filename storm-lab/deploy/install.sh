#!/bin/bash
set -euo pipefail
umask 027
if [[ $(id -u) != 0 ]]; then echo 'Run install.sh as root (sudo).'; exit 1; fi
src=$(cd -- "$(dirname -- "$0")/.." && pwd)
for c in /usr/bin/python3 /usr/bin/git /usr/bin/g++ /usr/bin/bwrap; do
  [[ -x "$c" ]] || { echo "Missing $c. Install python3 git gcc-c++ bubblewrap first."; exit 1; }
done
/usr/bin/python3 - <<'PY'
import sys, ctypes
if sys.version_info < (3, 9): raise SystemExit('Python >= 3.9 required')
ctypes.CDLL("libseccomp.so.2")
PY
if ! getent passwd storm-lab >/dev/null; then
  useradd --system --user-group --home-dir /var/lib/storm-lab --shell /sbin/nologin storm-lab
fi
install -d -o root -g root -m 0755 /opt/storm-lab
install -d -o storm-lab -g storm-lab -m 0700 /var/lib/storm-lab
install -d -o root -g storm-lab -m 0750 /etc/storm-lab
if [[ ! -f /etc/storm-lab/token ]]; then
  tmp=$(mktemp /etc/storm-lab/.token.XXXXXX)
  /usr/bin/python3 -c 'import secrets; print(secrets.token_urlsafe(48))' >"$tmp"
  install -m 0440 -o root -g storm-lab "$tmp" /etc/storm-lab/token
  rm -f -- "$tmp"
fi
if systemctl is-active --quiet storm-lab.service; then
  systemctl stop storm-lab.service
fi
for f in server.py lab_github.py lab_reports.py lab_build.py lab_exec.py lab_matches.py openapi.json openings.json imbalanced.json; do
  test -f "$src/$f"
  install -m 0644 "$src/$f" "/opt/storm-lab/$f"
done
for d in static vendor deploy/spdlog; do
  test -d "$src/$d"
  install -d -m 0755 "/opt/storm-lab/$d"
  cp -a -- "$src/$d/." "/opt/storm-lab/$d/"
  chown -R root:root "/opt/storm-lab/$d"
  # Git checkout umask can be 077; public app assets/deps must be readable
  # and traversable by the dedicated nonroot service, never writable.
  chmod -R a+rX,go-w "/opt/storm-lab/$d"
done
install -d -m 0755 /opt/storm-lab/tools
install -m 0755 "$src/tools/stormlab.py" /opt/storm-lab/tools/stormlab.py
install -m 0644 "$src/deploy/storm-lab.service" /etc/systemd/system/storm-lab.service
systemctl daemon-reload
systemctl enable --now storm-lab.service
systemctl is-active storm-lab.service
echo 'Storm Lab service running at http://127.0.0.1:8788 (local only).'
echo 'Token path: /etc/storm-lab/token. Do not include it in URL or logs.'
