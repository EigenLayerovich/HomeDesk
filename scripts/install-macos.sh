#!/bin/bash
# HomeDesk installer for macOS (agent, optionally the hub too).
#
#   bash scripts/install-macos.sh            # agent only (typical for a MacBook)
#   bash scripts/install-macos.sh --hub      # agent + hub on this Mac
#
# Installs into ~/Library/Application Support/HomeDesk, starts at login via a
# LaunchAgent and restarts automatically. Logs: ~/Library/Logs/HomeDesk/
set -euo pipefail

SRC="$(cd "$(dirname "$0")/.." && pwd)"
APP="$HOME/Library/Application Support/HomeDesk"
CODE="$APP/app"
VENV="$APP/venv"
LOGS="$HOME/Library/Logs/HomeDesk"
LA="$HOME/Library/LaunchAgents"
WITH_HUB=0
[[ "${1:-}" == "--hub" ]] && WITH_HUB=1

PY=""
for c in python3.13 python3.12 python3.11 python3.10 python3; do
  if command -v "$c" >/dev/null && "$c" -c 'import sys; sys.exit(sys.version_info < (3,10))' 2>/dev/null; then PY="$c"; break; fi
done
if [[ -z "$PY" ]]; then
  echo "Python 3.10+ is required. Install it from https://www.python.org/downloads/macos/ or 'brew install python', then re-run."
  exit 1
fi

echo "== HomeDesk setup =="
mkdir -p "$APP" "$LOGS" "$LA"
rm -rf "$CODE"; mkdir -p "$CODE"
cp -R "$SRC/agent" "$SRC/hub" "$SRC/web" "$CODE/"

[[ -x "$VENV/bin/python" ]] || "$PY" -m venv "$VENV"
"$VENV/bin/python" -m pip install --upgrade pip --quiet
"$VENV/bin/python" -m pip install --quiet -r "$CODE/agent/requirements.txt"

write_plist() { # label, args...
  local label="$1"; shift
  local plist="$LA/$label.plist"
  {
    echo '<?xml version="1.0" encoding="UTF-8"?>'
    echo '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">'
    echo '<plist version="1.0"><dict>'
    echo "  <key>Label</key><string>$label</string>"
    echo '  <key>ProgramArguments</key><array>'
    for a in "$@"; do echo "    <string>$a</string>"; done
    echo '  </array>'
    echo '  <key>RunAtLoad</key><true/>'
    echo '  <key>KeepAlive</key><true/>'
    echo '  <key>ThrottleInterval</key><integer>10</integer>'
    echo '  <key>ProcessType</key><string>Interactive</string>'
    echo '  <key>LimitLoadToSessionType</key><string>Aqua</string>'
    echo "  <key>StandardErrorPath</key><string>$LOGS/$label.stderr.log</string>"
    echo '</dict></plist>'
  } > "$plist"
  launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
  # When updating, the old process needs a moment to stop before it can be started again.
  local try
  for try in 1 2 3 4 5 6 7 8 9 10; do
    launchctl bootstrap "gui/$(id -u)" "$plist" 2>/dev/null && break
    [[ $try == 10 ]] && { echo "Could not start $label"; exit 1; }
    sleep 1
  done
  echo "Started $label"
}

if [[ $WITH_HUB == 1 ]]; then
  "$VENV/bin/python" -m pip install --quiet -r "$CODE/hub/requirements.txt"
  if ! grep -q password_hash "$HOME/.homedesk/hub.json" 2>/dev/null; then
    echo; echo "Choose the password you'll use to sign in from your phone/browser:"
    "$VENV/bin/python" "$CODE/hub/hub.py" init
  fi
  write_plist com.homedesk.hub "$VENV/bin/python" "$CODE/hub/hub.py" run --log "$LOGS/hub.log"
fi

if [[ ! -f "$HOME/.homedesk/agent.json" ]]; then
  if [[ $WITH_HUB == 1 ]]; then
    TOKEN=$("$VENV/bin/python" "$CODE/hub/hub.py" add-device "$(scutil --get ComputerName)" | grep -E '^\s+\S+\.\S+$' | tr -d ' ')
    "$VENV/bin/python" "$CODE/agent/agent.py" setup --hub http://127.0.0.1:8765 --token "$TOKEN"
  else
    echo; echo "On your hub computer run:   python hub.py add-device \"$(scutil --get ComputerName)\""
    echo "then enter the hub URL (e.g. https://lenovo.your-tailnet.ts.net) and the token it printed:"
    "$VENV/bin/python" "$CODE/agent/agent.py" setup
  fi
fi

write_plist com.homedesk.agent "$VENV/bin/python" "$CODE/agent/agent.py" --log "$LOGS/agent.log"

REAL_PY="$("$VENV/bin/python" -c 'import os,sys; print(os.path.realpath(sys.executable))')"
cat <<EOF

Done. Two permissions are needed (macOS asks once):

  System Settings > Privacy & Security > Screen & System Audio Recording
  System Settings > Privacy & Security > Accessibility

Enable "python" in both. If it isn't listed, click "+", press Cmd+Shift+G and paste:
  $REAL_PY

Then restart the agent:
  launchctl kickstart -k gui/$(id -u)/com.homedesk.agent

Logs: $LOGS   (open "$LOGS/agent.log" if something doesn't work)
EOF
