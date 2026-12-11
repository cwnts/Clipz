# Clipz

Ultra-lightweight, 100% local game clipping software built for **CachyOS (Arch Linux)**.  
All the core clipping, auto-clipping, auto-naming, and editing tools you want from Medal — **with zero social feed, zero accounts, zero Electron bloat, and zero telemetry.**

## Why It's So Lightweight
- **GPU-only capture**: Uses [`gpu-screen-recorder`](https://git.dec05eba.com/gpu-screen-recorder/about/) (in Arch `extra` / CachyOS `cachyos-extra-v3`) for zero-copy NVENC/VAAPI/AMF replay buffering directly in RAM.
- **Zero third-party Python packages**: 100% Python 3.11+ standard library (`tomllib`, `sqlite3`, `http.server`). Never breaks on Arch/CachyOS rolling updates.
- **Local-only UI (`127.0.0.1:7420`)**: Fast dark-mode clip library and editor served locally with zero external JS/CSS frameworks.

## Features
- **Instant Replay Buffer**: Save the last 10s, 30s, 60s, 5m, or 10m with a single hotkey, plus continuous recording toggle and instant GPU screenshots.
- **Auto-Clipping Engine**:
  - **CS2 & Dota 2 Game State Integration (GSI)** on `127.0.0.1:7421` (auto-clips triple kills, quad kills, aces, bomb defuses, kill streaks).
  - **Game Log Regex Watcher** (Minecraft advancements/challenges, CS2 console, TF2, or any custom game log).
  - **Optional PipeWire Audio Spike Trigger** (auto-clips hype reactions above a configurable dB threshold).
  - Configurable post-event delay (captures the reaction/aftermath) and cooldown protection. Automatic clips require a supported event source to be configured and the replay buffer to be running; Clipz does not infer highlights from arbitrary gameplay.
- **Auto-Naming & Per-Game Folders**:
  - Detects active games via Steam/Proton `/proc` (`SteamAppId` + local `appmanifest_*.acf`), Hyprland, Sway, KDE Plasma, and X11.
  - Renames and organizes clips automatically, e.g. `~/Videos/Clipz/Counter-Strike_2/Counter-Strike_2_TripleKill_2026-12-02_21-14-08.mp4`.
- **Built-in Clip Toolkit (UI + CLI)**:
  - **Fast Lossless & Frame-Accurate Trimmer**
  - **Discord / Chat Size Compressor** (one-click 10 MB, 25 MB, 50 MB targets)
  - **Multi-Track Audio Tools** (records game audio + mic on separate tracks; mute mic, mix tracks, mute all, or extract MP3)
  - **Crisp Palette-Optimized GIF Exporter**
  - **Timestamped Highlight Bookmarks**
  - **Automatic Storage Quota Cleanup** (protects favorited clips)

## Quick Install on CachyOS

### Option 1: Install the Native CachyOS Package Directly (Recommended)
```bash
sudo pacman -U clipz-1.1.2-1-any.pkg.tar.zst
systemctl --user enable --now clipz.service
```
Launch **Clipz** from your KDE Plasma Application Launcher (or run `clipz-app`).  
An optional matching **Clipz Crimson (Black & Dark Red)** KDE Plasma system color scheme is also installed under **System Settings → Colors & Themes → Colors**.

### Option 2: One-Command User Install
```bash
./install-clipz.sh
systemctl --user enable --now clipz.service
```

### Option 3: Build a Native Arch/CachyOS Package (`makepkg`)
```bash
makepkg -si
systemctl --user enable --now clipz.service
```

## Global Hotkey Setup

### Hyprland (`~/.config/hypr/hyprland.conf`)
```ini
bind = ALT, F10, exec, clipz save
bind = ALT, F11, exec, clipz save --seconds 30
bind = ALT, F9,  exec, clipz record-toggle
bind = ALT, F8,  exec, clipz bookmark
bind = ALT, F7,  exec, clipz screenshot
```

### KDE Plasma 6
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

## Enable CS2 Auto-Clipping (GSI)
```bash
clipz cs2-gsi-install
```
This drops `gamestate_integration_clipz.cfg` into your CS2 `cfg` directory pointing to `http://127.0.0.1:7421/gsi`.

## Useful CLI Commands
```bash
clipz doctor                                    # Verify CachyOS setup & print hotkeys
clipz ui --open                                 # Open local clip library (http://127.0.0.1:7420)
clipz list                                      # List saved clips
clipz trim clip.mp4 --start 5 --end 20          # Fast lossless trim
clipz compress clip.mp4 --target-mb 10          # Compress under 10 MB for Discord
clipz audio clip.mp4 --mode mute-mic            # Strip mic track (keeps game audio)
clipz gif clip.mp4 --start 2 --end 6            # Export crisp GIF
clipz cleanup --dry-run                         # Preview storage quota cleanup
```

## Configuration
Edit `~/.config/clipz/config.toml` (or use the Settings button in `http://127.0.0.1:7420`).  
Tip: Set `only_record_when_gaming = true` under `[recorder]` if you want the replay buffer to automatically pause when no game is running.

The desktop app has a dedicated **Settings** page for capture, storage, notifications, auto-clipping, and editable keyboard shortcuts. Auto-clipping settings include GSI event thresholds, per-game log watchers and regex rules, and audio trigger source/sensitivity. The CS2 GSI installer uses the configured listener address, port, and selected game `cfg` folder. Restart the replay buffer after changing capture or auto-clipping settings so the background engine reloads them. Enable **system-wide hotkeys** there to register shortcuts with the desktop's GlobalShortcuts portal; the desktop may ask you to approve them. On Arch-based systems, this option needs the optional `python-dbus` and `python-gobject` packages. This is the supported Wayland-friendly option for using Clipz shortcuts while a game has focus.

The **floating game bar** shows replay-buffer status, surfaces auto-clip detections, and provides quick save/screenshot controls. Toggle it from the sidebar or with the configurable `Alt+F6` shortcut. Its position and startup visibility are configurable in Settings. It is a compositor-managed desktop window, not an injected Steam/Discord-style overlay; it may not appear over exclusive-fullscreen games. Borderless/windowed mode and approved system-wide hotkeys provide the most reliable in-game workflow.
