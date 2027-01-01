# Changelog

## [4.0.0] - 2027-01-01

### Added
- **Command palette (`Ctrl+K`)**: instant keyboard access to clip actions, pages, games, settings, diagnostics, and recent clips.
- **Session Highlight Reels**: one-click **Highlight reel** on the home session view joins a session's best plays into a single video.
- **Universal Smart Action Trim**: audio-visual energy peak detection (`Smart trim action` in the editor and `clipz smart-trim` on the CLI) automatically finds and trims to the action climax in any clip from any game, even without game telemetry.
- **Smart search filters**: search by `unwatched` (`is:new`), `favorites` (`is:fav`), `gold` / `silver` / `bronze` (`has:medal`), resolution (`4k`, `1440p`, `1080p`, `720p`), duration (`>30s`, `<15s`, `>1m`), and clip source (`is:auto`, `is:manual`, `is:edited`).
- **GPU Eco mode & 1-click Game-only Eco switch**: adaptive hardware HEVC/H.264 variable-bitrate replay encoding (up to 97.5% less memory bandwidth on menus/idle frames), hardware-accelerated exports with automatic software fallback, and a one-click **Game-only Eco** toggle in the status panel.
- **Zero-dependency Windows WASAPI system audio**: built-in `clipz-win-audio.exe` captures Windows speaker loopback and default microphone directly with no Stereo Mix or third-party virtual audio driver.
- **Zero-dependency Linux desktop integration**: built-in pure-Python DBus 1.0 wire client for XDG Global Shortcuts portal hotkeys inside the AppImage (no `python-dbus` or `python-gobject`), native DBus desktop notifications (no `libnotify`), portal Wayland screenshots (no `grim`), built-in Qt PipeWire Wayland screen capture fallback, native X11 window lookup (no `xdotool`), and `./install-clipz.sh --self-contained`.
- **Adaptive cross-platform voice hype detection**: rolling noise-floor and crest-factor microphone excitement detector working across Windows, macOS, and Linux.
- **41 additional games** recognized out of the box plus four visual health summary cards on the Diagnostics page.

### Changed
- **Lighter Qt6 GUI**: preview players cap frame decoding to 24 fps and downscale frames once to target display bounds; background previews and artwork generation pause and release hardware video decode memory automatically whenever a game is in front or Clipz is hidden in the tray; POSIX signal handling and daemon status watching are now event-driven with zero idle polling wakeups; screen-cue capture is capped to 720p.

### Fixed
- Fixed a crash when clicking **Copy report** on the Diagnostics page.
- Fixed a crash when switching pages twice within a 140 ms transition.
- Fixed long option labels truncating prematurely in settings drop-downs.
- Fixed Qt Multimedia stalling on startup when PipeWire libraries are installed without a running PipeWire server.
