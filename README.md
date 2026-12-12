# Clipz

Ultra-lightweight, 100% local game clipping software for **Windows and Linux** (built on and for CachyOS/Arch).  
All the core clipping, auto-clipping, auto-naming, and editing tools you want from Medal — **with zero social feed, zero accounts, zero Electron bloat, and zero telemetry.**

## Why It's So Lightweight
- **GPU capture**: on Linux, [`gpu-screen-recorder`](https://git.dec05eba.com/gpu-screen-recorder/about/) gives zero-copy NVENC/VAAPI/AMF replay buffering directly in RAM. On Windows (and Linux without it) Clipz uses a rolling ffmpeg buffer with NVENC/AMF/QuickSync when available.
- **Native Qt6 desktop app**: a fast dark-mode library, built-in video player and editor, and settings UI (`clipz-app`) with a system-tray mode, written against PyQt6 and nothing else.
- **No other Python packages**: the daemon, CLI and auto-clip engine are 100% standard library (`tomllib`, `sqlite3`, `http.server`).
- **Optional local web UI (`127.0.0.1:7420`)** with zero external JS/CSS.

## Features
- **Auto game detection** (new in 2.0): Clipz finds supported games on any Steam library or drive (Windows and Linux) and creates their auto-clip config files for you. Today that is Counter-Strike 2 and Dota 2; it keeps the files repaired when you change a port and sets up a game as soon as you install it. See Settings → Auto-clip → Supported games, or `clipz games`.
- **Instant Replay Buffer**: Save the last 10s, 30s, 60s, 5m, or 10m with a single hotkey, plus continuous recording toggle and instant GPU screenshots.
- **Starts itself**: opening the desktop app starts the replay buffer and auto-clipper (configurable), and it can launch at login straight into the tray.
- **Auto-Clipping Engine** (needs a supported event source; Clipz never guesses highlights from arbitrary gameplay):
  - **Counter-Strike 2 Game State Integration (GSI)** on `127.0.0.1:7421`: triple kills, quad kills and aces, as **one clip per round** that starts 5 seconds before your first kill and ends 5 seconds after your last one. Your own bomb defuses count only when CS2 confirms you made them. Only *your* play counts; spectated players are ignored. One-click config install in Settings.
  - **Dota 2 GSI** kill streaks through the same listener (Dota needs its own `gamestate_integration_*.cfg`, not installed automatically).
  - **Game Log Regex Watcher** (Minecraft advancements/challenges, or any game that writes a log).
  - **Optional PipeWire Audio Spike Trigger** (clips hype reactions above a configurable dB threshold; works in any game).
  - Configurable post-event delay (captures the reaction/aftermath) and cooldown protection.
  - The **Library** page shows which sources are live and what they are waiting for; **Diagnostics** shows the detail.
- **Auto-Naming & Per-Game Folders**:
  - Detects active games via Steam/Proton `/proc` (`SteamAppId` + local `appmanifest_*.acf`), Hyprland, Sway, KDE Plasma, and X11.
  - Renames and organizes clips automatically, e.g. `~/Videos/Clipz/Counter-Strike_2/Counter-Strike_2_TripleKill_2026-12-02_21-14-08.mp4`.
- **Built-in Player & Editor** (its own tab): click any clip to watch it with frame stepping, speed control, separate game/mic audio tracks and fullscreen. Drag handles on a thumbnail timeline to pick a range, then keep it (fast or frame-exact), cut it out, shrink it for Discord, export a GIF, save a still frame, or mute/mix audio tracks. Every edit saves a new clip and never overwrites the original. Shortcuts: `Space` play/pause, `←/→` skip 1 s (`Shift` 5 s), `,` `.` step a frame, `I`/`O` set start/end, `L` loop.
- **Built-in Clip Toolkit (UI + CLI)**:
  - **Fast Lossless & Frame-Accurate Trimmer**
  - **Discord / Chat Size Compressor** (one-click 10 MB, 25 MB, 50 MB targets)
  - **Multi-Track Audio Tools** (records game audio + mic on separate tracks; mute mic, mix tracks, mute all, or extract MP3)
  - **Crisp Palette-Optimized GIF Exporter**
  - **Timestamped Highlight Bookmarks**
  - **Automatic Storage Quota Cleanup** (protects favorited clips)

## Install

### Windows 10 / 11
Download from the [latest release](https://github.com/dillonjohnson729-byte/Clipz/releases/latest):
- **`Clipz-Setup-<version>.exe`**: installer (Start menu entry, optional start-at-login).
- **`Clipz-<version>-windows-x64.zip`**: portable build; unzip anywhere and run `Clipz.exe`.

ffmpeg is bundled, so there is nothing else to install. Notes for Windows:
- Screen capture uses ffmpeg (`ddagrab` on the GPU, `gdigrab` as a fallback) and your GPU's hardware encoder when it has one (NVIDIA NVENC, AMD AMF, Intel QuickSync), else x264. Games in **borderless or windowed** mode capture best.
- **System audio** needs a loopback device. Enable *Stereo Mix* in Windows Sound settings, or install `virtual-audio-capturer`, then pick it in Settings → Capture → Windows capture (use *Detect audio devices*). Without one, clips are recorded without sound. A microphone track is optional there too.
- System-wide hotkeys use Windows' own hotkey registration; keys another program already owns are shown as conflicts.
- Audio-spike clipping isn't available on Windows yet.
- Windows SmartScreen may warn about an unsigned app the first time; choose *More info → Run anyway*.

### Linux (CachyOS / Arch)
**Recommended: build and install the package**
```bash
makepkg -si
systemctl --user enable --now clipz.service   # optional: replay buffer without the app open
```
Or install a prebuilt package from the release page:
```bash
sudo pacman -U clipz-2.0.0-1-any.pkg.tar.zst
```
Launch **Clipz** from your KDE Plasma Application Launcher (or run `clipz-app`).  
An optional matching **Clipz Crimson (Black & Dark Red)** KDE Plasma system color scheme is also installed under **System Settings → Colors & Themes → Colors**.

**Or: one-command user install (no package)**
```bash
./install-clipz.sh
```
This installs into `~/.local`. If an older system package is also installed, remove it (`sudo pacman -R clipz`) so the old launcher doesn't shadow the new one.

## Hotkeys

Clipz has two kinds of keyboard shortcuts, both editable in **Settings → Shortcuts**:

- **In-app shortcuts** work whenever a Clipz window has focus. Any key works, including bare keys.
- **System-wide hotkeys** work while a game has focus (Windows and KDE assign the keys themselves; elsewhere see the options below). Turn on **Enable system-wide hotkeys** and keep Clipz running (it lives in the tray when you close the window). To avoid breaking typing everywhere, a system-wide hotkey needs `Ctrl`, `Alt` or `Meta`, or must be an F-key. Bare keys such as `Backspace` stay in-app only, and Settings tells you which is which.
  - **KDE Plasma**: Clipz assigns the keys in KDE directly (no manual step) and reports conflicts, for example if `Meta+L` is already Lock Session.
  - **Other desktops (GNOME, Hyprland, …)**: uses the XDG GlobalShortcuts portal, which needs the optional `python-dbus` and `python-gobject` packages; your desktop may ask you to confirm the keys.

You can also skip the app entirely and bind the CLI in your compositor:

### Hyprland (`~/.config/hypr/hyprland.conf`)
```ini
bind = ALT, F10, exec, clipz save
bind = ALT, F11, exec, clipz save --seconds 30
bind = ALT, F9,  exec, clipz record-toggle
bind = ALT, F8,  exec, clipz bookmark
bind = ALT, F7,  exec, clipz screenshot
```

### KDE Plasma 6 (without the app)
Open **System Settings → Keyboard → Shortcuts → Add New → Command**:
- `clipz save` → `Alt+F10`
- `clipz save --seconds 30` → `Alt+F11`
- `clipz record-toggle` → `Alt+F9`
- `clipz bookmark` → `Alt+F8`
- `clipz screenshot` → `Alt+F7`

### Sway (`~/.config/sway/config`)
```ini
bindsym Mod1+F10 exec clipz save
bindsym Mod1+F9  exec clipz record-toggle
bindsym Mod1+F8  exec clipz bookmark
```

These CLI commands need the replay buffer running (start it from the app, or enable the `clipz.service` user unit).

## Auto-clipping setup (CS2, Dota 2)
Nothing to do: Clipz detects the game, writes its config file into the right folder (even on another drive) and keeps it up to date. Check or trigger it any time:
```bash
clipz games            # show detected games and their status
clipz games --install  # set up / repair every detected game now
```
or open **Settings → Auto-clip → Supported games**. Then restart the game once so it reads the config. **Dota 2** also needs the launch option `-gamestateintegration` (Steam → right-click Dota 2 → Properties) because Steam doesn't let other programs set it.

The Library's **Auto-clip** card changes from *Waiting for game data…* to showing your last auto-clip once events arrive. If nothing is clipped: check that the replay buffer is **Recording** (sidebar), that the card says *Listening*, and look at **Diagnostics** for the state of each source. If a game isn't found, add its Steam library under *Extra Steam library folders*.

## Useful CLI Commands
```bash
clipz app --background                          # Launch the desktop app minimized to the tray
clipz doctor                                    # Verify your setup (recorder, games, hotkeys)
clipz games --install                           # Detect games and write their auto-clip configs
clipz ui --open                                 # Open the local web library (http://127.0.0.1:7420)
clipz list                                      # List saved clips
clipz trim clip.mp4 --start 5 --end 20          # Fast lossless trim
clipz compress clip.mp4 --target-mb 10          # Compress under 10 MB for Discord
clipz audio clip.mp4 --mode mute-mic            # Strip mic track (keeps game audio)
clipz gif clip.mp4 --start 2 --end 6            # Export crisp GIF
clipz cleanup --dry-run                         # Preview storage quota cleanup
```

## Configuration
Everything is in the desktop app's **Settings** page (capture, library, auto-clipping, game bar, shortcuts, startup), or edit `~/.config/clipz/config.toml`.  
Capture and auto-clip changes restart the background engine automatically when you save. Tip: enable **Only record while a game is running** to pause the buffer on the desktop.

The recorder's own output is kept in `~/.cache/clipz/recorder.log` and shown on the Diagnostics page.

The **game bar** shows replay-buffer status, surfaces auto-clip detections, and provides quick save/screenshot controls. Toggle it from the sidebar or with the configurable `Alt+F6` shortcut. It is a compositor-managed desktop window, not an injected Steam/Discord-style overlay; it may not appear over exclusive-fullscreen games, and Wayland compositors may ignore its configured corner. Borderless/windowed mode and system-wide hotkeys provide the most reliable in-game workflow.
