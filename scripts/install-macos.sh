#!/bin/bash
# HomeDesk for macOS: installs, updates or removes it. Paste this in Terminal:
#
#   /bin/bash -c "$(curl -fsSL https://github.com/EigenLayerovich/HomeDesk/releases/latest/download/install-macos.sh)"
#
# Or from a copy of the source code:  bash scripts/install-macos.sh [--uninstall]
#
# Program:  ~/Library/Application Support/HomeDesk (with its own Python; nothing else is touched)
# Settings: ~/.homedesk        Logs: ~/Library/Logs/HomeDesk
# It starts when you sign in (LaunchAgent) and restarts if it stops.
set -euo pipefail

REPO="https://github.com/EigenLayerovich/HomeDesk"
APP="$HOME/Library/Application Support/HomeDesk"
CODE="$APP/app"
VENV="$APP/venv"
LOGS="$HOME/Library/Logs/HomeDesk"
LA="$HOME/Library/LaunchAgents"
PORT=8765
UV_VERSION="0.14.0"
case "$(uname -m)" in
  arm64) UV_ARCH=aarch64; UV_SHA=9f29a3f22aff771cb5695eb5e3f77e359177e6d09ea0278b0aa3928ec6b63fb1 ;;
  *)     UV_ARCH=x86_64;  UV_SHA=07fdb9ee2c47f75a690aa112499a47795d16f4d4c6003e1fb039d129a7f75f45 ;;
esac

stop() { launchctl bootout "gui/$(id -u)/$1" 2>/dev/null || true; }

if [[ "${1:-}" == "--uninstall" ]]; then
  stop com.homedesk.agent; stop com.homedesk.hub
  rm -rf "$LA/com.homedesk.agent.plist" "$LA/com.homedesk.hub.plist" "$APP"
  echo "HomeDesk was removed. Your settings (~/.homedesk) and synced files were kept."
  exit 0
fi

# -- What to install (HOMEDESK_ROLE, _NAME, _PASSWORD and _CODE answer the questions in advance) ----
IS_HUB=0; IS_AGENT=0
grep -q password_hash "$HOME/.homedesk/hub.json" 2>/dev/null && IS_HUB=1
[[ -f "$HOME/.homedesk/agent.json" ]] && IS_AGENT=1
ROLE="${HOMEDESK_ROLE:-}"
[[ "${1:-}" == "--hub" ]] && ROLE=both
if [[ -z "$ROLE" ]]; then
  if [[ $IS_HUB == 1 ]]; then ROLE=both            # an update: keep what is there
  elif [[ $IS_AGENT == 1 ]]; then ROLE=agent
  else
    echo "What is this Mac?"
    echo "  1  Another computer (I have a connection code from HomeDesk on my phone)"
    echo "  2  My always-on computer (the others and your phone connect to it)"
    read -r -p "1 or 2: " answer
    if [[ "$answer" == 2 ]]; then ROLE=both; else ROLE=agent; fi
  fi
fi

echo "== HomeDesk setup =="
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

# -- The program: from this folder, or the latest release ----------------------------------------------
SRC=""
if [[ -n "${BASH_SOURCE[0]:-}" && -f "$(dirname "${BASH_SOURCE[0]}")/../agent/agent.py" ]]; then
  SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
else
  echo "Downloading HomeDesk"
  curl -fsSL "$REPO/releases/latest/download/HomeDesk.tar.gz" | tar xz -C "$WORK"
  SRC="$WORK/HomeDesk"
fi
mkdir -p "$APP" "$LOGS" "$LA" "$HOME/.homedesk"
stop com.homedesk.agent; stop com.homedesk.hub
rm -rf "$CODE"; mkdir -p "$CODE"
cp -R "$SRC/agent" "$SRC/hub" "$SRC/web" "$SRC/constraints.txt" "$CODE/"

# -- Python, just for HomeDesk -------------------------------------------------------------------------------
echo "Downloading Python and components (a few minutes the first time)"
curl -fsSL -o "$WORK/uv.tgz" "https://github.com/astral-sh/uv/releases/download/$UV_VERSION/uv-$UV_ARCH-apple-darwin.tar.gz"
echo "$UV_SHA  $WORK/uv.tgz" | shasum -a 256 -c - >/dev/null || { echo "The download was damaged. Please try again."; exit 1; }
tar xzf "$WORK/uv.tgz" -C "$WORK"
UV="$WORK/uv-$UV_ARCH-apple-darwin/uv"
export UV_PYTHON_INSTALL_DIR="$APP/python" UV_CACHE_DIR="$WORK/cache" UV_NO_CONFIG=1 UV_NO_PROGRESS=1 UV_LINK_MODE=copy
[[ -d "$APP/python" ]] || rm -rf "$VENV"             # from a version that used another Python
PY="$VENV/bin/python"
[[ -x "$PY" ]] || "$UV" venv --quiet --managed-python --python 3.12 "$VENV"
"$UV" pip install --quiet --python "$PY" -c "$CODE/constraints.txt" -r "$CODE/hub/requirements.txt" -r "$CODE/agent/requirements.txt"
MEDIA=(pip install --quiet --python "$PY" --only-binary av -r "$CODE/agent/requirements-media.txt")
"$UV" "${MEDIA[@]}" -c "$CODE/constraints.txt" 2>/dev/null || "$UV" "${MEDIA[@]}" ||     # older macOS: older versions
  echo "Sound and smooth video could not be installed on this macOS version. Everything else works."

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
  # When updating, the old process needs a moment to stop before it can be started again.
  local try
  for try in 1 2 3 4 5 6 7 8 9 10; do
    launchctl bootstrap "gui/$(id -u)" "$plist" 2>/dev/null && break
    [[ $try == 10 ]] && { echo "Could not start $label"; exit 1; }
    sleep 1
  done
}

# -- Settings, then start ------------------------------------------------------------------------------------------
if [[ $ROLE == both || $ROLE == hub ]]; then
  if [[ $IS_HUB == 0 ]]; then
    [[ -n "${HOMEDESK_PASSWORD:-}" ]] || { echo; echo "Choose the password you'll use to sign in from your phone and browser:"; }
    "$PY" "$CODE/hub/hub.py" init
  fi
  write_plist com.homedesk.hub "$PY" "$CODE/hub/hub.py" run --port "$PORT" --log "$LOGS/hub.log"
fi
if [[ $ROLE != hub ]]; then
  if [[ $IS_AGENT == 0 ]]; then
    if [[ $ROLE == both ]]; then
      NAME="${HOMEDESK_NAME:-$(scutil --get ComputerName)}"
      TOKEN="$("$PY" "$CODE/hub/hub.py" add-device "$NAME" | grep -E '^ +[^ ]+\.[^ ]+$' | tr -d ' ')"
      "$PY" "$CODE/agent/agent.py" setup --hub "http://127.0.0.1:$PORT" --token "$TOKEN"
    else
      [[ -n "${HOMEDESK_CODE:-}" ]] || { echo; echo "On your phone: open HomeDesk, tap \"Add or remove a computer\", create a code, and paste it here."; }
      "$PY" "$CODE/agent/agent.py" setup
    fi
  fi
  write_plist com.homedesk.agent "$PY" "$CODE/agent/agent.py" --log "$LOGS/agent.log"
fi

if [[ $ROLE != hub ]]; then
  cat <<TEXT

Almost done. macOS needs your permission for two things:

  System Settings > Privacy & Security > Screen & System Audio Recording
  System Settings > Privacy & Security > Accessibility

Switch on "python3.12" in both. If it isn't listed, click "+", press Cmd+Shift+G and paste:
  $("$PY" -c 'import os,sys; print(os.path.realpath(sys.executable))')

Then restart HomeDesk with this line:
  launchctl kickstart -k gui/$(id -u)/com.homedesk.agent

TEXT
fi
if [[ $ROLE != agent ]]; then echo "Open http://localhost:$PORT on this Mac. It explains how to connect your phone."; fi
