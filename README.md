# HomeDesk

A small, self-hosted alternative to TeamViewer for your own computers.

## Download

| | |
|---|---|
| **Windows 10/11** | **[HomeDesk-Setup.exe](https://github.com/EigenLayerovich/HomeDesk/releases/latest/download/HomeDesk-Setup.exe)** |
| **Mac** | Paste the line below into Terminal |
| **iPhone, Android** | Nothing to download: open your HomeDesk address in the browser and add it to the home screen |

```bash
/bin/bash -c "$(curl -fsSL https://github.com/EigenLayerovich/HomeDesk/releases/latest/download/install-macos.sh)"
```

Start with the computer that is always on, then follow [Setup](#setup-about-10-minutes). All versions are under [Releases](https://github.com/EigenLayerovich/HomeDesk/releases).

## What it does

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

* **Smooth video**: when something moves (a film, scrolling, dragging a window) HomeDesk switches to H.264 video: up to 30 pictures per second, 24 with *Data saver* and 60 with *Sharp*. The quality follows your connection, so it stays fluid on a weak signal. As soon as the picture stands still you get a sharp image again. It needs HTTPS (as with Tailscale) and an up-to-date browser; otherwise pictures are sent as before. You can switch it off in Settings.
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

## Setup (about 10 minutes)

### 1. The always-on computer (for example the Lenovo)

Download and run **[HomeDesk-Setup.exe](https://github.com/EigenLayerovich/HomeDesk/releases/latest/download/HomeDesk-Setup.exe)**.

* Windows may say *"Windows protected your PC"*, because the program isn't signed with a paid certificate. Choose **More info → Run anyway**.
* Choose **My always-on computer**, then a name and a password. You sign in with this password on your phone.
* It downloads its own copy of Python, so you need nothing else, and starts by itself whenever you sign in to Windows.

At the end, HomeDesk opens at <http://localhost:8765>. Keep this computer awake (**Settings → System → Power → Sleep: Never**) and signed in; see *Limitations* about the lock screen.

(An always-on Mac works too: use the line for the Mac above and answer *2*.)

### 2. Your phone

Your phone reaches the computer through [Tailscale](https://tailscale.com), a private encrypted network between your devices. It is free for personal use, and nothing is exposed to the public internet.

1. Install Tailscale on the always-on computer, on your phone and on your other computers. Sign in with the same account everywhere.
2. On the always-on computer, open PowerShell (on a Mac: Terminal) and run this. It shows your HomeDesk address, like `https://lenovo.tail1234.ts.net`:
   ```
   tailscale serve --bg 8765
   ```
3. Open that address on your phone and sign in.
   * **iPhone**: in Safari, Share → **Add to Home Screen**.
   * **Android**: in Chrome, ⋮ → **Install app** / *Add to Home screen*.

<details>
<summary>Alternatives to Tailscale: Cloudflare Tunnel or your own server</summary>

* **Cloudflare Tunnel** (needs a domain on Cloudflare): `cloudflared tunnel --url http://localhost:8765` or a named tunnel to `desk.yourdomain.com`. For extra protection put *Cloudflare Access* in front of it. If logins fail with "bad origin", start the hub with `--allow-origin https://desk.yourdomain.com`.
* **Your own server / port forwarding**: run the hub behind Caddy (`reverse_proxy localhost:8765` gives automatic Let's Encrypt HTTPS), or give the hub a certificate directly with `hub.py run --cert fullchain.pem --key privkey.pem`. Behind a reverse proxy add `--trust-proxy` so the login rate limit sees real client IPs.
</details>

### 3. The other computers (for example the MacBook)

1. Install Tailscale on it, if you haven't yet.
2. Open your HomeDesk address on it, or on your phone, and choose **Add or remove a computer**. Enter a name and create a **connection code**.
3. **Mac**: paste the line from *Download* into Terminal, answer *1* and paste the code. **Windows**: run HomeDesk-Setup.exe, choose **Another computer** and paste the code.

On a Mac, macOS then needs your permission for two things. Switch on **python3.12** in both places:

* **System Settings → Privacy & Security → Screen & System Audio Recording**
* **System Settings → Privacy & Security → Accessibility**

If it isn't listed, the installer shows the file to add with the **+** button. Then restart HomeDesk with the line it shows. Sound uses the same permission (macOS 13 or newer). On older macOS you can install the free [BlackHole](https://existential.audio/blackhole/) virtual audio device and send the Mac's output to it.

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

## Updating and removing

* **Update**: run the new HomeDesk-Setup.exe, or paste the line for the Mac again. Nothing is asked, and settings and files are kept. Update the always-on computer first.
* **Remove on Windows**: Settings → Apps → Installed apps → HomeDesk → Uninstall.
* **Remove on a Mac**:
  ```bash
  /bin/bash -c "$(curl -fsSL https://github.com/EigenLayerovich/HomeDesk/releases/latest/download/install-macos.sh)" -- --uninstall
  ```
* Your settings (`.homedesk` in your home folder) and the *HomeDesk Sync* folder are kept. Delete them yourself if you no longer need them.
* **Lost phone?** Change the password on the always-on computer; that also signs out every browser. On Windows:
  ```powershell
  & "$env:ProgramFiles\HomeDesk\venv\Scripts\python.exe" "$env:ProgramFiles\HomeDesk\app\hub\hub.py" set-password
  ```
  On a Mac:
  ```bash
  cd ~/Library/Application\ Support/HomeDesk && venv/bin/python app/hub/hub.py set-password
  ```

## For developers

Config and logs:
* Hub config: `~/.homedesk/hub.json`. Index of the synced folder: `~/.homedesk/hub-sync.db`. Agent config: `~/.homedesk/agent.json`.
* Windows logs: `%LOCALAPPDATA%\HomeDesk\logs`. macOS logs: `~/Library/Logs/HomeDesk`.

Run things by hand (useful for troubleshooting):

```bash
pip install -r hub/requirements.txt -r agent/requirements.txt -r agent/requirements-media.txt -c constraints.txt
python hub/hub.py init && python hub/hub.py run
python agent/agent.py --hub http://127.0.0.1:8765 --token TOKEN -v
```

Run the tests (they use temporary folders and don't touch your clipboard):

```bash
python -m unittest discover tests
```

**Releases**: raise `VERSION` in `hub/hub.py` and `agent/agent.py`, then open *Actions → Release → Run workflow* on GitHub (or push a tag such as `v1.1.0`). GitHub builds the installer, tries installing, using, updating and removing it on Windows and macOS, and publishes it.

**Linux hosts (X11)** work too (sound via PulseAudio/PipeWire): `pip install -r agent/requirements.txt -r agent/requirements-media.txt`, then `python agent/agent.py setup`, then run `python agent/agent.py` at login (for example from a systemd user unit). Wayland sessions aren't supported.

## Limitations (honest list)

* **Windows lock screen, UAC prompts and Ctrl+Alt+Del** run on Windows' "secure desktop", which a normal program can't see or control. While the Lenovo is locked you'll see a black screen. For a home machine, set *Settings → Accounts → Sign-in options → "If you've been away…" → Never* and don't press Win+L. Logging in after a reboot needs to happen at the machine, or you can enable Windows auto-login (`netplwiz`).
* **Sleeping computers can't be reached.** A MacBook with its lid closed (not on external power and display) is asleep.
* **Protected video** (Netflix and similar, in most browsers) shows as a black rectangle: Windows and macOS don't let any program capture it.
* **The microphone needs HTTPS.** Browsers only allow microphone access on secure pages, so open the hub through Tailscale serve, Cloudflare Tunnel or your own certificate. Plain `http://192.168.x.x` on your home Wi-Fi won't work for the mic (everything else does).
* Sound and microphone follow the computer you're looking at. In split view, the active pane gets both.
* The **⇪ share button** loads the file into the phone's memory first, so it's offered for files up to 200 MB. Larger files use a normal download.
* The hub relays all traffic, so it uses the Lenovo's upload bandwidth when you view the Mac. That's typically 50–500 KB/s while things change and close to zero when idle.
