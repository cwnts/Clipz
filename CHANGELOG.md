# Changelog

## [4.0.0] - 2027-01-01

### Added
- **Command palette (`Ctrl+K`)**: instant keyboard access to clip actions, pages, games, settings, diagnostics, and recent clips.
- **Session Highlight Reels**: one-click **Highlight reel** on the home session view joins a session's best plays into a single video.
- **Universal Smart Action Trim**: audio-visual energy peak detection (`Smart trim action` in the editor and `clipz smart-trim` on the CLI) automatically finds and trims to the action climax in any clip from any game, even without game telemetry.
- **Smart search filters**: search by `unwatched` (`is:new`), `favorites` (`is:fav`), `gold` / `silver` / `bronze` (`has:medal`), resolution (`4k`, `1440p`, `1080p`, `720p`), duration (`>30s`, `<15s`, `>1m`), and clip source (`is:auto`, `is:manual`, `is:edited`).
- **GPU Eco mode & 1-click Game-only Eco switch**: on Linux the recorder skips pictures that did not change, so a still screen costs the graphics card next to nothing; **Maximum GPU savings** also records at most 30 frames per second on every system; hardware-accelerated exports with automatic software fallback, and a one-click **Game-only Eco** toggle in the status panel.
- **Zero-dependency Windows WASAPI system audio**: built-in `clipz-win-audio.exe` records what you hear with no Stereo Mix or third-party virtual audio driver, follows you to another speaker or headset, and listens to the default microphone for loud moments.
- **Clipz's own screen recorder for Linux** (Wayland), so gpu-screen-recorder is no longer needed. On NVIDIA cards the picture never leaves the graphics card. It is written in Blood, asks nothing on KDE Plasma and once on other desktops, and keeps sound and picture in step. gpu-screen-recorder is still used, if installed, on X11 and with AMD or Intel graphics.
- **Zero-dependency Linux desktop integration**: built-in pure-Python DBus 1.0 wire client for XDG Global Shortcuts portal hotkeys inside the AppImage (no `python-dbus` or `python-gobject`), native DBus desktop notifications (no `libnotify`), portal Wayland screenshots (no `grim`), built-in Qt PipeWire Wayland screen capture fallback, native X11 window lookup (no `xdotool`), and `./install-clipz.sh --self-contained`.
- **Adaptive cross-platform voice hype detection**: loud moments are measured against the noise of your room as well as the loudness you choose, on Windows, macOS, and Linux.
- **41 additional games** recognized out of the box plus four visual health summary cards on the Diagnostics page.

### Changed
- **Lighter Qt6 GUI**: preview players cap frame decoding to 24 fps and downscale frames once to target display bounds; background previews and artwork generation pause and release hardware video decode memory automatically whenever a game is in front or Clipz is hidden in the tray; POSIX signal handling and daemon status watching are now event-driven with zero idle polling wakeups; screen-cue capture is capped to 720p.
- **A calmer window**: quiet key hints after each action, softer lines, more air between icons and words, and a home page whose side list fills up with clips from your other games.
- **Favorites** is one dense grid without a heading for every day, and **Best plays** leaves out the clips Favorites already shows.

### Fixed
- Cleaning up storage no longer deletes a clip you made a favorite at that moment, or a picture another clip still uses.
- Clips saved and recordings started at the same moment no longer overwrite or run into each other.
- A settings file with a broken section no longer stops Clipz from opening; that section goes back to its defaults.
- Search results no longer stick to the filters above them.
- Clipz keeps recording without sound, and says so, when a sound device cannot be opened.
- Declining to share the screen on Wayland no longer makes Clipz ask again and again; recording waits until you start it.
- Cutting a clip by hand while **Smart trim action** is still looking no longer loses your cut.
- A broken message on the desktop's message bus no longer stops hotkeys and notifications.
- A failed `./install-clipz.sh --self-contained` leaves the installed copy working.
- Fixed a crash when clicking **Copy report** on the Diagnostics page.
- Fixed a crash when switching pages twice within a 140 ms transition.
- Fixed long option labels truncating prematurely in settings drop-downs.
- Fixed Qt Multimedia stalling on startup when PipeWire libraries are installed without a running PipeWire server.
