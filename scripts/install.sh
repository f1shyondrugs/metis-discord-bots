#!/usr/bin/env bash
# Idempotent installer for the Metis Discord bots. Run as root:
#   sudo /opt/metis-discord-bots/scripts/install.sh
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP_USER=metisbots
BOTS=(community moderation)
UNIT_DIR=/etc/systemd/system

if [[ $EUID -ne 0 ]]; then
    echo "install.sh must run as root" >&2
    exit 1
fi

cd "$APP_DIR"

# 1. System user
if ! id "$APP_USER" >/dev/null 2>&1; then
    useradd --system --home "$APP_DIR" --shell /usr/sbin/nologin "$APP_USER"
    echo "created system user $APP_USER"
fi

# 2. Virtualenv (only built when missing; update.sh refreshes packages)
if [[ ! -x "$APP_DIR/.venv/bin/python" ]]; then
    python3 -m venv "$APP_DIR/.venv"
    "$APP_DIR/.venv/bin/pip" install --upgrade pip
    "$APP_DIR/.venv/bin/pip" install -r "$APP_DIR/requirements.txt"
fi

# 3. Runtime dirs and .env files (never overwrite an existing .env)
for bot in "${BOTS[@]}"; do
    dir="$APP_DIR/bots/$bot"
    mkdir -p "$dir/data" "$dir/logs"
    if [[ ! -f "$dir/.env" && -f "$dir/.env.example" ]]; then
        cp "$dir/.env.example" "$dir/.env"
        echo "created $dir/.env from .env.example – fill in DISCORD_TOKEN"
    fi
done

# 4. Ownership and permissions (.git stays root-owned)
chown -R "$APP_USER:$APP_USER" "$APP_DIR"
if [[ -d "$APP_DIR/.git" ]]; then
    chown -R root:root "$APP_DIR/.git"
    # Worktree is owned by metisbots; let root's git operate on it.
    if ! git config --system --get-all safe.directory 2>/dev/null | grep -qxF "$APP_DIR"; then
        git config --system --add safe.directory "$APP_DIR"
    fi
fi
chmod -R u+rwX,g+rX,g-w,o-rwx "$APP_DIR"
chmod u+x "$APP_DIR"/scripts/*.sh
for bot in "${BOTS[@]}"; do
    env_file="$APP_DIR/bots/$bot/.env"
    if [[ -f "$env_file" ]]; then
        chown "$APP_USER:$APP_USER" "$env_file"
        chmod 600 "$env_file"
    fi
done

# 5. systemd units
for bot in "${BOTS[@]}"; do
    install -m 0644 -o root -g root \
        "$APP_DIR/deploy/systemd/metis-$bot-bot.service" "$UNIT_DIR/metis-$bot-bot.service"
done
systemctl daemon-reload
for bot in "${BOTS[@]}"; do
    systemctl enable "metis-$bot-bot.service" >/dev/null
    systemctl restart "metis-$bot-bot.service"
done

echo "installed. Status:"
for bot in "${BOTS[@]}"; do
    printf '  metis-%s-bot: %s / %s\n' "$bot" \
        "$(systemctl is-enabled "metis-$bot-bot.service" || true)" \
        "$(systemctl is-active "metis-$bot-bot.service" || true)"
done
