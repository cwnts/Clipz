"""Ultra-lightweight 127.0.0.1 local Web UI & REST API for Clipz (zero external assets, zero social)."""

from __future__ import annotations

import json
import mimetypes
import os
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .config import load_config, save_config
from .db import ClipDatabase
from .namer import sanitize_segment
from .recorder import read_recorder_pid, take_screenshot, trigger_save_clip
from .tools import (
    compress_for_target_size,
    enforce_storage_quota,
    export_gif,
    generate_thumbnail,
    probe_media,
    process_audio_tracks,
    trim_clip,
)

UI_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Clipz — Local Clip Library</title>
<style>
  :root {
    color-scheme: dark;
    --bg: #09090c; --panel: #111116; --panel-2: #18181f; --border: #292932;
    --text: #f4f4f5; --muted: #a1a1aa; --accent: #c62832; --accent-2: #fb7185;
    --danger: #dc2626; --warn: #fda4af; --radius: 12px;
  }
  * { box-sizing: border-box; }
  body { margin: 0; font-family: Inter, ui-sans-serif, system-ui, -apple-system, sans-serif; background: radial-gradient(ellipse at 70% -30%, #241216 0, transparent 48%), var(--bg); color: var(--text); display: flex; min-height: 100vh; }
  aside { width: 264px; flex: 0 0 264px; background: rgba(17,17,22,.94); border-right: 1px solid var(--border); padding: 22px 18px; display: flex; flex-direction: column; gap: 16px; }
  .brand { font-size: 1.25rem; font-weight: 750; letter-spacing: -0.035em; display: flex; align-items: center; justify-content: space-between; }
  .pill { font-size: 0.7rem; padding: 4px 9px; border-radius: 999px; background: var(--panel-2); color: var(--muted); border: 1px solid var(--border); }
  .pill.live { color: #86efac; border-color: #28523a; background: #142019; }
  .btn { background: linear-gradient(180deg, #1d1d24, #17171d); color: var(--text); border: 1px solid #34343d; padding: 9px 13px; border-radius: 9px; cursor: pointer; font-size: 0.84rem; font-weight: 650; transition: border-color .16s, background .16s, transform .16s; }
  .btn:hover { border-color: #8d343b; background: #21171b; }
  .btn:active { transform: translateY(1px); }
  .btn.primary { background: linear-gradient(135deg, #d0343e, #a91e28); color: #ffffff; border-color: #d34a52; box-shadow: 0 5px 16px #a91e2828; }
  .btn.danger { color: #fecaca; border-color: #7f1d1d; }
  .btn.danger:hover { background: var(--danger); color: #fff; }
  .nav-list { display: flex; flex-direction: column; gap: 5px; overflow-y: auto; max-height: 45vh; }
  .nav-item { text-align: left; background: transparent; border: 1px solid transparent; color: var(--muted); padding: 9px 11px; border-radius: 9px; cursor: pointer; display: flex; justify-content: space-between; font-size: 0.86rem; }
  .nav-item.active, .nav-item:hover { background: #1c1c23; border-color: #2b2b34; color: var(--text); }
  main { flex: 1; min-width: 0; padding: 30px clamp(20px, 4vw, 56px); overflow-y: auto; }
  .page-heading { margin: 4px 0 22px; }
  .page-heading h1 { margin: 0 0 5px; font-size: clamp(1.55rem, 2.4vw, 2rem); letter-spacing: -0.045em; }
  .page-heading p { margin: 0; color: var(--muted); font-size: .9rem; }
  .topbar { display: flex; gap: 10px; align-items: center; margin-bottom: 20px; flex-wrap: wrap; }
  input[type=text], input[type=number], select { background: #101015; color: var(--text); border: 1px solid var(--border); border-radius: 9px; padding: 9px 12px; font-size: 0.88rem; }
  input:focus, select:focus { outline: none; border-color: #a54149; box-shadow: 0 0 0 3px #c6283218; }
  .search { flex: 1; min-width: 220px; }
  .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(270px, 1fr)); gap: 17px; }
  .card { background: linear-gradient(155deg, #141419, #101014); border: 1px solid var(--border); border-radius: var(--radius); overflow: hidden; display: flex; flex-direction: column; cursor: pointer; transition: transform .16s, border-color .16s, box-shadow .16s; }
  .card:hover { transform: translateY(-3px); border-color: #78343a; box-shadow: 0 12px 30px #0005; }
  .thumb { width: 100%; aspect-ratio: 16/9; background: #090b0e; object-fit: cover; display: block; }
  .card-body { padding: 13px 14px 14px; display: flex; flex-direction: column; gap: 8px; }
  .card-title { font-size: 0.89rem; font-weight: 650; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .meta { font-size: 0.78rem; color: var(--muted); display: flex; justify-content: space-between; gap: 8px; }
  .badges { display: flex; gap: 6px; flex-wrap: wrap; }
  .badge { font-size: 0.7rem; padding: 3px 8px; border-radius: 6px; background: #202027; color: #d4d4d8; }
  .badge.auto { color: var(--warn); }
  .modal-bg { position: fixed; inset: 0; background: rgba(0,0,0,0.78); backdrop-filter: blur(7px); display: none; align-items: center; justify-content: center; padding: 18px; z-index: 20; }
  .modal-bg.open { display: flex; }
  .modal { background: #121217; border: 1px solid #34343d; border-radius: 16px; width: min(980px, 100%); max-height: 92vh; overflow-y: auto; padding: 20px; display: flex; flex-direction: column; gap: 15px; box-shadow: 0 28px 90px #0009; }
  video { width: 100%; max-height: 52vh; background: #000; border-radius: 10px; }
  .tool-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 12px; }
  .tool-box { background: #18181f; border: 1px solid #2e2e37; border-radius: 11px; padding: 13px; display: flex; flex-direction: column; gap: 9px; }
  .tool-box h4 { margin: 0; font-size: 0.86rem; color: #fda4af; }
  .row { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
  .toast { position: fixed; bottom: 20px; right: 20px; background: #1b1b22; border: 1px solid #71333a; color: var(--text); padding: 11px 15px; border-radius: 11px; display: none; z-index: 50; font-size: 0.86rem; box-shadow: 0 12px 35px #0008; }
  .storage-box { margin-top: auto; padding-top: 14px; border-top: 1px solid var(--border); font-size: 0.79rem; color: var(--muted); display: flex; flex-direction: column; gap: 8px; }
  @media (max-width: 760px) {
    body { display: block; }
    aside { width: 100%; padding: 12px 14px; border-right: 0; border-bottom: 1px solid var(--border); }
    .nav-list { flex-direction: row; max-height: none; overflow-x: auto; }
    .nav-item { flex: 0 0 auto; gap: 14px; }
    .storage-box { display: none; }
    main { padding: 22px 14px; }
    .grid { grid-template-columns: repeat(auto-fill, minmax(230px, 1fr)); }
  }
</style>
</head>
<body>
<aside>
  <div class="brand">
    <span>Clipz</span>
    <span id="daemonStatus" class="pill">Offline</span>
  </div>
  <div class="row">
    <button class="btn primary" style="flex:1" onclick="saveNow()">Save Clip</button>
    <button class="btn" onclick="takeShot()" title="Take Screenshot">Shot</button>
  </div>
  <div class="nav-list" id="navGames"></div>
  <div class="storage-box">
    <div id="storageText">Storage: --</div>
    <button class="btn" onclick="runCleanup()">Run Quota Cleanup</button>
    <button class="btn" onclick="openSettings()">Settings</button>
  </div>
</aside>

<main>
  <header class="page-heading">
    <h1>Your clips</h1>
    <p>Every highlight, organized and ready to replay.</p>
  </header>
  <div class="topbar">
    <input id="searchBox" class="search" type="text" placeholder="Search clips, games, auto-clip triggers, tags..." oninput="loadClips()">
    <button id="favBtn" class="btn" onclick="toggleFavFilter()">Favorites Only</button>
    <button class="btn" onclick="refreshAll()">Refresh</button>
  </div>
  <div id="clipGrid" class="grid"></div>
</main>

<div id="playerModal" class="modal-bg" onclick="if(event.target===this) closeModal()">
  <div class="modal">
    <div class="row" style="justify-content:space-between">
      <strong id="mTitle">Clip</strong>
      <div class="row">
        <button id="mFavBtn" class="btn" onclick="toggleClipFav()">★ Favorite</button>
        <button class="btn danger" onclick="deleteCurrent()">Delete</button>
        <button class="btn" onclick="closeModal()">Close</button>
      </div>
    </div>
    <video id="mVideo" controls preload="metadata"></video>
    <div class="tool-grid">
      <div class="tool-box">
        <h4>Trim Clip</h4>
        <div class="row">
          <input id="trimStart" type="number" step="0.1" min="0" value="0" style="width:90px" placeholder="Start s">
          <input id="trimEnd" type="number" step="0.1" min="0.5" value="10" style="width:90px" placeholder="End s">
        </div>
        <div class="row">
          <button class="btn" onclick="setTrimFromVideo('start')">Set Start</button>
          <button class="btn" onclick="setTrimFromVideo('end')">Set End</button>
          <button class="btn primary" onclick="doTrim(false)">Fast Trim</button>
        </div>
      </div>
      <div class="tool-box">
        <h4>Discord / Size Compress</h4>
        <div class="row">
          <button class="btn" onclick="doCompress(10)">10 MB</button>
          <button class="btn" onclick="doCompress(25)">25 MB</button>
          <button class="btn" onclick="doCompress(50)">50 MB</button>
        </div>
        <div class="row">
          <button class="btn" onclick="doGif()">Export 5s GIF</button>
        </div>
      </div>
      <div class="tool-box">
        <h4>Audio Tracks</h4>
        <div class="row">
          <button class="btn" onclick="doAudio('mute-mic')">Mute Mic</button>
          <button class="btn" onclick="doAudio('mix')">Mix All</button>
          <button class="btn" onclick="doAudio('mute-all')">Mute All</button>
          <button class="btn" onclick="doAudio('extract-mp3')">MP3</button>
        </div>
      </div>
      <div class="tool-box">
        <h4>Rename / Tags</h4>
        <input id="mTags" type="text" placeholder="tags (comma separated)">
        <button class="btn" onclick="saveClipMeta()">Save Metadata</button>
      </div>
    </div>
  </div>
</div>

<div id="settingsModal" class="modal-bg" onclick="if(event.target===this) closeSettings()">
  <div class="modal" style="max-width:560px">
    <div class="row" style="justify-content:space-between">
      <strong>Clipz Settings (Local Only)</strong>
      <button class="btn" onclick="closeSettings()">Close</button>
    </div>
    <div class="tool-box">
      <label>Replay Buffer (seconds) <input id="cfgReplay" type="number" min="5" max="1800"></label>
      <label>FPS <input id="cfgFps" type="number" min="15" max="240"></label>
      <label>Bitrate / Quality <input id="cfgQuality" type="text"></label>
      <label>Max Storage (GB) <input id="cfgStorage" type="number" step="1" min="1"></label>
      <label><input id="cfgAutoClip" type="checkbox"> Enable Auto-Clipping (GSI / Logs / Audio)</label>
      <label><input id="cfgOrganize" type="checkbox"> Organize Clips in Per-Game Folders</label>
      <button class="btn primary" onclick="saveSettings()">Save Config</button>
    </div>
  </div>
</div>

<div id="toast" class="toast"></div>

<script>
let activeGame = "";
let favOnly = false;
let currentClip = null;
let cachedConfig = null;

function toast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.style.display = "block";
  clearTimeout(el._t);
  el._t = setTimeout(() => el.style.display = "none", 3200);
}

function fmtBytes(b) {
  if (!b) return "0 B";
  const u = ["B","KB","MB","GB"]; let i = 0; let v = b;
  while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
  return v.toFixed(1) + " " + u[i];
}

async function api(path, opts = {}) {
  const res = await fetch(path, opts);
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || "Request failed");
  return data;
}

async function refreshAll() {
  const status = await api("/api/status");
  const pill = document.getElementById("daemonStatus");
  pill.textContent = status.recorder_running ? "Replay ON" : "Idle";
  pill.className = "pill" + (status.recorder_running ? " live" : "");
  document.getElementById("storageText").textContent =
    `Storage: ${fmtBytes(status.total_bytes)} / ${status.max_storage_gb} GB`;

  const nav = document.getElementById("navGames");
  nav.innerHTML = "";
  const allBtn = document.createElement("button");
  allBtn.className = "nav-item" + (activeGame === "" ? " active" : "");
  allBtn.innerHTML = `<span>All Clips</span><span>${status.total_clips}</span>`;
  allBtn.onclick = () => { activeGame = ""; refreshAll(); };
  nav.appendChild(allBtn);

  for (const g of status.games) {
    const b = document.createElement("button");
    b.className = "nav-item" + (activeGame === g.game ? " active" : "");
    b.innerHTML = `<span>${g.game}</span><span>${g.count}</span>`;
    b.onclick = () => { activeGame = g.game; refreshAll(); };
    nav.appendChild(b);
  }
  await loadClips();
}

async function loadClips() {
  const q = encodeURIComponent(document.getElementById("searchBox").value || "");
  const g = encodeURIComponent(activeGame);
  const data = await api(`/api/clips?game=${g}&search=${q}&favorites=${favOnly ? 1 : 0}`);
  const grid = document.getElementById("clipGrid");
  grid.innerHTML = "";
  if (!data.clips.length) {
    grid.innerHTML = `<div style="color:var(--muted)">No clips found yet. Press your hotkey or click Save Clip.</div>`;
    return;
  }
  for (const c of data.clips) {
    const card = document.createElement("div");
    card.className = "card";
    card.onclick = () => openClip(c);
    const thumb = c.thumbnail_path ? `/api/thumb/${c.id}` : "";
    const autoCls = c.trigger_type !== "Manual" ? " auto" : "";
    card.innerHTML = `
      ${thumb ? `<img class="thumb" src="${thumb}" loading="lazy">` : `<div class="thumb"></div>`}
      <div class="card-body">
        <div class="card-title" title="${c.filename}">${c.favorite ? "★ " : ""}${c.filename}</div>
        <div class="badges">
          <span class="badge">${c.game}</span>
          <span class="badge${autoCls}">${c.trigger_type}</span>
        </div>
        <div class="meta">
          <span>${(c.duration_sec || 0).toFixed(1)}s · ${c.width}x${c.height}</span>
          <span>${fmtBytes(c.size_bytes)}</span>
        </div>
      </div>`;
    grid.appendChild(card);
  }
}

function toggleFavFilter() {
  favOnly = !favOnly;
  document.getElementById("favBtn").className = "btn" + (favOnly ? " primary" : "");
  loadClips();
}

function openClip(c) {
  currentClip = c;
  document.getElementById("mTitle").textContent = c.filename;
  document.getElementById("mFavBtn").textContent = c.favorite ? "★ Favorited" : "☆ Favorite";
  document.getElementById("mTags").value = c.tags || "";
  document.getElementById("trimStart").value = "0";
  document.getElementById("trimEnd").value = Math.max(1, (c.duration_sec || 10)).toFixed(1);
  const v = document.getElementById("mVideo");
  v.src = `/api/media/${c.id}`;
  document.getElementById("playerModal").classList.add("open");
}

function closeModal() {
  const v = document.getElementById("mVideo");
  v.pause(); v.src = "";
  document.getElementById("playerModal").classList.remove("open");
}

function setTrimFromVideo(which) {
  const t = document.getElementById("mVideo").currentTime.toFixed(1);
  document.getElementById(which === "start" ? "trimStart" : "trimEnd").value = t;
}

async function toggleClipFav() {
  if (!currentClip) return;
  const fav = !currentClip.favorite;
  await api(`/api/clips/${currentClip.id}`, {
    method: "PATCH",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({favorite: fav})
  });
  currentClip.favorite = fav ? 1 : 0;
  document.getElementById("mFavBtn").textContent = fav ? "★ Favorited" : "☆ Favorite";
  toast(fav ? "Marked favorite (protected from auto-cleanup)" : "Removed favorite");
  refreshAll();
}

async function saveClipMeta() {
  if (!currentClip) return;
  await api(`/api/clips/${currentClip.id}`, {
    method: "PATCH",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({tags: document.getElementById("mTags").value})
  });
  toast("Saved metadata");
  refreshAll();
}

async function deleteCurrent() {
  if (!currentClip || !confirm("Delete this clip permanently from disk?")) return;
  await api(`/api/clips/${currentClip.id}`, {method: "DELETE"});
  closeModal();
  toast("Clip deleted");
  refreshAll();
}

async function doTrim(accurate) {
  if (!currentClip) return;
  toast("Trimming clip...");
  const start = parseFloat(document.getElementById("trimStart").value);
  const end = parseFloat(document.getElementById("trimEnd").value);
  await api(`/api/clips/${currentClip.id}/trim`, {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({start, end, accurate})
  });
  toast("Trimmed clip added to library");
  refreshAll();
}

async function doCompress(mb) {
  if (!currentClip) return;
  toast(`Compressing for ${mb} MB...`);
  await api(`/api/clips/${currentClip.id}/compress`, {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({target_mb: mb})
  });
  toast(`Saved ${mb} MB compressed copy`);
  refreshAll();
}

async function doAudio(mode) {
  if (!currentClip) return;
  toast(`Processing audio (${mode})...`);
  await api(`/api/clips/${currentClip.id}/audio`, {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({mode})
  });
  toast(`Audio tool complete (${mode})`);
  refreshAll();
}

async function doGif() {
  if (!currentClip) return;
  const start = parseFloat(document.getElementById("trimStart").value) || 0;
  const end = Math.min(start + 5, parseFloat(document.getElementById("trimEnd").value) || (start + 5));
  toast("Exporting GIF...");
  await api(`/api/clips/${currentClip.id}/gif`, {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({start, end})
  });
  toast("GIF exported next to clip");
}

async function saveNow() {
  try {
    await api("/api/actions/save", {method: "POST"});
    toast("Replay save signal sent!");
    setTimeout(refreshAll, 1800);
  } catch (e) { toast(e.message); }
}

async function takeShot() {
  try {
    await api("/api/actions/screenshot", {method: "POST"});
    toast("Screenshot captured");
  } catch (e) { toast(e.message); }
}

async function runCleanup() {
  const res = await api("/api/actions/cleanup", {method: "POST"});
  toast(`Cleanup complete (${res.removed} clips pruned)`);
  refreshAll();
}

async function openSettings() {
  cachedConfig = await api("/api/config");
  document.getElementById("cfgReplay").value = cachedConfig.recorder.replay_seconds;
  document.getElementById("cfgFps").value = cachedConfig.recorder.fps;
  document.getElementById("cfgQuality").value = cachedConfig.recorder.quality;
  document.getElementById("cfgStorage").value = cachedConfig.general.max_storage_gb;
  document.getElementById("cfgAutoClip").checked = !!cachedConfig.autoclip.enabled;
  document.getElementById("cfgOrganize").checked = !!cachedConfig.general.organize_by_game;
  document.getElementById("settingsModal").classList.add("open");
}

function closeSettings() { document.getElementById("settingsModal").classList.remove("open"); }

async function saveSettings() {
  cachedConfig.recorder.replay_seconds = parseInt(document.getElementById("cfgReplay").value, 10) || 60;
  cachedConfig.recorder.fps = parseInt(document.getElementById("cfgFps").value, 10) || 60;
  cachedConfig.recorder.quality = document.getElementById("cfgQuality").value || "20000";
  cachedConfig.general.max_storage_gb = parseFloat(document.getElementById("cfgStorage").value) || 50;
  cachedConfig.autoclip.enabled = document.getElementById("cfgAutoClip").checked;
  cachedConfig.general.organize_by_game = document.getElementById("cfgOrganize").checked;
  await api("/api/config", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify(cachedConfig)
  });
  closeSettings();
  toast("Settings saved (restart daemon to apply capture and auto-clip changes)");
}

refreshAll();
</script>
</body>
</html>
"""


def create_ui_server(
    host: str = "127.0.0.1",
    port: int = 7420,
    *,
    db: ClipDatabase | None = None,
    cfg_path: Path | None = None,
) -> ThreadingHTTPServer:
    """Create the local-only HTTP server for Clipz's UI & clip tools."""
    database = db or ClipDatabase()

    class Handler(BaseHTTPRequestHandler):
        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0:
                return {}
            raw = self.rfile.read(min(length, 1048576))
            return json.loads(raw.decode("utf-8"))

        def _serve_file(self, path: Path, support_range: bool = False) -> None:
            if not path.is_file():
                self._send_json(404, {"error": "File not found"})
                return
            size = path.stat().st_size
            ctype = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
            range_header = self.headers.get("Range") if support_range else None

            if range_header and range_header.startswith("bytes="):
                spec = range_header[6:].split(",")[0]
                try:
                    start_s, end_s = spec.split("-", 1)
                    start = int(start_s) if start_s else max(0, size - int(end_s))
                    end = int(end_s) if end_s else size - 1
                except (TypeError, ValueError):
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.end_headers()
                    return
                if start < 0 or start >= size or end < start:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.end_headers()
                    return
                end = min(end, size - 1)
                length = max(0, end - start + 1)
                self.send_response(206)
                self.send_header("Content-Type", ctype)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                self.send_header("Content-Length", str(length))
                self.end_headers()
                with path.open("rb") as fh:
                    fh.seek(start)
                    remaining = length
                    while remaining > 0:
                        chunk = fh.read(min(65536, remaining))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        remaining -= len(chunk)
                return

            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(size))
            self.end_headers()
            with path.open("rb") as fh:
                while True:
                    chunk = fh.read(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)

        def _register_derived(self, out_path: Path, parent: dict[str, Any], trigger: str) -> dict[str, Any]:
            info = probe_media(out_path)
            thumb = generate_thumbnail(out_path) if out_path.suffix.lower() in {".mp4", ".mkv", ".webm"} else None
            cid = database.add_clip(
                filepath=out_path,
                game=str(parent["game"]),
                trigger_type=trigger,
                duration_sec=info.duration_sec,
                size_bytes=info.size_bytes,
                width=info.width,
                height=info.height,
                fps=info.fps,
                audio_tracks=info.audio_tracks,
                thumbnail_path=str(thumb) if thumb else "",
            )
            return {"id": cid, "filepath": str(out_path)}

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)

            if path == "/":
                raw = UI_HTML.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return

            if path == "/api/status":
                cfg = load_config(cfg_path)
                games = database.list_games()
                self._send_json(
                    200,
                    {
                        "recorder_running": read_recorder_pid() is not None,
                        "total_bytes": database.total_storage_bytes(),
                        "max_storage_gb": cfg["general"]["max_storage_gb"],
                        "total_clips": sum(int(g["count"]) for g in games),
                        "games": games,
                    },
                )
                return

            if path == "/api/clips":
                game = (qs.get("game") or [""])[0] or None
                search = (qs.get("search") or [""])[0] or None
                favs = (qs.get("favorites") or ["0"])[0] == "1"
                self._send_json(200, {"clips": database.list_clips(game=game, search=search, favorites_only=favs)})
                return

            if path == "/api/config":
                self._send_json(200, load_config(cfg_path))
                return

            if path.startswith("/api/media/"):
                try:
                    cid = int(path.rsplit("/", 1)[-1])
                except ValueError:
                    self._send_json(400, {"error": "Invalid clip ID"})
                    return
                clip = database.get_clip(cid)
                if not clip:
                    self._send_json(404, {"error": "Clip not found"})
                    return
                self._serve_file(Path(clip["filepath"]), support_range=True)
                return

            if path.startswith("/api/thumb/"):
                try:
                    cid = int(path.rsplit("/", 1)[-1])
                except ValueError:
                    self._send_json(400, {"error": "Invalid clip ID"})
                    return
                clip = database.get_clip(cid)
                if not clip or not clip.get("thumbnail_path"):
                    self._send_json(404, {"error": "Thumbnail not found"})
                    return
                self._serve_file(Path(clip["thumbnail_path"]), support_range=False)
                return

            self._send_json(404, {"error": "Not found"})

        def do_POST(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            try:
                body = self._read_json()
            except json.JSONDecodeError:
                self._send_json(400, {"error": "Invalid JSON"})
                return

            try:
                if path == "/api/config":
                    save_config(body, cfg_path)
                    self._send_json(200, {"saved": True})
                    return
                if path == "/api/actions/save":
                    ok = trigger_save_clip(trigger="Manual")
                    if not ok:
                        self._send_json(409, {"error": "Replay daemon is not running. Start with: clipz daemon"})
                        return
                    self._send_json(200, {"ok": True})
                    return
                if path == "/api/actions/screenshot":
                    out = take_screenshot(load_config(cfg_path))
                    self._send_json(200, {"filepath": str(out)})
                    return
                if path == "/api/actions/cleanup":
                    cfg = load_config(cfg_path)
                    removed = enforce_storage_quota(database, float(cfg["general"]["max_storage_gb"]))
                    self._send_json(200, {"removed": len(removed)})
                    return

                parts = [p for p in path.split("/") if p]
                if len(parts) == 4 and parts[0] == "api" and parts[1] == "clips":
                    cid = int(parts[2])
                    action = parts[3]
                    clip = database.get_clip(cid)
                    if not clip:
                        self._send_json(404, {"error": "Clip not found"})
                        return
                    src = Path(clip["filepath"])
                    if action == "trim":
                        out = trim_clip(
                            src,
                            float(body.get("start", 0.0)),
                            float(body.get("end", 10.0)),
                            accurate=bool(body.get("accurate", False)),
                        )
                        self._send_json(200, self._register_derived(out, clip, "Trimmed"))
                        return
                    if action == "compress":
                        mb = float(body.get("target_mb", 10.0))
                        out = compress_for_target_size(src, target_mb=mb)
                        self._send_json(200, self._register_derived(out, clip, f"Compressed{int(mb)}MB"))
                        return
                    if action == "audio":
                        mode = str(body.get("mode", "mute-mic"))
                        out = process_audio_tracks(src, mode=mode)
                        if out.suffix.lower() in {".mp4", ".mkv", ".webm"}:
                            self._send_json(200, self._register_derived(out, clip, f"Audio_{sanitize_segment(mode)}"))
                        else:
                            self._send_json(200, {"filepath": str(out)})
                        return
                    if action == "gif":
                        out = export_gif(src, float(body.get("start", 0.0)), float(body.get("end", 5.0)))
                        self._send_json(200, {"filepath": str(out)})
                        return
            except Exception as exc:
                self._send_json(500, {"error": str(exc)})
                return

            self._send_json(404, {"error": "Not found"})

        def do_PATCH(self) -> None:
            parts = [p for p in self.path.split("/") if p]
            if len(parts) == 3 and parts[0] == "api" and parts[1] == "clips":
                cid = int(parts[2])
                body = self._read_json()
                ok = database.update_clip(
                    cid,
                    favorite=body.get("favorite") if "favorite" in body else None,
                    tags=body.get("tags") if "tags" in body else None,
                    notes=body.get("notes") if "notes" in body else None,
                )
                self._send_json(200 if ok else 404, {"updated": ok})
                return
            self._send_json(404, {"error": "Not found"})

        def do_DELETE(self) -> None:
            parts = [p for p in self.path.split("/") if p]
            if len(parts) == 3 and parts[0] == "api" and parts[1] == "clips":
                cid = int(parts[2])
                clip = database.delete_clip(cid)
                if not clip:
                    self._send_json(404, {"error": "Clip not found"})
                    return
                for key in ("filepath", "thumbnail_path"):
                    if clip.get(key):
                        try:
                            os.unlink(clip[key])
                        except OSError:
                            pass
                self._send_json(200, {"deleted": True})
                return
            self._send_json(404, {"error": "Not found"})

        def log_message(self, format: str, *args: Any) -> None:
            return

    return ThreadingHTTPServer((host, port), Handler)
