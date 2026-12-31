#!/bin/bash
# Installs or updates the bot on a Debian or Ubuntu server:  sudo bash install.sh
# Running it again updates the program and keeps the settings, the people and what was already sent.
# To type the token and chat ID again, delete /etc/jobnik.env first.
set -euo pipefail

REPO=https://github.com/roeileitner/jobnik-bot
CODE=/opt/jobnik DATA=/var/lib/jobnik SETTINGS=/etc/jobnik.env
[ "$(id -u)" = 0 ] || { echo "Please run: sudo bash install.sh"; exit 1; }

get() {  # get <branch> <folder>
    mkdir -p "$2"
    curl -fsSL --retry 3 "$REPO/archive/refs/heads/$1.tar.gz" | tar xz --strip-components=1 --no-same-owner -C "$2"
}
work=$(mktemp -d); trap 'rm -rf "$work"' EXIT; chmod 755 "$work"

echo "1/4 Downloading the program"
get main "$work/code"
[ -f "$work/code/server.py" ] || { echo "The download has no server.py. Nothing was changed."; exit 1; }
id jobnik >/dev/null 2>&1 || useradd --system --home-dir "$DATA" --shell /usr/sbin/nologin jobnik
install -d -o jobnik -g jobnik -m 700 "$DATA"

if [ ! -f "$SETTINGS" ]; then
    echo "2/4 Your Telegram details. They stay on this server. The token stays invisible while you paste it."
    while read -rsp "Token from BotFather: " token </dev/tty; echo; ! [[ $token =~ ^[0-9]+:[A-Za-z0-9_-]{30,}$ ]]; do echo "That does not look like a token. Try again."; done
    while read -rp "Your chat ID: " chat </dev/tty; ! [[ $chat =~ ^[0-9]+$ ]]; do echo "The chat ID is a number. Try again."; done
    (umask 077; printf 'TELEGRAM_BOT_TOKEN=%s\nTELEGRAM_CHAT_ID=%s\n' "$token" "$chat" > "$work/settings")
    set -a; . "$work/settings"; set +a
    if ! (cd / && env PYTHONDONTWRITEBYTECODE=1 python3 "$work/code/bot.py" test) 2>"$work/error"; then
        tail -n 1 "$work/error"; echo "Telegram did not accept these details. Run this again."; exit 1
    fi
    echo "A test message is on its way to your phone."
    install -m 600 "$work/settings" "$SETTINGS"
else
    echo "2/4 Keeping the settings in $SETTINGS"
fi

echo "3/4 Installing"
systemctl stop jobnik 2>/dev/null || true
rm -rf "$CODE"; cp -r "$work/code" "$CODE"; chmod -R u=rwX,go=rX "$CODE"
if [ ! -f "$DATA/jobnik.db" ]; then  # the first time: take over what the GitHub version already sent
    get state "$work/state"
    chmod -R go+rX "$work/state"
    (cd / && set -a && . "$SETTINGS" && set +a && DATA_DIR="$DATA" PYTHONDONTWRITEBYTECODE=1 setpriv --reuid=jobnik --regid=jobnik --clear-groups python3 "$CODE/server.py" import "$work/state/state.json") \
        || { rm -f "$DATA"/jobnik.db*; echo "The list of sent jobs could not be taken over. The bot was not started."; exit 1; }
fi
cat > /etc/systemd/system/jobnik.service <<UNIT
[Unit]
Description=Student job alerts
After=network-online.target
Wants=network-online.target
StartLimitIntervalSec=0

[Service]
User=jobnik
EnvironmentFile=$SETTINGS
Environment=DATA_DIR=$DATA PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 MALLOC_ARENA_MAX=2
ExecStart=/usr/bin/python3 $CODE/server.py
Restart=always
RestartSec=15
MemoryMax=80%
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
ReadWritePaths=$DATA

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable --quiet jobnik
systemctl restart jobnik

echo "4/4 Checking"
sleep 8
if systemctl is-active --quiet jobnik; then
    echo "The bot is running, and starts by itself after a restart. Its log: sudo journalctl -u jobnik -f"
else
    journalctl -u jobnik -n 15 --no-pager; echo "The bot did not start. The lines above say why."; exit 1
fi
