#!/command/with-contenv sh
# shellcheck shell=sh
# Cold-sleep sentinel: an s6 service that stops the profile gateway slot when
# the instance is idle and starts it again on a Telegram update or a due cron
# job. Baked into the image; the slot is created here at boot.
#
# Gated on ISKRA_SENTINEL_IDLE (seconds, e.g. 3600): containers that do not set
# it keep the gateway always up. Runs after 02-reconcile-profiles (which makes
# /run/iskra-service iskra-owned and publishes the gateway slots) and before
# s6-rc starts profile-gateways, so its s6-svscan picks the slot up at scan.
set -eu

[ -n "${ISKRA_SENTINEL_IDLE:-}" ] || exit 0

S=/run/iskra-service/sentinel
mkdir -p "$S"
cat > "$S/run" <<'EOF'
#!/bin/sh
exec /opt/iskra/.venv/bin/python /opt/iskra/sentinel/iskra-sentinel.py
EOF
chmod 0755 "$S/run"
chown -R iskra:iskra "$S"
echo "[sentinel] slot ready: $S"
