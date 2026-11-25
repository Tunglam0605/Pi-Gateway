#!/usr/bin/env python3
"""B300 Gateway WebUI control plane.

This process deliberately has no serial dependency.  It uses the same safe
configuration backend and never opens a physical UART or a virtual serial port.
"""

from __future__ import annotations

import argparse
import difflib
import hmac
import json
import os
import secrets
import subprocess
import threading
import time
import zlib
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs, urlparse

from gateway.config import normalize_config, validate_config
from tools.gconfig_backend import GconfigBackend
from tools.control_socket import request_json
from tools.firmware_library_lock import firmware_library_lock
from tools.uart import APP_BASE_ADDRESS, extract_manifest, load_image


WEB_ASSETS_DIR = Path(__file__).resolve().parent / "web-assets"
WEB_ASSETS = {
    "company-logo-light.jpg": "image/jpeg",
    "company-logo.png": "image/png",
}


LOGIN_PAGE = r"""<!doctype html>
<html lang="vi">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Đăng nhập · B300 Gateway</title>
<style>
:root { color-scheme: dark; --bg:#111827; --panel:#1e293b; --border:#334155; --text:#f8fafc; --muted:#94a3b8; --accent:#10b981; --danger:#f87171; }
* { box-sizing:border-box; }
body { min-height:100vh; margin:0; display:grid; place-items:center; padding:24px; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif; color:var(--text); background:radial-gradient(circle at top right,#164e63 0,transparent 38%),var(--bg); }
.login-card { width:min(100%,400px); background:var(--panel); border:1px solid var(--border); border-radius:14px; padding:32px; box-shadow:0 18px 50px rgba(0,0,0,.35); }
.logo { width:174px; height:54px; display:block; object-fit:contain; object-position:left center; margin:0 0 28px; }
h1 { margin:0 0 8px; font-size:24px; } p { color:var(--muted); line-height:1.5; margin:0 0 24px; }
label { display:block; margin-bottom:8px; font-size:14px; font-weight:700; }
input { width:100%; min-height:44px; border:1px solid var(--border); border-radius:8px; padding:10px 12px; color:var(--text); background:#0f172a; font:inherit; }
input:focus { outline:3px solid rgba(16,185,129,.3); border-color:var(--accent); }
button { width:100%; min-height:44px; margin-top:16px; border:0; border-radius:8px; color:#fff; background:var(--accent); cursor:pointer; font:700 15px inherit; }
button:hover { filter:brightness(1.08); } button:disabled { opacity:.6; cursor:wait; }
#error { min-height:20px; margin-top:14px; color:var(--danger); font-size:13px; } .hint { margin-top:20px; font-size:12px; }
</style>
</head>
<body>
<main class="login-card" aria-labelledby="loginTitle">
  <img class="logo" src="/assets/company-logo.png" alt="AUBOT">
  <h1 id="loginTitle">B300 Gateway</h1>
  <p>Đăng nhập để quản lý gateway, OTA và cấu hình kết nối STM32.</p>
  <form id="loginForm">
    <label for="token">Mã truy cập</label>
    <input id="token" name="token" type="password" autocomplete="current-password" required autofocus>
    <button id="loginButton" type="submit">Đăng nhập</button>
    <div id="error" role="alert" aria-live="polite"></div>
  </form>
  <p class="hint">Không lưu mã truy cập trong trình duyệt. Phiên đăng nhập tự hết hạn.</p>
</main>
<script>
document.getElementById('loginForm').addEventListener('submit', async event => {
  event.preventDefault();
  const token = document.getElementById('token').value;
  const button = document.getElementById('loginButton');
  const error = document.getElementById('error');
  error.textContent = ''; button.disabled = true;
  try {
    const response = await fetch('/api/auth/login', { method:'POST', credentials:'same-origin', headers:{'Content-Type':'application/json'}, body:JSON.stringify({token}) });
    const body = await response.json();
    if (!response.ok) throw new Error(body.error || 'Đăng nhập thất bại');
    window.location.replace('/');
  } catch (err) {
    error.textContent = err.message;
    document.getElementById('token').value = '';
    document.getElementById('token').focus();
  } finally { button.disabled = false; }
});
</script>
</body>
</html>"""


PAGE = r"""<!doctype html>
<html lang="vi" data-theme="dark">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>WebUI Gateway B300</title>
<style>
/* ===================================================================
   B300 DESIGN SYSTEM — áp dụng từ ESP32_UI_RULES.md
   =================================================================== */

/* ── Theme variables ───────────────────────────────────────────── */
[data-theme="dark"] {
  color-scheme: dark;
  --bg: #111827;
  --panel: #1e293b;
  --panel-alt: #1a2332;
  --border: #334155;
  --text: #e2e8f0;
  --text-strong: #f8fafc;
  --muted: #94a3b8;
  --accent: #10b981;
  --accent-hover: #34d399;
  --danger: #ef4444;
  --danger-hover: #f87171;
  --input-bg: #0f172a;
  --shadow: rgba(0,0,0,0.4);
}
[data-theme="light"] {
  color-scheme: light;
  --bg: #f3f7fb;
  --panel: #ffffff;
  --panel-alt: #f8fafc;
  --border: #d7e2ee;
  --text: #1e293b;
  --text-strong: #0f172a;
  --muted: #64748b;
  --accent: #059669;
  --accent-hover: #047857;
  --danger: #dc2626;
  --danger-hover: #b91c1c;
  --input-bg: #ffffff;
  --shadow: rgba(0,0,0,0.08);
}

/* ── Reset & base ──────────────────────────────────────────────── */
* { margin: 0; padding: 0; box-sizing: border-box; }
html, body { height: 100%; overflow: hidden; }
body {
  font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
  background: var(--bg);
  color: var(--text);
  display: flex;
  min-height: 100vh;
}

/* ── Sidebar ───────────────────────────────────────────────────── */
.sidebar {
  width: 220px;
  height: 100vh;
  overflow-y: auto;
  background: var(--panel);
  border-right: 1px solid var(--border);
  padding: 20px 16px;
  display: flex;
  flex-direction: column;
  flex-shrink: 0;
}
.brand-lockup { margin-bottom: 20px; }
.brand-logo { display: block; width: 164px; max-width: 100%; height: 48px; object-fit: contain; object-position: left center; margin-bottom: 10px; }
.brand { font-size: 18px; font-weight: 800; color: var(--text-strong); margin-bottom: 4px; }
.brand-sub { font-size: 12px; color: var(--muted); }
.sidebar-info {
  background: var(--panel-alt);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 12px;
  font-size: 13px;
  font-weight: 600;
  line-height: 1.5;
  margin-bottom: auto;
  cursor: default;
  transition: all .25s ease;
}
.sidebar-info:hover {
  border-color: var(--accent);
  box-shadow: 0 4px 16px rgba(16,185,129,0.1);
  transform: translateY(-2px);
}
.sidebar-info small { font-weight: 400; color: var(--muted); font-size: 11px; display: block; margin-top: 6px; }

/* Nav */
.nav { display: flex; flex-direction: column; gap: 2px; margin: 16px 0; }
.nav button {
  background: transparent;
  border: none;
  border-radius: 6px;
  padding: 10px 12px;
  text-align: left; display: flex; align-items: center; gap: 9px;
  font-size: 14px;
  font-weight: 600;
  color: var(--muted);
  cursor: pointer;
  transition: all .2s ease;
}
.nav button:hover { background: var(--panel-alt); color: var(--text); }
.nav button.active { background: color-mix(in srgb, var(--accent) 20%, transparent); color: var(--accent); }
.nav-icon { width: 17px; height: 17px; flex: 0 0 17px; stroke: currentColor; stroke-width: 1.9; fill: none; stroke-linecap: round; stroke-linejoin: round; }
.nav .notification-count { margin-left: auto; }

/* ── Main ──────────────────────────────────────────────────────── */
.main {
  flex: 1;
  height: 100vh;
  padding: 28px 32px;
  min-width: 0;
  min-height: 0;
  overflow-y: auto;
  overflow-x: hidden;
  display: flex;
  flex-direction: column;
}
.page-header { margin-bottom: 24px; }
.page-header h1 { font-size: 22px; font-weight: 700; color: var(--text-strong); }
.page-header p { color: var(--muted); font-size: 14px; margin-top: 4px; }

/* Tabs */
.page-tabs { display: flex; align-items: stretch; gap: 4px; min-height: 48px; border-bottom: 1px solid var(--border); margin-bottom: 16px; }
.page-tab {
  background: transparent; border: none;
  border-bottom: 2px solid transparent;
  color: var(--muted); min-height: 48px; padding: 0 14px;
  display: inline-flex; align-items: center;
  cursor: pointer; font-size: 13px; font-weight: 700;
}
.page-tab:hover { color: var(--text-strong); }
.page-tab.active { color: var(--accent); border-bottom-color: var(--accent); }
#notice:empty { display: none; }
.page-view { display: none; min-height: 0; }
.page-view.active { display: block; flex: 1; }
/* YAML remains an internal, validated configuration format; it is not an operator page. */
[data-page="yaml"], #yaml { display: none !important; }

/* ── Overview dashboard ────────────────────────────────────────── */
.overview-grid {
  display: grid;
  grid-template-columns: repeat(12, minmax(0, 1fr));
  gap: 14px;
  margin-bottom: 20px;
}
.stat-card {
  background: var(--panel);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 17px 18px;
  min-height: 112px;
  grid-column: span 3;
  transition: all .25s ease;
  cursor: default;
}
.stat-card:hover {
  transform: translateY(-3px);
  box-shadow: 0 8px 25px rgba(16,185,129,0.15);
  border-color: var(--accent);
}
.stat-card label { display: block; color: var(--muted); font-size: 11px; text-transform: uppercase; letter-spacing: 0.72px; margin-bottom: 10px; }
.stat-card .value { font-size: 20px; line-height: 1.28; font-weight: 750; color: var(--text); overflow-wrap: anywhere; }
.stat-card-firmware { grid-column: span 6; min-height: 126px; }
.stat-card-firmware .value { font-size: 25px; letter-spacing: -0.02em; }
.stat-card-empty { grid-column: span 6; min-height: 112px; }
.stat-card-ota-state { grid-column: span 9; min-height: 112px; }
.stat-card .ota-state-value { font-size: 14px; font-weight: 600; line-height: 1.5; }
.stat-card-clients { grid-column: span 12; min-height: 98px; }
.client-list { display: flex; flex-wrap: wrap; gap: 8px; }
.client-chip { display: inline-flex; align-items: center; gap: 7px; max-width: 100%; padding: 7px 10px; border: 1px solid var(--border); border-radius: 999px; background: var(--panel-alt); color: var(--text); font-size: 13px; font-weight: 650; }
.client-chip::before { content: ''; width: 7px; height: 7px; flex: 0 0 auto; border-radius: 50%; background: var(--accent); box-shadow: 0 0 0 3px color-mix(in srgb, var(--accent) 14%, transparent); }
.client-chip code { color: var(--accent); font: inherit; }
.client-chip small { color: var(--muted); font-weight: 500; overflow-wrap: anywhere; }
#laserOtaCard { min-height: 0; padding: 10px 14px; }
.laser-ota-heading { display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 10px; }
.laser-ota-heading h3 { margin: 0; font-size: 14px; }
.laser-ota-heading .muted { overflow-wrap: anywhere; font-size: 13px; }
.laser-ota-nodes:not(:empty) { margin-top: 8px; }
.laser-chip { padding: 3px 8px; font-variant-numeric: tabular-nums; }
.laser-chip::before { background: var(--muted); box-shadow: none; }
.laser-chip[data-state="complete"]::before { background: var(--accent); }
.laser-chip[data-state="failed"]::before { background: var(--danger); }
.firmware-meta { display: block; margin-top: 7px; color: var(--muted); font-size: 13px; font-weight: 500; letter-spacing: 0; line-height: 1.4; overflow-wrap: anywhere; }
.phase-badge { display: inline-flex; align-items: center; min-height: 30px; padding: 4px 10px; border-radius: 999px; background: var(--panel-alt); border: 1px solid var(--border); color: var(--text); font-size: 14px; font-weight: 700; letter-spacing: .02em; }
.phase-complete { color: var(--accent); border-color: color-mix(in srgb, var(--accent) 38%, var(--border)); background: color-mix(in srgb, var(--accent) 10%, var(--panel)); }
.phase-wait { color: #b7791f; border-color: color-mix(in srgb, #d69e2e 40%, var(--border)); background: color-mix(in srgb, #d69e2e 10%, var(--panel)); }
.phase-active { color: #2563eb; border-color: color-mix(in srgb, #3b82f6 40%, var(--border)); background: color-mix(in srgb, #3b82f6 10%, var(--panel)); }
.session-controls { margin-top: auto; padding-top: 12px; }
.sidebar-logout { display: block; width: 100%; padding: 8px 10px; border: 0; border-radius: 6px; color: var(--muted); background: transparent; font: 600 12px inherit; text-align: center; cursor: pointer; }
.sidebar-logout:hover { color: var(--text); background: var(--panel-alt); }
.sidebar-quick-controls { display: flex; justify-content: center; gap: 10px; margin-bottom: 8px; }
.sidebar-quick-controls .btn { margin: 0; }
/* Status is refreshed automatically; do not occupy the sidebar with a manual reload. */
button[onclick="loadAll()"] { display: none; }
button[onclick="logout()"] { width: 100%; padding: 8px 10px; border: 0; border-radius: 6px; color: var(--muted); background: transparent; font-size: 12px; font-weight: 600; }
button[onclick="logout()"]:hover { color: var(--text); background: var(--panel-alt); border-color: transparent; }

/* ── Card ──────────────────────────────────────────────────────── */
.card { background: var(--panel); border: 1px solid var(--border); border-radius: 8px; padding: 1rem; margin: 1rem 0; }

/* ── OTA library ───────────────────────────────────────────────── */
.ota-library-grid { display: grid; grid-template-columns: minmax(0, 5fr) minmax(0, 7fr); gap: 12px; }
.ota-library-panel { min-width: 0; border: 1px solid var(--border); border-radius: 10px; background: var(--panel-alt); overflow: hidden; }
.ota-library-panel > header { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 14px 16px; border-bottom: 1px solid var(--border); }
.ota-library-panel h3 { margin: 0; font-size: 14px; letter-spacing: .03em; }
.ota-library-path { display: block; padding: 10px 16px; color: var(--muted); font: 12px/1.45 ui-monospace, SFMono-Regular, Consolas, monospace; overflow-wrap: anywhere; }
.ota-library-list { display: grid; gap: 8px; padding: 0 12px 12px; }
.ota-library-item { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 12px; border: 1px solid var(--border); border-radius: 8px; background: var(--panel); }
.ota-library-item-main { min-width: 0; flex: 1; }
.ota-library-item-end { display: flex; flex: 0 0 auto; align-items: center; gap: 8px; margin-left: auto; }
.ota-library-item b { display: block; font-size: 13px; overflow-wrap: anywhere; }
.ota-library-item small { display: block; margin-top: 4px; color: var(--muted); font-size: 12px; overflow-wrap: anywhere; }
.ota-library-version { padding: 4px 8px; border: 1px solid color-mix(in srgb, var(--accent) 45%, var(--border)); border-radius: 999px; color: var(--text); background: color-mix(in srgb, var(--accent) 14%, var(--panel)); font-size: 12px; font-weight: 700; font-variant-numeric: tabular-nums; line-height: 1.2; white-space: nowrap; }
.ota-library-empty { padding: 18px 16px; color: var(--muted); font-size: 13px; }
.ota-library-note { margin: 0 0 12px; padding: 10px 12px; border: 1px solid var(--border); border-radius: 8px; color: var(--muted); font-size: 13px; line-height: 1.45; }
.ota-library-note.warning { color: #b7791f; border-color: color-mix(in srgb, #d69e2e 45%, var(--border)); background: color-mix(in srgb, #d69e2e 8%, var(--panel)); }
.ota-library-panel-wide { grid-column: 1 / -1; }
.ota-upload-controls { display: flex; align-items: end; gap: 8px 10px; padding: 10px 16px 8px; flex-wrap: wrap; }
.ota-upload-field { min-width: min(100%, 360px); flex: 1; }
.ota-upload-field label { display: block; margin-bottom: 5px; color: var(--text); font-size: 13px; font-weight: 700; }
.ota-upload-field input { width: 100%; min-height: 44px; }
.ota-upload-controls .btn { min-height: 44px; }
.ota-upload-help, .ota-upload-status { display: block; width: 100%; color: var(--muted); font-size: 12px; line-height: 1.45; }
.ota-upload-status.bad { color: var(--danger); }
.ota-upload-list:empty { display: none; }

/* ── Buttons ───────────────────────────────────────────────────── */
.btn {
  display: inline-flex; align-items: center; gap: 6px;
  padding: 8px 18px; border-radius: 6px;
  font-size: 13px; font-weight: 600; cursor: pointer; border: none;
  transition: all .2s ease;
}
.btn-primary { background: var(--accent); color: #fff; }
.btn-primary:hover { background: var(--accent-hover); transform: translateY(-2px); box-shadow: 0 4px 14px rgba(16,185,129,0.35); }
.btn-primary:disabled { opacity: .5; cursor: not-allowed; transform: none; box-shadow: none; }
.btn-danger { background: var(--danger); color: #fff; }
.btn-danger:hover { background: var(--danger-hover); transform: translateY(-2px); box-shadow: 0 4px 14px rgba(239,68,68,0.35); }
.btn-secondary { background: var(--panel-alt); border: 1px solid var(--border); color: var(--text); }
.btn-secondary:hover { border-color: var(--accent); }
.btn-sm { padding: 4px 12px; font-size: 12px; }
.btn-outline { background: transparent; border: 1px solid var(--border); color: var(--text); }
.btn[hidden] { display: none; }
.btn-outline:hover { border-color: var(--accent); color: var(--accent); }

/* ── Form fields ───────────────────────────────────────────────── */
.form-row {
  display: grid;
  grid-template-columns: 170px minmax(260px, 1fr);
  align-items: center;
  gap: 8px;
  margin: .5rem 0;
  max-width: 760px;
}
.form-row label { color: var(--muted); font-size: 12px; font-weight: 600; text-transform: uppercase; letter-spacing: 0.5px; }
input, select, textarea {
  font-family: inherit;
  padding: 10px 12px;
  background: var(--input-bg);
  border: 1px solid var(--border);
  border-radius: 6px;
  color: var(--text);
  font-size: 14px;
  outline: none;
  transition: border .2s ease, box-shadow .2s ease;
}
input:focus, select:focus, textarea:focus {
  border-color: var(--accent);
  box-shadow: 0 0 0 3px rgba(16,185,129,0.15);
}
textarea { font-family: 'SF Mono', 'Consolas', 'Courier New', monospace; font-size: 13px; }
select { appearance: auto; }

/* ── Channel block ─────────────────────────────────────────────── */
.channel-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: .75rem; margin: .6rem 0; max-width: 1100px; }
.channel-block { border: 1px solid var(--border); border-radius: 6px; padding: .75rem; }
.channel-block b { display: block; margin-bottom: 4px; }
.channel-block code { color: var(--accent); }
.gateway-config-grid { display: grid; grid-template-columns: minmax(500px, 2fr) minmax(320px, 1fr); gap: 1.25rem; align-items: start; }
.gateway-channel-panel { border-left: 1px solid var(--border); padding-left: 1.25rem; }
.gateway-channel-panel h3 { margin: 0 0 .75rem; font-size: 14px; color: var(--muted); text-transform: uppercase; letter-spacing: .5px; }
.gateway-channel-panel .channel-grid { grid-template-columns: 1fr; margin: 0; max-width: none; }

/* ── YAML side-by-side diff ────────────────────────────────────── */
.yaml-diff-panel { margin: 14px 0; }
.yaml-diff-toolbar { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 8px; }
.yaml-diff-toolbar h3 { font-size: 15px; color: var(--text-strong); }
.yaml-diff-grid { display: grid; grid-template-columns: minmax(0, 1fr); }
.yaml-diff-column { min-width: 0; border: 1px solid var(--border); border-radius: 7px; overflow: hidden; }
.yaml-diff-heading { padding: 9px 12px; background: var(--panel-alt); border-bottom: 1px solid var(--border); font-size: 13px; font-weight: 700; }
.yaml-diff-code { margin: 0; max-height: 520px; overflow: auto; padding: 8px 0; background: var(--input-bg); font: 12px/1.55 Consolas, 'Courier New', monospace; white-space: pre; }
.yaml-diff-line { display: block; min-height: 19px; padding: 0 12px; }
.yaml-diff-line .diff-number { display: inline-block; width: 42px; color: var(--muted); user-select: none; }
.yaml-diff-line.diff-removed { background: color-mix(in srgb, var(--danger) 20%, transparent); }
.yaml-diff-line.diff-added { background: color-mix(in srgb, var(--accent) 20%, transparent); }
.yaml-diff-line.diff-empty { color: transparent; }

/* ── Priority guide ────────────────────────────────────────────── */
.module-config-grid { display: grid; grid-template-columns: minmax(460px, 1.55fr) minmax(280px, .85fr); gap: 1.25rem; align-items: start; }
.module-registration-form { min-width: 0; }
.module-registration-form .form-row { max-width: none; }
.module-registration-form details { max-width: none !important; }
.module-subtabs { display: flex; gap: 6px; margin: 1rem 0 1.15rem; border-bottom: 1px solid var(--border); }
.module-subtab { padding: 9px 12px; border: 0; border-bottom: 2px solid transparent; background: transparent; color: var(--muted); font: 700 13px inherit; cursor: pointer; }
.module-subtab.active { color: var(--accent); border-bottom-color: var(--accent); }
.module-subview { display: none; }
.module-subview.active { display: block; }
.priority-guide { background: var(--bg); border: 1px solid var(--border); border-radius: 6px; padding: 1rem; margin: 0; max-width: none; position: sticky; top: 1rem; }
.priority-guide b { color: var(--text-strong); display: block; font-size: 15px; }
.priority-guide ol { margin: .45rem 0 .1rem 1.25rem; padding: 0; }

/* ── Operator notifications ───────────────────────────────────── */
.notification-center { margin-top: .75rem; border-top: 1px solid var(--border); padding-top: .65rem; }
.notification-center summary { display: flex; align-items: center; justify-content: space-between; gap: .5rem; cursor: pointer; color: var(--muted); font-size: 12px; font-weight: 700; list-style: none; }
.notification-center summary::-webkit-details-marker { display: none; }
.notification-center summary::before { content: '▸'; margin-right: .35rem; }
.notification-center[open] summary::before { content: '▾'; }
.notification-count { min-width: 20px; padding: 1px 6px; border-radius: 999px; background: var(--panel-alt); color: var(--text); text-align: center; }
.notification-list { max-height: none; overflow: visible; margin-top: .55rem; border: 1px solid var(--border); border-radius: 6px; background: var(--input-bg); }
.notification-item { padding: .55rem .65rem; border-top: 1px solid var(--border); font-size: 12px; line-height: 1.4; }
.notification-item:first-child { border-top: 0; }
.notification-item time { display: block; margin-bottom: 2px; color: var(--muted); font-size: 11px; }
.notification-item.error { border-left: 3px solid var(--danger); }
.notification-empty { padding: .65rem; color: var(--muted); font-size: 12px; }
.toast-host { position: fixed; top: 18px; right: 18px; z-index: 1000; width: min(390px, calc(100vw - 36px)); display: grid; gap: 8px; pointer-events: none; }
.toast { display: grid; grid-template-columns: 1fr auto; gap: 10px; align-items: start; padding: 12px 14px; background: var(--panel); color: var(--text); border: 1px solid var(--border); border-left: 4px solid var(--accent); border-radius: 8px; box-shadow: 0 12px 30px rgba(0,0,0,.18); font-size: 14px; line-height: 1.4; pointer-events: auto; animation: toast-in .18s ease-out; }
.toast.error { border-left-color: var(--danger); }
.toast time { color: var(--muted); font-size: 11px; white-space: nowrap; }
@keyframes toast-in { from { opacity: 0; transform: translateY(-8px); } to { opacity: 1; transform: translateY(0); } }

/* ── Confirmation dialog ─────────────────────────────────────── */
.confirmation-modal { position: fixed; inset: 0; z-index: 1100; display: grid; place-items: center; padding: 20px; background: rgba(15, 23, 42, .56); backdrop-filter: blur(4px); }
.confirmation-modal[hidden] { display: none; }
.confirmation-dialog { width: min(520px, 100%); background: var(--panel); color: var(--text); border: 1px solid var(--border); border-radius: 12px; box-shadow: 0 22px 60px rgba(0,0,0,.35); padding: 22px; }
.confirmation-dialog h2 { margin: 0 0 .7rem; color: var(--text-strong); font-size: 20px; }
.confirmation-dialog p { margin: 0; color: var(--muted); line-height: 1.55; }
.confirmation-actions { display: flex; justify-content: flex-end; gap: 8px; margin-top: 1.4rem; }

/* ── Table ─────────────────────────────────────────────────────── */
.table-wrap { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; }
th {
  background: var(--panel-alt);
  color: var(--muted); font-weight: 600; font-size: 11px;
  text-transform: uppercase; letter-spacing: .6px;
  padding: 12px 14px; text-align: left;
  position: sticky; top: 0;
}
td { padding: 12px 14px; border-top: 1px solid var(--border); font-size: 14px; }
tr:hover td { background: rgba(128,128,128,0.04); }

/* ── Badge ─────────────────────────────────────────────────────── */
.badge {
  display: inline-flex; align-items: center; gap: 6px; min-height: 28px;
  padding: 0 10px; border: 1px solid currentColor; border-radius: 999px;
  font-size: 11px; font-weight: 750; letter-spacing: .07em;
  line-height: 1; text-transform: uppercase; white-space: nowrap;
}
.badge::before { content: ''; width: 6px; height: 6px; border-radius: 50%; background: currentColor; flex: 0 0 auto; }
.badge-ok { background: color-mix(in srgb, var(--accent) 12%, var(--panel)); color: var(--accent); }
.badge-bad { background: color-mix(in srgb, var(--danger) 12%, var(--panel)); color: var(--danger); }
.state-toggle { border: 0; cursor: pointer; font: inherit; }
.state-toggle:hover { filter: brightness(1.12); outline: 1px solid currentColor; }

/* ── Progress ──────────────────────────────────────────────────── */
.progress { height: 8px; background: var(--bg); border-radius: 999px; overflow: hidden; margin: .45rem 0; }
.progress > span { display: block; height: 100%; background: var(--accent); transition: width .25s ease; }

/* ── Log ───────────────────────────────────────────────────────── */
.log-list { font-family: 'SF Mono', 'Consolas', 'Courier New', monospace; font-size: 13px; background: var(--bg); padding: .65rem; border-radius: 6px; max-height: 130px; overflow: auto; }

/* ── Utilities ─────────────────────────────────────────────────── */
.ok { color: var(--accent); }
.bad { color: var(--danger); }
.muted { color: var(--muted); }
code { color: #a9d6ff; }
summary { cursor: pointer; font-weight: 600; }
.details-note { margin: .5rem 0; padding: .75rem; background: var(--bg); border-radius: 6px; font-size: 13px; line-height: 1.6; }

/* ── Responsive ────────────────────────────────────────────────── */
@media (max-width: 900px) {
  html, body { height: auto; overflow: auto; }
  body { flex-direction: column; }
  .sidebar { width: 100%; height: auto; overflow: visible; }
  .main { height: auto; overflow: visible; padding: 20px; }
  .overview-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .stat-card, .stat-card-firmware, .stat-card-ota-state { grid-column: span 1; }
  .stat-card-clients { grid-column: span 2; }
  .stat-card-empty { grid-column: span 2; }
  .form-row { grid-template-columns: 1fr; }
  .channel-grid { grid-template-columns: 1fr; }
  .gateway-config-grid { grid-template-columns: 1fr; }
  .module-config-grid { grid-template-columns: 1fr; }
  .ota-library-grid { grid-template-columns: 1fr; }
  .module-subtabs { overflow-x: auto; }
  .priority-guide { position: static; }
  .gateway-channel-panel { border-left: 0; border-top: 1px solid var(--border); padding: 1rem 0 0; }
}
@media (max-width: 520px) {
  .overview-grid { grid-template-columns: 1fr; }
  .ota-library-item { align-items: stretch; flex-direction: column; }
  .ota-library-item-end { width: 100%; justify-content: space-between; }
  .ota-upload-controls { align-items: stretch; flex-direction: column; }
  .ota-upload-controls .btn { justify-content: center; width: 100%; }
  .stat-card, .stat-card-firmware, .stat-card-ota-state, .stat-card-clients { grid-column: span 1; }
}
</style>
</head>
<body>

<!-- ============================================================= -->
<!-- SIDEBAR -->
<!-- ============================================================= -->
<div class="sidebar">
  <div class="brand-lockup">
    <img id="brandLogo" class="brand-logo" src="/assets/company-logo.png?v=3" alt="AUBOT">
    <div class="brand">B300 Gateway</div>
    <div class="brand-sub" data-i18n="subtitle">Điều khiển cấu hình</div>
  </div>

  <div class="nav">
    <button class="active" data-page="tong-quan" onclick="showPage('tong-quan')"><svg class="nav-icon" viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="3" width="7" height="7"/><rect x="14" y="3" width="7" height="7"/><rect x="3" y="14" width="7" height="7"/><rect x="14" y="14" width="7" height="7"/></svg><span data-i18n="tabOverview">Tổng quan</span></button>
    <button data-page="ota-library" onclick="showPage('ota-library')"><svg class="nav-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M5 4h14v16H5z"/><path d="M8 8h8M8 12h8M8 16h5"/></svg><span data-i18n="tabOtaLibrary">Quản lý firmware</span></button>
    <button data-page="gateway" onclick="showPage('gateway')"><svg class="nav-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M4 7h16M4 17h16"/><circle cx="9" cy="7" r="2"/><circle cx="15" cy="17" r="2"/></svg><span data-i18n="tabGateway">Cấu hình Gateway</span></button>
    <button data-page="modules" onclick="showPage('modules')"><svg class="nav-icon" viewBox="0 0 24 24" aria-hidden="true"><circle cx="9" cy="8" r="3"/><path d="M3 20c0-3.3 2.7-6 6-6s6 2.7 6 6M17 11a3 3 0 1 0-1.7-5.5M17 14c2.3.2 4 2.2 4 4.5"/></svg><span data-i18n="tabModules">Ứng dụng kết nối</span></button>
    <button data-page="notifications" onclick="showPage('notifications')"><svg class="nav-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M18 8a6 6 0 0 0-12 0c0 7-3 7-3 9h18c0-2-3-2-3-9M10 21h4"/></svg><span data-i18n="notifications">Thông báo chung</span><span id="notificationCount" class="notification-count">0</span></button>
    <button data-page="yaml" onclick="showPage('yaml')"><svg class="nav-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M8 4H5a2 2 0 0 0-2 2v3M16 4h3a2 2 0 0 1 2 2v3M8 20H5a2 2 0 0 1-2-2v-3M16 20h3a2 2 0 0 0 2-2v-3"/></svg><span data-i18n="tabYaml">YAML nâng cao</span></button>
  </div>

  <!-- Session controls: the access token is never present in this page. -->
  <div style="margin-top: auto; padding-top: 12px;">
    <button class="btn btn-primary" onclick="loadAll()" style="width:100%;justify-content:center;" data-i18n="refreshBtn">Làm mới</button>
    <button class="btn btn-outline" onclick="logout()" style="width:100%;justify-content:center;margin-top:6px;" data-i18n="logoutBtn">Đăng xuất</button>
  </div>

</div>

<div id="confirmationModal" class="confirmation-modal" role="dialog" aria-modal="true" aria-labelledby="confirmationTitle" hidden>
  <div class="confirmation-dialog">
    <h2 id="confirmationTitle">Xác nhận thao tác</h2>
    <p id="confirmationText"></p>
    <div class="confirmation-actions">
      <button class="btn btn-secondary" type="button" onclick="closeOperatorConfirmation(false)" data-i18n="cancelAction">Hủy</button>
      <button id="confirmationAccept" class="btn btn-primary" type="button" onclick="closeOperatorConfirmation(true)" data-i18n="continueAction">Tiếp tục</button>
    </div>
  </div>
</div>

<!-- ============================================================= -->
<!-- MAIN -->
<!-- ============================================================= -->
<div class="main">
  <div id="toastHost" class="toast-host" aria-live="polite" aria-atomic="true"></div>
  <div id="notice" class="muted" style="margin-bottom:8px;"></div>

  <!-- =============================================================== -->
  <!-- TAB 1: TỔNG QUAN -->
  <!-- =============================================================== -->
  <section id="tong-quan" class="page-view active">
    <div class="card">
      <div class="overview-grid" id="statusGrid">
        <div class="stat-card"><label data-i18n="gatewayService">Gateway</label><div class="value" id="gwStatus">—</div></div>
        <div class="stat-card"><label data-i18n="clientOtaService">Client OTA</label><div class="value" id="otaStatus">—</div></div>
        <div class="stat-card"><label data-i18n="stm32Status">STM32</label><div class="value" id="stm32Status">—</div></div>
        <div class="stat-card"><label data-i18n="otaPhase">Pha OTA</label><div class="value" id="otaPhase">—</div></div>
        <div class="stat-card"><label data-i18n="autoOta">OTA tự động</label><div class="value" id="autoOtaStatus">—</div></div>
        <div class="stat-card stat-card-ota-state"><label data-i18n="otaStateDetail">Trạng thái OTA gần nhất</label><div class="value ota-state-value" id="otaStateDetail">—</div></div>
        <div class="stat-card stat-card-clients"><label data-i18n="activeClients">Client đang kết nối cổng ảo</label><div class="value client-list" id="activeClients">—</div></div>
        <div class="stat-card"><label data-i18n="runningFirmware">Firmware đang chạy</label><div class="value" id="runningFirmware">—</div></div>
        <div class="stat-card"><label data-i18n="folderFirmware">Firmware trong thư mục Pi</label><div class="value" id="folderFirmware">—</div></div>
      </div>

      <div style="display:flex;flex-wrap:wrap;gap:8px;margin-bottom:16px;">
        <button class="btn btn-primary" onclick="otaAction('request-update')" data-i18n="requestOta">Yêu cầu STM32 kiểm tra & OTA</button>
        <button class="btn btn-primary" id="laserStart" type="button" onclick="startLaserOta(false)" disabled data-i18n="laserOtaStart">OTA laser online</button>
      </div>
      <div id="otaActionMessage" class="muted" style="margin-bottom:12px;"></div>

      <div id="progressArea" style="display:none;">
        <div class="progress"><span id="progressBar" style="width:0%"></span></div>
        <div id="progressText" class="muted" style="font-size:13px;"></div>
      </div>

    </div>
    <div class="stat-card" id="laserOtaCard">
      <div class="laser-ota-heading">
        <h3>OTA laser CANopen</h3>
        <span id="laserState" class="muted" role="status" aria-live="polite">Đang đọc trạng thái…</span>
      </div>
      <div id="laserNodes" class="client-list laser-ota-nodes" role="list" aria-label="Tiến độ OTA theo Node-ID"></div>
    </div>
  </section>

  <!-- =============================================================== -->
  <!-- TAB 2: OTA LIBRARY -->
  <!-- =============================================================== -->
  <section id="ota-library" class="page-view">
    <div class="card">
      <div style="display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;">
        <div>
          <h2 style="margin:0;" data-i18n="otaLibraryTitle">Quản lý firmware</h2>
          <p class="muted" style="margin:6px 0 0;" data-i18n="otaLibraryDescription">Quản lý firmware chờ nạp và các bản đã sao lưu sau OTA thành công.</p>
        </div>
        <button class="btn btn-outline" type="button" onclick="refreshOtaLibrary()" data-i18n="otaLibraryRefresh">Làm mới danh sách</button>
      </div>
      <div id="otaLibraryGroup">
      <h3 data-i18n="mainFirmwareSection">Firmware STM32 Main</h3>
      <div style="display:flex;flex-wrap:wrap;gap:8px;margin:0 0 12px;">
        <button class="btn btn-outline" onclick="otaAction('info')" data-i18n="readInfo">Đọc thông tin STM32</button>
        <button id="autoOtaToggle" class="btn btn-outline" onclick="toggleAutoOta()">—</button>
      </div>
      <div id="mainFirmwareMessage" class="muted" role="status"></div>
      <p id="otaLibraryNotice" class="ota-library-note" aria-live="polite"></p>
      <div class="ota-library-grid">
        <article class="ota-library-panel ota-library-panel-wide">
          <header><h3 data-i18n="otaLibraryUploads">Firmware tải lên thủ công</h3></header>
          <code id="otaUploadDirectory" class="ota-library-path">—</code>
          <div class="ota-upload-controls">
            <div class="ota-upload-field">
              <label for="otaUploadInput" data-i18n="otaUploadChoose">Chọn firmware HEX hoặc BIN</label>
              <input id="otaUploadInput" type="file" accept=".hex,.ihx,.bin" aria-describedby="otaUploadHelp otaUploadStatus" onchange="updateOtaUploadSelection()">
            </div>
            <button id="otaUploadButton" class="btn btn-primary" type="button" onclick="uploadOtaFirmware()" disabled data-i18n="otaUploadButton">Tải lên Pi</button>
            <small id="otaUploadHelp" class="ota-upload-help" data-i18n="otaUploadHelp">Tối đa 2 MiB. WebUI kiểm tra manifest, địa chỉ Application và kích thước trước khi lưu.</small>
            <div id="otaUploadStatus" class="ota-upload-status" role="status" aria-live="polite"></div>
          </div>
          <div id="otaUploadList" class="ota-library-list ota-upload-list"></div>
        </article>
        <article class="ota-library-panel">
          <header><h3 data-i18n="otaLibraryWaiting">Firmware chờ OTA</h3></header>
          <code id="otaFirmwareDirectory" class="ota-library-path">—</code>
          <div id="otaFirmwareList" class="ota-library-list"></div>
        </article>
        <article class="ota-library-panel">
          <header><h3 data-i18n="otaLibraryBackups">Firmware sao lưu</h3></header>
          <code id="otaBackupDirectory" class="ota-library-path">—</code>
          <div id="otaBackupList" class="ota-library-list"></div>
        </article>
      </div>
      </div>
    </div>
    <div class="card" id="laserLibraryGroup">
      <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
        <h3 data-i18n="laserFirmwareSection">Firmware laser CANopen</h3>
        <button class="btn btn-outline" id="laserRecover" type="button" onclick="startLaserOta(true)" hidden disabled data-i18n="laserOtaRecover">Phục hồi phiên dang dở</button>
      </div>
      <p id="laserLibraryNotice" class="ota-library-note" aria-live="polite"></p>
      <div class="ota-library-grid">
        <article class="ota-library-panel ota-library-panel-wide">
          <header><h3 data-i18n="otaLibraryUploads">Firmware tải lên thủ công</h3></header>
          <code id="laserUploadDirectory" class="ota-library-path">—</code>
          <div class="ota-upload-controls">
            <div class="ota-upload-field">
              <label for="laserUploadInput" data-i18n="laserUploadChoose">Chọn firmware Laser APP2 (.bin)</label>
              <input id="laserUploadInput" type="file" accept=".bin" aria-describedby="laserUploadHelp laserUploadStatus" onchange="updateOtaUploadSelection('laser')">
            </div>
            <button id="laserUploadButton" class="btn btn-primary" type="button" onclick="uploadOtaFirmware('laser')" disabled data-i18n="otaUploadButton">Tải lên Pi</button>
            <small id="laserUploadHelp" class="ota-upload-help" data-i18n="laserUploadHelp">WebUI kiểm tra định dạng Laser APP2 trước khi lưu.</small>
            <div id="laserUploadStatus" class="ota-upload-status" role="status" aria-live="polite"></div>
          </div>
          <div id="laserUploadList" class="ota-library-list ota-upload-list"></div>
        </article>
        <article class="ota-library-panel">
          <header><h3 data-i18n="otaLibraryWaiting">Firmware chờ OTA</h3></header>
          <code id="laserFirmwareDirectory" class="ota-library-path">—</code>
          <div id="laserFirmwareList" class="ota-library-list"></div>
        </article>
        <article class="ota-library-panel">
          <header><h3 data-i18n="otaLibraryBackups">Firmware sao lưu</h3></header>
          <code id="laserBackupDirectory" class="ota-library-path">—</code>
          <div id="laserBackupList" class="ota-library-list"></div>
        </article>
      </div>
    </div>
  </section>

  <!-- =============================================================== -->
  <!-- TAB 3: CẤU HÌNH GATEWAY -->
  <!-- =============================================================== -->
  <section id="gateway" class="page-view">
    <div class="card">

      <!-- Driver config -->
      <h2 class="page-header" style="border:none;margin-top:0;"><span data-i18n="driverConfig">Khai báo Gateway</span></h2>
      <p class="muted" data-i18n="driverDesc">Điền form bên dưới. WebUI sinh YAML có chú thích; chưa Lưu cho đến khi bạn bấm nút tại tab YAML nâng cao.</p>

      <div class="gateway-config-grid">
      <div class="gateway-form">
      <div class="form-row">
        <label data-i18n="driverType">Loại giao tiếp</label>
        <select id="driverType">
          <option value="serial">Serial / UART</option>
          <option disabled>CAN native — chưa có driver</option>
          <option disabled>USB-CAN — chưa có driver</option>
        </select>
      </div>

      <div class="form-row">
        <label data-i18n="serialRole">Vai trò cổng đã nhận diện</label>
        <select id="serialRole" onchange="filterPortsByRole()">
          <option value="UNVERIFIED">Cổng serial khác (cần xác minh)</option>
          <option value="RS485">RS485 B300 (đã xác minh)</option>
        </select>
      </div>

      <div class="form-row">
        <label data-i18n="devicePort">Thiết bị kết nối</label>
        <select id="portChoice" onchange="copyPortChoice()">
          <option data-i18n="scanHint">Nhấn Kết nối để quét</option>
        </select>
      </div>

      <details>
        <summary data-i18n="advancedPath">Đường dẫn kỹ thuật</summary>
        <div class="form-row">
          <label data-i18n="linuxPath">Đường dẫn Linux</label>
          <input id="port" placeholder="/dev/serial/by-id/..." autocomplete="off">
        </div>
      </details>

      <div class="form-row">
        <label data-i18n="baudrate">Baudrate</label>
        <select id="baudrate">
          <option>9600</option><option>115200</option><option selected>230400</option>
          <option>460800</option><option>921600</option>
        </select>
      </div>

      <div class="form-row">
        <label data-i18n="parity">Parity</label>
        <select id="parity">
          <option value="none" data-i18n="none">Không</option>
          <option value="even" data-i18n="even">Chẵn</option>
          <option value="odd" data-i18n="odd">Lẻ</option>
        </select>
      </div>

      <div class="form-row">
        <label data-i18n="flowControl">Flow control</label>
        <select id="flow">
          <option value="none" data-i18n="none">Không dùng</option>
          <option value="rtscts">RTS/CTS</option>
          <option value="xonxoff">XON/XOFF</option>
        </select>
      </div>

      <div class="form-row">
        <label data-i18n="readTimeout">Read timeout (s)</label>
        <input id="readTimeout" type="number" min="0.01" step="0.01" value="0.05">
      </div>

      <div class="form-row">
        <label data-i18n="writeTimeout">Write timeout (s)</label>
        <input id="writeTimeout" type="number" min="0.1" step="0.1" value="2">
      </div>

      <div style="display:flex;gap:8px;margin:16px 0;">
        <button class="btn btn-primary" onclick="applyGatewayForm()" data-i18n="updateForm">Lưu & áp dụng</button>
      </div>
      </div>

      <aside class="gateway-channel-panel">
        <h3 data-i18n="defaultChannels">Kênh mặc định</h3>
        <div class="channel-grid">
        <div class="channel-block">
          <b data-i18n="channelOta">Kênh OTA</b>
          <span class="muted"><span data-i18n="otaChannelDescription">Cập nhật firmware qua MUX V1</span> · <code>/run/b300/tty-ota</code> · priority 255 (cao nhất)</span>
        </div>
        </div>
      </aside>
      </div>
    </div>
  </section>

  <!-- =============================================================== -->
  <!-- TAB 3: MODULE CLIENT -->
  <!-- =============================================================== -->
  <section id="modules" class="page-view">
    <div class="card">
      <h2 data-i18n="tabModules">Ứng dụng kết nối</h2>
      <p class="muted" data-i18n="moduleDesc">Mỗi module dùng một cổng ảo và một MUX Channel ID. Gateway chỉ định tuyến theo Channel ID, không đọc payload nghiệp vụ.</p>

      <div class="module-subtabs" role="tablist" aria-label="Ứng dụng kết nối">
        <button class="module-subtab active" data-module-page="register" onclick="showModuleSubpage('register')" data-i18n="registerModule">Đăng ký module</button>
        <button class="module-subtab" data-module-page="list" onclick="showModuleSubpage('list')" data-i18n="clientManager">Danh sách module</button>
      </div>

      <div id="module-register" class="module-subview active">
      <div class="module-config-grid">
      <div class="module-registration-form">
      <div class="form-row">
        <label data-i18n="moduleName">Tên module</label>
        <input id="moduleName" placeholder="tunglam" pattern="[a-z][a-z0-9_]*" oninput="defaultModuleNames()">
      </div>
      <div id="moduleNameError" class="bad" style="font-size:13px;margin:-.25rem 0 .5rem 180px;"></div>

      <div class="form-row">
        <label data-i18n="displayName">Tên hiển thị</label>
        <input id="moduleLabel" placeholder="Tùng Lâm Aubot" oninput="moduleLabelManual = true">
      </div>

      <div class="form-row">
        <label data-i18n="virtualPort">Cổng ảo</label>
        <input id="modulePort" placeholder="tty-tunglam" oninput="modulePortManual = true">
      </div>

      <div class="form-row">
        <label data-i18n="muxChannelId">MUX Channel ID</label>
        <input id="moduleChannelId" type="number" min="1" max="254" value="3" oninput="validateModuleChannelId()">
      </div>
      <div id="moduleChannelError" class="bad" style="font-size:13px;margin:-.25rem 0 .5rem 180px;"></div>

      <div class="form-row">
        <label data-i18n="muxTransport">Transport</label>
        <strong data-i18n="muxV1Fixed">MUX V1 — mặc định, không thay đổi</strong>
      </div>

      <div class="form-row">
        <label data-i18n="priority">Priority</label>
        <input id="modulePriority" type="number" min="0" max="254" value="30" oninput="previewModulePriority()">
      </div>

      <div class="form-row">
        <label data-i18n="blockOnOtaLabel">Chặn khi OTA</label>
        <input id="blockOta" type="checkbox" checked style="width:auto;margin:0;">
      </div>

      <div style="display:flex;gap:8px;margin:8px 0;">
        <button class="btn btn-primary" onclick="registerModule()" data-i18n="addModule">Thêm & áp dụng module</button>
      </div>
      <div id="moduleMessage" class="muted" style="font-size:13px;"></div>
      </div>

      <aside class="priority-guide" aria-live="polite">
        <b data-i18n="priorityOrder">Thứ tự ưu tiên hiện tại</b>
        <ol id="priorityList"><li class="muted" data-i18n="connectToSee">Kết nối để xem danh sách.</li></ol>
        <div id="priorityHint" class="muted"></div>
      </aside>
      </div>
      </div>

      <!-- Client Manager table -->
      <div id="module-list" class="module-subview">
      <div style="max-width:none;">
        <h3 data-i18n="clientManager">Danh sách module</h3>
        <div class="table-wrap">
          <table>
            <thead><tr>
              <th data-i18n="moduleNameCol">Tên</th>
              <th data-i18n="moduleLabelCol">Nhãn</th>
              <th data-i18n="channelIdCol">MUX ID</th>
              <th data-i18n="ptyCol">PTY</th>
              <th data-i18n="priorityCol">Pri</th>
              <th data-i18n="blockedByCol">Chặn OTA</th>
              <th data-i18n="statusCol">Trạng thái</th>
              <th data-i18n="actionsCol">Thao tác</th>
            </tr></thead>
            <tbody id="channelTableBody">
              <tr><td colspan="8" class="muted" data-i18n="connectToSee">Kết nối để xem danh sách.</td></tr>
            </tbody>
          </table>
        </div>
      </div>
<details style="margin-top:16px;">
        <summary data-i18n="moduleRules">Quy tắc cần nhớ</summary>
        <div class="details-note">
          <ul style="margin-left:1.25rem;">
            <li><b data-i18n="ruleOneModule">Một module = một cổng ảo và một MUX Channel ID riêng.</b> <code>tunglam</code> → <code>/run/b300/tty-tunglam</code>.</li>
            <li><b data-i18n="rulePriority">Priority càng lớn càng ưu tiên.</b> OTA cố định 255; module mới từ 0-254. Xem bảng ưu tiên.</li>
            <li><b data-i18n="ruleBlockOta">Chặn khi OTA</b> nên bật cho module gửi lệnh nghiệp vụ.</li>
          </ul>
          <p class="muted" data-i18n="advancedNote">Channel ID phải được đăng ký cùng giá trị ở STM32. Marker/length/CRC chỉ là protocol payload nội bộ của module.</p>
        </div>
      </details>
      </div>
    </div>
  </section>

  <section id="notifications" class="page-view">
    <div class="card">
      <h2 data-i18n="notifications">Thông báo chung</h2>
      <p class="muted" data-i18n="notificationsDescription">Lịch sử OTA lưu trên Pi và thông báo phát sinh trong phiên hiện tại.</p>
      <div id="notificationList" class="notification-list"><div class="notification-empty" data-i18n="noNotifications">Chưa có thông báo.</div></div>
    </div>
  </section>

  <!-- =============================================================== -->
  <!-- TAB 4: YAML NÂNG CAO -->
  <!-- =============================================================== -->
  <section id="yaml" class="page-view">
    <div class="card">
      <h2 data-i18n="yamlPreview">YAML được sinh ra</h2>
      <p class="muted" data-i18n="yamlDesc">Preview có chú thích. Dùng các form trước để giảm lỗi.</p>

      <div style="display:flex;gap:8px;margin:12px 0;">
        <button class="btn btn-secondary" onclick="enableYamlEdit()" data-i18n="enableYamlEdit">Bật sửa YAML nâng cao</button>
      </div>

      <div id="yamlDiffPanel" class="yaml-diff-panel" hidden>
        <div class="yaml-diff-toolbar">
          <h3 data-i18n="yamlCompareTitle">So sánh thay đổi</h3>
          <button class="btn btn-secondary btn-sm" onclick="hideYamlDiff()" data-i18n="backToYamlEdit">Quay lại sửa YAML</button>
        </div>
        <div class="yaml-diff-grid">
          <div class="yaml-diff-column">
            <div class="yaml-diff-heading" data-i18n="yamlCandidateChanged">Bản đang chỉnh — dòng xanh là mới hoặc đã sửa</div>
            <pre id="yamlDiffAfter" class="yaml-diff-code"></pre>
          </div>
        </div>
      </div>

      <textarea id="config" spellcheck="false" readonly style="width:100%;height:500px;"></textarea>

      <div style="display:flex;gap:8px;margin:12px 0;flex-wrap:wrap;">
        <button class="btn btn-primary" onclick="validateConfig()" data-i18n="validate">Kiểm tra</button>
        <button class="btn btn-primary" onclick="saveConfig()" data-i18n="save">Lưu</button>
        <button class="btn btn-danger" onclick="applyConfig()" data-i18n="apply">Áp dụng & Restart</button>
        <button class="btn btn-outline" onclick="rollbackConfig()" data-i18n="rollback">Khôi phục file</button>
      </div>

      <pre id="result" style="background:var(--bg);border:1px solid var(--border);border-radius:6px;padding:.75rem;overflow:auto;max-height:300px;font-size:13px;"></pre>
    </div>
  </section>
</div>

<!-- ============================================================= -->
<!-- JAVASCRIPT -->
<!-- ============================================================= -->
<script>
/* ── I18N ─────────────────────────────────────────────────────── */
const LANG = {
  vi: {
    subtitle: 'Điều khiển cấu hình',
    noToken: 'Phiên đăng nhập đang hoạt động',
    connectBtn: 'Làm mới',
    refreshBtn: 'Làm mới',
    logoutBtn: 'Đăng xuất',
    notifications: 'Thông báo',
    noNotifications: 'Chưa có thông báo.',
    notificationsDescription: 'Lịch sử OTA lưu trên Pi và thông báo phát sinh trong phiên hiện tại.',
    otaNoticeSourceAuto: 'TỰ ĐỘNG',
    otaNoticeSourceManual: 'THỦ CÔNG',
    otaNoticeSourceSystem: 'HỆ THỐNG',
    otaNoticeStarted: 'Đã bắt đầu OTA',
    otaNoticeCompleted: 'OTA thành công; Application đã được xác nhận',
    otaNoticeFailed: 'OTA thất bại; đang chờ yêu cầu OTACHECK khôi phục',
    otaNoticeOtaCheckIgnored: 'Đã bỏ qua OTACHECK vì OTA tự động đang tắt',
    otaNoticeOtaCheckBlocked: 'OTACHECK bị chặn',
    otaNoticeUpdateCheckRequested: 'STM32 đã chấp nhận kiểm tra cập nhật; đang chờ Bootloader OTACHECK',
    otaNoticeAutoEnabled: 'Đã bật OTA tự động; đang chờ OTACHECK hoặc yêu cầu thủ công',
    otaNoticeAutoDisabled: 'Đã tắt OTA tự động; OTACHECK sẽ bị bỏ qua',
    confirmTitle: 'Xác nhận thao tác',
    continueAction: 'Tiếp tục',
    cancelAction: 'Hủy',
    tabOverview: 'Tổng quan',
    tabOtaLibrary: 'Quản lý firmware',
    tabGateway: 'Cấu hình Gateway',
    tabModules: 'Ứng dụng kết nối',
    tabYaml: 'YAML nâng cao',
    gatewayService: 'Gateway',
    otaService: 'OTA',
    clientOtaService: 'Client OTA',
    stm32Status: 'STM32',
    otaPhase: 'Pha OTA',
    otaStateDetail: 'Trạng thái OTA gần nhất',
    autoOta: 'OTA tự động',
    autoOtaEnabled: 'BẬT',
    autoOtaDisabled: 'TẮT',
    enableAutoOta: 'Bật OTA tự động',
    disableAutoOta: 'Tắt OTA tự động',
    runningFirmware: 'Firmware đang chạy',
    folderFirmware: 'Firmware trong thư mục Pi',
    noFirmware: 'Chưa có file HEX',
    otaLibraryTitle: 'Quản lý firmware',
    mainFirmwareSection: 'Firmware STM32 Main',
    laserFirmwareSection: 'Firmware laser CANopen',
    laserUploadChoose: 'Chọn firmware Laser APP2 (.bin)',
    laserUploadHelp: 'WebUI kiểm tra định dạng Laser APP2 trước khi lưu.',
    laserOtaStart: 'OTA laser online',
    laserOtaRecover: 'Phục hồi phiên dang dở',
    otaLibraryDescription: 'Tải lên, chọn firmware chờ OTA và quản lý bản sao lưu cho Main và laser.',
    otaLibraryRefresh: 'Làm mới danh sách',
    otaLibraryWaiting: 'Firmware chờ OTA',
    otaLibraryBackups: 'Firmware sao lưu',
    otaLibraryUploads: 'Firmware tải lên thủ công',
    otaUploadChoose: 'Chọn firmware HEX hoặc BIN',
    otaUploadButton: 'Tải lên Pi',
    otaUploadHelp: 'Tối đa 2 MiB. WebUI kiểm tra manifest, địa chỉ Application và kích thước trước khi lưu.',
    otaUploadUploading: 'Đang tải lên và xác minh firmware…',
    otaUploadSuccess: 'Firmware đã tải lên và xác minh thành công.',
    otaUploadEmpty: 'Chưa có firmware nào được tải lên từ WebUI.',
    otaUploadPromote: 'Chuyển vào firmware chờ OTA',
    otaUploadPromoteConfirm: 'Chuyển {name} vào firmware chờ OTA? Firmware đang chờ hiện tại sẽ được đưa vào backup. Thao tác này chưa kích hoạt OTA.',
    otaUploadPromoteError: 'Lỗi chuyển firmware tải lên: ',
    otaLibraryEmptyWaiting: 'Chưa có firmware nào chờ OTA.',
    otaLibraryEmptyBackup: 'Chưa có backup OTA nào.',
    otaLibraryVersionUnavailable: 'Không đọc được VER từ manifest firmware',
    otaLibrarySwap: 'Đổi vào firmware chờ OTA',
    otaLibrarySwapConfirm: 'Đưa {name} sang firmware chờ OTA? Bản đang chờ OTA sẽ được đưa vào backup.',
    otaLibraryDelete: 'Xóa backup',
    otaLibraryDeleteConfirm: 'Xóa vĩnh viễn backup {name}? Không thể khôi phục file này.',
    otaLibraryDeleteError: 'Lỗi xóa backup: ',
    otaLibraryBusy: 'OTA đang chạy hoặc không xác minh được trạng thái OTA. Không thể đổi file.',
    otaLibraryReady: 'Có thể đổi firmware khi OTA đang rảnh.',
    otaLibraryWaitIdle: 'File đã tải lên an toàn, nhưng chỉ có thể chuyển vào firmware chờ OTA khi otad ở đúng trạng thái IDLE.',
    activeClients: 'Client đang kết nối cổng ảo',
    noActiveClients: 'Chưa có client nào mở cổng ảo.',
    readInfo: 'Đọc thông tin STM32',
    requestOta: 'Yêu cầu STM32 kiểm tra & OTA',
    recentLogs: 'Log gần nhất',
    noLogs: 'Chưa có log.',
    driverConfig: 'Khai báo Gateway',
    driverDesc: 'Chọn thông số kết nối rồi Lưu & áp dụng. WebUI sẽ kiểm tra, sao lưu và restart Gateway khi OTA đang rảnh.',
    driverType: 'Loại giao tiếp',
    serialRole: 'Vai trò cổng đã nhận diện',
    devicePort: 'Thiết bị kết nối',
    scanHint: 'Nhấn Kết nối để quét',
    advancedPath: 'Đường dẫn kỹ thuật',
    linuxPath: 'Đường dẫn Linux',
    baudrate: 'Baudrate',
    parity: 'Parity',
    none: 'Không',
    even: 'Chẵn',
    odd: 'Lẻ',
    flowControl: 'Flow control',
    readTimeout: 'Read timeout (s)',
    writeTimeout: 'Write timeout (s)',
    updateForm: 'Lưu & áp dụng',
    createTemplate: 'Tạo YAML có chú thích',
    channelOta: 'Kênh OTA',
    defaultChannels: 'Kênh mặc định',
    otaChannelDescription: 'Cập nhật firmware qua MUX V1',
    protocolBuiltin: 'Protocol OTA tích hợp',
    blockOnOta: 'tự chặn khi OTA',
    registerModule: 'Đăng ký ứng dụng kết nối mới',
    moduleDesc: 'Mỗi module dùng một cổng ảo và một MUX Channel ID. Gateway chỉ định tuyến theo Channel ID, không đọc payload nghiệp vụ.',
    moduleName: 'Tên module',
    displayName: 'Tên hiển thị',
    virtualPort: 'Cổng ảo',
    muxChannelId: 'ID kênh MUX',
    muxTransport: 'Kiểu truyền tải',
    muxV1Fixed: 'MUX V1 — mặc định, không thay đổi',
    payloadProtocol: 'Protocol payload bên trong MUX',
    payloadProtocolNote: 'Nếu payload có marker, length field hoặc CRC thì client và firmware STM32 tự xử lý. Không khai báo marker trong Gateway vì MUX Channel ID đã quyết định nơi nhận.',
    frameType: 'Kiểu nhận diện frame',
    markerPair: 'Marker đầu + marker cuối',
    markerHex: 'Marker đầu (hex)',
    suffixHex: 'Marker cuối (hex)',
    maxFrame: 'Độ dài tối đa',
    priority: 'Ưu tiên',
    priorityOrder: 'Thứ tự ưu tiên hiện tại',
    connectToSee: 'Kết nối để xem danh sách.',
    blockOnOtaLabel: 'Chặn khi OTA',
    addModule: 'Thêm & áp dụng module',
    moduleRules: 'Quy tắc cần nhớ',
    ruleOneModule: 'Một module = một cổng ảo và một MUX Channel ID riêng.',
    rulePriority: 'Priority càng lớn càng ưu tiên.',
    ruleBlockOta: 'Chặn khi OTA',
    advancedNote: 'Channel ID phải được đăng ký cùng giá trị ở STM32. Marker/length/CRC chỉ là protocol payload nội bộ của module.',
    yamlPreview: 'YAML được sinh ra',
    yamlDesc: 'Preview có chú thích. Dùng các form trước để giảm lỗi.',
    enableYamlEdit: 'Bật sửa YAML nâng cao',
    yamlCompareTitle: 'So sánh thay đổi',
    yamlSaved: 'Bản đang lưu',
    yamlCandidate: 'Bản đang chỉnh',
    yamlCandidateChanged: 'Bản đang chỉnh — dòng xanh là mới hoặc đã sửa',
    backToYamlEdit: 'Quay lại sửa YAML',
    validate: 'Kiểm tra',
    save: 'Lưu',
    apply: 'Áp dụng & Restart',
    rollback: 'Khôi phục file',
    connected: 'Đã kết nối',
    disconnected: 'Mất kết nối',
    active: 'ĐANG CHẠY',
    inactive: 'ĐÃ DỪNG',
    clientManager: 'Danh sách module',
    moduleNameCol: 'Tên module',
    moduleLabelCol: 'Nhãn',
    channelIdCol: 'MUX ID',
    ptyCol: 'Cổng ảo',
    priorityCol: 'Pri',
    blockedByCol: 'Chặn OTA',
    statusCol: 'Trạng thái',
    actionsCol: 'Thao tác',
    protected: 'Bảo vệ',
    enabled: 'Bật',
    disabled: 'Tắt',
    cannotDeleteProtected: 'Không thể xóa module được bảo vệ.',
    deleteConfirm: 'Xóa module',
    edit: 'Sửa',
    updateModule: 'Cập nhật & áp dụng',
    cancelEdit: 'Hủy sửa',
    deleted: 'Đã xóa module',
    deleteError: 'Lỗi khi xóa module',
    turnOn: 'Bật',
    turnOff: 'Tắt',
    moduleNamePattern: 'Chỉ dùng chữ thường, số và dấu gạch dưới; phải bắt đầu bằng chữ.',
    moduleNameExists: 'Tên module đã tồn tại. Hãy nhập tên khác.',
    muxChannelRange: 'ID kênh MUX phải trong khoảng 1–254; 255 được dành riêng.',
    muxChannelReserved: 'ID kênh MUX {id} đã được dành riêng cho hệ thống.',
    muxChannelUsed: 'ID kênh MUX {id} đã được dùng. Hãy chọn ID khác.',
  },
  en: {
    subtitle: 'Configuration control plane',
    noToken: 'Signed-in session is active',
    connectBtn: 'Refresh',
    refreshBtn: 'Refresh',
    logoutBtn: 'Sign out',
    notifications: 'Notifications',
    noNotifications: 'No notifications.',
    notificationsDescription: 'Persistent Pi OTA history and notifications from the current session.',
    otaNoticeSourceAuto: 'AUTO',
    otaNoticeSourceManual: 'MANUAL',
    otaNoticeSourceSystem: 'SYSTEM',
    otaNoticeStarted: 'OTA started',
    otaNoticeCompleted: 'OTA complete; application confirmed',
    otaNoticeFailed: 'OTA failed; waiting for an OTACHECK recovery request',
    otaNoticeOtaCheckIgnored: 'OTACHECK ignored because automatic OTA is disabled',
    otaNoticeOtaCheckBlocked: 'OTACHECK blocked',
    otaNoticeUpdateCheckRequested: 'STM32 accepted update check; waiting for Bootloader OTACHECK',
    otaNoticeAutoEnabled: 'Automatic OTA enabled; waiting for OTACHECK or manual command',
    otaNoticeAutoDisabled: 'Automatic OTA disabled; OTACHECK will be ignored',
    confirmTitle: 'Confirm action',
    continueAction: 'Continue',
    cancelAction: 'Cancel',
    tabOverview: 'Overview',
    tabOtaLibrary: 'Firmware Manager',
    tabGateway: 'Gateway Config',
    tabModules: 'Client modules',
    tabYaml: 'Advanced YAML',
    gatewayService: 'Gateway',
    otaService: 'OTA',
    clientOtaService: 'Client OTA',
    stm32Status: 'STM32',
    otaPhase: 'OTA Phase',
    otaStateDetail: 'Latest OTA status',
    autoOta: 'Automatic OTA',
    autoOtaEnabled: 'ON',
    autoOtaDisabled: 'OFF',
    enableAutoOta: 'Enable automatic OTA',
    disableAutoOta: 'Disable automatic OTA',
    runningFirmware: 'Running firmware',
    folderFirmware: 'Firmware in Pi folder',
    noFirmware: 'No HEX file',
    otaLibraryTitle: 'Firmware Manager',
    mainFirmwareSection: 'STM32 Main firmware',
    laserFirmwareSection: 'CANopen laser firmware',
    laserUploadChoose: 'Choose Laser APP2 firmware (.bin)',
    laserUploadHelp: 'WebUI validates the APP2 format before saving.',
    laserOtaStart: 'Update online lasers',
    laserOtaRecover: 'Recover interrupted update',
    otaLibraryDescription: 'Upload, select and manage backups for Main and laser firmware.',
    otaLibraryRefresh: 'Refresh list',
    otaLibraryWaiting: 'Firmware waiting for OTA',
    otaLibraryBackups: 'Firmware backups',
    otaLibraryUploads: 'Manually uploaded firmware',
    otaUploadChoose: 'Choose HEX or BIN firmware',
    otaUploadButton: 'Upload to Pi',
    otaUploadHelp: 'Maximum 2 MiB. WebUI validates the manifest, Application address and image size before storage.',
    otaUploadUploading: 'Uploading and validating firmware…',
    otaUploadSuccess: 'Firmware uploaded and validated successfully.',
    otaUploadEmpty: 'No firmware has been uploaded from WebUI.',
    otaUploadPromote: 'Move into waiting firmware',
    otaUploadPromoteConfirm: 'Move {name} into firmware waiting for OTA? The current waiting firmware will be backed up. This does not start OTA.',
    otaUploadPromoteError: 'Error moving uploaded firmware: ',
    otaLibraryEmptyWaiting: 'No firmware is waiting for OTA.',
    otaLibraryEmptyBackup: 'No OTA backup is available.',
    otaLibraryVersionUnavailable: 'Firmware manifest VER is unavailable',
    otaLibrarySwap: 'Swap into waiting firmware',
    otaLibrarySwapConfirm: 'Move {name} into firmware waiting for OTA? The current waiting firmware will be backed up.',
    otaLibraryDelete: 'Delete backup',
    otaLibraryDeleteConfirm: 'Permanently delete backup {name}? This file cannot be recovered.',
    otaLibraryDeleteError: 'Error deleting backup: ',
    otaLibraryBusy: 'OTA is active or its state cannot be verified. Files cannot be swapped.',
    otaLibraryReady: 'Firmware can be swapped while OTA is idle.',
    otaLibraryWaitIdle: 'The upload is safe, but it can move into waiting firmware only when otad is exactly IDLE.',
    activeClients: 'Clients connected to virtual ports',
    noActiveClients: 'No client currently has a virtual port open.',
    readInfo: 'Read STM32 INFO',
    requestOta: 'Request STM32 check & OTA',
    recentLogs: 'Recent logs',
    noLogs: 'No logs yet.',
    driverConfig: 'Gateway declaration',
    driverDesc: 'Select the connection settings, then Save & apply. WebUI validates, backs up and restarts Gateway only while OTA is idle.',
    driverType: 'Communication type',
    serialRole: 'Detected port role',
    devicePort: 'Connected device',
    scanHint: 'Click Connect to scan',
    advancedPath: 'Technical path',
    linuxPath: 'Linux path',
    baudrate: 'Baudrate',
    parity: 'Parity',
    none: 'None',
    even: 'Even',
    odd: 'Odd',
    flowControl: 'Flow control',
    readTimeout: 'Read timeout (s)',
    writeTimeout: 'Write timeout (s)',
    updateForm: 'Save & apply',
    createTemplate: 'Create documented standard config',
    channelOta: 'OTA channel',
    defaultChannels: 'Default channels',
    otaChannelDescription: 'Firmware update via MUX V1',
    protocolBuiltin: 'Built-in OTA protocol',
    blockOnOta: 'auto-blocked during OTA',
    registerModule: 'Register new client module',
    moduleDesc: 'Each module uses one virtual port and one MUX Channel ID. The gateway routes by Channel ID and does not inspect business payload.',
    moduleName: 'Module name',
    displayName: 'Display name',
    virtualPort: 'Virtual port',
    muxChannelId: 'MUX Channel ID',
    muxTransport: 'Transport',
    muxV1Fixed: 'MUX V1 — fixed transport',
    payloadProtocol: 'Payload protocol inside MUX',
    payloadProtocolNote: 'If payload uses a marker, length field or CRC, the client and STM32 firmware handle it. Do not define markers in Gateway because the MUX Channel ID determines the destination.',
    frameType: 'Frame detection type',
    markerPair: 'Start marker + end marker',
    markerHex: 'Start marker (hex)',
    suffixHex: 'End marker (hex)',
    maxFrame: 'Max length',
    priority: 'Priority',
    priorityOrder: 'Current priority order',
    connectToSee: 'Connect to see the list.',
    blockOnOtaLabel: 'Block during OTA',
    addModule: 'Add & apply module',
    moduleRules: 'Important rules',
    ruleOneModule: 'One module = one virtual port and one MUX Channel ID.',
    rulePriority: 'Higher priority runs first.',
    ruleBlockOta: 'Block during OTA',
    advancedNote: 'The Channel ID must be registered with the same value in STM32. Marker/length/CRC belong to the module payload protocol.',
    yamlPreview: 'Generated YAML',
    yamlDesc: 'Preview with annotations. Use the forms above to reduce errors.',
    enableYamlEdit: 'Enable advanced YAML editing',
    yamlCompareTitle: 'Compare changes',
    yamlSaved: 'Saved version',
    yamlCandidate: 'Working version',
    yamlCandidateChanged: 'Working version — green lines are new or changed',
    backToYamlEdit: 'Back to YAML editing',
    validate: 'Validate',
    save: 'Save',
    apply: 'Apply & Restart',
    rollback: 'Rollback file',
    connected: 'Connected',
    disconnected: 'Disconnected',
    active: 'RUNNING',
    inactive: 'STOPPED',
    clientManager: 'Client Manager',
    moduleNameCol: 'Module',
    moduleLabelCol: 'Label',
    channelIdCol: 'MUX ID',
    ptyCol: 'Virtual port',
    priorityCol: 'Pri',
    blockedByCol: 'Block OTA',
    statusCol: 'Status',
    actionsCol: 'Actions',
    protected: 'Protected',
    enabled: 'Enabled',
    disabled: 'Disabled',
    cannotDeleteProtected: 'Cannot delete a protected module.',
    deleteConfirm: 'Delete module',
    edit: 'Edit',
    updateModule: 'Update & apply',
    cancelEdit: 'Cancel edit',
    deleted: 'Deleted module',
    deleteError: 'Error deleting module',
    turnOn: 'Enable',
    turnOff: 'Disable',
    moduleNamePattern: 'Use lowercase letters, digits and underscores only; the name must start with a letter.',
    moduleNameExists: 'This module name already exists. Enter a different name.',
    muxChannelRange: 'MUX Channel ID must be between 1 and 254; 255 is reserved.',
    muxChannelReserved: 'MUX Channel ID {id} is reserved for the system.',
    muxChannelUsed: 'MUX Channel ID {id} is already in use. Choose another ID.',
  }
};
let currentLang = localStorage.getItem('b300_webui_lang') || 'vi';
let langBtn = null;

function t(key) {
  const fallback = LANG.vi[key] || key;
  return (LANG[currentLang] && LANG[currentLang][key]) || fallback;
}

function tf(key, values = {}) {
  return t(key).replace(/\{([A-Za-z0-9_]+)\}/g, (_match, name) => String(values[name] ?? ''));
}

function applyLang(lang) {
  currentLang = lang;
  localStorage.setItem('b300_webui_lang', lang);
  document.documentElement.lang = lang === 'vi' ? 'vi' : 'en';
  document.querySelectorAll('[data-i18n]').forEach(el => {
    const key = el.getAttribute('data-i18n');
    if (t(key)) {
      if (el.tagName === 'INPUT' && el.type === 'password') return;
      if (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA') el.placeholder = t(key);
      else el.textContent = t(key);
    }
  });
  if (latestStatus) renderStatus(latestStatus);
  for (const [kind, library] of Object.entries(latestOtaLibraries)) renderOtaLibrary(library, kind);
  renderNotifications();
  renderPriorityList();
  renderChannelTable();
  defaultModuleNames();
  if (langBtn) langBtn.textContent = currentLang === 'vi' ? '🇻🇳' : '🇺🇸';
}

/* ── Theme toggle ─────────────────────────────────────────────── */
function updateBrandLogo(theme) {
  const logo = document.getElementById('brandLogo');
  if (logo) logo.src = theme === 'light' ? '/assets/company-logo-light.jpg?v=3' : '/assets/company-logo.png?v=3';
}

function toggleTheme() {
  const html = document.documentElement;
  const theme = html.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
  html.setAttribute('data-theme', theme);
  localStorage.setItem('b300_webui_theme', theme);
  updateBrandLogo(theme);
  document.getElementById('themeBtn').textContent = theme === 'dark' ? '🌙' : '☀️';
}

// Init theme
const savedTheme = localStorage.getItem('b300_webui_theme') || 'dark';
document.documentElement.setAttribute('data-theme', savedTheme);
updateBrandLogo(savedTheme);

/* ── State ────────────────────────────────────────────────────── */
let original = null;
let existingModuleNames = new Set(['ota', 'vda']);
let existingMuxChannelIds = new Set([1, 2]);
const RESERVED_CHANNEL_IDS = new Set([0, 255]);
let currentChannels = {};
let editingModuleName = null;
let moduleLabelManual = false;
let modulePortManual = false;
let latestStatus = null;
const latestOtaLibraries = {};
let discoveredPorts = [];
let discoveredDevices = {};
const MAX_SESSION_NOTIFICATIONS = 200;
const sessionNotifications = [];
let persistentOtaNotifications = [];

function notificationLevel(message) {
  return /(^|\s)(lỗi|error|failed|không thể|cannot|timeout)\b/i.test(message) ? 'error' : 'info';
}

function notificationTimestamp() {
  return new Date().toLocaleTimeString(currentLang === 'vi' ? 'vi-VN' : 'en-GB', {
    hour: '2-digit', minute: '2-digit', second: '2-digit'
  });
}

function otaNotificationSource(source) {
  const key = {
    AUTO: 'otaNoticeSourceAuto',
    MANUAL: 'otaNoticeSourceManual',
    SYSTEM: 'otaNoticeSourceSystem',
  }[String(source || '').toUpperCase()];
  return key ? t(key) : String(source || '');
}

function persistentOtaNotificationText(item) {
  const event = String(item?.event || '');
  let messageKey = {
    ota_started: 'otaNoticeStarted',
    ota_completed: 'otaNoticeCompleted',
    otacheck_ignored: 'otaNoticeOtaCheckIgnored',
    update_check_requested: 'otaNoticeUpdateCheckRequested',
  }[event];
  if (event === 'auto_ota_changed') {
    messageKey = /enabled/i.test(String(item?.text || item?.message || ''))
      ? 'otaNoticeAutoEnabled' : 'otaNoticeAutoDisabled';
  }
  if (event === 'ota_failed') messageKey = 'otaNoticeFailed';
  if (event === 'otacheck_blocked') messageKey = 'otaNoticeOtaCheckBlocked';
  const message = messageKey ? t(messageKey) : String(item?.text || item?.message || '');
  const source = otaNotificationSource(item?.source);
  const technicalDetail = ['ota_failed', 'otacheck_blocked'].includes(event)
    ? String(item?.text || item?.message || '') : '';
  return `${source ? source + ': ' : ''}${message}${technicalDetail ? ' — ' + technicalDetail : ''}`;
}

function renderNotifications() {
  const count = document.getElementById('notificationCount');
  const list = document.getElementById('notificationList');
  if (!count || !list) return;
  const allNotifications = [...persistentOtaNotifications, ...sessionNotifications];
  count.textContent = String(allNotifications.length);
  list.replaceChildren();
  if (!allNotifications.length) {
    const empty = document.createElement('div');
    empty.className = 'notification-empty';
    empty.textContent = t('noNotifications');
    list.append(empty);
    return;
  }
  [...allNotifications].reverse().forEach(item => {
    const row = document.createElement('div');
    row.className = 'notification-item ' + (item.level === 'error' ? 'error' : '');
    const time = document.createElement('time');
    time.textContent = item.time;
    const text = document.createElement('div');
    text.textContent = item.persistent ? persistentOtaNotificationText(item) : item.text;
    row.append(time, text);
    list.append(row);
  });
}

async function refreshPersistentOtaNotifications() {
  try {
    const response = await request('/api/ota/notifications');
    persistentOtaNotifications = (response.notifications || []).map(item => ({
      time: item.time, text: item.message, source: item.source, event: item.event, persistent: true,
      level: item.level === 'ERR' ? 'error' : 'info'
    }));
    renderNotifications();
  } catch (_) {
    // The overview remains usable when otad is temporarily unavailable.
  }
}

function showToast(item) {
  const host = document.getElementById('toastHost');
  if (!host) return;
  const toast = document.createElement('div');
  toast.className = 'toast ' + (item.level === 'error' ? 'error' : '');
  const text = document.createElement('div');
  text.textContent = item.text;
  const time = document.createElement('time');
  time.textContent = item.time;
  toast.append(text, time);
  host.append(toast);
  const createdAt = performance.now();
  let timer = null;
  const dismissAfter = delay => {
    window.clearTimeout(timer);
    timer = window.setTimeout(() => toast.remove(), Math.max(0, delay));
  };
  dismissAfter(3000);
  toast.addEventListener('mouseenter', () => window.clearTimeout(timer));
  toast.addEventListener('mouseleave', () => dismissAfter(3000 - (performance.now() - createdAt)));
}

function addNotification(value) {
  const text = operatorMessage(value);
  if (!text) return;
  const item = { text, time: notificationTimestamp(), level: notificationLevel(text) };
  sessionNotifications.push(item);
  if (sessionNotifications.length > MAX_SESSION_NOTIFICATIONS) {
    sessionNotifications.splice(0, sessionNotifications.length - MAX_SESSION_NOTIFICATIONS);
  }
  renderNotifications();
  showToast(item);
}

let operatorConfirmationResolver = null;
function confirmOperator(message, title = t('confirmTitle'), destructive = false) {
  const modal = document.getElementById('confirmationModal');
  const accept = document.getElementById('confirmationAccept');
  document.getElementById('confirmationTitle').textContent = title;
  document.getElementById('confirmationText').textContent = message;
  accept.classList.toggle('btn-danger', destructive);
  accept.classList.toggle('btn-primary', !destructive);
  accept.textContent = destructive ? t('otaLibraryDelete') : t('continueAction');
  modal.hidden = false;
  accept.focus();
  return new Promise(resolve => { operatorConfirmationResolver = resolve; });
}

function closeOperatorConfirmation(accepted) {
  const modal = document.getElementById('confirmationModal');
  modal.hidden = true;
  const resolve = operatorConfirmationResolver;
  operatorConfirmationResolver = null;
  if (resolve) resolve(Boolean(accepted));
}

document.addEventListener('keydown', event => {
  if (event.key === 'Escape' && !document.getElementById('confirmationModal').hidden) {
    closeOperatorConfirmation(false);
  }
});

function operatorMessage(value) {
  if (typeof value === 'string') return value;
  if (value && value.ok === false) return value.message || value.error || 'Thao tác không thành công.';
  if (value && value.message) return value.message;
  if (value && Array.isArray(value.expected_virtual_paths)) {
    return 'Cấu hình hợp lệ. Đã kiểm tra cổng ảo OTA và VDA.';
  }
  if (value && Array.isArray(value.diff)) return 'Đã tạo danh sách thay đổi cấu hình.';
  if (value && value.backup) return 'Đã lưu cấu hình; đã tạo bản sao lưu.';
  if (value && value.ok) return 'Thao tác hoàn tất.';
  return 'Đã cập nhật thông tin kỹ thuật.';
}

function renderChannelTable() {
  const tbody = document.getElementById('channelTableBody');
  const items = Object.entries(currentChannels || {});
  if (!items.length) {
    tbody.innerHTML = '<tr><td colspan="8" class="muted">' + t('connectToSee') + '</td></tr>';
    return;
  }
  tbody.innerHTML = items.map(([name, ch]) => {
    const enabledClass = ch.enabled !== false ? 'badge badge-ok' : 'badge badge-bad';
    const enabledLabel = ch.enabled !== false ? t('enabled') : t('disabled');
    const stateControl = ch.protected
      ? '<span class="' + enabledClass + '">' + enabledLabel + '</span>'
      : '<button class="' + enabledClass + ' state-toggle" data-toggle-channel="' + esc(name) + '" data-target-enabled="' + (ch.enabled === false ? 'true' : 'false') + '" title="' + (ch.enabled === false ? t('turnOn') : t('turnOff')) + '">' + enabledLabel + '</button>';
    const actions = ch.protected
      ? '<span class="muted" style="font-size:12px;">' + t('protected') + '</span>'
      : '<button class="btn btn-secondary btn-sm" data-edit-channel="' + esc(name) + '">' + t('edit') + '</button> ' +
        '<button class="btn btn-danger btn-sm" data-delete-channel="' + esc(name) + '">' + t('delete') + '</button>';
    return '<tr>' +
      '<td><code>' + esc(name) + '</code></td>' +
      '<td>' + esc(ch.label || '') + '</td>' +
      '<td>' + esc(ch.channel_id) + '</td>' +
      '<td><code>' + esc(ch.virtual_port || '') + '</code></td>' +
      '<td>' + esc(ch.priority) + '</td>' +
      '<td>' + (Array.isArray(ch.blocked_by) && ch.blocked_by.includes('ota') ? '&#10003;' : '') + '</td>' +
      '<td>' + stateControl + '</td>' +
      '<td>' + actions + '</td>' +
      '</tr>';
  }).join('');
  tbody.querySelectorAll('[data-toggle-channel]').forEach(button => {
    button.addEventListener('click', () => setModuleChannelEnabled(button.dataset.toggleChannel, button.dataset.targetEnabled === 'true'));
  });
  tbody.querySelectorAll('[data-delete-channel]').forEach(button => {
    button.addEventListener('click', () => deleteModuleChannel(button.dataset.deleteChannel));
  });
  tbody.querySelectorAll('[data-edit-channel]').forEach(button => {
    button.addEventListener('click', () => editModuleChannel(button.dataset.editChannel));
  });
}

const OUT = x => {
  const technical = typeof x === 'string' ? x : JSON.stringify(x, null, 2);
  document.getElementById('result').textContent = technical;
  document.getElementById('notice').textContent = '';
  addNotification(x);
};
const moduleOut = text => {
  document.getElementById('moduleMessage').textContent = '';
  OUT(text);
};

/* ── Page navigation ──────────────────────────────────────────── */
function showPage(name) {
  const allowed = ['tong-quan', 'ota-library', 'gateway', 'modules', 'notifications'];
  if (!allowed.includes(name)) name = 'tong-quan';
  document.querySelectorAll('.page-view').forEach(el => el.classList.toggle('active', el.id === name));
  document.querySelectorAll('.nav button, .page-tab').forEach(el => el.classList.toggle('active', el.dataset.page === name));
  history.replaceState(null, '', '#' + name);
  if (name === 'ota-library') void refreshOtaLibrary();
  if (name === 'ota-library' || name === 'tong-quan') setTimeout(refreshLaserOta, 0);
  if (name === 'notifications') void refreshPersistentOtaNotifications();
}

// Init page from hash
showPage((location.hash || '#tong-quan').slice(1));

/* ── API helpers ──────────────────────────────────────────────── */
function headers() {
  return { 'Content-Type': 'application/json' };
}

function showModuleSubpage(name) {
  const selected = name === 'list' ? 'list' : 'register';
  document.querySelectorAll('.module-subview').forEach(el => el.classList.toggle('active', el.id === 'module-' + selected));
  document.querySelectorAll('.module-subtab').forEach(el => el.classList.toggle('active', el.dataset.modulePage === selected));
}

async function request(path, body) {
  const r = await fetch(path, {
    method: body ? 'POST' : 'GET',
    headers: headers(),
    body: body ? JSON.stringify(body) : undefined,
    credentials: 'same-origin'
  });
  const d = await r.json();
  if (r.status === 401) { window.location.replace('/'); throw new Error('Phiên đăng nhập đã hết hạn'); }
  if (!r.ok) throw new Error(d.error || d.message || r.statusText);
  return d;
}

async function logout() {
  try {
    const response = await fetch('/api/auth/logout', {
      method: 'POST', credentials: 'same-origin', headers: headers()
    });
    if (!response.ok) throw new Error('Không thể đóng phiên đăng nhập.');
  }
  catch (_) { /* The local session is cleared server-side when it expires. */ }
  window.location.replace('/');
}

function yamlText() { return document.getElementById('config').value; }
function yamlHasUnsavedChanges() { return original !== null && yamlText() !== original; }
function setYamlText(value, refresh = true) {
  document.getElementById('config').value = value;
  if (refresh) refreshYamlDiffView();
}
function esc(v) { return String(v ?? '—').replace(/[&<>"']/g, x => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[x]); }
function versionText(v) {
  if (v === null || v === undefined) return '—';
  const n = Number(v) >>> 0;
  return `${(n >>> 16) & 255}.${(n >>> 8) & 255}.${n & 255} (0x${n.toString(16).toUpperCase().padStart(8, '0')})`;
}
function serviceBadge(v) {
  const ok = v === 'active';
  return `<span class="badge ${ok ? 'badge-ok' : 'badge-bad'}">${ok ? t('active') : t('inactive')}</span>`;
}
function firmwareMarkup(version, detail = '') {
  if (version === null || version === undefined || version === '') return '—';
  const value = Number(version) >>> 0;
  const semantic = `${(value >>> 16) & 255}.${(value >>> 8) & 255}.${value & 255}`;
  const hex = `0x${value.toString(16).toUpperCase().padStart(8, '0')}`;
  return `v${semantic}<span class="firmware-meta">${esc(hex)}${detail ? ` · ${esc(detail)}` : ''}</span>`;
}
function otaPhaseBadge(phase) {
  const value = String(phase || '—');
  let tone = '';
  if (value === 'COMPLETE') tone = 'phase-complete';
  else if (['TRANSFER', 'PRECHECK', 'BOOTLOADER', 'APP_CHECK'].includes(value)) tone = 'phase-active';
  else if (['WAIT_OTACHECK', 'DISCONNECTED'].includes(value)) tone = 'phase-wait';
  return `<span class="phase-badge ${tone}">${esc(value)}</span>`;
}
const OTA_BUSY_PHASES = new Set(['PRECHECK', 'BOOTLOADER', 'TRANSFER', 'APP_CHECK']);

function otaProgressText(text) {
  const value = String(text || '');
  if (currentLang !== 'vi') return value;
  const translations = {
    'Connected; waiting for OTACHECK or manual command': 'Đã kết nối; chờ OTACHECK hoặc yêu cầu thủ công',
    'Bootloader connected; waiting for STM32 OTACHECK': 'Đã kết nối Bootloader; chờ STM32 gửi OTACHECK',
    'Automatic OTA enabled; waiting for OTACHECK or manual command': 'Đã bật OTA tự động; chờ OTACHECK hoặc yêu cầu thủ công',
    'Automatic OTA disabled; OTACHECK will be ignored': 'Đã tắt OTA tự động; OTACHECK sẽ được bỏ qua',
    'Automatic OTA disabled; OTACHECK ignored': 'Đã tắt OTA tự động; đã bỏ qua OTACHECK',
    'STM32 accepted update check; waiting for Bootloader OTACHECK': 'STM32 đã nhận yêu cầu kiểm tra; chờ Bootloader gửi OTACHECK',
    'STM32 did not enter bootloader after update request': 'STM32 chưa vào Bootloader sau yêu cầu kiểm tra OTA',
    'OTA complete; application confirmed': 'OTA hoàn tất; đã xác nhận Application',
    'Reading INFO after START': 'Đang đọc INFO sau START',
  };
  if (translations[value]) return translations[value];
  return value
    .replace(/^OTA failed: /, 'OTA thất bại: ')
    .replace(/waiting for new STM32 OTACHECK$/, 'chờ STM32 gửi OTACHECK mới');
}

function renderStatus(status) {
  latestStatus = status;
  const ota = status.otad_status || {};
  const device = ota.device || {};
  const firmware = ota.firmware || null;
  const folderFirmware = ota.folder_firmware || null;
  const percent = ota.progress === null || ota.progress === undefined ? 0 : Math.max(0, Math.min(100, Number(ota.progress)));
  const chunks = ota.total_chunks ? `${ota.sent_chunks}/${ota.total_chunks} chunk · ${percent.toFixed(1)}%` : '';
  const stm32Connected = ota.connected;

  document.getElementById('gwStatus').innerHTML = serviceBadge(status.gatewayd);
  document.getElementById('otaStatus').innerHTML = serviceBadge(status.otad);
  document.getElementById('stm32Status').innerHTML = `<span class="${stm32Connected ? 'ok' : 'bad'}">${stm32Connected ? t('connected') : t('disconnected')}</span>`;
  document.getElementById('otaPhase').innerHTML = otaPhaseBadge(ota.phase);
  const autoOtaEnabled = ota.auto_ota_enabled !== false;
  document.getElementById('autoOtaStatus').innerHTML = `<span class="${autoOtaEnabled ? 'ok' : 'bad'}">${autoOtaEnabled ? t('autoOtaEnabled') : t('autoOtaDisabled')}</span>`;
  const autoOtaToggle = document.getElementById('autoOtaToggle');
  autoOtaToggle.textContent = autoOtaEnabled ? t('disableAutoOta') : t('enableAutoOta');
  autoOtaToggle.disabled = ota.phase !== 'IDLE';
  document.querySelector('button[onclick="otaAction(\'request-update\')"]').disabled =
    OTA_BUSY_PHASES.has(ota.phase) || String(device.mode || '').toUpperCase() !== 'APP';
  const clientStatus = status.client_status?.channels || {};
  const activeClients = Object.entries(clientStatus)
    .filter(([, client]) => client && client.client_connected);
  const clients = document.getElementById('activeClients');
  clients.innerHTML = activeClients.length
    ? activeClients.map(([name, client]) => `<span class="client-chip"><code>${esc(name)}</code><small>${esc(client.virtual_path || '')}</small></span>`).join('')
    : `<span class="muted">${esc(t('noActiveClients'))}</span>`;
  const running = document.getElementById('runningFirmware');
  const folder = document.getElementById('folderFirmware');
  running.closest('.stat-card').classList.add('stat-card-firmware');
  const folderCard = folder.closest('.stat-card');
  folderCard.classList.toggle('stat-card-firmware', Boolean(folderFirmware));
  folderCard.classList.toggle('stat-card-empty', !folderFirmware);
  running.innerHTML = firmwareMarkup(device.firmware, device.mode || '');
  if (folderFirmware) {
    const candidateVersion = folderFirmware.version ? parseInt(String(folderFirmware.version), 16) : null;
    const fileName = folderFirmware.path ? String(folderFirmware.path).split('/').pop() : '';
    folder.innerHTML = firmwareMarkup(candidateVersion, fileName);
  } else {
    folder.textContent = t('noFirmware');
  }

  const lastResult = ota.last_result || null;
  const failure = lastResult?.phase === 'FAILED' ? lastResult.text : '';
  const stateText = otaProgressText(failure || ota.progress_text) || '—';
  const checkText = ota.last_otacheck_at
    ? `${currentLang === 'vi' ? 'OTACHECK gần nhất' : 'Last OTACHECK'}: ${ota.last_otacheck_at}`
    : '';
  document.getElementById('otaStateDetail').textContent = [stateText, checkText].filter(Boolean).join(' · ');

  const progressArea = document.getElementById('progressArea');
  if (percent > 0) {
    progressArea.style.display = 'block';
    document.getElementById('progressBar').style.width = percent + '%';
    document.getElementById('progressText').textContent = `${otaProgressText(ota.progress_text)} ${chunks}`;
  } else {
    progressArea.style.display = 'none';
  }

}

function otaLibrarySize(bytes) {
  const value = Number(bytes) || 0;
  if (value < 1024) return `${value} B`;
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KiB`;
  return `${(value / (1024 * 1024)).toFixed(2)} MiB`;
}

function otaLibraryTime(seconds) {
  const value = Number(seconds) || 0;
  if (!value) return '—';
  const locale = currentLang === 'vi' ? 'vi-VN' : 'en-GB';
  return new Intl.DateTimeFormat(locale, {dateStyle: 'short', timeStyle: 'medium'}).format(new Date(value * 1000));
}

function otaLibraryVersion(file) {
  if (file.version_value === null || file.version_value === undefined) {
    return `<span class="ota-library-version" title="${esc(t('otaLibraryVersionUnavailable'))}">VER —</span>`;
  }
  const value = Number(file.version_value) >>> 0;
  const semantic = `${(value >>> 16) & 255}.${(value >>> 8) & 255}.${value & 255}`;
  const raw = String(file.version || value.toString(16).toUpperCase().padStart(8, '0'));
  return `<span class="ota-library-version" title="VER ${esc(raw)}">VER ${semantic}</span>`;
}

function firmwareLibraryElement(kind, suffix) {
  return document.getElementById((kind === 'laser' ? 'laser' : 'ota') + suffix);
}

function firmwareLibraryUrl(kind) {
  return kind === 'laser' ? '/api/laser-ota/library' : '/api/ota-library';
}

function renderOtaLibrary(library, kind = 'main') {
  latestOtaLibraries[kind] = library;
  const waiting = Array.isArray(library.firmware) ? library.firmware : [];
  const backups = Array.isArray(library.backups) ? library.backups : [];
  const uploads = Array.isArray(library.uploads) ? library.uploads : [];
  const allowed = Boolean(library.swap_allowed);
  const promoteAllowed = Boolean(library.promote_allowed);
  firmwareLibraryElement(kind, 'FirmwareDirectory').textContent = library.firmware_directory || '—';
  firmwareLibraryElement(kind, 'BackupDirectory').textContent = library.backup_directory || '—';
  firmwareLibraryElement(kind, 'UploadDirectory').textContent = library.upload_directory || '—';
  const itemMarkup = (file, action = '') => `<div class="ota-library-item"><div class="ota-library-item-main"><b>${esc(file.name)}</b><small>${esc(file.path)} · ${otaLibrarySize(file.size)} · ${otaLibraryTime(file.modified)}</small></div><div class="ota-library-item-end">${kind === "laser" ? "" : otaLibraryVersion(file)}${action}</div></div>`;
  firmwareLibraryElement(kind, 'UploadList').innerHTML = uploads.length
    ? uploads.map(file => itemMarkup(file,
        `<button class="btn btn-primary" type="button" data-promote-upload="${esc(file.path)}" ${promoteAllowed ? '' : 'disabled'}>${esc(t('otaUploadPromote'))}</button>`)).join('')
    : '';
  firmwareLibraryElement(kind, 'FirmwareList').innerHTML = waiting.length
    ? waiting.map(file => itemMarkup(file)).join('')
    : `<div class="ota-library-empty">${esc(t('otaLibraryEmptyWaiting'))}</div>`;
  firmwareLibraryElement(kind, 'BackupList').innerHTML = backups.length
    ? backups.map(file => itemMarkup(file,
        `<button class="btn btn-primary" type="button" data-swap-backup="${esc(file.path)}" ${allowed ? '' : 'disabled'}>${esc(t('otaLibrarySwap'))}</button>` +
        `<button class="btn btn-danger" type="button" data-delete-backup="${esc(file.path)}" ${allowed ? '' : 'disabled'}>${esc(t('otaLibraryDelete'))}</button>`)).join('')
    : `<div class="ota-library-empty">${esc(t('otaLibraryEmptyBackup'))}</div>`;
  const notice = firmwareLibraryElement(kind, 'LibraryNotice');
  const waitingForIdle = !promoteAllowed && uploads.length > 0;
  notice.classList.toggle('warning', !allowed || waitingForIdle);
  notice.textContent = !allowed ? t('otaLibraryBusy')
    : (!promoteAllowed && uploads.length ? t('otaLibraryWaitIdle') : t('otaLibraryReady'));
  firmwareLibraryElement(kind, 'LibraryGroup').querySelectorAll('[data-swap-backup]').forEach(button => {
    button.addEventListener('click', () => swapOtaBackup(button.dataset.swapBackup || '', kind));
  });
  firmwareLibraryElement(kind, 'LibraryGroup').querySelectorAll('[data-delete-backup]').forEach(button => {
    button.addEventListener('click', () => deleteOtaBackup(button.dataset.deleteBackup || '', kind));
  });
  firmwareLibraryElement(kind, 'LibraryGroup').querySelectorAll('[data-promote-upload]').forEach(button => {
    button.addEventListener('click', () => promoteOtaUpload(button.dataset.promoteUpload || '', kind));
  });
}

function updateOtaUploadSelection(kind = 'main') {
  const input = firmwareLibraryElement(kind, 'UploadInput');
  const button = firmwareLibraryElement(kind, 'UploadButton');
  button.disabled = !input.files || input.files.length !== 1;
  firmwareLibraryElement(kind, 'UploadStatus').textContent = '';
}

async function uploadOtaFirmware(kind = 'main') {
  const input = firmwareLibraryElement(kind, 'UploadInput');
  const button = firmwareLibraryElement(kind, 'UploadButton');
  const status = firmwareLibraryElement(kind, 'UploadStatus');
  const file = input.files && input.files[0];
  if (!file) return;
  if (file.size > (kind === 'laser' ? 0x1c800 : 2 * 1024 * 1024)) {
    status.classList.add('bad');
    status.textContent = kind === 'laser' ? 'File vượt quá kích thước APP2.' : 'File vượt quá giới hạn 2 MiB.';
    return;
  }
  button.disabled = true;
  button.setAttribute('aria-busy', 'true');
  status.classList.remove('bad');
  status.textContent = t('otaUploadUploading');
  try {
    const response = await fetch(firmwareLibraryUrl(kind) + '/upload?filename=' + encodeURIComponent(file.name), {
      method: 'POST', credentials: 'same-origin',
      headers: {'Content-Type': 'application/octet-stream'}, body: file
    });
    const result = await response.json();
    if (response.status === 401) { window.location.replace('/'); throw new Error('Phiên đăng nhập đã hết hạn'); }
    if (!response.ok) throw new Error(result.error || result.message || response.statusText);
    renderOtaLibrary(result, kind);
    input.value = '';
    status.textContent = t('otaUploadSuccess');
    addNotification(result.message || t('otaUploadSuccess'));
  } catch (error) {
    status.classList.add('bad');
    status.textContent = 'Lỗi upload: ' + error.message;
  } finally {
    button.removeAttribute('aria-busy');
    button.disabled = !input.files || input.files.length !== 1;
  }
}

async function promoteOtaUpload(path, kind) {
  const name = String(path).split('/').pop() || path;
  if (!(await confirmOperator(tf('otaUploadPromoteConfirm', {name}), t('otaLibraryTitle')))) return;
  try {
    const result = await request(firmwareLibraryUrl(kind) + '/promote', {upload_path: path});
    if (!result.refresh_error) renderOtaLibrary(result, kind);
    addNotification(result.message || t('otaUploadPromote'));
    if (result.refresh_error) await refreshFirmwareLibrary(kind);
    await (kind === 'laser' ? refreshLaserOta() : refreshOtaStatus(true));
  } catch (error) {
    const notice = firmwareLibraryElement(kind, 'LibraryNotice');
    notice.classList.add('warning');
    notice.textContent = t('otaUploadPromoteError') + error.message;
  }
}

async function refreshOtaLibrary() {
  await Promise.all([refreshFirmwareLibrary('main'), refreshFirmwareLibrary('laser')]);
}

async function refreshFirmwareLibrary(kind) {
  try {
    renderOtaLibrary(await request(firmwareLibraryUrl(kind)), kind);
  } catch (error) {
    const notice = firmwareLibraryElement(kind, 'LibraryNotice');
    notice.classList.add('warning');
    notice.textContent = 'Lỗi đọc thư viện OTA: ' + error.message;
  }
}

async function swapOtaBackup(path, kind) {
  const name = String(path).split('/').pop() || path;
  if (!(await confirmOperator(tf('otaLibrarySwapConfirm', {name}), t('otaLibraryTitle')))) return;
  try {
    const result = await request(firmwareLibraryUrl(kind) + '/swap', {backup_path: path});
    renderOtaLibrary(result, kind);
    addNotification(result.message || t('otaLibraryReady'));
    await (kind === 'laser' ? refreshLaserOta() : refreshOtaStatus(true));
  } catch (error) {
    const notice = firmwareLibraryElement(kind, 'LibraryNotice');
    notice.classList.add('warning');
    notice.textContent = 'Lỗi đổi firmware: ' + error.message;
  }
}

async function deleteOtaBackup(path, kind) {
  const name = String(path).split('/').pop() || path;
  if (!(await confirmOperator(tf('otaLibraryDeleteConfirm', {name}), t('otaLibraryTitle'), true))) return;
  try {
    const result = await request(firmwareLibraryUrl(kind) + '/delete', {backup_path: path});
    renderOtaLibrary(result, kind);
    addNotification(result.message || t('otaLibraryDelete'));
    await (kind === 'laser' ? refreshLaserOta() : refreshOtaStatus(true));
  } catch (error) {
    const notice = firmwareLibraryElement(kind, 'LibraryNotice');
    notice.classList.add('warning');
    notice.textContent = t('otaLibraryDeleteError') + error.message;
  }
}

/* ── Load all ─────────────────────────────────────────────────── */
async function loadAll() {
  try {
    const [status, config, ports] = await Promise.all([
      request('/api/status'),
      request('/api/config'),
      request('/api/serial-ports')
    ]);
    renderStatus(status);
    original = config.yaml;
    setYamlText(config.yaml, false);
    hideYamlDiff();
    fillForm(config.candidate);
    currentChannels = structuredClone(config.candidate.channels || {});
    renderPriorityList();
    renderChannelTable();
    existingModuleNames = new Set([
      ...Object.keys(config.candidate.protocols || {}),
      ...Object.keys(config.candidate.channels || {})
    ]);
    existingMuxChannelIds = new Set(Object.values(config.candidate.channels || {})
      .map(channel => Number(channel.channel_id))
      .filter(channelId => Number.isInteger(channelId)));
    defaultModuleNames();
    discoveredPorts = ports.ports || [];
    discoveredDevices = ports.devices || {};
    const configuredPort = config.candidate.drivers.stm32_uart.connection.port;
    document.getElementById('serialRole').value = serialRoleForPort(configuredPort, discoveredDevices[configuredPort]);
    filterPortsByRole();
  } catch (e) {
    addNotification('Lỗi tải cấu hình: ' + e.message);
  }
}

/* ── Form helpers ─────────────────────────────────────────────── */
function setSelect(id, value) {
  const el = document.getElementById(id);
  if ([...el.options].some(x => x.value === String(value))) el.value = String(value);
}

function fillForm(config) {
  const c = config.drivers.stm32_uart.connection;
  const io = config.drivers.stm32_uart.io;
  document.getElementById('port').value = c.port;
  setSelect('baudrate', c.baudrate);
  setSelect('parity', c.parity);
  setSelect('flow', c.flow_control);
  document.getElementById('readTimeout').value = io.read_timeout;
  document.getElementById('writeTimeout').value = io.write_timeout;
}

function friendlyPort(port, device = '') {
  const name = String(port).split('/').pop();
  const linuxDevice = String(device).split('/').pop();
  const serial = (name.match(/_([A-Za-z0-9]{8,})-if\d+$/) || [])[1];
  if (String(port) === B300_RS485_PORT) {
    return `RS485 B300 đã xác minh — ${linuxDevice || 'USB Dual Serial if00'} (đường dẫn ổn định)`;
  }
  if (isB300Rs485Port(port, device)) return `RS485 B300 — ${name} (alias kernel; không dùng để lưu)`;
  if (/^ttyACM\d+$/.test(name)) return `USB Serial ACM — ${name} (chưa xác minh RS232/RS485)`;
  if (/^ttyUSB\d+$/.test(name)) return `USB serial — ${name} (chưa xác minh RS232/RS485)`;
  if (name.includes('Quectel')) return `Modem 4G Quectel${linuxDevice ? ' — ' + linuxDevice : ''} (không dùng cho STM32)`;
  if (name.includes('USB_Dual_Serial')) return `USB-UART kép${linuxDevice ? ' — ' + linuxDevice : ''}${serial ? ' — ' + serial : ''} (xác nhận vai trò trước khi chọn)`;
  if (name.includes('1a86_USB_Single_Serial')) return `USB-UART CH340/CH341${linuxDevice ? ' — ' + linuxDevice : ''}${serial ? ' — ' + serial : ''}`;
  // A CH340 device alone does not prove whether it is the EdgeBox RS485
  // interface or an external adapter.  Keep the label neutral until a
  // hardware loopback/STM32 INFO test verifies the connector mapping.
  if (name === 'usb-1a86_5523-if00-port0') {
    return 'USB Serial CH340/CH341 — cần xác nhận vai trò';
  }
  if (name.includes('1a86_USB_Single_Serial')) return `USB-UART CH340/CH341${serial ? ' — ' + serial : ''}`;
  if (name.includes('Quectel')) return `Modem 4G Quectel${serial ? ' — ' + serial : ''} (không dùng cho STM32)`;
  if (name.includes('USB_Dual_Serial')) return `USB-UART kép${serial ? ' — ' + serial : ''} (xác nhận vai trò trước khi chọn)`;
  if (name.startsWith('usb-')) return `USB Serial khác${serial ? ' — ' + serial : ''} (xác nhận vai trò trước khi chọn)`;
  return name;
}

const B300_RS485_PORT = '/dev/serial/by-id/usb-1a86_USB_Dual_Serial_5AFA019614-if00';

function isB300Rs485Port(port, device = '') {
  const verifiedDevice = discoveredDevices[B300_RS485_PORT] || '';
  return String(port) === B300_RS485_PORT ||
    (verifiedDevice !== '' && String(port) === verifiedDevice);
}

function isAcmPort(port, device = '') {
  return /^ttyACM\d+$/.test(String(port).split('/').pop()) || /^ttyACM\d+$/.test(String(device).split('/').pop());
}

function isUsbPort(port, device = '') {
  return /^ttyUSB\d+$/.test(String(port).split('/').pop()) || /^ttyUSB\d+$/.test(String(device).split('/').pop());
}

function isKernelSerialPort(port) {
  return /^tty(?:ACM|USB)\d+$/.test(String(port).split('/').pop());
}

function serialRoleForPort(port, device = '') {
  if (isB300Rs485Port(port, device)) return 'RS485';
  return 'UNVERIFIED';
}

function filterPortsByRole() {
  const role = document.getElementById('serialRole').value;
  const current = document.getElementById('port').value;
  const ports = role === 'RS485'
    ? discoveredPorts.filter(port => String(port) === B300_RS485_PORT)
    : discoveredPorts.filter(port => isKernelSerialPort(port) && !isB300Rs485Port(port, discoveredDevices[port]));
  // A Linux ttyACM/ttyUSB name says nothing about its electrical interface.
  // Only the documented B300 by-id path is offered as verified RS485; all other
  // kernel serial devices remain explicitly unverified.
  const selected = ports.includes(current) ? current : (ports[0] || current);
  if (ports.length) document.getElementById('port').value = selected;
  setPorts(ports, selected, discoveredDevices);
}

function setPorts(ports, current, devices = {}) {
  const el = document.getElementById('portChoice');
  el.innerHTML = '';
  if (!ports.length) {
    const option = document.createElement('option');
    option.textContent = 'Không phát hiện cổng RS485 B300 đã xác minh';
    option.disabled = true;
    option.selected = true;
    el.appendChild(option);
    return;
  }
  for (const port of ports) {
    const option = document.createElement('option');
    option.value = port;
    option.textContent = friendlyPort(port, devices[port]);
    option.title = port + (devices[port] ? ' → ' + devices[port] : '');
    option.selected = port === current;
    el.appendChild(option);
  }
  if (!ports.length) el.innerHTML = '<option>' + t('scanHint') + '</option>';
}

function copyPortChoice() {
  const value = document.getElementById('portChoice').value;
  if (value.startsWith('/dev/')) document.getElementById('port').value = value;
}

function renderPriorityList() {
  const items = Object.entries(currentChannels || {})
    .filter(([, ch]) => ch.enabled !== false)
    .sort((a, b) => Number(b[1].priority || 0) - Number(a[1].priority || 0) || a[0].localeCompare(b[0]));
  const list = document.getElementById('priorityList');
  list.innerHTML = items.length
    ? items.map(([name, ch]) =>
        `<li><b>${esc(ch.label || name)}</b> — ${esc(ch.priority)}${name === 'ota' ? ' · OTA' : ''}${Array.isArray(ch.blocked_by) && ch.blocked_by.includes('ota') ? ' · ' + t('blockOnOta') : ''}</li>`
      ).join('')
    : '<li class="muted">' + t('connectToSee') + '</li>';
  previewModulePriority();
}

function previewModulePriority() {
  const input = document.getElementById('modulePriority');
  const hint = document.getElementById('priorityHint');
  const priority = Number(input.value);
  if (!Number.isInteger(priority) || priority < 0 || priority > 254) {
    hint.textContent = 'Nhập priority từ 0 đến 254; 255 chỉ dành cho OTA.';
    return;
  }
  const ahead = Object.entries(currentChannels || {})
    .filter(([, ch]) => ch.enabled !== false && Number(ch.priority) > priority)
    .sort((a, b) => Number(b[1].priority) - Number(a[1].priority));
  const before = ahead.length ? `Sau ${ahead.map(([name]) => name).join(', ')}.` : 'Đứng đầu các module thường; vẫn sau OTA.';
  hint.textContent = `Module mới priority ${priority}. ${before}`;
}

function defaultModuleNames() {
  const input = document.getElementById('moduleName');
  const name = input.value.trim();
  const error = document.getElementById('moduleNameError');
  if (editingModuleName) return;
  if (!moduleLabelManual) document.getElementById('moduleLabel').value = name ? name.replace(/[_-]/g, ' ').replace(/\b\w/g, c => c.toUpperCase()) : '';
  if (!modulePortManual) document.getElementById('modulePort').value = name ? 'tty-' + name.replaceAll('_', '-') : '';
  let msg = '';
  if (name && !/^[a-z][a-z0-9_]{0,31}$/.test(name)) msg = t('moduleNamePattern');
  else if (name && existingModuleNames.has(name)) msg = t('moduleNameExists');
  input.setCustomValidity(msg);
  error.textContent = msg;
  const channelInput = document.getElementById('moduleChannelId');
  if (!channelInput.value) channelInput.value = String(nextAvailableMuxChannelId());
  validateModuleChannelId();
}

function editModuleChannel(name) {
  const channel = currentChannels[name];
  if (!channel || channel.protected) return;
  editingModuleName = name;
  moduleLabelManual = true;
  modulePortManual = true;
  document.getElementById('moduleName').value = name;
  document.getElementById('moduleName').readOnly = true;
  document.getElementById('moduleLabel').value = channel.label || name;
  document.getElementById('modulePort').value = channel.virtual_port || ('tty-' + name);
  document.getElementById('moduleChannelId').value = String(channel.channel_id);
  document.getElementById('modulePriority').value = String(channel.priority);
  document.getElementById('blockOta').checked = Array.isArray(channel.blocked_by) && channel.blocked_by.includes('ota');
  document.getElementById('moduleNameError').textContent = '';
  validateModuleChannelId();
  const submit = document.querySelector('button[onclick="registerModule()"]');
  submit.textContent = t('updateModule');
  showPage('modules');
  showModuleSubpage('register');
}

function resetModuleEditor() {
  editingModuleName = null;
  const nameInput = document.getElementById('moduleName');
  nameInput.readOnly = false;
  nameInput.value = '';
  moduleLabelManual = false;
  modulePortManual = false;
  document.getElementById('moduleChannelId').value = String(nextAvailableMuxChannelId());
  document.querySelector('button[onclick="registerModule()"]').textContent = t('addModule');
  defaultModuleNames();
}

function nextAvailableMuxChannelId() {
  for (let channelId = 3; channelId <= 254; channelId += 1) {
    if (!RESERVED_CHANNEL_IDS.has(channelId) && !existingMuxChannelIds.has(channelId)) return channelId;
  }
  return 0;
}

function validateModuleChannelId() {
  const input = document.getElementById('moduleChannelId');
  const error = document.getElementById('moduleChannelError');
  const channelId = Number(input.value);
  let msg = '';
  if (!Number.isInteger(channelId) || channelId < 1 || channelId > 254) {
    msg = t('muxChannelRange');
  } else if (RESERVED_CHANNEL_IDS.has(channelId)) {
    msg = tf('muxChannelReserved', {id: channelId});
  } else if (existingMuxChannelIds.has(channelId) && (!editingModuleName || Number(currentChannels[editingModuleName]?.channel_id) !== channelId)) {
    msg = tf('muxChannelUsed', {id: channelId});
  }
  input.setCustomValidity(msg);
  error.textContent = msg;
}

function sectionBounds(text, section) {
  const header = new RegExp('^'+section+':\\s*$', 'm').exec(text);
  if (!header) throw new Error('Không tìm thấy block YAML: ' + section);
  const after = header.index + header[0].length;
  let next=/\n[A-Za-z_][A-Za-z0-9_]*:\s*$/m;
  next.lastIndex = after;
  const found = next.exec(text.slice(after));
  return { start: after, end: found ? after + found.index : text.length };
}

function addToSection(text, section, block) {
  const bounds = sectionBounds(text, section);
  return text.slice(0, bounds.end).replace(/\s*$/, '') + '\n' + block + text.slice(bounds.end);
}

function removeChannelBlock(text, name) {
  const bounds = sectionBounds(text, 'channels');
  const block = text.slice(bounds.start, bounds.end);
  const escapedName = name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const start = new RegExp('^  ' + escapedName + ':\\s*(?:#.*)?\\r?$', 'm').exec(block);
  if (!start) throw new Error('Không tìm thấy channel trong YAML: ' + name);
  const afterStart = start.index + start[0].length;
  const next = /^  [A-Za-z_][A-Za-z0-9_-]*:\s*(?:#.*)?\r?$/m;
  next.lastIndex = afterStart;
  const following = next.exec(block.slice(afterStart));
  const end = following ? afterStart + following.index : block.length;
  return text.slice(0, bounds.start) + block.slice(0, start.index) + block.slice(end) + text.slice(bounds.end);
}

async function setModuleChannelEnabled(name, enabled) {
  if (!name || !currentChannels[name] || currentChannels[name].protected) return;
  try {
    const bounds = sectionBounds(yamlText(), 'channels');
    const source = yamlText();
    const block = source.slice(bounds.start, bounds.end);
    const escapedName = name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    const start = new RegExp('^  ' + escapedName + ':\\s*(?:#.*)?\\r?$', 'm').exec(block);
    if (!start) throw new Error('Không tìm thấy channel trong YAML: ' + name);
    const afterStart = start.index + start[0].length;
    const next = /^  [A-Za-z_][A-Za-z0-9_-]*:\s*(?:#.*)?\r?$/m;
    const following = next.exec(block.slice(afterStart));
    const end = following ? afterStart + following.index : block.length;
    const channelBlock = block.slice(start.index, end);
    const value = enabled ? 'true' : 'false';
    const enabledLine = /^    enabled:\s*(?:true|false)\s*(?:#.*)?\r?$/m;
    const updatedBlock = enabledLine.test(channelBlock)
      ? channelBlock.replace(enabledLine, '    enabled: ' + value)
      : channelBlock.slice(0, start[0].length) + '\n    enabled: ' + value + channelBlock.slice(start[0].length);
    setYamlText(source.slice(0, bounds.start) + block.slice(0, start.index) + updatedBlock + block.slice(end) + source.slice(bounds.end));
    if (!(await confirmOperator((enabled ? 'Bật' : 'Tắt') + ' module ' + name + ' và restart gatewayd?'))) {
      setYamlText(source);
      return;
    }
    await applyWorkingConfiguration('Đã ' + (enabled ? 'bật' : 'tắt') + ' module ' + name + '; gatewayd đã restart.');
    currentChannels[name].enabled = enabled;
    renderChannelTable();
  } catch (error) { await loadAll(); moduleOut('LỖI: ' + error.message); }
}

/* ── YAML manipulation ────────────────────────────────────────── */
function yamlValue(value) { return JSON.stringify(String(value)); }
function replaceScalar(text, key, value) {
  const pattern = new RegExp('^(\\s*' + key + ':\\s*).*$', 'm');
  if (!pattern.test(text)) throw new Error('Không tìm thấy trường YAML: ' + key);
  return text.replace(pattern, '$1' + value);
}

function enableYamlEdit() {
  document.getElementById('config').readOnly = false;
  OUT('Đã bật sửa YAML nâng cao. Bạn vẫn phải nhấn Kiểm tra trước khi Lưu/Áp dụng.');
}

async function applyWorkingConfiguration(successMessage) {
  const response = await request('/api/config/apply', { yaml: yamlText() });
  if (!response.ok) throw new Error(response.message || 'Không thể áp dụng cấu hình Gateway.');
  original = yamlText();
  OUT(successMessage || response.message);
  await loadAll();
}

function fillUart() {
  try {
    const port = document.getElementById('port').value.trim();
    if (!port.startsWith('/dev/')) throw new Error('Chọn hoặc nhập đường dẫn UART /dev/... trước.');
    let text = yamlText();
    text = replaceScalar(text, 'port', yamlValue(port));
    text = replaceScalar(text, 'baudrate', document.getElementById('baudrate').value);
    text = replaceScalar(text, 'parity', document.getElementById('parity').value);
    text = replaceScalar(text, 'flow_control', document.getElementById('flow').value);
    text = replaceScalar(text, 'read_timeout', document.getElementById('readTimeout').value);
    text = replaceScalar(text, 'write_timeout', document.getElementById('writeTimeout').value);
    setYamlText(text);
    return true;
  } catch (error) { OUT('LỖI: ' + error.message); }
}

async function applyGatewayForm() {
  if (!fillUart()) return;
  if (!(await confirmOperator('Lưu cấu hình Gateway, tạo backup và restart gatewayd?'))) return;
  try {
    await applyWorkingConfiguration('Đã áp dụng cấu hình Gateway; gatewayd đã restart.');
  } catch (error) { OUT('LỖI: ' + error.message); }
}

async function createTemplate() {
  if (!(await confirmOperator('Thay toàn bộ YAML hiện tại bằng Gateway OTA + VDA có chú thích?'))) return;
  const port = document.getElementById('port').value.trim();
  if (!port.startsWith('/dev/')) { OUT('LỖI: Chọn hoặc nhập đường dẫn UART /dev/... trước.'); return; }
  const b = document.getElementById('baudrate').value, p = document.getElementById('parity').value;
  const f = document.getElementById('flow').value, r = document.getElementById('readTimeout').value;
  const w = document.getElementById('writeTimeout').value;
  setYamlText(
`# =============================================================================
# CẤU HÌNH GATEWAY B300
# =============================================================================
# Chỉ gatewayd được mở UART vật lý. Client kết nối qua PTY.
# Mỗi PTY = 1 MUX Channel ID. Thêm channel mới qua tab "Module client".
# Sau khi sửa: Kiểm tra (Validate) → Lưu (Save) → Áp dụng & Restart.
# =============================================================================
version: 2                    # Phiên bản schema cấu hình Gateway

# =============================================================================
# RUNTIME — thư mục chứa các PTY
# =============================================================================
runtime:
  directory: /run/b300        # Nơi gatewayd tạo các cổng ảo tty-*

# =============================================================================
# DRIVERS — cổng vật lý (chỉ gatewayd mở)
# =============================================================================
drivers:
  stm32_uart:
    type: serial              # Driver UART/USB-UART dùng pyserial
    enabled: true             # Chỉ một driver vật lý được phép bật
    label: Main STM32 UART    # Tên hiển thị trên WebUI
    connection:
      port: ${yamlValue(port)} # Đường dẫn Linux ổn định, ưu tiên /dev/serial/by-id
      baudrate: ${b}          # Phải khớp với STM32
      data_bits: 8            # Độ dài mỗi ký tự UART
      parity: ${p}            # none / even / odd
      stop_bits: 1            # Số stop bit UART
      flow_control: ${f}      # none / rtscts / xonxoff
    io:
      read_size: 4096         # Số byte tối đa lấy trong một lần đọc
      read_timeout: ${r}      # Giới hạn chờ đọc, đơn vị giây
      write_timeout: ${w}     # Giới hạn chờ ghi, đơn vị giây

# =============================================================================
# PROTOCOLS — loại transport
# =============================================================================
protocols:
  ota:
    type: mux_v1              # Mọi dữ liệu COM3 đều nằm trong phong bì MUX V1
    protected: false          # Khóa quản lý nằm ở channels.ota
    label: B300 OTA           # Tên hiển thị của protocol
  vda:
    type: mux_v1              # Payload VDA đi trong MUX V1
    protected: false          # VDA là client thường
    label: B300 VDA           # Tên hiển thị của protocol
  mux_v1:
    type: mux_v1              # Protocol chung cho client mới
    protected: false          # Client mới có thể quản lý qua WebUI
    label: B300 MUX V1        # Tên transport dùng chung
    max_payload: 480          # Payload tối đa mỗi MUX frame, byte

# =============================================================================
# CHANNELS — cổng ảo
# enabled: true  → gatewayd tạo PTY
# protected: true → không xóa qua WebUI
# blocked_by: [ota] → chặn TX khi OTA đang chạy
# =============================================================================
channels:
  # ---------------------------------------------------------------------------
  # OTA — Cập nhật firmware STM32. Priority cao nhất. Không bị chặn.
  # ---------------------------------------------------------------------------
  ota:
    enabled: true             # Luôn tạo /run/b300/tty-ota
    protected: true           # OTA là kênh duy nhất không cho xóa/tắt
    label: ota                # Tên hiển thị kênh
    driver: stm32_uart        # Dùng UART vật lý ở trên
    protocol: ota             # Tham chiếu protocols.ota
    channel_id: 1             # MUX ID OTA, phải khớp Bootloader/Application
    virtual_port: tty-ota     # Tạo /run/b300/tty-ota
    # 255 dành riêng cho OTA — cao nhất.
    priority: 255             # Cao nhất, dành riêng cho OTA
    blocked_by: []            # OTA không bị chặn bởi mode nào
  # ---------------------------------------------------------------------------
  # VDA — Giao tiếp VDA5050. Bị chặn TX khi OTA đang chạy.
  # ---------------------------------------------------------------------------
  vda:
    enabled: true             # Tạo /run/b300/tty-vda
    protected: false          # Có thể bật/tắt hoặc xóa trên WebUI
    label: vda                # Tên hiển thị kênh
    driver: stm32_uart        # Dùng UART vật lý ở trên
    protocol: vda             # Tham chiếu protocols.vda
    channel_id: 2             # MUX ID VDA, phải khớp Application
    virtual_port: tty-vda     # Tạo /run/b300/tty-vda
    priority: 60              # Thấp hơn OTA, cao hơn client thường
    blocked_by: [ota]         # Chặn TX VDA trong OTA mode
`);
  OUT('Đã tạo YAML mẫu từ form. Hãy nhấn Kiểm tra trước khi Lưu/Áp dụng.');
}



async function deleteModuleChannel(name) {
  if (!name || !currentChannels[name]) return;
  if (name === 'ota') { moduleOut('Khong the xoa OTA'); return; }
  if (!(await confirmOperator(t('deleteConfirm') + ' ' + name + ' (MUX ID ' + currentChannels[name].channel_id + ') và restart gatewayd?'))) return;
  try {
    const channelId = Number(currentChannels[name].channel_id);
    const text = removeChannelBlock(yamlText(), name);
    setYamlText(text);
    await applyWorkingConfiguration('Đã xóa module ' + name + '; gatewayd đã restart.');
    delete currentChannels[name];
    existingModuleNames.delete(name);
    if (Number.isInteger(channelId)) existingMuxChannelIds.delete(channelId);
    renderPriorityList();
    renderChannelTable();
    moduleOut(t('deleted') + ' ' + name);
  } catch (e) { await loadAll(); moduleOut(t('deleteError') + ': ' + e.message); }
}

async function registerModule() {
  try {
    defaultModuleNames();
    const nameInput = document.getElementById('moduleName');
    const editing = editingModuleName;
    if (!nameInput.checkValidity()) throw new Error(nameInput.validationMessage);
    const name = nameInput.value.trim(), label = document.getElementById('moduleLabel').value.trim();
    const port = document.getElementById('modulePort').value.trim();
    validateModuleChannelId();
    const channelIdInput = document.getElementById('moduleChannelId');
    if (!channelIdInput.checkValidity()) throw new Error(channelIdInput.validationMessage);
    const channelId = Number(channelIdInput.value);
    const priority = Number(document.getElementById('modulePriority').value);
    const blocked = document.getElementById('blockOta').checked;
    if (!/^[a-z][a-z0-9_]{0,31}$/.test(name)) throw new Error('Tên module không hợp lệ.');
    if (!/^tty-[a-z][a-z0-9_-]*$/.test(port)) throw new Error('Cổng ảo phải có dạng tty-ten-module.');
    const ownChannelId = editing ? Number(currentChannels[editing]?.channel_id) : -1;
    if (!Number.isInteger(channelId) || channelId < 1 || channelId > 254 || RESERVED_CHANNEL_IDS.has(channelId) || (existingMuxChannelIds.has(channelId) && channelId !== ownChannelId)) throw new Error('MUX Channel ID không hợp lệ hoặc đã được dùng.');
    if (!Number.isInteger(priority) || priority < 0 || priority > 254) throw new Error('Priority module mới phải trong khoảng 0..254; OTA giữ 255.');
    let text = yamlText();
    if (!editing && new RegExp('^  ' + name + '\\s*:\\s*$', 'm').test(text)) throw new Error('Tên module/protocol đã tồn tại: ' + name);
    if (!new RegExp('^  mux_v1\\s*:\\s*$', 'm').test(text)) {
      text = text.replace(/^(protocols:)/m, '$1\n  mux_v1:\n    type: mux_v1\n    protected: false\n    label: B300 MUX V1\n    max_payload: 480');
    }
    const channel = `  # ---------------------------------------------------------------------------\n  # ${label} — MUX channel ${channelId}, thêm từ WebUI\n  # Cổng ảo: ${port}. Nếu không dùng nữa, xóa block này qua WebUI.\n  # ---------------------------------------------------------------------------\n  ${name}:\n    enabled: true             # true → gatewayd tạo /run/b300/${port}\n    protected: false          # false → có thể sửa/xóa qua WebUI\n    label: ${yamlValue(label)}  # Tên hiển thị, không ảnh hưởng kỹ thuật\n    driver: stm32_uart        # Cổng vật lý (luôn là stm32_uart)\n    protocol: mux_v1          # Loại transport (mux_v1 là MUX V1 envelope)\n    channel_id: ${channelId}      # MUX Channel ID, phải khớp với STM32\n    virtual_port: ${port}         # Tên PTY, sẽ tạo tại /run/b300/${port}\n    priority: ${priority}         # Số lớn hơn = ưu tiên cao hơn. OTA=255, VDA=60\n    blocked_by: ${blocked ? '[ota]' : '[]'}  # [ota] = chặn TX khi OTA đang chạy. [] = không chặn\n`;
    if (editing) text = removeChannelBlock(text, editing);
    text = addToSection(text, 'channels', channel);
    setYamlText(text);
    const operation = editing ? 'Cập nhật' : 'Thêm';
    if (!(await confirmOperator(operation + ' module ' + name + ' và restart gatewayd?'))) {
      await loadAll();
      return;
    }
    await applyWorkingConfiguration('Đã ' + (editing ? 'cập nhật' : 'thêm') + ' module ' + name + '; gatewayd đã restart.');
    currentChannels[name] = {
      enabled: true,
      protected: false,
      label,
      protocol: 'mux_v1',
      channel_id: channelId,
      virtual_port: port,
      priority,
      blocked_by: blocked ? ['ota'] : []
    };
    renderPriorityList();
    renderChannelTable();
    existingModuleNames.add(name);
    existingMuxChannelIds.add(channelId);
    resetModuleEditor();
    moduleOut('Đã ' + (editing ? 'cập nhật' : 'thêm') + ' MUX channel ' + channelId + ' cho module ' + name + '. Hãy đăng ký cùng Channel ID ở STM32 trước khi client gửi dữ liệu.');
  } catch (e) { await loadAll(); moduleOut('LỖI: ' + e.message); }
}

/* ── API actions ──────────────────────────────────────────────── */
async function validateConfig() { try { OUT(await request('/api/config/validate', { yaml: yamlText() })); } catch (e) { OUT('LỖI: ' + e.message); } }

function yamlDiffOperations(beforeLines, afterLines) {
  const rows = beforeLines.length, columns = afterLines.length;
  if (rows * columns > 250000) {
    const length = Math.max(rows, columns);
    return Array.from({ length }, (_, index) => ({
      before: beforeLines[index], after: afterLines[index],
      beforeKind: beforeLines[index] === afterLines[index] ? 'same' : 'removed',
      afterKind: beforeLines[index] === afterLines[index] ? 'same' : 'added'
    }));
  }
  const matrix = Array.from({ length: rows + 1 }, () => new Uint16Array(columns + 1));
  for (let left = rows - 1; left >= 0; left--) {
    for (let right = columns - 1; right >= 0; right--) {
      matrix[left][right] = beforeLines[left] === afterLines[right]
        ? matrix[left + 1][right + 1] + 1
        : Math.max(matrix[left + 1][right], matrix[left][right + 1]);
    }
  }
  const operations = [];
  let left = 0, right = 0;
  while (left < rows || right < columns) {
    if (left < rows && right < columns && beforeLines[left] === afterLines[right]) {
      operations.push({ kind: 'same', before: beforeLines[left++], after: afterLines[right++] });
    } else if (right < columns && (left === rows || matrix[left][right + 1] >= matrix[left + 1][right])) {
      operations.push({ kind: 'added', after: afterLines[right++] });
    } else {
      operations.push({ kind: 'removed', before: beforeLines[left++] });
    }
  }
  const result = [];
  for (let index = 0; index < operations.length;) {
    if (operations[index].kind === 'same') {
      result.push({ before: operations[index].before, after: operations[index].after, beforeKind: 'same', afterKind: 'same' });
      index++;
      continue;
    }
    const removed = [], added = [];
    while (index < operations.length && operations[index].kind !== 'same') {
      if (operations[index].kind === 'removed') removed.push(operations[index].before);
      else added.push(operations[index].after);
      index++;
    }
    const length = Math.max(removed.length, added.length);
    for (let row = 0; row < length; row++) {
      result.push({ before: removed[row], after: added[row], beforeKind: removed[row] === undefined ? 'empty' : 'removed', afterKind: added[row] === undefined ? 'empty' : 'added' });
    }
  }
  return result;
}

function yamlDiffHtml(rows) {
  let line = 0;
  return rows.filter(row => row.after !== undefined).map(row => {
    const number = String(++line);
    return '<span class="yaml-diff-line diff-' + row.afterKind + '"><span class="diff-number">' + number + '</span>' + esc(row.after) + '</span>';
  }).join('');
}

function renderYamlDiff(before, after) {
  const rows = yamlDiffOperations(before.split('\n'), after.split('\n'));
  document.getElementById('yamlDiffAfter').innerHTML = yamlDiffHtml(rows);
}

function hideYamlDiff() {
  document.getElementById('yamlDiffPanel').hidden = true;
  document.getElementById('config').hidden = false;
}

function refreshYamlDiffView() {
  if (!yamlHasUnsavedChanges()) {
    hideYamlDiff();
    return;
  }
  renderYamlDiff(original || '', yamlText());
  document.getElementById('yamlDiffPanel').hidden = false;
  document.getElementById('config').hidden = true;
}

async function saveConfig() { try { OUT(await request('/api/config/save', { yaml: yamlText() })); await loadAll(); } catch (e) { OUT('LỖI: ' + e.message); } }
async function applyConfig() { if (!(await confirmOperator('Lưu YAML và restart gatewayd?'))) return; try { OUT(await request('/api/config/apply', { yaml: yamlText() })); await loadAll(); } catch (e) { OUT('LỖI: ' + e.message); } }
async function rollbackConfig() { if (!(await confirmOperator('Khôi phục file backup mới nhất?'))) return; try { OUT(await request('/api/config/rollback', {})); await loadAll(); } catch (e) { OUT('LỖI: ' + e.message); } }

/* ── OTA polling ──────────────────────────────────────────────── */
let otaPollTimer = null;
let otaStatusInFlight = null;
let laserRefreshBusy = false;
let lastLaserRunning = false;
let laserTimer = null;
async function refreshLaserOta() {
  if (laserRefreshBusy) return;
  laserRefreshBusy = true;
  clearTimeout(laserTimer);
  try {
    const data = await request('/api/laser-ota/status');
    const sample = data.progress || {};
    const report = data.report || {};
    const status = sample.node_bytes ? sample : (report.final_status || {});
    const selected = sample.nodes || report.nodes || [];
    const ids = (report.targets || sample.target_mask) ? selected : [1,11,21,22,31,32,41,42,51,52];
    const image = data.image;
    const size = sample.image_bytes || report.image_bytes || image?.size;
    const summary = data.state === 'IDLE' && image ? image.name : data.state;
    document.getElementById('laserState').textContent = summary +
      (sample.error ? ' · ' + sample.error : '') +
      (!image ? ' · Chưa có firmware chờ OTA' : '');
    const list = document.getElementById('laserNodes');
    list.replaceChildren();
    for (const id of selected) {
      const index = ids.indexOf(id);
      const written = status.node_bytes?.[index];
      const failed = index >= 0 && !!((status.failed || 0) & (1 << index));
      const verified = index >= 0 && !!((status.done || 0) & (1 << index));
      const percent = verified ? '100%' : Number.isFinite(written) && size > 0
        ? Math.floor(Math.max(0, Math.min(100, written * 100 / size))) + '%' : '—';
      const chip = document.createElement('span');
      chip.className = 'client-chip laser-chip';
      chip.setAttribute('role', 'listitem');
      chip.dataset.state = failed ? 'failed' : verified ? 'complete' : 'pending';
      chip.title = 'Node ' + id + (Number.isFinite(written) ? ' · ' + written + ' byte' : '') +
        (failed ? ' · Lỗi ' + (status.node_error?.[index] || status.error || '—') : '');
      const code = document.createElement('code');
      code.textContent = 'Node ' + id;
      const value = document.createElement('small');
      value.textContent = percent;
      chip.append(code, value);
      list.appendChild(chip);
    }
    document.getElementById('laserStart').disabled = !!data.ota_busy || !!data.running || !!data.recovery_required || !data.image;
    document.getElementById('laserRecover').disabled = !!data.running || !data.recovery_required || !data.image;
    document.getElementById('laserRecover').hidden = !data.recovery_required;
    if (data.running) laserTimer = setTimeout(refreshLaserOta, 1000);
    else if (lastLaserRunning && document.getElementById('ota-library').classList.contains('active'))
      void refreshFirmwareLibrary('laser');
    lastLaserRunning = !!data.running;
  } catch (error) {
    document.getElementById('laserState').textContent = error.message;
    document.getElementById('laserStart').disabled = true;
    document.getElementById('laserRecover').disabled = true;
    if (lastLaserRunning) laserTimer = setTimeout(refreshLaserOta, 2500);
  } finally { laserRefreshBusy = false; }
}
async function startLaserOta(recover) {
  if (!(await confirmOperator(recover ? 'Phục hồi toàn bộ các laser trong phiên dang dở bằng đúng firmware cũ?' :
      'Pi sẽ tạm chặn điều khiển và nạp firmware cho toàn bộ laser online. Tiếp tục?', 'OTA Laser'))) return;
  document.getElementById('laserStart').disabled = true;
  document.getElementById('laserRecover').disabled = true;
  try {
    await request(recover ? '/api/laser-ota/recover' : '/api/laser-ota/start', {});
    lastLaserRunning = true;
    await refreshLaserOta();
  } catch (error) {
    await refreshLaserOta();
    document.getElementById(recover ? 'laserLibraryNotice' : 'laserState').textContent = error.message;
  }
}

let otaFastPolling = false;
let lastOtaStatusNoticeKey = '';
let otaStatusNoticeBaselineSet = false;
const OTA_ACTIVE_POLL_PHASES = new Set(['PRECHECK', 'BOOTLOADER', 'TRANSFER', 'APP_CHECK', 'WAIT_OTACHECK']);
async function refreshOtaStatus(quiet = false) {
  if (otaStatusInFlight) return otaStatusInFlight;
  otaStatusInFlight = (async () => {
    try {
      const status = await request('/api/status');
      renderStatus(status);
      const phase = status.otad_status?.phase || '';
      const lastResultPhase = status.otad_status?.last_result?.phase || '';
      const ota = status.otad_status || {};
      const source = ota.ota_source || ota.last_result?.source || '';
      const sourceLabel = source === 'AUTO' ? 'OTA tự động' : source === 'MANUAL' ? 'OTA thủ công' : '';
      const eventKey = lastResultPhase === 'COMPLETE'
        ? `complete:${source}:${ota.last_result?.finished_at || ''}`
        : OTA_ACTIVE_POLL_PHASES.has(phase) ? `active:${source}:${ota.operation_started_at || ''}` : '';
      if (!otaStatusNoticeBaselineSet) {
        otaStatusNoticeBaselineSet = true;
        lastOtaStatusNoticeKey = eventKey;
      } else if (eventKey && eventKey !== lastOtaStatusNoticeKey && sourceLabel) {
        lastOtaStatusNoticeKey = eventKey;
        addNotification(`${sourceLabel}: ${lastResultPhase === 'COMPLETE' ? 'OTA thành công' : (ota.progress_text || 'OTA đang chạy')}`);
      }
      const transactionFinished = ['COMPLETE', 'IDLE', 'DISCONNECTED'].includes(phase)
        || (phase === 'WAIT_OTACHECK' && lastResultPhase === 'FAILED');
      if (transactionFinished && otaFastPolling) {
        otaFastPolling = false;
        document.getElementById('otaActionMessage').textContent = lastResultPhase === 'COMPLETE'
          ? 'OTA thành công'
          : lastResultPhase === 'FAILED' ? otaProgressText(ota.last_result.text) : 'OTA đã dừng ở trạng thái ' + phase;
      }
      return phase;
    } catch (e) {
      if (!quiet) document.getElementById('otaActionMessage').textContent = 'Không đọc được trạng thái: ' + e.message;
      return '';
    } finally {
      otaStatusInFlight = null;
    }
  })();
  return otaStatusInFlight;
}
function scheduleOtaPoll(delay = 5000) {
  if (otaPollTimer) clearTimeout(otaPollTimer);
  otaPollTimer = null;
  if (!document.hidden) otaPollTimer = setTimeout(runOtaPoll, delay);
}
async function runOtaPoll() {
  if (document.hidden) return;
  const phase = await refreshOtaStatus(true);
  scheduleOtaPoll(otaFastPolling || OTA_ACTIVE_POLL_PHASES.has(phase) ? 1000 : 5000);
}
function startOtaPolling() { otaFastPolling = true; scheduleOtaPoll(0); }
function otaErrorMessage(error) {
  const raw = String(error?.message || error || '');
  if (raw.includes('no compatible firmware with a different version')) {
    return 'Không có firmware khác phiên bản để cập nhật; STM32 giữ nguyên Application hiện tại.';
  }
  if (raw.includes('STM32 must be running Application')) {
    return 'STM32 chưa ở chế độ Application nên chưa thể yêu cầu kiểm tra cập nhật.';
  }
  if (raw.includes('direct upload is disabled')) {
    return 'Đã chặn nạp trực tiếp. Hãy dùng nút Yêu cầu STM32 kiểm tra & OTA.';
  }
  if (raw.includes('OTA is already active')) {
    return 'OTA đang chạy; không thể tạo yêu cầu mới.';
  }
  return 'Lỗi OTA: ' + raw;
}
async function otaAction(action) {
  if (action === 'request-update' && !(await confirmOperator('STM32 sẽ dừng theo quy trình an toàn, reset vào Bootloader và chỉ OTA khi Pi có firmware khác version. Tiếp tục?', 'Xác nhận yêu cầu OTA'))) return;
  const msg = document.getElementById(action === 'request-update' ? 'otaActionMessage' : 'mainFirmwareMessage');
  msg.textContent = action === 'request-update' ? 'Đang yêu cầu STM32 kiểm tra cập nhật…' : 'Đang đọc STM32…';
  try {
    const response = await request('/api/ota/' + action, {});
    const prefix = action === 'request-update' ? 'OTA thủ công: ' : '';
    msg.textContent = prefix + (response.message || (action === 'request-update' ? 'STM32 đang chuyển sang kiểm tra OTA' : 'Đã đọc thông tin STM32'));
    addNotification(msg.textContent);
    await refreshOtaStatus();
    if (action === 'request-update') startOtaPolling();
  } catch (e) { msg.textContent = otaErrorMessage(e); addNotification(msg.textContent); await refreshOtaStatus(); }
}
async function toggleAutoOta() {
  const ota = latestStatus?.otad_status || {};
  if (ota.phase !== 'IDLE') return;
  const enabled = ota.auto_ota_enabled === false;
  const question = enabled
    ? 'Bật OTA tự động? Pi sẽ xử lý OTACHECK từ STM32.'
    : 'Tắt OTA tự động? Pi sẽ bỏ qua OTACHECK; phù hợp khi nạp bằng ST-Link.';
  if (!(await confirmOperator(question, enabled ? 'Bật OTA tự động' : 'Tắt OTA tự động'))) return;
  const msg = document.getElementById('mainFirmwareMessage');
  try {
    const response = await request('/api/ota/auto-ota', { enabled });
    msg.textContent = response.message || 'Đã cập nhật trạng thái OTA tự động';
    addNotification(msg.textContent);
  } catch (e) {
    msg.textContent = otaErrorMessage(e);
    addNotification(msg.textContent);
  }
  await refreshOtaStatus();
}

/* ── Init ─────────────────────────────────────────────────────── */
document.getElementById('config').addEventListener('input', refreshYamlDiffView);
applyLang(currentLang);
renderNotifications();
loadAll();
scheduleOtaPoll(5000);
document.addEventListener('visibilitychange', () => {
  if (document.hidden && otaPollTimer) { clearTimeout(otaPollTimer); otaPollTimer = null; }
  else if (!document.hidden && !otaPollTimer) scheduleOtaPoll(0);
});
const logoutButton = document.querySelector('button[onclick="logout()"]');
logoutButton.className = 'sidebar-logout';
logoutButton.style.marginTop = '0';
const sidebarControls = document.querySelector('.sidebar > div:last-child');
const quickControls = document.createElement('div');
quickControls.className = 'sidebar-quick-controls';
sidebarControls.prepend(quickControls);

// Theme toggle button in sidebar
const themeBtn = document.createElement('button');
themeBtn.id = 'themeBtn';
themeBtn.textContent = savedTheme === 'dark' ? '🌙' : '☀️';
themeBtn.className = 'btn btn-outline btn-sm';
themeBtn.onclick = toggleTheme;
quickControls.append(themeBtn);

// Lang toggle
langBtn = document.createElement('button');
langBtn.textContent = currentLang === 'vi' ? '🇻🇳' : '🇺🇸';
langBtn.className = 'btn btn-outline btn-sm';
langBtn.onclick = () => applyLang(currentLang === 'vi' ? 'en' : 'vi');
quickControls.prepend(langBtn);
</script>
</body>
</html>"""

ACTIVE_OTA_PHASES = {"PRECHECK", "BOOTLOADER", "TRANSFER", "APP_CHECK"}
SESSION_COOKIE_NAME = "b300_webui_session"
LOGIN_ATTEMPT_WINDOW_SECONDS = 300
LOGIN_ATTEMPT_LIMIT = 5
OTA_LIBRARY_EXTENSIONS = {".hex", ".ihx", ".bin"}
MAX_OTA_UPLOAD_BYTES = 2 * 1024 * 1024
MAX_OTA_IMAGE_BYTES = 0x08080000 - APP_BASE_ADDRESS


class OtaUploadTooLarge(ValueError):
    pass


def service_state(service: str) -> str:
    """Read only fixed service names; no caller-controlled shell commands."""
    try:
        result = subprocess.run(["systemctl", "is-active", service], capture_output=True,
                                text=True, timeout=3, check=False)
    except (OSError, subprocess.TimeoutExpired):
        # Windows/macOS development hosts do not provide systemctl.  The WebUI
        # remains useful there for reviewing and validating gateway.yaml; only
        # live service status is unavailable.
        return "unknown"
    return result.stdout.strip() or "unknown"


class WebUiApplication:
    def __init__(self, config_path: str | Path, token: str, session_seconds: int = 1800,
                 secure_cookie: bool = False) -> None:
        if not token:
            raise ValueError("B300_WEBUI_TOKEN must not be empty")
        if session_seconds < 60:
            raise ValueError("session_seconds must be at least 60")
        self.backend = GconfigBackend(config_path)
        self.token = token
        self.session_seconds = session_seconds
        self.secure_cookie = secure_cookie
        self._sessions: dict[str, float] = {}
        self._failed_logins: dict[str, list[float]] = {}
        self._lock = threading.Lock()
        # File moves must be serialized: two WebUI tabs must not accidentally
        # swap the same pending package twice.
        self._ota_library_lock = threading.Lock()
        self._status_lock = threading.Lock()
        self._status_cached_at = 0.0
        self._status_cache: dict[str, Any] | None = None

    @staticmethod
    def _cookie_value(cookie_header: Optional[str], name: str) -> Optional[str]:
        if not cookie_header:
            return None
        for item in cookie_header.split(";"):
            key, separator, value = item.strip().partition("=")
            if separator and key == name:
                return value
        return None

    def authorized(self, cookie_header: Optional[str]) -> bool:
        session_id = self._cookie_value(cookie_header, SESSION_COOKIE_NAME)
        if not session_id:
            return False
        now = time.monotonic()
        with self._lock:
            expires_at = self._sessions.get(session_id)
            if expires_at is None or expires_at <= now:
                self._sessions.pop(session_id, None)
                return False
            self._sessions[session_id] = now + self.session_seconds
            return True

    def login(self, token: Any, client_ip: str) -> Optional[str]:
        if not isinstance(token, str):
            return None
        now = time.monotonic()
        with self._lock:
            attempts = [stamp for stamp in self._failed_logins.get(client_ip, [])
                        if now - stamp < LOGIN_ATTEMPT_WINDOW_SECONDS]
            if len(attempts) >= LOGIN_ATTEMPT_LIMIT:
                self._failed_logins[client_ip] = attempts
                raise PermissionError("too many failed login attempts; wait 5 minutes")
            if not hmac.compare_digest(token, self.token):
                attempts.append(now)
                self._failed_logins[client_ip] = attempts
                return None
            self._failed_logins.pop(client_ip, None)
            self._sessions = {key: expiry for key, expiry in self._sessions.items() if expiry > now}
            session_id = secrets.token_urlsafe(32)
            self._sessions[session_id] = now + self.session_seconds
            return session_id

    def logout(self, cookie_header: Optional[str]) -> None:
        session_id = self._cookie_value(cookie_header, SESSION_COOKIE_NAME)
        if session_id:
            with self._lock:
                self._sessions.pop(session_id, None)

    def cookie_header(self, session_id: str, *, clear: bool = False) -> str:
        attributes = [f"{SESSION_COOKIE_NAME}={session_id}", "Path=/", "HttpOnly", "SameSite=Strict"]
        if clear:
            attributes.append("Max-Age=0")
        else:
            attributes.append(f"Max-Age={self.session_seconds}")
        if self.secure_cookie:
            attributes.append("Secure")
        return "; ".join(attributes)

    def status(self) -> dict[str, Any]:
        """Return one short-lived summary shared by concurrent browser tabs."""
        with self._status_lock:
            now = time.monotonic()
            if self._status_cache is not None and now - self._status_cached_at <= 0.75:
                return self._status_cache
            config = validate_config(normalize_config(self.backend.load()))
            self._status_cache = {
                "gatewayd": service_state("gatewayd"),
                "otad": service_state("otad"),
                "otad_status": self.backend.otad_status(),
                "client_status": self.gateway_client_status(config),
                "expected_virtual_paths": config.expected_virtual_paths,
                "config_version": config.version,
            }
            self._status_cached_at = time.monotonic()
            return self._status_cache

    def _invalidate_status_cache(self) -> None:
        with self._status_lock:
            self._status_cached_at = 0.0
            self._status_cache = None

    @staticmethod
    def gateway_client_status(config: Any) -> dict[str, Any]:
        """Read gatewayd's operator-only PTY status snapshot.

        The file intentionally contains no UART payload. It only tells the
        WebUI which configured PTY slave endpoints have a client open.
        """
        status_path = Path(config.runtime.directory) / "gateway-status.json"
        try:
            raw = json.loads(status_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            raw = {}
        supplied = raw.get("channels", {}) if isinstance(raw, dict) else {}
        if not isinstance(supplied, dict):
            supplied = {}

        channels: dict[str, dict[str, Any]] = {}
        for name, channel in config.channels.items():
            if not channel.enabled:
                continue
            supplied_channel = supplied.get(name, {})
            if not isinstance(supplied_channel, dict):
                supplied_channel = {}
            channels[name] = {
                "virtual_path": str(supplied_channel.get(
                    "virtual_path", Path(config.runtime.directory) / channel.virtual_port
                )),
                "client_connected": bool(supplied_channel.get("client_connected", False)),
            }
        return {"channels": channels}

    def laser_ota_command(self, action):
        if action not in ('laser-status', 'laser-start', 'laser-recover'):
            raise ValueError('Unsupported laser OTA action')
        return request_json(self.backend.otad_socket, {'action': action}, timeout=6.0 if action == 'laser-status' else 12.0)

    def laser_library(self):
        from tools.laser_ota.library import LaserLibrary
        try:
            laser = self.laser_ota_command('laser-status')
            main = self.otad_command('status')
            allowed = (main.get('phase') == 'IDLE' and laser.get('ok') is True
                       and not laser.get('ota_busy') and not laser.get('recovery_required'))
        except (OSError, RuntimeError, ValueError):
            allowed = False
        return LaserLibrary(self._ota_library_home()).status(allowed=allowed)

    def upload_laser_image(self, filename, blob, *, select=False):
        from tools.laser_ota.library import LaserLibrary
        result = LaserLibrary(self._ota_library_home()).stage(filename, blob)
        if select:
            selected = self.change_laser_firmware('promote', result['path'])
            if not selected.get('ok'):
                raise RuntimeError(selected.get('error', 'Cannot select Laser firmware'))
            return dict(result, ok=True)
        return dict(self.laser_library(), message='Laser firmware uploaded and validated')

    def change_laser_firmware(self, action, path):
        result = request_json(self.backend.otad_socket, {'action': 'laser-' + action, 'path': path}, timeout=8)
        if not result.get('ok'):
            return result
        return self.laser_library()

    def otad_command(self, action: str) -> dict[str, Any]:
        """Use the existing local otad control socket, never a gateway PTY."""
        if action not in {"status", "info", "request-update"}:
            raise ValueError("unsupported otad action")
        response = request_json(
            self.backend.otad_socket,
            {"action": action},
            timeout=12.0 if action == "request-update" else 2.0,
        )
        self._invalidate_status_cache()
        return response

    def set_auto_ota(self, payload: dict[str, Any]) -> dict[str, Any]:
        enabled = payload.get("enabled")
        if not isinstance(enabled, bool):
            raise ValueError("enabled must be a boolean")
        response = request_json(
            self.backend.otad_socket,
            {"action": "auto-ota-set", "enabled": enabled},
            timeout=2.0,
        )
        self._invalidate_status_cache()
        return response

    def ota_notifications(self) -> dict[str, Any]:
        return request_json(
            self.backend.otad_socket,
            {"action": "notifications", "limit": 100},
            timeout=2.0,
        )

    def config(self) -> dict[str, Any]:
        raw = self.backend.load()
        normalized = normalize_config(raw)
        return {"raw_version": int(raw.get("version", 1)), "candidate": normalized,
                "yaml": self.backend.load_text(),
                "legacy_notice": "Legacy schema v1 loaded; save it as v2 before Apply." if int(raw.get("version", 1)) == 1 else None}

    @staticmethod
    def yaml_text(payload: dict[str, Any]) -> str:
        value = payload.get("yaml")
        if not isinstance(value, str):
            raise ValueError("request must contain YAML text")
        return value

    def validate(self, payload: dict[str, Any]) -> dict[str, Any]:
        _raw, _normalized, config = self.backend.parse_yaml_text(self.yaml_text(payload))
        return {"ok": True, "expected_virtual_paths": config.expected_virtual_paths}

    def diff(self, payload: dict[str, Any]) -> dict[str, Any]:
        text = self.yaml_text(payload)
        self.backend.parse_yaml_text(text)
        diff = difflib.unified_diff(self.backend.load_text().splitlines(), text.splitlines(),
                                    fromfile="gateway.yaml (current)", tofile="gateway.yaml (candidate)", lineterm="")
        return {"ok": True, "diff": list(diff)}

    def save(self, payload: dict[str, Any]) -> dict[str, Any]:
        backup, _config = self.backend.save_yaml_text(self.yaml_text(payload))
        return {"ok": True, "backup": str(backup)}

    def apply(self, payload: dict[str, Any]) -> dict[str, Any]:
        ok, message = self.backend.apply_yaml_text(self.yaml_text(payload))
        return {"ok": ok, "message": message}

    def serial_ports(self) -> dict[str, Any]:
        current = self.config()["candidate"]["drivers"]["stm32_uart"]["connection"]["port"]
        stable = Path("/dev/serial/by-id")
        entries = [item for item in sorted(stable.glob("*")) if item.exists()]
        raw_entries = []
        for pattern in ("ttyACM*", "ttyUSB*"):
            raw_entries.extend(item for item in sorted(Path("/dev").glob(pattern)) if item.exists())
        choices = [str(item) for item in raw_entries]
        devices = {str(item): str(item) for item in raw_entries}
        for item in entries:
            stable_path = str(item)
            resolved = str(item.resolve())
            # Keep stable by-id aliases even when they resolve to an existing
            # ttyACM/ttyUSB entry.  The WebUI uses the alias to distinguish the
            # documented B300 RS485 interface from an otherwise anonymous ACM
            # node and must offer the stable path for saving.
            if stable_path not in choices:
                choices.append(stable_path)
            devices[stable_path] = resolved
        if current not in choices:
            choices.insert(0, current)
            current_path = Path(current)
            devices[current] = str(current_path.resolve()) if current_path.exists() else ""
        return {"ok": True, "ports": choices, "devices": devices}

    def rollback(self) -> dict[str, Any]:
        status = self.backend.otad_status()
        if status and status.get("phase") in ACTIVE_OTA_PHASES:
            return {"ok": False, "message": "otad is active; rollback was not written"}
        backup = self.backend.rollback_latest()
        return {"ok": True, "backup": str(backup),
                "message": "configuration restored; restart gatewayd manually when OTA is idle"}

    @staticmethod
    def _ota_library_home() -> Path:
        configured = os.environ.get("B300_OTA_HOME", "").strip()
        home = Path(configured).expanduser() if configured else Path.home() / "B300_OTA"
        if not home.is_absolute():
            raise ValueError("B300_OTA_HOME must be an absolute path")
        return home

    @staticmethod
    def _ota_library_contains(root: Path, path: Path) -> bool:
        try:
            path.resolve().relative_to(root.resolve())
            return True
        except ValueError:
            return False

    @staticmethod
    def _ota_library_reject_symlinks(root: Path, path: Path) -> None:
        """Reject symlinked OTA roots, parents and files before any rename."""
        try:
            relative = path.relative_to(root)
        except ValueError as error:
            raise ValueError("OTA library path is outside its root") from error
        if any(part in {".", ".."} for part in relative.parts):
            raise ValueError("OTA library path contains an unsafe segment")
        current = root
        if current.is_symlink():
            raise ValueError(f"OTA library path is a symbolic link: {current}")
        for part in relative.parts:
            current = current / part
            if current.is_symlink():
                raise ValueError(f"OTA library path is a symbolic link: {current}")

    @classmethod
    def _ota_library_files(cls, root: Path) -> list[Path]:
        if not root.is_dir():
            return []
        files: list[Path] = []
        for item in root.rglob("*"):
            if (item.is_file() and item.suffix.lower() in OTA_LIBRARY_EXTENSIONS and
                    cls._ota_library_contains(root, item)):
                files.append(item)
        return sorted(files, key=lambda item: item.stat().st_mtime, reverse=True)

    @staticmethod
    def _ota_library_item(root: Path, path: Path) -> dict[str, Any]:
        stat = path.stat()
        item = {
            "path": path.relative_to(root).as_posix(),
            "name": path.name,
            "size": stat.st_size,
            "modified": int(stat.st_mtime),
        }
        try:
            manifest = extract_manifest(load_image(path, APP_BASE_ADDRESS))
            item["version"] = manifest["VER"]
            item["version_value"] = manifest["version_value"]
        except (OSError, RuntimeError, UnicodeError, ValueError):
            # A malformed or legacy image remains visible and manageable, but
            # its version must never be guessed from its name or path.
            item["version"] = None
            item["version_value"] = None
        return item

    @staticmethod
    def _ota_upload_name(filename: object) -> str:
        if not isinstance(filename, str) or not filename or filename in {".", ".."}:
            raise ValueError("upload filename is required")
        if ("/" in filename or "\\" in filename or "\x00" in filename or
                any(not (character.isalnum() or character in "._- ") for character in filename)):
            raise ValueError("upload filename must be a safe basename")
        if Path(filename).suffix.lower() not in OTA_LIBRARY_EXTENSIONS:
            raise ValueError("upload must be a .hex, .ihx, or .bin file")
        return filename

    @staticmethod
    def _ota_manifest_segment(value: object, field: str) -> str:
        if (not isinstance(value, str) or not value or value in {".", ".."} or
                any(not (character.isalnum() or character in "_.-") for character in value)):
            raise ValueError(f"firmware manifest {field} is unsafe")
        return value

    @staticmethod
    def _strict_ota_details(path: Path) -> dict[str, Any]:
        if not path.is_file():
            raise ValueError("uploaded firmware does not exist")
        raw_size = path.stat().st_size
        if raw_size <= 0:
            raise ValueError("uploaded firmware is empty")
        if raw_size > MAX_OTA_UPLOAD_BYTES:
            raise ValueError("firmware file exceeds the 2 MiB limit")
        try:
            image = load_image(path, APP_BASE_ADDRESS)
            manifest = extract_manifest(image)
        except (RuntimeError, UnicodeError) as error:
            raise ValueError(str(error)) from error
        if len(image) > MAX_OTA_IMAGE_BYTES:
            raise ValueError(
                f"firmware image is {len(image)} bytes; maximum is {MAX_OTA_IMAGE_BYTES} bytes"
            )
        return {
            "manifest": manifest,
            "board": manifest["BOARD"],
            "version": manifest["VER"],
            "image_size": len(image),
            "crc32": f"{zlib.crc32(image) & 0xFFFFFFFF:08X}",
        }

    def upload_ota_image(self, filename: object, content: bytes) -> dict[str, Any]:
        """Validate and atomically publish one browser-uploaded OTA package."""
        safe_name = self._ota_upload_name(filename)
        if not content:
            raise ValueError("uploaded firmware is empty")
        if len(content) > MAX_OTA_UPLOAD_BYTES:
            raise OtaUploadTooLarge("firmware upload exceeds the 2 MiB limit")

        with self._ota_library_lock:
            home = self._ota_library_home()
            upload_root = home / "uploads"
            upload_root.mkdir(parents=True, exist_ok=True)
            self._ota_library_reject_symlinks(home, upload_root)
            temporary = upload_root / f".upload-{secrets.token_hex(8)}{Path(safe_name).suffix.lower()}"
            try:
                with temporary.open("xb") as stream:
                    stream.write(content)
                    stream.flush()
                    os.fsync(stream.fileno())
                details = self._strict_ota_details(temporary)
                board = self._ota_manifest_segment(details["board"], "BOARD")
                version = self._ota_manifest_segment(details["version"], "VER")
                destination_dir = upload_root / board / version
                destination_dir.mkdir(parents=True, exist_ok=True)
                self._ota_library_reject_symlinks(home, destination_dir)
                destination = destination_dir / safe_name
                self._ota_library_reject_symlinks(home, destination)
                if destination.exists():
                    if destination.read_bytes() == content:
                        temporary.unlink()
                    else:
                        destination = destination.with_name(
                            f"{destination.stem}-{details['crc32']}{destination.suffix}"
                        )
                        self._ota_library_reject_symlinks(home, destination)
                        if destination.exists():
                            raise ValueError("a different upload already uses this filename and CRC")
                        os.replace(temporary, destination)
                else:
                    os.replace(temporary, destination)
            finally:
                temporary.unlink(missing_ok=True)

            result = self.ota_library()
            result["message"] = "firmware uploaded and validated"
            return result

    def ota_library(self) -> dict[str, Any]:
        home = self._ota_library_home()
        firmware_root = home / "firmware"
        backup_root = home / "backup"
        upload_root = home / "uploads"
        status = self.backend.otad_status()
        phase = str(status.get("phase", "UNKNOWN")) if isinstance(status, dict) else "UNKNOWN"
        return {
            "ok": True,
            "firmware_directory": str(firmware_root),
            "backup_directory": str(backup_root),
            "upload_directory": str(upload_root),
            "firmware": [self._ota_library_item(firmware_root, item)
                         for item in self._ota_library_files(firmware_root)],
            "backups": [self._ota_library_item(backup_root, item)
                        for item in self._ota_library_files(backup_root)],
            "uploads": [dict(self._ota_library_item(upload_root, item),
                             **self._strict_ota_details(item))
                        for item in self._ota_library_files(upload_root)],
            "ota_phase": phase,
            "swap_allowed": isinstance(status, dict) and phase not in ACTIVE_OTA_PHASES,
            "promote_allowed": isinstance(status, dict) and phase == "IDLE",
        }

    def promote_ota_upload(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Move one validated browser upload into firmware/ while otad is idle."""
        with self._ota_library_lock:
            lock_path = self._ota_library_home() / ".firmware-library.lock"
            try:
                lock_context = firmware_library_lock(
                    lock_path, exclusive=True, timeout=3.0
                )
                with lock_context:
                    lease = request_json(
                        self.backend.otad_socket,
                        {"action": "firmware-library-lease-acquire"},
                        timeout=2.0,
                    )
                    if not isinstance(lease, dict) or not lease.get("ok"):
                        message = lease.get("error", "cannot acquire otad firmware library lease") \
                            if isinstance(lease, dict) else "invalid otad lease response"
                        raise RuntimeError(str(message))
                    token = lease.get("token")
                    if not isinstance(token, str) or not token:
                        raise RuntimeError("otad returned an invalid firmware library lease token")
                    try:
                        message = self._promote_ota_upload_locked(payload)
                    except Exception as operation_error:
                        try:
                            released = request_json(
                                self.backend.otad_socket,
                                {"action": "firmware-library-lease-release", "token": token},
                                timeout=2.0,
                            )
                            if not isinstance(released, dict) or not released.get("ok"):
                                release_message = released.get("error", "invalid release response") \
                                    if isinstance(released, dict) else "invalid release response"
                                raise RuntimeError(str(release_message))
                        except Exception as release_error:
                            raise RuntimeError(
                                f"{operation_error}; additionally failed to release otad firmware "
                                f"library lease: {release_error}; kernel lock is released safely"
                            ) from operation_error
                        raise

                    release_warning = None
                    try:
                        released = request_json(
                            self.backend.otad_socket,
                            {"action": "firmware-library-lease-release", "token": token},
                            timeout=2.0,
                        )
                        if not isinstance(released, dict) or not released.get("ok"):
                            release_warning = released.get("error", "invalid release response") \
                                if isinstance(released, dict) else "invalid release response"
                    except Exception as release_error:
                        release_warning = str(release_error)
            except TimeoutError as error:
                raise RuntimeError("firmware library is busy; try again when OTA is idle") from error

            try:
                result = self.ota_library()
            except Exception as refresh_error:
                suffix = f"; otad lease warning: {release_warning}" if release_warning else ""
                return {
                    "ok": True,
                    "committed": True,
                    "message": f"{message}; list refresh failed{suffix}",
                    "refresh_error": str(refresh_error),
                }
            result["committed"] = True
            result["message"] = message
            if release_warning:
                result["lease_warning"] = str(release_warning)
                result["message"] += f"; otad lease warning: {release_warning}"
            return result

    def _promote_ota_upload_locked(self, payload: dict[str, Any]) -> str:
        relative = payload.get("upload_path")
        if not isinstance(relative, str) or not relative or Path(relative).is_absolute():
            raise ValueError("upload_path must be a relative OTA upload path")

        home = self._ota_library_home()
        upload_root = home / "uploads"
        firmware_root = home / "firmware"
        backup_root = home / "backup"
        upload_path = upload_root / Path(relative)
        self._ota_library_reject_symlinks(home, upload_root)
        self._ota_library_reject_symlinks(home, upload_path)
        if (upload_path.suffix.lower() not in OTA_LIBRARY_EXTENSIONS or
                not upload_path.is_file() or
                not self._ota_library_contains(upload_root, upload_path)):
            raise ValueError("selected upload does not exist or is outside the OTA upload directory")
        upload_details = self._strict_ota_details(upload_path)
        self._ota_manifest_segment(upload_details["board"], "BOARD")
        self._ota_manifest_segment(upload_details["version"], "VER")

        firmware_files = self._ota_library_files(firmware_root)
        if len(firmware_files) > 1:
            raise RuntimeError("firmware directory has more than one image; resolve it before promoting")
        waiting = firmware_files[0] if firmware_files else None
        if waiting is not None:
            self._ota_library_reject_symlinks(home, waiting)
        waiting_details = self._strict_ota_details(waiting) if waiting is not None else None
        firmware_root.mkdir(parents=True, exist_ok=True)
        self._ota_library_reject_symlinks(home, firmware_root)
        target = firmware_root / upload_path.name
        self._ota_library_reject_symlinks(home, target)
        if target.exists() and target != waiting:
            raise RuntimeError("destination file already exists in firmware directory")

        backup_destination = None
        waiting_is_already_backed_up = False
        if waiting is not None and waiting_details is not None:
            waiting_board = self._ota_manifest_segment(waiting_details["board"], "BOARD")
            waiting_version = self._ota_manifest_segment(waiting_details["version"], "VER")
            backup_dir = backup_root / waiting_board / waiting_version
            backup_dir.mkdir(parents=True, exist_ok=True)
            self._ota_library_reject_symlinks(home, backup_dir)
            for backup_file in self._ota_library_files(backup_dir):
                self._ota_library_reject_symlinks(home, backup_file)
                backup_details = self._strict_ota_details(backup_file)
                if (backup_details["board"] == waiting_board and
                        backup_details["version"] == waiting_version and
                        backup_details["crc32"] == waiting_details["crc32"]):
                    waiting_is_already_backed_up = True
                    break
            if not waiting_is_already_backed_up:
                backup_destination = backup_dir / waiting.name
                self._ota_library_reject_symlinks(home, backup_destination)
                if backup_destination.exists():
                    backup_destination = backup_destination.with_name(
                        f"{backup_destination.stem}-{waiting_details['crc32']}-{secrets.token_hex(4)}"
                        f"{backup_destination.suffix}"
                    )
                    self._ota_library_reject_symlinks(home, backup_destination)

        moved_waiting = False
        staged_waiting = None
        try:
            if waiting is not None and backup_destination is not None:
                os.replace(waiting, backup_destination)
                moved_waiting = True
            elif waiting is not None and waiting_is_already_backed_up:
                staged_waiting = firmware_root / f".replaced-{secrets.token_hex(8)}"
                self._ota_library_reject_symlinks(home, staged_waiting)
                os.replace(waiting, staged_waiting)
                moved_waiting = True
            os.replace(upload_path, target)
        except OSError as error:
            rollback_error = None
            try:
                if moved_waiting and waiting is not None and not waiting.exists():
                    previous_location = backup_destination if backup_destination is not None else staged_waiting
                    if previous_location is not None and previous_location.exists():
                        os.replace(previous_location, waiting)
            except OSError as restore_error:
                rollback_error = restore_error
            if rollback_error is not None:
                raise RuntimeError(
                    f"firmware promotion failed: {error}; rollback also failed: {rollback_error}; "
                    f"previous firmware remains at {backup_destination}; restore it to {waiting}"
                ) from error
            raise RuntimeError(f"firmware promotion failed: {error}") from error

        if staged_waiting is not None:
            try:
                staged_waiting.unlink()
            except OSError as error:
                raise RuntimeError(
                    f"uploaded firmware moved to waiting, but temporary cleanup failed: {error}; "
                    f"remove {staged_waiting} after verifying the new firmware"
                ) from error

        return ("uploaded firmware moved to waiting; previous firmware was already backed up"
                if waiting_is_already_backed_up else
                "uploaded firmware moved to waiting; previous firmware backed up"
                if waiting is not None else
                "uploaded firmware moved to waiting")

    def swap_ota_backup(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Serialize a firmware-library swap requested by an operator."""
        with self._ota_library_lock:
            return self._swap_ota_backup_locked(payload)

    def delete_ota_backup(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Delete one confirmed OTA backup while the OTA daemon is idle."""
        with self._ota_library_lock:
            relative = payload.get("backup_path")
            if not isinstance(relative, str) or not relative or Path(relative).is_absolute():
                raise ValueError("backup_path must be a relative OTA backup path")
            status = self.backend.otad_status()
            if not isinstance(status, dict):
                raise RuntimeError("cannot verify otad status; firmware files were not changed")
            if str(status.get("phase", "UNKNOWN")) in ACTIVE_OTA_PHASES:
                raise RuntimeError("OTA is active; firmware files were not changed")

            backup_root = self._ota_library_home() / "backup"
            backup_path = backup_root / Path(relative)
            if (backup_path.suffix.lower() not in OTA_LIBRARY_EXTENSIONS or
                    not backup_path.is_file() or not self._ota_library_contains(backup_root, backup_path)):
                raise ValueError("selected backup file does not exist or is outside the OTA backup directory")
            try:
                backup_path.unlink()
            except OSError as error:
                raise RuntimeError(f"backup delete failed: {error}") from error

            result = self.ota_library()
            result["message"] = "backup deleted"
            return result

    def _swap_ota_backup_locked(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Swap one saved OTA image with the single image waiting in firmware/.

        The operation is refused while the OTA daemon cannot be verified idle.
        It only accepts a relative path returned by :meth:`ota_library`; path
        traversal and symlinks escaping the backup directory are rejected.
        """
        relative = payload.get("backup_path")
        if not isinstance(relative, str) or not relative or Path(relative).is_absolute():
            raise ValueError("backup_path must be a relative OTA backup path")
        status = self.backend.otad_status()
        if not isinstance(status, dict):
            raise RuntimeError("cannot verify otad status; firmware files were not changed")
        if str(status.get("phase", "UNKNOWN")) in ACTIVE_OTA_PHASES:
            raise RuntimeError("OTA is active; firmware files were not changed")

        home = self._ota_library_home()
        firmware_root = home / "firmware"
        backup_root = home / "backup"
        backup_path = backup_root / Path(relative)
        if (backup_path.suffix.lower() not in OTA_LIBRARY_EXTENSIONS or
                not backup_path.is_file() or not self._ota_library_contains(backup_root, backup_path)):
            raise ValueError("selected backup file does not exist or is outside the OTA backup directory")

        firmware_files = self._ota_library_files(firmware_root)
        if len(firmware_files) > 1:
            raise RuntimeError("firmware directory has more than one image; resolve it before swapping")
        waiting = firmware_files[0] if firmware_files else None
        firmware_root.mkdir(parents=True, exist_ok=True)
        target = waiting if waiting is not None else firmware_root / backup_path.name
        if waiting is None and target.exists():
            raise RuntimeError("destination file already exists in firmware directory")

        temporary = backup_path.with_name(f".{backup_path.name}.swap-{secrets.token_hex(8)}")
        moved_waiting = False
        try:
            os.replace(backup_path, temporary)
            if waiting is not None:
                os.replace(waiting, backup_path)
                moved_waiting = True
            os.replace(temporary, target)
        except OSError as error:
            # Best-effort rollback: never leave a known selected backup only in
            # the staging name when a filesystem error occurs mid-swap.
            try:
                if moved_waiting and backup_path.exists() and waiting is not None and not waiting.exists():
                    os.replace(backup_path, waiting)
                if temporary.exists() and not backup_path.exists():
                    os.replace(temporary, backup_path)
            except OSError:
                pass
            raise RuntimeError(f"firmware swap failed: {error}") from error

        result = self.ota_library()
        result["message"] = ("backup swapped with firmware waiting for OTA"
                             if waiting is not None else "backup moved to firmware waiting for OTA")
        return result


def make_handler(application: WebUiApplication):
    class Handler(BaseHTTPRequestHandler):
        server_version = "B300WebUI/1"
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            print("webui:", format % args, flush=True)

        def security_headers(self) -> None:
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
            self.send_header("Content-Security-Policy", "default-src 'self'; base-uri 'none'; object-src 'none'; frame-ancestors 'none'; form-action 'self'; connect-src 'self'; img-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'")

        def respond(self, status: HTTPStatus, value: dict[str, Any], *, cookie: Optional[str] = None) -> None:
            body = json.dumps(value).encode("utf-8")
            self.send_response(status); self.send_header("Content-Type", "application/json")
            self.security_headers()
            self.send_header("Content-Length", str(len(body))); self.send_header("Cache-Control", "no-store")
            if cookie:
                self.send_header("Set-Cookie", cookie)
            self.end_headers(); self.wfile.write(body)

        def page(self, body: str) -> None:
            encoded = body.encode("utf-8")
            self.send_response(HTTPStatus.OK); self.send_header("Content-Type", "text/html; charset=utf-8")
            self.security_headers()
            self.send_header("Content-Length", str(len(encoded))); self.send_header("Cache-Control", "no-store")
            self.end_headers(); self.wfile.write(encoded)

        def read_json(self, maximum_length: int = 1_000_000) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > maximum_length:
                raise ValueError("invalid request body length")
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("request must be a JSON object")
            return payload

        def read_binary(self, maximum_length: int) -> bytes:
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError as error:
                raise ValueError("invalid request body length") from error
            if length > maximum_length:
                raise OtaUploadTooLarge(f"firmware upload exceeds the {maximum_length}-byte limit")
            if length <= 0:
                raise ValueError("invalid request body length")
            if self.headers.get_content_type() != "application/octet-stream":
                raise ValueError("firmware upload must use application/octet-stream")
            payload = self.rfile.read(length)
            if len(payload) != length:
                raise ValueError("incomplete request body")
            return payload

        def discard_request_body(self, maximum_length: int = 1024) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            if length < 0 or length > maximum_length:
                raise ValueError("invalid request body length")
            if length:
                self.rfile.read(length)

        def do_GET(self) -> None:
            request_path = urlparse(self.path).path
            if request_path.startswith("/assets/"):
                asset_name = request_path.removeprefix("/assets/")
                content_type = WEB_ASSETS.get(asset_name)
                asset_path = WEB_ASSETS_DIR / asset_name
                if content_type is None or not asset_path.is_file():
                    self.respond(HTTPStatus.NOT_FOUND, {"error": "asset not found"}); return
                body = asset_path.read_bytes()
                self.send_response(HTTPStatus.OK); self.send_header("Content-Type", content_type)
                self.security_headers()
                self.send_header("Content-Length", str(len(body))); self.send_header("Cache-Control", "public, max-age=86400")
                self.end_headers(); self.wfile.write(body); return
            if self.path == "/":
                self.page(PAGE if application.authorized(self.headers.get("Cookie")) else LOGIN_PAGE); return
            if not self.path.startswith("/api/"):
                self.respond(HTTPStatus.NOT_FOUND, {"error": "not found"}); return
            if not application.authorized(self.headers.get("Cookie")):
                self.respond(HTTPStatus.UNAUTHORIZED, {"error": "valid signed-in session required"}); return
            try:
                if self.path == "/api/status": self.respond(HTTPStatus.OK, application.status())
                elif self.path == "/api/config": self.respond(HTTPStatus.OK, application.config())
                elif self.path == "/api/serial-ports": self.respond(HTTPStatus.OK, application.serial_ports())
                elif self.path == '/api/laser-ota/status': self.respond(HTTPStatus.OK, application.laser_ota_command('laser-status'))
                elif self.path == '/api/laser-ota/library': self.respond(HTTPStatus.OK, application.laser_library())
                elif self.path == "/api/ota/status": self.respond(HTTPStatus.OK, application.otad_command("status"))
                elif self.path == "/api/ota/notifications": self.respond(HTTPStatus.OK, application.ota_notifications())
                elif self.path == "/api/ota-library": self.respond(HTTPStatus.OK, application.ota_library())
                else: self.respond(HTTPStatus.NOT_FOUND, {"error": "not found"})
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
                self.respond(HTTPStatus.BAD_REQUEST, {"error": str(error)})

        def do_POST(self) -> None:
            try:
                parsed_path = urlparse(self.path)
                request_path = parsed_path.path
                if request_path == "/api/auth/login":
                    payload = self.read_json(512)
                    session_id = application.login(payload.get("token"), self.client_address[0])
                    if session_id is None:
                        self.respond(HTTPStatus.UNAUTHORIZED, {"error": "mã truy cập không đúng"}); return
                    self.respond(HTTPStatus.OK, {"ok": True}, cookie=application.cookie_header(session_id)); return
                if not request_path.startswith("/api/") or not application.authorized(self.headers.get("Cookie")):
                    self.respond(HTTPStatus.UNAUTHORIZED, {"error": "valid signed-in session required"}); return
                if request_path == "/api/auth/logout":
                    self.discard_request_body()
                    application.logout(self.headers.get("Cookie"))
                    self.respond(HTTPStatus.OK, {"ok": True}, cookie=application.cookie_header("", clear=True)); return
                if request_path in ('/api/laser-ota/library/upload', '/api/laser-ota/upload'):
                    select = request_path == '/api/laser-ota/upload'
                    filenames = parse_qs(parsed_path.query, keep_blank_values=True).get('filename', [])
                    filename = 'firmware.app.bin' if select else filenames[0] if len(filenames) == 1 else None
                    self.respond(HTTPStatus.CREATED,
                                 application.upload_laser_image(filename, self.read_binary(0x1c800), select=select))
                    return
                if request_path == "/api/ota-library/upload":
                    filenames = parse_qs(parsed_path.query, keep_blank_values=True).get("filename", [])
                    filename = filenames[0] if len(filenames) == 1 else None
                    result = application.upload_ota_image(filename, self.read_binary(MAX_OTA_UPLOAD_BYTES))
                    self.respond(HTTPStatus.CREATED, result); return
                payload = self.read_json()
                actions = {'/api/laser-ota/start': lambda _payload: application.laser_ota_command('laser-start'),
                           '/api/laser-ota/recover': lambda _payload: application.laser_ota_command('laser-recover'),
                           '/api/laser-ota/library/promote': lambda payload: application.change_laser_firmware('promote', payload.get('upload_path')),
                           '/api/laser-ota/library/swap': lambda payload: application.change_laser_firmware('swap', payload.get('backup_path')),
                           '/api/laser-ota/library/delete': lambda payload: application.change_laser_firmware('delete', payload.get('backup_path')),
                           "/api/config/validate": application.validate, "/api/config/diff": application.diff,
                           "/api/config/save": application.save, "/api/config/apply": application.apply,
                           "/api/config/rollback": lambda _payload: application.rollback(),
                           "/api/ota/info": lambda _payload: application.otad_command("info"),
                           "/api/ota/request-update": lambda _payload: application.otad_command("request-update"),
                           "/api/ota/auto-ota": application.set_auto_ota,
                           "/api/ota-library/promote": application.promote_ota_upload,
                           "/api/ota-library/swap": application.swap_ota_backup,
                           "/api/ota-library/delete": application.delete_ota_backup}
                action = actions.get(request_path)
                if action is None: self.respond(HTTPStatus.NOT_FOUND, {"error": "not found"}); return
                result = action(payload)
                self.respond(HTTPStatus.OK if result.get("ok", True) else HTTPStatus.CONFLICT, result)
            except PermissionError as error:
                self.respond(HTTPStatus.TOO_MANY_REQUESTS, {"error": str(error)})
            except OtaUploadTooLarge as error:
                self.close_connection = True
                self.respond(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": str(error)})
            except RuntimeError as error:
                self.respond(HTTPStatus.CONFLICT, {"error": str(error)})
            except (UnicodeDecodeError, json.JSONDecodeError, OSError, ValueError, subprocess.SubprocessError) as error:
                self.respond(HTTPStatus.BAD_REQUEST, {"error": str(error)})
    return Handler


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="B300 Gateway WebUI control plane")
    parser.add_argument("--config", default="gateway.yaml")
    parser.add_argument("--bind", default=os.environ.get("B300_WEBUI_BIND", "127.0.0.1"), help="default loopback; choose a LAN address only with a token")
    parser.add_argument("--port", type=int, default=int(os.environ.get("B300_WEBUI_PORT", "8080")))
    parser.add_argument("--session-seconds", type=int, default=int(os.environ.get("B300_WEBUI_SESSION_SECONDS", "1800")),
                        help="signed-in session lifetime; default 1800 seconds")
    parser.add_argument("--secure-cookie", action="store_true", default=os.environ.get("B300_WEBUI_COOKIE_SECURE", "0") == "1",
                        help="require HTTPS before the browser sends the session cookie")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    token = os.environ.get("B300_WEBUI_TOKEN", "")
    application = WebUiApplication(args.config, token, args.session_seconds, args.secure_cookie)
    server = ThreadingHTTPServer((args.bind, args.port), make_handler(application))
    print(f"B300 WebUI listening on http://{args.bind}:{args.port}", flush=True)
    try: server.serve_forever()
    except KeyboardInterrupt: pass
    finally: server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
