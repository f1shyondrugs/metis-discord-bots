#!/usr/bin/env bash
# Pull the latest code, refresh dependencies and restart both bots. Run as root.
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP_USER=metisbots

if [[ $EUID -ne 0 ]]; then
    echo "update.sh must run as root" >&2
    exit 1
fi

cd "$APP_DIR"
git pull --ff-only
"$APP_DIR/.venv/bin/pip" install -r "$APP_DIR/requirements.txt"

# git/pip ran as root: hand new files back to the service user (.git stays root).
chown -R "$APP_USER:$APP_USER" "$APP_DIR"
chown -R root:root "$APP_DIR/.git"
chmod -R u+rwX,g+rX,g-w,o-rwx "$APP_DIR"
chmod 600 "$APP_DIR"/bots/*/.env 2>/dev/null || true

# Pick up unit changes shipped in the repo.
for bot in community moderation; do
    install -m 0644 -o root -g root \
        "$APP_DIR/deploy/systemd/metis-$bot-bot.service" "/etc/systemd/system/metis-$bot-bot.service"
done
systemctl daemon-reload
systemctl restart metis-community-bot.service metis-moderation-bot.service
systemctl --no-pager --lines=0 status metis-community-bot.service metis-moderation-bot.service || true
