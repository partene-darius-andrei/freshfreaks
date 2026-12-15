#!/usr/bin/env python3
"""FreshFreaks: log daily activities in a local web page and upload
them to FreshBooks as time entries.

Opened by the FreshFreaks app in ~/Applications (see README), which runs this
file: it starts the local server in the background if needed and opens the
page. Everything else happens in the page. Python 3.9+, standard library only.

Data: log/YYYY-MM.txt next to this file (plain text, one block per day).
Credentials: ~/.config/freshfreaks/config.json, readable only by you.
"""
import argparse
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from datetime import date, datetime, time as dtime, timedelta, timezone

API = "https://api.freshbooks.com"
AUTH_URL = "https://auth.freshbooks.com/oauth/authorize/"
TOKEN_URL = API + "/auth/oauth/token"
SCOPES = "user:profile:read user:time_entries:read user:time_entries:write"
CONFIG_DIR = os.path.expanduser("~/.config/freshfreaks")
CONFIG_FILE = os.path.join(CONFIG_DIR, "config.json")
LOG_DIR = os.path.join(os.path.dirname(os.path.realpath(__file__)), "log")
ICON_FILE = os.path.join(os.path.dirname(os.path.realpath(__file__)), "icon.svg")
TEMPLATE_FIELDS = ("client_id", "project_id", "service_id", "task_id",
                   "billable", "internal", "identity_id")
DAY_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:\s+(skip|\d+(?:[:.]\d+)?))?(?:\s+#(\d+))?\s*$")



# ---------- config ----------

def load_config():
    try:
        with open(CONFIG_FILE) as f:
            cfg = json.load(f)
    except FileNotFoundError:
        cfg = {}
    return cfg


def save_config(cfg):
    os.makedirs(CONFIG_DIR, mode=0o700, exist_ok=True)
    tmp = CONFIG_FILE + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(cfg, f, indent=2)
    os.replace(tmp, CONFIG_FILE)


# ---------- http ----------

class ApiError(Exception):
    def __init__(self, status, body):
        super().__init__(f"HTTP {status}: {body}")
        self.status = status


def http(method, url, body=None, token=None):
    headers = {"User-Agent": "fb-time-script/1.0", "Api-Version": "alpha"}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as e:
        raise ApiError(e.code, e.read().decode(errors="replace")[:1000])
    return json.loads(raw) if raw else {}


def store_tokens(cfg, tok):
    cfg["access_token"] = tok["access_token"]
    # Refresh tokens are single-use: always keep the newest one.
    cfg["refresh_token"] = tok["refresh_token"]
    cfg["expires_at"] = int(time.time()) + int(tok.get("expires_in", 3600))
    save_config(cfg)


def refresh(cfg):
    tok = http("POST", TOKEN_URL, {
        "grant_type": "refresh_token",
        "client_id": cfg["client_id"],
        "client_secret": cfg["client_secret"],
        "refresh_token": cfg["refresh_token"],
        "redirect_uri": cfg["redirect_uri"],
    })
    store_tokens(cfg, tok)


def api(cfg, method, path, body=None, params=None):
    if "refresh_token" not in cfg:
        raise ValueError("Not connected to FreshBooks. Open Setup.")
    if time.time() > cfg.get("expires_at", 0) - 60:
        refresh(cfg)
    url = API + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    try:
        return http(method, url, body, cfg["access_token"])
    except ApiError as e:
        if e.status != 401:
            raise
        refresh(cfg)
        return http(method, url, body, cfg["access_token"])


# ---------- dates ----------

def utc_iso(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def parse_utc(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def day_bounds(d):
    """Local calendar day as a pair of UTC timestamps."""
    start = datetime.combine(d, dtime.min).astimezone()
    end = datetime.combine(d + timedelta(days=1), dtime.min).astimezone()
    return utc_iso(start), utc_iso(end - timedelta(seconds=1))


# ---------- freshbooks ----------

def entries_for_day(cfg, d):
    start, end = day_bounds(d)
    path = f"/timetracking/business/{cfg['business_id']}/time_entries"
    out, page = [], 1
    while True:
        r = api(cfg, "GET", path,
                params={"started_from": start, "started_to": end, "page": page})
        out += r.get("time_entries", [])
        if page >= r.get("meta", {}).get("pages", 1):
            break
        page += 1
    return [e for e in out if e.get("is_logged", True)]



# ---------- local log ----------

def parse_hours(text):
    """'8', '8:30' or '7.5' -> seconds."""
    if ":" in text:
        h, m = text.split(":", 1)
        return int(h) * 3600 + int(m) * 60
    return round(float(text) * 3600)


def fmt_hours(secs):
    return f"{secs // 3600}:{secs % 3600 // 60:02d}"


def month_arg(text):
    if not text:
        return date.today().strftime("%Y-%m")
    datetime.strptime(text, "%Y-%m")
    return text


def log_path(month):
    return os.path.join(LOG_DIR, month + ".txt")


def read_log(month):
    """-> {date: {"secs": int, "id": str|None, "notes": [str], "skip": bool}}

    A "skip" day is a day off (holiday, nothing to bill): never uploaded and
    not counted as missing. Its header line reads `YYYY-MM-DD  skip`."""
    days, cur = {}, None
    try:
        with open(log_path(month)) as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        return days
    for n, line in enumerate(lines, 1):
        m = DAY_RE.match(line)
        if m:
            d = date.fromisoformat(m.group(1))
            if d in days:
                raise ValueError(f"{log_path(month)}:{n}: {d} appears twice")
            skip = m.group(2) == "skip"
            cur = days[d] = {"secs": parse_hours(m.group(2))
                             if m.group(2) and not skip
                             else default_secs(load_config()),
                             "id": m.group(3), "notes": [], "skip": skip}
        elif line.strip():
            if cur is None:
                raise ValueError(
                    f"{log_path(month)}:{n}: text before the first date line")
            cur["notes"].append(line.rstrip())
    return days


def write_log(month, days):
    os.makedirs(LOG_DIR, exist_ok=True)
    out = []
    for d in sorted(days):
        e = days[d]
        if e.get("skip"):
            out += [f"{d}  skip", ""]
            continue
        head = f"{d}  {fmt_hours(e['secs'])}"
        if e["id"]:
            head += f"  #{e['id']}"
        # A note line that looks like a date header would start a new day.
        notes = ["- " + n if DAY_RE.match(n) else n for n in e["notes"]]
        out += [head, *notes, ""]
    tmp = log_path(month) + ".tmp"
    with open(tmp, "w") as f:
        f.write("\n".join(out))
    os.replace(tmp, log_path(month))


def default_secs(cfg):
    return cfg.get("template", {}).get("duration", 8 * 3600)


def month_last(month):
    first = date.fromisoformat(month + "-01")
    return (first.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)


def build_plan(cfg, month, force=False):
    """-> (days, plan, skipped). plan is [(date, request body)]."""
    tpl = cfg.get("template")
    if not tpl:
        raise ValueError("No template yet. Choose one in Setup.")
    days = read_log(month)
    hh, mm = (int(x) for x in tpl.get("start_time", "09:00").split(":"))
    plan, skipped = [], []
    for d in sorted(days):
        e = days[d]
        if e["id"] or e.get("skip") or not e["notes"]:
            continue
        if not force and entries_for_day(cfg, d):
            skipped.append(d)
            continue
        body = {k: tpl[k] for k in TEMPLATE_FIELDS if tpl.get(k) is not None}
        body["duration"] = e["secs"]
        body["note"] = "\n".join(e["notes"])
        body["started_at"] = utc_iso(
            datetime.combine(d, dtime(hh, mm)).astimezone())
        body["is_logged"] = True
        plan.append((d, body))
    return days, plan, skipped


def execute_plan(cfg, month, days, plan, report=lambda d, entry_id: None):
    path = f"/timetracking/business/{cfg['business_id']}/time_entries"
    done = []
    for d, body in plan:
        r = api(cfg, "POST", path, {"time_entry": body})
        days[d]["id"] = str(r.get("time_entry", {}).get("id") or "0")
        write_log(month, days)   # record each upload as it happens
        done.append(d)
        report(d, days[d]["id"])
    return done



def month_payload(cfg, month):
    days = read_log(month)
    today = date.today()
    rows, d = [], date.fromisoformat(month + "-01")
    last = month_last(month)
    while d <= last:
        e = days.get(d)
        rows.append({
            "date": d.isoformat(), "day": d.day, "dow": d.strftime("%a"),
            "weekend": d.weekday() >= 5, "future": d > today, "today": d == today,
            "hours": fmt_hours(e["secs"]) if e and not e.get("skip") else "",
            "notes": "\n".join(e["notes"]) if e else "",
            "id": e["id"] if e else None,
            "skipped": bool(e and e.get("skip")),
        })
        d += timedelta(days=1)
    return {
        "month": month,
        "title": date.fromisoformat(month + "-01").strftime("%B %Y"),
        "days": rows,
        "default_hours": fmt_hours(default_secs(cfg)),
        "logged_in": bool(cfg.get("refresh_token") and cfg.get("business_id")),
        "has_template": bool(cfg.get("template")),
        "setup": setup_state(cfg),
    }


def save_day(cfg, data):
    d = date.fromisoformat(data["date"])
    month = d.strftime("%Y-%m")
    days = read_log(month)
    if d in days and days[d]["id"]:
        raise ValueError(f"{d} is already uploaded; edit it in FreshBooks.")
    notes = [ln.rstrip() for ln in str(data.get("notes", "")).splitlines()
             if ln.strip()]
    hours = str(data.get("hours", "")).strip()
    if data.get("skip"):
        days[d] = {"secs": default_secs(cfg), "id": None, "notes": [],
                   "skip": True}
    elif notes:
        days[d] = {"secs": parse_hours(hours) if hours else default_secs(cfg),
                   "id": None, "notes": notes, "skip": False}
    else:
        days.pop(d, None)
    write_log(month, days)


def web_push(cfg, data):
    month = month_arg(data.get("month"))
    if not (cfg.get("refresh_token") and cfg.get("business_id")):
        raise ValueError("Not connected to FreshBooks. Open Setup.")
    days, plan, skipped = build_plan(cfg, month)
    out = {
        "plan": [{"date": d.isoformat(), "hours": fmt_hours(b["duration"]),
                  "note": b["note"]} for d, b in plan],
        "total": fmt_hours(sum(b["duration"] for _, b in plan)),
        "skipped": [d.isoformat() for d in skipped],
    }
    if data.get("confirm"):
        out["done"] = [d.isoformat()
                       for d in execute_plan(cfg, month, days, plan)]
    return out


def setup_state(cfg):
    tpl = cfg.get("template")
    return {
        "client_id": cfg.get("client_id", ""),
        "redirect_uri": cfg.get("redirect_uri", ""),
        "has_secret": bool(cfg.get("client_secret")),
        "connected": bool(cfg.get("refresh_token") and cfg.get("business_id")),
        "business": cfg.get("business_name", ""),
        "template": {
            "hours": fmt_hours(tpl.get("duration", 8 * 3600)),
            "billable": tpl.get("billable"),
            "project_id": tpl.get("project_id"),
            "service_id": tpl.get("service_id"),
        } if tpl else None,
    }


def web_app(cfg, data):
    """Save the FreshBooks app details; return the approval link."""
    for key in ("client_id", "client_secret", "redirect_uri"):
        val = str(data.get(key, "")).strip()
        if val:
            cfg[key] = val
        elif not cfg.get(key):
            raise ValueError(f"{key.replace('_', ' ').capitalize()} is required.")
    if not cfg["redirect_uri"].startswith("https://"):
        raise ValueError("FreshBooks requires an https redirect URI.")
    save_config(cfg)
    return {"auth_url": AUTH_URL + "?" + urllib.parse.urlencode({
        "response_type": "code", "client_id": cfg["client_id"],
        "redirect_uri": cfg["redirect_uri"], "scope": SCOPES})}


def web_login(cfg, data):
    pasted = str(data.get("pasted", "")).strip()
    if not pasted:
        raise ValueError("Paste the address you were redirected to.")
    code = pasted
    if "code=" in pasted:
        code = urllib.parse.parse_qs(urllib.parse.urlparse(pasted).query)["code"][0]
    tok = http("POST", TOKEN_URL, {
        "grant_type": "authorization_code",
        "client_id": cfg["client_id"],
        "client_secret": cfg["client_secret"],
        "code": code,
        "redirect_uri": cfg["redirect_uri"],
    })
    store_tokens(cfg, tok)
    me = api(cfg, "GET", "/auth/api/v1/users/me")["response"]
    cfg["identity_id"] = me.get("id")
    businesses = [{"id": m["business"]["id"], "name": m["business"]["name"]}
                  for m in me.get("business_memberships", [])]
    if not businesses:
        raise ValueError("No businesses found on this account.")
    if len(businesses) == 1:
        cfg["business_id"] = businesses[0]["id"]
        cfg["business_name"] = businesses[0]["name"]
    save_config(cfg)
    return {"businesses": businesses, "connected": len(businesses) == 1}


def web_business(cfg, data):
    cfg["business_id"] = int(data["id"])
    cfg["business_name"] = str(data.get("name", ""))
    save_config(cfg)
    return {"ok": True}


def web_template(cfg, data):
    if not (cfg.get("refresh_token") and cfg.get("business_id")):
        raise ValueError("Connect to FreshBooks first.")
    if not data.get("date"):
        raise ValueError("Pick a day.")
    d = date.fromisoformat(data["date"])
    entries = entries_for_day(cfg, d)
    if not entries:
        raise ValueError(f"No time entries in FreshBooks on {d}.")
    e = entries[0]
    tpl = {k: e[k] for k in TEMPLATE_FIELDS if e.get(k) is not None}
    tpl.setdefault("identity_id", cfg.get("identity_id"))
    tpl["duration"] = e.get("duration") or 8 * 3600
    tpl["start_time"] = parse_utc(e["started_at"]).astimezone().strftime("%H:%M")
    cfg["template"] = tpl
    save_config(cfg)
    return {"ok": True, "entries_that_day": len(entries)}


WEB_ACTIONS = {"/api/app": web_app, "/api/login": web_login,
               "/api/business": web_business, "/api/template": web_template,
               "/api/push": web_push}

def serve(args):
    from http.server import BaseHTTPRequestHandler, HTTPServer
    # Kept across restarts so an open tab keeps working.
    cfg0 = load_config()
    if not cfg0.get("web_token"):
        cfg0["web_token"] = secrets.token_urlsafe(24)
        save_config(cfg0)
    token = cfg0["web_token"]

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def send(self, status, body, ctype="application/json"):
            if not isinstance(body, bytes):
                body = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def handle_any(self):
            # Only this machine's browser, only this page: blocks other
            # websites from reaching the local server.
            if self.headers.get("Host") not in (f"127.0.0.1:{args.port}",
                                                f"localhost:{args.port}"):
                return self.send(403, {"error": "bad host"})
            parsed = urllib.parse.urlparse(self.path)
            if self.command == "GET" and parsed.path == "/":
                page = PAGE.replace("__TOKEN__", token)
                return self.send(200, page.encode(), "text/html; charset=utf-8")
            if self.command == "GET" and parsed.path == "/icon.svg":
                try:
                    with open(ICON_FILE, "rb") as f:
                        return self.send(200, f.read(), "image/svg+xml")
                except OSError:
                    return self.send(404, {"error": "not found"})
            if not parsed.path.startswith("/api/"):
                return self.send(404, {"error": "not found"})
            if not secrets.compare_digest(self.headers.get("X-Token") or "", token):
                return self.send(403, {"error": "bad token"})
            try:
                cfg = load_config()
                if self.command == "GET" and parsed.path == "/api/month":
                    q = urllib.parse.parse_qs(parsed.query)
                    return self.send(200, month_payload(
                        cfg, month_arg(q.get("m", [""])[0])))
                size = int(self.headers.get("Content-Length") or 0)
                data = json.loads(self.rfile.read(size) or b"{}")
                if self.command == "POST" and parsed.path == "/api/day":
                    save_day(cfg, data)
                    return self.send(200, {"ok": True})
                if self.command == "POST" and parsed.path in WEB_ACTIONS:
                    return self.send(200, WEB_ACTIONS[parsed.path](cfg, data))
                return self.send(404, {"error": "not found"})
            except (ApiError, ValueError, KeyError) as e:
                return self.send(400, {"error": str(e)})

        do_GET = do_POST = handle_any

    try:
        server = HTTPServer(("127.0.0.1", args.port), Handler)
    except OSError:
        return   # already running
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>FreshFreaks</title>
<link rel="icon" type="image/svg+xml" href="/icon.svg">
<style>
  :root {
    --bg: #f6f6f4; --card: #fff; --text: #1d1d1f; --muted: #6e6e73;
    --line: #e2e2de; --accent: #2f6fde; --warn: #c2410c; --warn-bg: #fff4ec;
    --ok: #1a7f37; --field: #fff;
  }
  @media (prefers-color-scheme: dark) {
    :root {
      --bg: #1c1c1e; --card: #2a2a2d; --text: #f2f2f4; --muted: #a0a0a6;
      --line: #3a3a3e; --accent: #6ea0ff; --warn: #ff9a5c; --warn-bg: #3a2a20;
      --ok: #5fd07f; --field: #1f1f22;
    }
  }
  * { box-sizing: border-box; }
  body {
    margin: 0; background: var(--bg); color: var(--text);
    font: 15px/1.45 -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
  }
  main { max-width: 820px; margin: 0 auto; padding: 24px 16px 80px; }
  header { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
  h1 { font-size: 22px; margin: 0; min-width: 190px; text-align: center; }
  .spacer { flex: 1; }
  button {
    font: inherit; color: var(--text); background: var(--card);
    border: 1px solid var(--line); border-radius: 8px; padding: 6px 12px;
    cursor: pointer;
  }
  button:hover:not(:disabled) { border-color: var(--accent); }
  button:disabled { opacity: .5; cursor: default; }
  button.primary { background: var(--accent); border-color: var(--accent); color: #fff; }
  button.link { border: 0; background: none; color: var(--accent); padding: 0; font-size: 13px; }
  #summary { color: var(--muted); margin: 10px 0 18px; }
  #summary b.missing { color: var(--warn); }
  #msg { margin: 0 0 16px; padding: 12px 14px; border-radius: 10px;
         background: var(--card); border: 1px solid var(--line); }
  #msg.error { border-color: var(--warn); color: var(--warn); }
  #msg ul { margin: 8px 0; padding-left: 20px; }
  #msg .actions { display: flex; gap: 8px; margin-top: 10px; }
  .day {
    display: grid; grid-template-columns: 76px 64px 1fr 92px; gap: 10px;
    align-items: start; padding: 10px 12px; margin-bottom: 6px;
    background: var(--card); border: 1px solid var(--line);
    border-left: 4px solid transparent; border-radius: 10px;
  }
  .day.missing { border-left-color: var(--warn); background: var(--warn-bg); }
  .day.today { border-color: var(--accent); border-left-color: var(--accent); }
  .day.weekend, .day.future, .day.skipped { opacity: .55; }
  .day.weekend:focus-within, .day.future:focus-within, .day.skipped:hover { opacity: 1; }
  .when { padding-top: 6px; white-space: nowrap; }
  .when .dow { color: var(--muted); margin-left: 4px; font-size: 13px; }
  input, textarea {
    font: inherit; color: var(--text); background: var(--field);
    border: 1px solid var(--line); border-radius: 6px; padding: 5px 8px; width: 100%;
  }
  textarea { resize: vertical; min-height: 34px; }
  input:focus, textarea:focus { outline: 2px solid var(--accent); outline-offset: -1px; }
  input:disabled, textarea:disabled { opacity: .8; }
  .state { padding-top: 6px; font-size: 13px; color: var(--muted); text-align: right; }
  .state.missing { color: var(--warn); font-weight: 600; }
  .state.uploaded { color: var(--ok); }
  #setup { margin: 0 0 16px; padding: 14px 16px; border-radius: 10px;
           background: var(--card); border: 1px solid var(--line); }
  #setup h2 { font-size: 17px; margin: 0 0 4px; }
  #setup h3 { font-size: 14px; margin: 16px 0 4px; }
  #setup .fields { display: flex; gap: 8px; flex-wrap: wrap; margin: 6px 0 8px; }
  #setup .fields input { flex: 1 1 200px; }
  .hint { color: var(--muted); font-size: 13px; margin: 4px 0; }
  .hint.error { color: var(--warn); }
  .hint.ok { color: var(--ok); }
  @media (max-width: 560px) {
    .day { grid-template-columns: 70px 60px 1fr; }
    .state { grid-column: 1 / -1; text-align: left; padding-top: 0; }
  }
</style>
</head>
<body>
<main>
  <header>
    <button id="prev" aria-label="Previous month">&larr;</button>
    <h1 id="title"></h1>
    <button id="next" aria-label="Next month">&rarr;</button>
    <span class="spacer"></span>
    <button id="setupBtn">Setup</button>
    <button id="upload" class="primary">Upload to FreshBooks</button>
  </header>
  <p id="summary"></p>
  <div id="setup" hidden></div>
  <div id="msg" hidden></div>
  <div id="days"></div>
</main>
<script>
const TOKEN = "__TOKEN__";
let state = null;
const $ = id => document.getElementById(id);

async function call(method, path, body) {
  let r;
  try {
    r = await fetch(path, {
      method,
      headers: {"X-Token": TOKEN, "Content-Type": "application/json"},
      body: body ? JSON.stringify(body) : undefined,
    });
  } catch (e) {
    throw new Error("FreshFreaks is not running. Open it again, then reload this page.");
  }
  const data = await r.json();
  if (!r.ok) throw new Error(data.error || "Request failed");
  return data;
}

function el(tag, props, ...kids) {
  const e = Object.assign(document.createElement(tag), props || {});
  kids.forEach(k => e.append(k));
  return e;
}

function showMsg(content, isError) {
  const m = $("msg");
  m.replaceChildren(...[].concat(content));
  m.className = isError ? "error" : "";
  m.hidden = false;
}
const hideMsg = () => { $("msg").hidden = true; };

function isMissing(d) { return !d.weekend && !d.future && !d.skipped && !d.notes.trim(); }

function toMinutes(h) {
  if (!h) return 0;
  if (h.includes(":")) { const [a, b] = h.split(":"); return a * 60 + +b; }
  return Math.round(parseFloat(h) * 60) || 0;
}

function renderSummary() {
  const logged = state.days.filter(d => d.notes.trim());
  const missing = state.days.filter(isMissing).length;
  const waiting = logged.filter(d => !d.id).length;
  const off = state.days.filter(d => d.skipped).length;
  const mins = logged.reduce((t, d) => t + toMinutes(d.hours || state.default_hours), 0);
  const s = $("summary");
  s.replaceChildren(
    `${logged.length} day(s) logged, ${Math.floor(mins / 60)}:${String(mins % 60).padStart(2, "0")} hours. `,
    off ? `${off} day(s) off. ` : "",
    missing ? el("b", {className: "missing", textContent: `${missing} weekday(s) missing. `}) : "",
    waiting ? `${waiting} not uploaded yet.` : (logged.length ? "Everything uploaded." : ""));
  const up = $("upload");
  up.disabled = !waiting || !state.logged_in || !state.has_template;
  up.title = !state.logged_in ? "Connect to FreshBooks in Setup first"
    : !state.has_template ? "Choose a template in Setup first" : "";
}

function renderRow(d) {
  const row = el("div", {className: "day"});
  const hours = el("input", {value: d.hours, placeholder: state.default_hours,
                             ariaLabel: `Hours on ${d.date}`});
  const notes = el("textarea", {value: d.notes, placeholder: "What did you do?",
                                ariaLabel: `Activities on ${d.date}`});
  const st = el("div", {className: "state"});

  function paint() {
    row.className = "day" + (d.weekend ? " weekend" : "") + (d.future ? " future" : "")
      + (d.today ? " today" : "") + (isMissing(d) ? " missing" : "")
      + (d.skipped ? " skipped" : "");
    notes.placeholder = d.skipped ? "Day off" : "What did you do?";
    notes.rows = Math.max(1, notes.value.split("\n").length);
    hours.disabled = notes.disabled = !!d.id || d.skipped;
    st.className = "state" + (d.id ? " uploaded" : isMissing(d) ? " missing" : "");
    st.replaceChildren();
    if (d.id) st.textContent = "Uploaded";
    else if (d.skipped) {
      st.append("Day off", el("br"), el("button", {className: "link", textContent: "Undo",
        onclick: () => setSkip(false)}));
    }
    else if (d.notes.trim()) st.textContent = "Saved";
    else if (!d.weekend) {
      if (isMissing(d)) {
        st.append("Missing", el("br"));
        const prev = [...state.days].reverse().find(p => p.date < d.date && p.notes.trim());
        if (prev) {
          st.append(el("button", {className: "link", textContent: "Copy previous",
            title: `Copy from ${prev.date}`,
            onclick: () => { notes.value = prev.notes; hours.value = prev.hours; save(); }}),
            el("br"));
        }
      }
      st.append(el("button", {className: "link", textContent: "Day off",
        title: "Holiday or nothing to bill: not counted as missing, never uploaded",
        onclick: () => setSkip(true)}));
    }
  }

  async function setSkip(on) {
    try {
      await call("POST", "/api/day", {date: d.date, skip: on, hours: "", notes: ""});
      d.skipped = on; d.notes = ""; d.hours = "";
      notes.value = ""; hours.value = "";
      hideMsg();
    } catch (e) { showMsg(`${d.date}: ${e.message}`, true); }
    paint();
    renderSummary();
  }

  async function save() {
    if (notes.value === d.notes && hours.value === d.hours) return;
    try {
      await call("POST", "/api/day", {date: d.date, hours: hours.value, notes: notes.value});
      d.notes = notes.value;
      d.hours = notes.value.trim() ? (hours.value || state.default_hours) : "";
      hours.value = d.hours;
      hideMsg();
    } catch (e) { showMsg(`${d.date}: ${e.message}`, true); }
    paint();
    renderSummary();
  }

  notes.addEventListener("input", () => { notes.rows = Math.max(1, notes.value.split("\n").length); });
  notes.addEventListener("blur", save);
  hours.addEventListener("blur", save);
  row.append(
    el("div", {className: "when"}, String(d.day), el("span", {className: "dow", textContent: d.dow})),
    hours, notes, st);
  paint();
  return row;
}

function renderSetup() {
  const s = state.setup;
  const cid = el("input", {value: s.client_id, placeholder: "Client ID", ariaLabel: "Client ID"});
  const sec = el("input", {type: "password", ariaLabel: "Client secret",
    placeholder: s.has_secret ? "Client secret (saved)" : "Client secret"});
  const red = el("input", {value: s.redirect_uri || "https://localhost/callback",
    placeholder: "Redirect URI", ariaLabel: "Redirect URI"});
  const pasted = el("input", {placeholder: "Paste the address you were redirected to",
    ariaLabel: "Redirected address"});
  const tday = el("input", {type: "date", ariaLabel: "Template day"});
  const note = el("p", {className: "hint"});
  const run = async fn => {
    note.className = "hint"; note.textContent = "Working…";
    try { await fn(); } catch (e) { note.textContent = e.message; note.className = "hint error"; }
  };
  const t = s.template;
  $("setup").replaceChildren(
    el("h2", {textContent: "Setup"}),
    el("h3", {textContent: "1. FreshBooks app"}),
    el("p", {className: "hint", textContent: "In FreshBooks, open my.freshbooks.com/#/developer and "
      + "create an app with the scopes user:profile:read, user:time_entries:read and "
      + "user:time_entries:write, and the redirect URI below."}),
    el("div", {className: "fields"}, cid, sec, red),
    el("button", {textContent: "Save and open FreshBooks", onclick: () => run(async () => {
      const r = await call("POST", "/api/app",
        {client_id: cid.value, client_secret: sec.value, redirect_uri: red.value});
      window.open(r.auth_url, "_blank", "noopener");
      note.textContent = "Approve access in the new tab. It then lands on a page that fails "
        + "to load: copy its address and paste it in step 2.";
    })}),
    el("h3", {textContent: "2. Connect"}),
    el("p", {className: "hint" + (s.connected ? " ok" : ""), textContent: s.connected
      ? `Connected${s.business ? " to " + s.business : ""}.` : "Not connected yet."}),
    el("div", {className: "fields"}, pasted),
    el("button", {textContent: s.connected ? "Reconnect" : "Connect", onclick: () => run(async () => {
      const r = await call("POST", "/api/login", {pasted: pasted.value});
      if (r.connected) return load(state.month, true);
      note.replaceChildren("Which business? ", ...r.businesses.map(b =>
        el("button", {textContent: b.name, onclick: () => run(async () => {
          await call("POST", "/api/business", b);
          await load(state.month, true);
        })})));
    })}),
    el("h3", {textContent: "3. Template"}),
    el("p", {className: "hint" + (t ? " ok" : ""), textContent: t
      ? `Every upload uses ${t.hours} hours, ${t.billable === false ? "not billable" : "billable"}, `
        + `project ${t.project_id ?? "none"}, service ${t.service_id ?? "none"}.`
      : "Pick a day that already has a time entry in FreshBooks with the right project, "
        + "service and hours. Uploads copy those settings."}),
    el("div", {className: "fields"}, tday),
    el("button", {textContent: "Use this day's entry", onclick: () => run(async () => {
      await call("POST", "/api/template", {date: tday.value});
      await load(state.month, true);
    })}),
    note);
}

async function load(month, keepSetup) {
  try {
    state = await call("GET", "/api/month?m=" + (month || ""));
  } catch (e) { return showMsg(e.message, true); }
  $("title").textContent = state.title;
  $("days").replaceChildren(...state.days.map(renderRow));
  renderSummary();
  renderSetup();
  const needs = !state.logged_in || !state.has_template;
  if (needs || !keepSetup) $("setup").hidden = !needs;
  const first = document.querySelector(".day.missing textarea");
  if (first && $("setup").hidden) first.focus();
}
$("setupBtn").onclick = () => { $("setup").hidden = !$("setup").hidden; };

function shift(n) {
  const [y, m] = state.month.split("-").map(Number);
  const d = new Date(y, m - 1 + n, 1);
  hideMsg();
  load(`${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`, true);
}
$("prev").onclick = () => shift(-1);
$("next").onclick = () => shift(1);

$("upload").onclick = async () => {
  if (document.activeElement) document.activeElement.blur();
  showMsg("Checking FreshBooks…");
  try {
    const p = await call("POST", "/api/push", {month: state.month});
    const parts = [];
    if (p.skipped.length) parts.push(el("p", {textContent:
      `Skipped, FreshBooks already has entries: ${p.skipped.join(", ")}`}));
    if (!p.plan.length) { parts.push("Nothing to upload."); return showMsg(parts); }
    parts.unshift(
      el("strong", {textContent: `Upload ${p.plan.length} day(s), ${p.total} hours?`}),
      el("ul", null, ...p.plan.map(x => el("li", {textContent: `${x.date}  ${x.hours}`}))));
    parts.push(el("div", {className: "actions"},
      el("button", {className: "primary", textContent: "Upload", onclick: async ev => {
        ev.target.disabled = true;
        try {
          const r = await call("POST", "/api/push", {month: state.month, confirm: true});
          await load(state.month);
          showMsg(`Uploaded ${r.done.length} day(s).`);
        } catch (e) { await load(state.month); showMsg(e.message, true); }
      }}),
      el("button", {textContent: "Cancel", onclick: hideMsg})));
    showMsg(parts);
  } catch (e) { showMsg(e.message, true); }
};

load();
</script>
</body>
</html>
"""



def is_running(port):
    with socket.socket() as sock:
        sock.settimeout(0.5)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def main():
    p = argparse.ArgumentParser(description="Open the FreshFreaks page.")
    p.add_argument("--port", type=int, default=8765, help=argparse.SUPPRESS)
    p.add_argument("--serve", action="store_true", help=argparse.SUPPRESS)
    args = p.parse_args()
    if args.serve:
        return serve(args)
    # Start the server in the background if needed, then open the page.
    if not is_running(args.port):
        subprocess.Popen(
            [sys.executable, os.path.realpath(__file__), "--serve",
             "--port", str(args.port)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True)
        for _ in range(50):
            if is_running(args.port):
                break
            time.sleep(0.1)
        else:
            sys.exit("FreshFreaks could not start.")
    webbrowser.open(f"http://127.0.0.1:{args.port}/")


if __name__ == "__main__":
    main()
