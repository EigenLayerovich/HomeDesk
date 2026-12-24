# HomeDesk

A small, self-hosted alternative to TeamViewer for your own computers.

* Control your **Windows laptop** and your **MacBook** from an **iPhone**, an **Android** phone or any browser.
* Use **several computers at once**: switch between them with tabs, or use **split view** to see them side by side (portrait: stacked, landscape: next to each other).
* Works from anywhere: computers connect *out* to your hub, so a MacBook on hotel Wi-Fi or a phone hotspot needs no port forwarding.
* No accounts, no cloud service, no subscription. Everything runs on your machines.

```
   iPhone / Android / browser                      MacBook (on the go)
            │  HTTPS + WebSocket                          │ agent dials out
            ▼                                             ▼
   ┌──────────────────────────── Hub ─────────────────────────────┐
   │  web app · login · device list · relays screen and input      │
   └──────────────────── runs on the home Lenovo ─────────────────┘
                                   ▲
                                   │ agent (same machine)
                          Lenovo (Windows, always on)
```

| Part | What it does | Where it runs |
|------|--------------|---------------|
| `hub/` | Login, device list, relays screen and input, serves the web app | The always-on Lenovo (or a cheap VPS) |
| `agent/` | Captures the screen, sends only the parts that changed, injects mouse and keyboard input | Each computer you want to control |
| `web/` | The remote-control app (installable to your home screen) | Opened from the hub in Safari/Chrome |

## Features

* **Touch controls made for phones**
  * *Trackpad mode* (default): drag to move the pointer, tap = click, double-tap and hold = drag, two-finger tap or long press = right-click, two-finger drag = scroll, pinch = zoom (the view follows the pointer), three-finger tap = keyboard.
  * *Direct touch*: tap exactly where you want to click.
* **Keyboard**: the phone keyboard works with autocorrect and predictive text. A special-keys bar has Esc, Tab, arrows, F1–F12, sticky Ctrl/Alt/Shift/⌘-or-Win (tap = once, double-tap = locked) and shortcuts (Copy, Paste, Alt+Tab or ⌘Tab, Spotlight, Task Manager, Lock…). The bar matches the remote system (Mac or Windows).
* **Desktop browsers**: real mouse, wheel and keyboard pass-through. An option swaps ⌘ and Ctrl when you drive Windows from a Mac keyboard.
* **Multiple devices**: a dashboard with live thumbnails, *Control all*, tabs, and a 2–4 pane split view. Devices you aren't looking at are paused, so they use no data.
* **Sound from the computer**: tap the speaker button to hear the computer you're controlling on your phone (Opus, 32–128 kbit/s depending on the quality preset, so about 15–60 MB per hour). With several computers open, only the one you're looking at plays, and switching tabs or panes switches the sound with it. Playback starts after about 80 ms of buffered audio and drops old audio if the delay grows past about 350 ms, so it stays close to real time. On iPhone it plays even when the silent switch is on (recent iOS versions).
* **Microphone from the phone**: tap the 🎙 button to send your phone's microphone to the computer (Opus at 32 kbit/s, with the phone's echo cancellation and noise suppression). In Settings, choose where it goes:
  * **A virtual audio cable** (recommended, chosen automatically when installed). Your phone becomes a microphone that Zoom, Teams, Discord and other apps can select. On Windows install the free [VB-CABLE](https://vb-audio.com/Cable/) and pick *CABLE Output* as the microphone in your app. On Mac install [BlackHole](https://existential.audio/blackhole/) and pick *BlackHole 2ch*.
  * **The speakers**, to talk to someone sitting at the computer. If sound streaming is also on, the computer's sound is muted for you while you speak, so you don't hear your own voice coming back.
* **Synced folder**: everything in **HomeDesk Sync** (in your home folder) is kept the same on all your computers, usually within a few seconds plus transfer time. Changes made offline are exchanged when the computer is back. The **Synced folder** card on the device list shows what each computer is doing, and can pause one computer (for example the MacBook on a phone hotspot) or switch sync off; files then stay where they are.
  * **Changed on two computers?** Both versions are kept: one becomes `name (conflict, computer, date).ext`. If a file was edited on one computer and deleted on another, the edit wins.
  * **Changed or deleted by mistake?** When another computer's change replaces or deletes a file, the previous version is moved to the hidden `.homedesk/trash` folder inside the synced folder, for 30 days (up to 5 GB). The computer where *you* deleted the file doesn't keep a copy, so look on one of the others.
  * Deleting the whole *HomeDesk Sync* folder doesn't delete your files elsewhere; it is filled again. To stop syncing, use the switch.
  * Interrupted transfers resume, and renamed or moved files aren't sent again.
  * Files go from one computer to another through the hub, which stores only their names, sizes and checksums. At least one computer that has the newest version must be online.
  * Not synced: empty folders, links (so Mac `.app` bundles won't work), temporary files (`.tmp`, `.part`, `~$…`, `.DS_Store`…), and on Windows, names Windows doesn't allow. The card lists files that couldn't be synced.
  * To use a different folder, add `"sync_dir": "D:\\Shared"` to `agent.json` and restart the agent. Don't put it inside OneDrive, iCloud or Dropbox.
  * It keeps computers in step; it isn't a backup.
* **Automatic clipboard sync between computers**: copy text or an image on the MacBook and paste it on the Lenovo, or the other way round, with nothing to tap. Changes are shared within about a second (large screenshots take a little longer on slow connections). A **Shared clipboard** card on the device list previews the latest copy, lets you copy it to your phone, send your phone's clipboard or a photo to all computers, or switch sync off.
  * **Text** up to 1 MB and **images** up to 25 MB: screenshots (⌘⇧⌃4, Win+Shift+S), "Copy image" in browsers, Preview, Photos, Paint, Office… Images travel as PNG, so transparency is kept. On Windows they're offered as both PNG and bitmap so every app can paste them.
  * If the clipboard holds both text and a picture (for example cells copied from Excel), the text is synced.
  * **Files and folders**: copy them in Finder or Explorer (⌘C / Ctrl+C) and paste them on the other computer.
    * They are sent as soon as you copy, so give bigger files a moment. The Shared clipboard card shows when each computer is *ready to paste*. Until then, pasting there gives the previous contents.
    * Copies over 200 MB aren't sent by themselves, because most are only meant for the same computer. Tap **Send anyway** on the card if you do want them. For large or frequent transfers the synced folder is better, since it resumes in the middle of a file.
    * If you copy something else on the receiving computer in the meantime, that is kept.
    * Tap a file on the card to save it on your phone.
    * It's always a copy: cutting (Ctrl+X) doesn't remove the original from the other computer. Links aren't copied, and characters Windows doesn't allow in names become `_`.
    * Received files wait in `~/.homedesk/clipboard` and are removed after a day.
    * Pausing a computer on the *Synced folder* card also stops it from sending and receiving copied files.
    * On the Mac, macOS may ask once whether *python* may access Desktop, Documents or Downloads. Without it, files copied there can't be sent.
  * Passwords copied from password managers (1Password, Bitwarden, KeePass…) are never synced: items they mark as concealed are skipped on Windows and macOS.
  * The hub keeps only the most recent text, in memory, and forgets it when you switch sync off. Nothing is written to disk.
  * Linux computers need `xclip` installed.
* **Clipboard**: send text and paste it on the remote, type it out, or fetch the remote clipboard. This also lets you copy from the Mac and paste on the Lenovo.
* **Files in both directions**
  * *Get from computer*: browse folders (shortcuts for Home, Desktop, Documents, Downloads and drives) and tap a file to download it to your phone. A whole folder can be downloaded as a `.zip` that is built on the fly. On iPhone, the **⇪** button opens the share sheet, so you can *Save to Files*, AirDrop it or open it in an app. Large files stream with flow control, so even multi-GB downloads don't fill up memory on the hub.
  * *Send to computer*: pick files on your phone; they land in the computer's `Downloads/HomeDesk` folder.
* **Multiple monitors**: choose which display to view.
* **Efficient streaming**: only changed screen areas are sent (often a few KB per update instead of about 100 KB), with flow control so the picture never lags behind on slow mobile networks, and a sharp repaint once the screen goes still. Three quality presets: Data saver, Balanced and Sharp.
* **Automatic reconnect** on both sides. If a laptop sleeps or changes networks, it reappears on its own.

## Security model

* One web login password (scrypt-hashed). Sessions are signed HttpOnly, SameSite=Strict cookies valid for 30 days. Repeated wrong passwords trigger a growing lockout.
* Each computer has its **own revocable token**: `hub.py remove-device ID` disconnects it within seconds.
* Cross-site requests and WebSockets are rejected (Origin checks). Strict CSP, no third-party scripts.
* **Always put HTTPS (or Tailscale) in front of the hub** when using it outside your home network. The options below all do this.
* `hub.py logout-all` signs out every browser.

---

## Setup (about 15 minutes)

You need **Python 3.10+** on each computer: [python.org](https://www.python.org/downloads/). On Windows, tick *"Add python.exe to PATH"*.

### 1. On the Lenovo (hub + agent)

Copy this folder to the Lenovo, open PowerShell in it and run:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install-windows.ps1 -Role both
```

The script (it needs administrator rights and asks for them):
* asks for the **login password** you'll use on your phone,
* registers the Lenovo itself as a device,
* sets up the hub and agent to start automatically when you log in (Task Scheduler, restart on failure).

Test it: open <http://localhost:8765> on the Lenovo.

Recommended Windows settings for an always-on host:
* **Settings → System → Power → Sleep: Never** (when plugged in).
* Keep Windows logged in. See *Limitations* about the lock screen.

### 2. Make the hub reachable from anywhere: Tailscale (recommended)

[Tailscale](https://tailscale.com) is free for personal use and creates a private encrypted network between your devices. Nothing is exposed to the public internet.

1. Install Tailscale on the **Lenovo, the MacBook, your iPhone and/or Android phone**, and sign in to the same account on all of them.
2. On the Lenovo (PowerShell or cmd):
   ```
   tailscale serve --bg 8765
   ```
   This gives you an HTTPS address like `https://lenovo.tail1234.ts.net`. `tailscale serve status` shows it.
3. That address is your **hub URL** from now on.

<details>
<summary>Alternatives: Cloudflare Tunnel or a VPS</summary>

* **Cloudflare Tunnel** (needs a domain on Cloudflare): `cloudflared tunnel --url http://localhost:8765` or a named tunnel to `desk.yourdomain.com`. For extra protection put *Cloudflare Access* in front of it. If logins fail with "bad origin", start the hub with `--allow-origin https://desk.yourdomain.com`.
* **Your own server / port forwarding**: run the hub behind Caddy (`reverse_proxy localhost:8765` gives automatic Let's Encrypt HTTPS), or give the hub a certificate directly with `hub.py run --cert fullchain.pem --key privkey.pem`. Behind a reverse proxy add `--trust-proxy` so the login rate limit sees real client IPs.
</details>

### 3. On the MacBook (agent)

First, on the **Lenovo**, register the Mac and copy the token it prints:

```powershell
& "$env:LOCALAPPDATA\HomeDesk\venv\Scripts\python.exe" "$env:LOCALAPPDATA\HomeDesk\app\hub\hub.py" add-device "MacBook"
```

Then on the **Mac**, in Terminal, from this folder:

```bash
bash scripts/install-macos.sh
```

Enter the hub URL (for example `https://lenovo.tail1234.ts.net`) and the token. Then grant the two permissions macOS asks for:

* **System Settings → Privacy & Security → Screen & System Audio Recording** → enable *python*.
* **System Settings → Privacy & Security → Accessibility** → enable *python*.

If *python* isn't listed, the installer prints the exact file to add with the **+** button. Sound streaming uses the same Screen Recording permission (macOS 13 or newer). On older macOS you can install the free [BlackHole](https://existential.audio/blackhole/) virtual audio device and send the Mac's output to it; the agent picks it up automatically. Afterwards, restart the agent:

```bash
launchctl kickstart -k gui/$(id -u)/com.homedesk.agent
```

### 4. On your phone

* **iPhone**: open the hub URL in **Safari** → Share → **Add to Home Screen**. HomeDesk then opens full-screen like a normal app.
* **Android**: open the hub URL in **Chrome** → ⋮ → **Install app** / *Add to Home screen*.
* Sign in with the password from step 1. Your computers appear with live previews. Tap one to control it, or tap **Control all** for split view.

---

## Everyday use

| I want to… | Do this |
|---|---|
| Click / right-click | Tap / two-finger tap (or long press) |
| Drag a window | Double-tap and hold, then move (trackpad mode), or switch to direct touch |
| Scroll | Two-finger drag |
| Zoom in on small text | Pinch. The **⛶** button resets to fit |
| Type | ⌨ button (or three-finger tap). Use the ⌘ button for the special-keys bar |
| Ctrl+C, ⌘+click, … | Tap **Ctrl** / **⌘** in the keys bar, then the key or click |
| Work on both computers | Open both (or **Control all**). Tap a tab to switch, or ◫ for split view. In split view, tap a pane to make it active |
| Get a file from a computer | Files button → *Get from computer* → open the folder → tap the file. On iPhone, ⇪ → *Save to Files* |
| Grab a whole folder | Open it in *Get from computer* → **⬇ Folder .zip** |
| Copy from Mac to Windows | Just copy on the Mac and paste on the Lenovo: clipboard sync does it automatically |
| Get a computer's copied text or screenshot onto my phone | Device list → Shared clipboard → *Copy to this phone* |
| Copy a file from one computer to the other | Copy it in Finder/Explorer, paste it on the other computer |
| Have the same files on both computers | Put them in *HomeDesk Sync* in your home folder |
| Paste a photo from my phone on a computer | Device list → Shared clipboard → *Send a photo…*, then paste on the computer |
| Hear the computer | Tap the 🔈 speaker button in the toolbar (tap again to mute) |
| Talk into Zoom/Teams on the computer from my phone | Install VB-CABLE (Windows) or BlackHole (Mac), tap 🎙, and select it as the microphone in the app |
| Save mobile data | Settings → *Data saver* |
| Control the Lenovo from the MacBook | Open the hub URL in a browser on the Mac. Mouse and keyboard pass straight through |

## Managing devices

Run on the hub computer (on Windows use the venv python shown above):

```bash
python hub.py add-device "Name"     # register a computer, prints its token
python hub.py list-devices
python hub.py remove-device ID      # revoke (it disconnects within seconds)
python hub.py set-password
python hub.py logout-all
```

**Updating:** get the new code and run the same installer again on each computer. Settings, devices and files are kept. Update the hub computer first.

Config and logs:
* Hub config: `~/.homedesk/hub.json`. Index of the synced folder: `~/.homedesk/hub-sync.db`. Agent config: `~/.homedesk/agent.json`.
* Windows logs: `%LOCALAPPDATA%\HomeDesk\logs`. macOS logs: `~/Library/Logs/HomeDesk`.

Run things by hand (useful for troubleshooting):

```bash
pip install -r hub/requirements.txt -r agent/requirements.txt
python hub/hub.py init && python hub/hub.py run
python agent/agent.py --hub http://127.0.0.1:8765 --token TOKEN -v
```

Run the tests for the synced folder and for copying files (they use temporary folders and don't touch your clipboard):

```bash
python -m unittest discover tests
```

**Linux hosts (X11)** work too (sound via PulseAudio/PipeWire): `pip install -r agent/requirements.txt`, then `python agent/agent.py setup`, then run `python agent/agent.py` at login (for example from a systemd user unit). Wayland sessions aren't supported.

## Uninstall

* **Windows**: delete the *HomeDesk Hub* and *HomeDesk Agent* tasks in Task Scheduler, then delete `%LOCALAPPDATA%\HomeDesk` and `%USERPROFILE%\.homedesk`.
* **macOS**:
  ```bash
  launchctl bootout gui/$(id -u)/com.homedesk.agent
  ```
  ```bash
  rm -rf ~/Library/LaunchAgents/com.homedesk.* ~/Library/Application\ Support/HomeDesk ~/.homedesk
  ```

## Limitations (honest list)

* **Windows lock screen, UAC prompts and Ctrl+Alt+Del** run on Windows' "secure desktop", which a normal program can't see or control. While the Lenovo is locked you'll see a black screen. For a home machine, set *Settings → Accounts → Sign-in options → "If you've been away…" → Never* and don't press Win+L. Logging in after a reboot needs to happen at the machine, or you can enable Windows auto-login (`netplwiz`).
* **Sleeping computers can't be reached.** A MacBook with its lid closed (not on external power and display) is asleep.
* **Screen streaming uses JPEG patches, not a video codec.** It's excellent for normal desktop work, but full-screen video plays back choppily. Sound is streamed separately and stays smooth.
* **The microphone needs HTTPS.** Browsers only allow microphone access on secure pages, so open the hub through Tailscale serve, Cloudflare Tunnel or your own certificate. Plain `http://192.168.x.x` on your home Wi-Fi won't work for the mic (everything else does).
* Sound and microphone follow the computer you're looking at. In split view, the active pane gets both.
* The **⇪ share button** loads the file into the phone's memory first, so it's offered for files up to 200 MB. Larger files use a normal download.
* The hub relays all traffic, so it uses the Lenovo's upload bandwidth when you view the Mac. That's typically 50–500 KB/s while things change and close to zero when idle.
