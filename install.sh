#!/bin/zsh
# Install (or reinstall) the hourly launchd agent for this checkout.
#   ./install.sh            install + load
#   ./install.sh uninstall  unload + remove
set -euo pipefail

REPO="${0:A:h}"
LABEL="${GRANOLA_SYNC_LABEL:-local.granola-notations-sync}"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

launchctl unload "$PLIST" 2>/dev/null || true

if [ "${1:-}" = "uninstall" ]; then
  rm -f "$PLIST"; echo "uninstalled $LABEL"; exit 0
fi

[ -f "$REPO/config.json" ] || { echo "missing config.json — copy config.example.json first"; exit 1; }

mkdir -p "$REPO/logs" "$HOME/Library/LaunchAgents"
sed -e "s|__REPO__|$REPO|g" -e "s|__LABEL__|$LABEL|g" "$REPO/launchd.plist.template" > "$PLIST"
launchctl load "$PLIST"
echo "installed $LABEL → $PLIST (runs hourly)"
echo "trigger a run now:  launchctl kickstart -k gui/\$(id -u)/$LABEL"
