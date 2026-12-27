"""The clip library as a web page plus its small REST API, served on 127.0.0.1 only. Loads nothing from the internet."""

from __future__ import annotations

import json
import mimetypes
import os
import socketserver
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from . import catalog
from .config import load_config, save_config
from .db import ClipDatabase
from .namer import sanitize_segment
from .recorder import read_recorder_pid, take_screenshot, trigger_save_clip
from .theme import CLIPZ_ICON_SVG, PALETTE
from .tools import (
    compress_for_target_size,
    enforce_storage_quota,
    export_gif,
    generate_thumbnail,
    probe_media,
    process_audio_tracks,
    trim_clip,
)

_FONT_DIR = Path(__file__).resolve().parent / "ui" / "fonts"

_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Clipz</title>
<link rel="icon" type="image/svg+xml" href="/icon.svg">
<style>
  @font-face { font-family: "Clipz Sans"; font-weight: 400; src: url("/fonts/ClipzSans-Regular.ttf"); font-display: swap; }
  @font-face { font-family: "Clipz Sans"; font-weight: 500; src: url("/fonts/ClipzSans-Medium.ttf"); font-display: swap; }
  @font-face { font-family: "Clipz Sans"; font-weight: 700; src: url("/fonts/ClipzSans-Bold.ttf"); font-display: swap; }
  @font-face { font-family: "Clipz Title"; font-weight: 900; src: url("/fonts/ClipzTitle-Heavy.ttf"); font-display: swap; }
  :root {
    color-scheme: dark;
    /* palette */
    --shade: color-mix(in srgb, var(--bg-stage) 72%, transparent);
    --light-hover: color-mix(in srgb, var(--text-primary) 86%, var(--bg-base));
    --panel: 12px; --round: 9px;
  }
  * { box-sizing: border-box; }
  body, button, input { font-family: "Clipz Sans", "Noto Sans", "Segoe UI", "Helvetica Neue", Arial, sans-serif; font-size: 15px; }
  body { margin: 0; display: flex; min-height: 100vh; background: var(--bg-chrome); color: var(--text-primary); line-height: 1.4; }
  :focus-visible { outline: 2px solid var(--text-primary); outline-offset: 2px; }
  svg.star { width: 17px; height: 17px; flex: 0 0 auto; fill: none; stroke: currentColor; stroke-width: 1.9; stroke-linejoin: round; }
  .on svg.star, .kept svg.star, .starred svg.star { fill: currentColor; }

  aside { width: 236px; flex: 0 0 236px; height: 100vh; position: sticky; top: 0; padding: 20px 12px 16px; display: flex; flex-direction: column; gap: 18px; }
  .brand { display: flex; align-items: center; gap: 10px; padding: 0 8px; }
  .brand svg { width: 34px; height: 34px; }
  .wordmark { font-family: "Clipz Title", "Clipz Sans", sans-serif; font-weight: 900; font-size: 27px; line-height: 1; }
  .status { padding: 0 8px; font-size: 14px; color: var(--text-muted); }
  .status::before { content: ""; display: inline-block; width: 8px; height: 8px; margin-right: 8px; border-radius: 50%; background: var(--border-strong); }
  .status.live { color: var(--text-secondary); }
  .status.live::before { background: var(--success); }
  .stack { display: flex; flex-direction: column; gap: 8px; }

  .btn { display: inline-flex; align-items: center; justify-content: center; gap: 8px; padding: 9px 15px; border: 0; border-radius: var(--round); background: var(--control); color: var(--text-primary); font-weight: 500; cursor: pointer; transition: background .15s; }
  .btn:hover { background: var(--control-hover); }
  .btn.primary, .btn.on { background: var(--text-primary); color: var(--bg-base); }
  .btn.primary { font-weight: 700; }
  .btn.primary:hover, .btn.on:hover { background: var(--light-hover); }
  .btn.quiet { padding: 6px 10px; background: transparent; color: var(--text-secondary); }
  .btn.quiet:hover { background: var(--bg-hover); color: var(--text-primary); }
  .btn.danger { background: transparent; color: var(--accent-text); }
  .btn.danger:hover { background: var(--accent-soft); }

  .nav-list { flex: 1; min-height: 0; overflow-y: auto; display: flex; flex-direction: column; gap: 2px; }
  .nav-item { display: flex; justify-content: space-between; gap: 12px; padding: 9px 12px; border: 0; border-radius: var(--round); background: transparent; color: var(--text-secondary); font-weight: 500; text-align: left; cursor: pointer; }
  .nav-item:focus-visible { outline-offset: -2px; }
  .nav-item span:last-child { color: var(--text-muted); font-weight: 400; font-variant-numeric: tabular-nums; }
  .nav-item:hover { background: var(--bg-surface); color: var(--text-primary); }
  .nav-item.active { background: var(--bg-elevated); color: var(--text-primary); }
  .storage { padding: 0 8px; font-size: 13px; color: var(--text-secondary); }
  .meter { height: 4px; margin: 8px 0 10px; border-radius: 2px; background: var(--border); overflow: hidden; }
  .meter i { display: block; height: 100%; width: 0; border-radius: 2px; background: var(--text-primary); }
  .meter i.full { background: var(--warning); }

  main { flex: 1; min-width: 0; padding: 22px clamp(18px, 2.6vw, 40px) 48px; border-top-left-radius: 14px; background: var(--bg-base); }
  .toolbar { display: flex; gap: 10px; align-items: center; margin-bottom: 22px; flex-wrap: wrap; }
  h1 { flex: 1 1 auto; margin: 0; font-size: 26px; line-height: 1.2; }
  input[type=text], input[type=number] { padding: 9px 12px; border: 1px solid var(--border-strong); border-radius: var(--round); background: var(--bg-surface); color: var(--text-primary); }
  input::placeholder { color: var(--text-muted); }
  input:focus { outline: 2px solid var(--text-primary); outline-offset: -1px; }
  .search { flex: 0 1 340px; min-width: 200px; }

  .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(260px, 1fr)); gap: 26px 18px; }
  .empty { max-width: 46ch; color: var(--text-secondary); }
  .card { display: block; width: 100%; padding: 0; border: 0; border-radius: var(--panel); background: transparent; color: inherit; text-align: left; cursor: pointer; }
  .thumb { position: relative; display: block; aspect-ratio: 16/9; border-radius: var(--panel); overflow: hidden; background: var(--bg-elevated); transition: box-shadow .15s ease; }
  .thumb img { width: 100%; height: 100%; object-fit: cover; display: block; transition: transform .25s ease; }
  .card:hover .thumb { box-shadow: 0 0 0 2px var(--border-strong), 0 10px 26px var(--shade); }
  .card:hover .thumb img { transform: scale(1.04); }
  .badge { position: absolute; bottom: 8px; padding: 1px 7px; border-radius: 6px; background: var(--shade); font-size: 13px; font-weight: 500; font-variant-numeric: tabular-nums; }
  .badge.length { right: 8px; }
  .badge.edit { left: 8px; }
  .kept { position: absolute; top: 8px; right: 8px; display: flex; padding: 5px; border-radius: 50%; background: var(--shade); }
  .card-title { display: block; margin: 10px 2px 0; font-weight: 700; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .card-line { display: flex; gap: 10px; margin: 1px 2px 0; font-size: 14px; color: var(--text-secondary); white-space: nowrap; }
  .card-line span:first-child { overflow: hidden; text-overflow: ellipsis; }
  .card-line span + span { flex: 0 0 auto; color: var(--text-muted); }

  .modal-bg { position: fixed; inset: 0; display: none; align-items: flex-start; justify-content: center; padding: 32px 18px; overflow-y: auto; background: var(--shade); z-index: 20; }
  .modal-bg.open { display: flex; }
  .modal { width: min(960px, 100%); border-radius: var(--panel); overflow: hidden; background: var(--bg-surface); box-shadow: 0 24px 70px var(--shade); }
  .modal.small { width: min(480px, 100%); }
  .modal-body { padding: 20px 24px 26px; display: flex; flex-direction: column; gap: 22px; }
  .modal-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 14px; flex-wrap: wrap; }
  .modal-head h2 { margin: 0; font-size: 22px; line-height: 1.25; overflow-wrap: anywhere; }
  .modal-head p { display: flex; flex-wrap: wrap; gap: 0 14px; margin: 3px 0 0; color: var(--text-secondary); }
  video { display: block; width: 100%; aspect-ratio: 16/9; max-height: 60vh; background: var(--bg-stage); }
  .row { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
  .tools { display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 24px 32px; }
  .tools h3 { margin: 0 0 10px; font-size: 16px; }
  .tools .row + .row { margin-top: 8px; }
  .tools input[type=number] { width: 88px; }
  .field { display: flex; align-items: center; justify-content: space-between; gap: 14px; }
  .field input[type=text], .field input[type=number] { width: 130px; }
  .check { display: flex; align-items: center; gap: 10px; }
  .check input { width: 18px; height: 18px; accent-color: var(--text-primary); }
  .toast { position: fixed; bottom: 24px; left: 50%; transform: translateX(-50%); display: none; max-width: calc(100vw - 32px); padding: 11px 17px; border: 1px solid var(--border-strong); border-radius: 11px; background: var(--bg-elevated); font-weight: 500; box-shadow: 0 10px 30px var(--shade); z-index: 50; }

  @media (max-width: 760px) {
    body { display: block; }
    aside { width: auto; height: auto; position: static; padding: 14px 14px 12px; gap: 12px; }
    .status { position: absolute; top: 21px; right: 8px; }
    .stack { flex-direction: row; }
    .stack .btn { flex: 1; }
    .nav-list { flex-direction: row; overflow-x: auto; }
    .nav-item { flex: 0 0 auto; }
    main { padding: 18px 14px 40px; border-radius: 14px 14px 0 0; }
    h1 { flex-basis: 100%; }
    .search { flex: 1 1 200px; }
    .grid { grid-template-columns: repeat(auto-fill, minmax(160px, 1fr)); gap: 18px 12px; }
    .modal-bg { padding: 0; }
    .modal { border-radius: 0; }
    .modal-body { padding: 18px 16px 28px; }
  }
  @media (prefers-reduced-motion: reduce) { * { transition: none !important; } }
</style>
</head>
<body>
<svg width="0" height="0" style="position: absolute" aria-hidden="true">
  <symbol id="star" viewBox="0 0 24 24"><path d="M12 3l2.7 5.8 6.3.7-4.7 4.3 1.3 6.2L12 16.8 6.4 20l1.3-6.2L3 9.5l6.3-.7z"/></symbol>
</svg>
<aside>
  <div class="brand"><!-- icon --><span class="wordmark">Clipz</span></div>
  <div id="daemonStatus" class="status">Replay off</div>
  <div class="stack">
    <button class="btn primary" onclick="saveNow()">Save clip</button>
    <button class="btn" onclick="takeShot()">Take screenshot</button>
  </div>
  <nav class="nav-list" id="navGames" aria-label="Games"></nav>
  <div class="storage">
    <span id="storageText">Storage</span>
    <div class="meter"><i id="storageBar"></i></div>
    <div class="row">
      <button class="btn quiet" onclick="runCleanup()">Clean up</button>
      <button class="btn quiet" onclick="openSettings()">Settings</button>
    </div>
  </div>
</aside>

<main>
  <div class="toolbar">
    <h1 id="heading">All clips</h1>
    <input id="searchBox" class="search" type="text" placeholder="Search clips, games and tags" aria-label="Search clips" oninput="loadClips()">
    <button id="favBtn" class="btn" aria-pressed="false" onclick="toggleFavFilter()"><svg class="star" aria-hidden="true"><use href="#star"/></svg>Favorites</button>
    <button class="btn" onclick="refreshAll()">Refresh</button>
  </div>
  <div id="clipGrid" class="grid"></div>
</main>

<div id="playerModal" class="modal-bg" onclick="if(event.target===this) closeModal()">
  <div class="modal" role="dialog" aria-modal="true" aria-labelledby="mTitle">
    <video id="mVideo" controls preload="metadata"></video>
    <div class="modal-body">
      <div class="modal-head">
        <div>
          <h2 id="mTitle">Clip</h2>
          <p id="mLine"></p>
        </div>
        <div class="row">
          <button id="mFavBtn" class="btn" onclick="toggleClipFav()"><svg class="star" aria-hidden="true"><use href="#star"/></svg><span id="mFavText">Add to favorites</span></button>
          <button class="btn danger" onclick="deleteCurrent()">Delete</button>
          <button id="mClose" class="btn" onclick="closeModal()">Close</button>
        </div>
      </div>
      <div class="tools">
        <section>
          <h3>Trim</h3>
          <div class="row">
            <input id="trimStart" type="number" step="0.1" min="0" value="0" aria-label="Start in seconds">
            <span>to</span>
            <input id="trimEnd" type="number" step="0.1" min="0.5" value="10" aria-label="End in seconds">
            <span>seconds</span>
          </div>
          <div class="row">
            <button class="btn" onclick="setTrimFromVideo('start')">Start here</button>
            <button class="btn" onclick="setTrimFromVideo('end')">End here</button>
            <button class="btn primary" onclick="doTrim(false)">Save trimmed copy</button>
          </div>
        </section>
        <section>
          <h3>Share a smaller copy</h3>
          <div class="row">
            <button class="btn" onclick="doCompress(10)">10 MB</button>
            <button class="btn" onclick="doCompress(25)">25 MB</button>
            <button class="btn" onclick="doCompress(50)">50 MB</button>
            <button class="btn" onclick="doGif()">GIF, 5 seconds</button>
          </div>
        </section>
        <section>
          <h3>Sound</h3>
          <div class="row">
            <button class="btn" onclick="doAudio('mute-mic', 'Removing the microphone')">Remove mic</button>
            <button class="btn" onclick="doAudio('mix', 'Mixing the tracks')">Mix tracks</button>
            <button class="btn" onclick="doAudio('mute-all', 'Muting the clip')">Mute</button>
            <button class="btn" onclick="doAudio('extract-mp3', 'Exporting the sound')">Export MP3</button>
          </div>
        </section>
        <section>
          <h3>Tags</h3>
          <div class="row">
            <input id="mTags" type="text" placeholder="clutch, ranked" aria-label="Tags, separated by commas">
            <button class="btn" onclick="saveClipMeta()">Save tags</button>
          </div>
        </section>
      </div>
    </div>
  </div>
</div>

<div id="settingsModal" class="modal-bg" onclick="if(event.target===this) closeSettings()">
  <div class="modal small" role="dialog" aria-modal="true" aria-labelledby="sTitle">
    <div class="modal-body">
      <div class="modal-head"><h2 id="sTitle">Settings</h2></div>
      <label class="field">Replay length in seconds <input id="cfgReplay" type="number" min="5" max="1800"></label>
      <label class="field">Frames per second <input id="cfgFps" type="number" min="15" max="240"></label>
      <label class="field">Bitrate or quality <input id="cfgQuality" type="text"></label>
      <label class="field">Storage limit in GB <input id="cfgStorage" type="number" step="1" min="1"></label>
      <label class="check"><input id="cfgAutoClip" type="checkbox"> Save highlights automatically</label>
      <label class="check"><input id="cfgOrganize" type="checkbox"> Keep each game in its own folder</label>
      <div class="row">
        <button class="btn primary" onclick="saveSettings()">Save settings</button>
        <button class="btn" onclick="closeSettings()">Cancel</button>
      </div>
    </div>
  </div>
</div>

<div id="toast" class="toast" role="status"></div>

<script>
let activeGame = "";
let favOnly = false;
let currentClip = null;
let cachedConfig = null;
const $ = (id) => document.getElementById(id);

function toast(msg) {
  const el = $("toast");
  el.textContent = msg;
  el.style.display = "block";
  clearTimeout(el._t);
  el._t = setTimeout(() => el.style.display = "none", 3200);
}
window.addEventListener("unhandledrejection", (event) => toast(event.reason?.message || "Something went wrong"));
window.addEventListener("keydown", (event) => { if (event.key === "Escape") { closeModal(); closeSettings(); } });

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function fmtBytes(b) {
  if (!b) return "0 B";
  const u = ["B", "KB", "MB", "GB"]; let i = 0; let v = b;
  while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
  return v.toFixed(v < 10 && i > 1 ? 1 : 0) + " " + u[i];
}

function fmtLength(seconds) {
  const s = Math.max(0, Math.round(seconds || 0));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

function fmtWhen(created) {
  if (!created) return "";
  const d = new Date(created * 1000), now = new Date();
  const days = Math.round((new Date(now.toDateString()) - new Date(d.toDateString())) / 86400000);
  const time = d.toLocaleTimeString([], {hour: "numeric", minute: "2-digit"});
  const day = days === 0 ? "Today" : days === 1 ? "Yesterday"
    : days > 1 && days < 7 ? d.toLocaleDateString([], {weekday: "long"})
    : d.toLocaleDateString([], {month: "short", day: "numeric", ...(d.getFullYear() === now.getFullYear() ? {} : {year: "numeric"})});
  return `${day}, ${time}`;
}

async function api(path, opts = {}) {
  const res = await fetch(path, opts);
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || "Request failed");
  return data;
}

function send(method, path, body) {
  return api(path, {method, headers: {"Content-Type": "application/json"}, body: JSON.stringify(body || {})});
}

function navItem(label, count, game) {
  const b = el("button", "nav-item" + (activeGame === game ? " active" : ""));
  b.append(el("span", "", label), el("span", "", count));
  if (activeGame === game) b.setAttribute("aria-current", "page");
  b.onclick = () => { activeGame = game; refreshAll(); };
  return b;
}

async function refreshAll() {
  const status = await api("/api/status");
  const state = $("daemonStatus");
  state.textContent = status.recorder_running ? "Replay on" : "Replay off";
  state.className = "status" + (status.recorder_running ? " live" : "");
  $("storageText").textContent = `${fmtBytes(status.total_bytes)} of ${status.max_storage_gb} GB used`;
  const share = status.total_bytes / (status.max_storage_gb * 1024 ** 3);
  $("storageBar").style.width = `${Math.min(100, Math.max(0, share * 100 || 0))}%`;
  $("storageBar").className = share > 0.9 ? "full" : "";
  $("heading").textContent = activeGame || "All clips";
  $("navGames").replaceChildren(
    navItem("All clips", status.total_clips, ""),
    ...status.games.map((g) => navItem(g.game, g.count, g.game)),
  );
  await loadClips();
}

function star() {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
  use.setAttribute("href", "#star");
  svg.setAttribute("class", "star"); svg.append(use);
  return svg;
}

function clipCard(c) {
  const card = el("button", "card");
  card.title = c.filename;
  card.onclick = () => openClip(c);
  const thumb = el("span", "thumb");
  if (c.thumbnail_path) {
    const img = el("img");
    img.src = `/api/thumb/${c.id}`; img.loading = "lazy"; img.alt = "";
    thumb.append(img);
  }
  if (c.edit) thumb.append(el("span", "badge edit", c.edit));
  thumb.append(el("span", "badge length", fmtLength(c.duration_sec)));
  if (c.favorite) {
    const kept = el("span", "kept");
    kept.setAttribute("role", "img"); kept.setAttribute("aria-label", "Favorite");
    kept.append(star());
    thumb.append(kept);
  }
  const line = el("span", "card-line");
  line.append(el("span", "", c.game), el("span", "", fmtWhen(c.created_at)));
  card.append(thumb, el("span", "card-title", c.title), line);
  return card;
}

async function loadClips() {
  const q = encodeURIComponent($("searchBox").value || "");
  const data = await api(`/api/clips?game=${encodeURIComponent(activeGame)}&search=${q}&favorites=${favOnly ? 1 : 0}`);
  const grid = $("clipGrid");
  if (data.clips.length) { grid.replaceChildren(...data.clips.map(clipCard)); return; }
  grid.replaceChildren(el("p", "empty", $("searchBox").value ? "No clips match that search."
    : favOnly ? "No favorites yet. Open a clip and choose the star to keep it safe from storage clean-up."
    : "No clips yet. Press your hotkey in a game, or choose Save clip."));
}

function toggleFavFilter() {
  favOnly = !favOnly;
  $("favBtn").className = "btn" + (favOnly ? " on" : "");
  $("favBtn").setAttribute("aria-pressed", favOnly);
  loadClips();
}

function showFavorite() {
  $("mFavBtn").className = "btn" + (currentClip.favorite ? " starred" : "");
  $("mFavText").textContent = currentClip.favorite ? "Remove from favorites" : "Add to favorites";
}

function openClip(c) {
  currentClip = c;
  $("mTitle").textContent = c.title;
  const facts = [c.game, fmtWhen(c.created_at), `${c.width}×${c.height}`, fmtBytes(c.size_bytes)];
  $("mLine").replaceChildren(...facts.filter(Boolean).map((fact) => el("span", "", fact)));
  showFavorite();
  $("mTags").value = c.tags || "";
  $("trimStart").value = "0";
  $("trimEnd").value = Math.max(1, (c.duration_sec || 10)).toFixed(1);
  $("mVideo").src = `/api/media/${c.id}`;
  $("playerModal").classList.add("open");
  $("mClose").focus();
}

function closeModal() {
  const v = $("mVideo");
  v.pause(); v.removeAttribute("src"); v.load();
  $("playerModal").classList.remove("open");
}

function setTrimFromVideo(which) {
  $(which === "start" ? "trimStart" : "trimEnd").value = $("mVideo").currentTime.toFixed(1);
}

async function toggleClipFav() {
  if (!currentClip) return;
  const fav = !currentClip.favorite;
  await send("PATCH", `/api/clips/${currentClip.id}`, {favorite: fav});
  currentClip.favorite = fav ? 1 : 0;
  showFavorite();
  toast(fav ? "Added to favorites. Clean-up will never delete it." : "Removed from favorites");
  refreshAll();
}

async function saveClipMeta() {
  if (!currentClip) return;
  await send("PATCH", `/api/clips/${currentClip.id}`, {tags: $("mTags").value});
  toast("Tags saved");
  refreshAll();
}

async function deleteCurrent() {
  if (!currentClip || !confirm("Delete this clip from your computer? This can't be undone.")) return;
  await api(`/api/clips/${currentClip.id}`, {method: "DELETE"});
  closeModal();
  toast("Clip deleted");
  refreshAll();
}

async function doTrim(accurate) {
  if (!currentClip) return;
  toast("Trimming");
  await send("POST", `/api/clips/${currentClip.id}/trim`,
    {start: parseFloat($("trimStart").value), end: parseFloat($("trimEnd").value), accurate});
  toast("Trimmed copy saved");
  refreshAll();
}

async function doCompress(mb) {
  if (!currentClip) return;
  toast(`Making a copy under ${mb} MB`);
  await send("POST", `/api/clips/${currentClip.id}/compress`, {target_mb: mb});
  toast(`Copy under ${mb} MB saved`);
  refreshAll();
}

async function doAudio(mode, doing) {
  if (!currentClip) return;
  toast(doing);
  await send("POST", `/api/clips/${currentClip.id}/audio`, {mode});
  toast("Saved as a new file");
  refreshAll();
}

async function doGif() {
  if (!currentClip) return;
  const start = parseFloat($("trimStart").value) || 0;
  const end = Math.min(start + 5, parseFloat($("trimEnd").value) || (start + 5));
  toast("Making the GIF");
  await send("POST", `/api/clips/${currentClip.id}/gif`, {start, end});
  toast("GIF saved next to the clip");
}

async function saveNow() {
  const before = (await api("/api/status")).newest_clip;
  await send("POST", "/api/actions/save");
  toast("Saving the clip");
  for (let i = 0; i < 24; i++) {  // the recorder needs a moment to write it
    await new Promise((resolve) => setTimeout(resolve, 500));
    if ((await api("/api/status")).newest_clip !== before) { toast("Clip saved"); return refreshAll(); }
  }
  toast("This is taking longer than usual. The clip shows up here once it's written.");
}

async function takeShot() {
  await send("POST", "/api/actions/screenshot");
  toast("Screenshot saved");
}

async function runCleanup() {
  const res = await send("POST", "/api/actions/cleanup");
  toast(res.removed === 0 ? "Nothing to clean up" : res.removed === 1 ? "Deleted 1 old clip" : `Deleted ${res.removed} old clips`);
  refreshAll();
}

async function openSettings() {
  cachedConfig = await api("/api/config");
  $("cfgReplay").value = cachedConfig.recorder.replay_seconds;
  $("cfgFps").value = cachedConfig.recorder.fps;
  $("cfgQuality").value = cachedConfig.recorder.quality;
  $("cfgStorage").value = cachedConfig.general.max_storage_gb;
  $("cfgAutoClip").checked = !!cachedConfig.autoclip.enabled;
  $("cfgOrganize").checked = !!cachedConfig.general.organize_by_game;
  $("settingsModal").classList.add("open");
  $("cfgReplay").focus();
}

function closeSettings() { $("settingsModal").classList.remove("open"); }

async function saveSettings() {
  cachedConfig.recorder.replay_seconds = parseInt($("cfgReplay").value, 10) || 60;
  cachedConfig.recorder.fps = parseInt($("cfgFps").value, 10) || 60;
  cachedConfig.recorder.quality = $("cfgQuality").value || "20000";
  cachedConfig.general.max_storage_gb = parseFloat($("cfgStorage").value) || 50;
  cachedConfig.autoclip.enabled = $("cfgAutoClip").checked;
  cachedConfig.general.organize_by_game = $("cfgOrganize").checked;
  await send("POST", "/api/config", cachedConfig);
  closeSettings();
  toast("Settings saved. Recording changes apply the next time the replay buffer starts.");
  refreshAll();
}

refreshAll();
</script>
</body>
</html>
"""

_COLORS = " ".join(f"--{name.replace('_', '-')}: {value};" for name, value in PALETTE.items())
UI_HTML = _PAGE.replace("/* palette */", _COLORS).replace("<!-- icon -->", CLIPZ_ICON_SVG.strip())


def _for_display(clip: dict[str, Any]) -> dict[str, Any]:
    """The library row plus the headline and edit label. The page writes the game underneath, so the title needn't."""
    return {**clip, "title": catalog.title_of(clip, game_known=True), "edit": catalog.edit_label(clip)}


class _LocalServer(ThreadingHTTPServer):
    def server_bind(self) -> None:
        """Skips looking up this computer's name: macOS would ask if Clipz may "find devices on local networks"."""
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = str(self.server_address[0]), int(self.server_address[1])


def create_ui_server(
    host: str = "127.0.0.1",
    port: int = 7420,
    *,
    db: ClipDatabase | None = None,
    cfg_path: Path | None = None,
) -> ThreadingHTTPServer:
    """Create the local HTTP server for the clip library page and its tools."""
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

            if path == "/icon.svg":
                raw = CLIPZ_ICON_SVG.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "image/svg+xml")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return

            if path.startswith("/fonts/"):
                fonts = {font.name: font for font in _FONT_DIR.glob("*.ttf")}
                self._serve_file(fonts.get(path.removeprefix("/fonts/"), _FONT_DIR / "missing"))
                return

            if path == "/api/status":
                cfg = load_config(cfg_path)
                games = database.list_games()
                newest = database.list_clips(limit=1)
                self._send_json(
                    200,
                    {
                        "recorder_running": read_recorder_pid() is not None,
                        "total_bytes": database.total_storage_bytes(),
                        "max_storage_gb": cfg["general"]["max_storage_gb"],
                        "total_clips": sum(int(g["count"]) for g in games),
                        "games": games,
                        "newest_clip": newest[0]["id"] if newest else None,
                    },
                )
                return

            if path == "/api/clips":
                game = (qs.get("game") or [""])[0] or None
                search = (qs.get("search") or [""])[0] or None
                favs = (qs.get("favorites") or ["0"])[0] == "1"
                clips = database.list_clips(game=game, search=search, favorites_only=favs)
                self._send_json(200, {"clips": [_for_display(clip) for clip in clips]})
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
                        self._send_json(409, {"error": "The replay buffer is off. Open the Clipz app, or run: clipz daemon"})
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

    return _LocalServer((host, port), Handler)
