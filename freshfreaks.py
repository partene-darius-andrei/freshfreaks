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
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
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
DAY_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:\s+(skip|\d+(?:[:.]\d+)?))?"
                    r"(?:\s+#(\d+)(\s+changed)?)?\s*$")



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
    if month in HELD:
        return os.path.join(HELD_DIR, month + ".txt")
    return os.path.join(LOG_DIR, month + ".txt")


# A test autofill moves the month's file out of the log folder while Codex
# runs, so Codex cannot find the entries it is being compared against. The app
# keeps reading and writing it at the held path meanwhile.
HELD_DIR = os.path.join(CONFIG_DIR, "held")
HELD = set()


def hold_log(month):
    src = os.path.join(LOG_DIR, month + ".txt")
    if os.path.exists(src):
        os.makedirs(HELD_DIR, mode=0o700, exist_ok=True)
        os.replace(src, os.path.join(HELD_DIR, month + ".txt"))
        HELD.add(month)


def release_logs():
    """Put every held file back. Also run at startup, in case the app was
    stopped in the middle of a test."""
    HELD.clear()
    try:
        names = os.listdir(HELD_DIR)
    except FileNotFoundError:
        return
    os.makedirs(LOG_DIR, exist_ok=True)
    for name in names:
        dst = os.path.join(LOG_DIR, name)
        if name.endswith(".txt") and not os.path.exists(dst):
            os.replace(os.path.join(HELD_DIR, name), dst)


def read_log(month):
    """-> {date: {"secs": int, "id": str|None, "notes": [str], "skip": bool,
                  "changed": bool}}

    A "skip" day is a day off (holiday, nothing to bill): never uploaded and
    not counted as missing. Its header line reads `YYYY-MM-DD  skip`.
    A "changed" day was uploaded and then reopened: the next upload replaces
    its FreshBooks entry. Its header line ends with `#id  changed`."""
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
                             "id": m.group(3), "notes": [], "skip": skip,
                             "changed": bool(m.group(4))}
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
            if e.get("changed"):
                head += "  changed"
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
    """-> (days, plan, skipped). plan is [(date, request body, entry id)];
    the entry id is set for a day that is uploaded again and replaces it."""
    tpl = cfg.get("template")
    if not tpl:
        raise ValueError("No template yet. Choose one in Setup.")
    days = read_log(month)
    hh, mm = (int(x) for x in tpl.get("start_time", "09:00").split(":"))
    plan, skipped = [], []
    for d in sorted(days):
        e = days[d]
        again = bool(e["id"] and e.get("changed"))
        if (e["id"] and not again) or e.get("skip") or not e["notes"]:
            continue
        if not again and not force and entries_for_day(cfg, d):
            skipped.append(d)
            continue
        body = {k: tpl[k] for k in TEMPLATE_FIELDS if tpl.get(k) is not None}
        body["duration"] = e["secs"]
        body["note"] = "\n".join(e["notes"])
        body["started_at"] = utc_iso(
            datetime.combine(d, dtime(hh, mm)).astimezone())
        body["is_logged"] = True
        plan.append((d, body, e["id"] if again else None))
    return days, plan, skipped


def execute_plan(cfg, month, days, plan, report=lambda d, entry_id: None):
    path = f"/timetracking/business/{cfg['business_id']}/time_entries"
    done = []
    for d, body, entry_id in plan:
        r = None
        if entry_id and entry_id != "0":
            try:
                r = api(cfg, "PUT", f"{path}/{entry_id}", {"time_entry": body})
            except ApiError as e:
                if e.status != 404:   # deleted in FreshBooks: create it again
                    raise
        if r is None:
            r = api(cfg, "POST", path, {"time_entry": body})
        days[d]["id"] = str(r.get("time_entry", {}).get("id") or entry_id or "0")
        days[d]["changed"] = False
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
            "changed": bool(e and e["id"] and e.get("changed")),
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
        "send": send_state(cfg),
    }


def save_day(cfg, data):
    d = date.fromisoformat(data["date"])
    month = d.strftime("%Y-%m")
    days = read_log(month)
    notes = [ln.rstrip() for ln in str(data.get("notes", "")).splitlines()
             if ln.strip()]
    hours = str(data.get("hours", "")).strip()
    cur = days.get(d)
    if cur and cur["id"]:
        # An uploaded day opens when the page changes it, and stays open until
        # the next upload replaces its FreshBooks entry.
        if not (data.get("reupload") or cur.get("changed")):
            raise ValueError(
                f"{d} is already uploaded. Reload the page and change it there.")
        if data.get("skip") or not notes:
            raise ValueError(
                f"{d} is already uploaded, so it cannot be emptied here. "
                "Delete the entry in FreshBooks instead.")
        days[d] = {"secs": parse_hours(hours) if hours else default_secs(cfg),
                   "id": cur["id"], "notes": notes, "skip": False,
                   "changed": True}
    elif data.get("skip"):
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
                  "note": b["note"], "again": bool(i)} for d, b, i in plan],
        "total": fmt_hours(sum(b["duration"] for _, b, _ in plan)),
        "skipped": [d.isoformat() for d in skipped],
    }
    if data.get("confirm"):
        out["done"] = [d.isoformat()
                       for d in execute_plan(cfg, month, days, plan)]
        # The month's total changed: send it. Whatever comes of it, the upload above is done.
        if out["done"] and send_state(cfg)["ready"]:
            out["sent"] = send_hours(cfg, month)
    return out


def setup_state(cfg):
    tpl = cfg.get("template")
    return {
        "autofill_hint": cfg.get("autofill_hint", ""),
        "has_codex": bool(find_codex()),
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


# ---------- autofill with Codex ----------

# The launcher app starts Python with a bare PATH, so look in the usual places.
TOOL_PATH = os.pathsep.join([
    os.path.expanduser("~/.local/bin"), "/opt/homebrew/bin", "/usr/local/bin",
    os.environ.get("PATH", "")])
CODEX_FALLBACK = ("/Applications/ChatGPT.app/Contents/Resources/codex-cli/"
                  "CodexCLI.app/Contents/MacOS/codex")
CODEX_TIMEOUT = 20 * 60
AUTOFILL_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["days"],
    "properties": {"days": {"type": "array", "items": {
        "type": "object", "additionalProperties": False,
        "required": ["date", "lines"],
        "properties": {"date": {"type": "string"},
                       "lines": {"type": "array", "items": {"type": "string"}}},
    }}},
}
# One Codex run at a time. The run happens on its own thread, so anything that
# rewrites the log takes LOG_LOCK.
AUTOFILL = {"running": False, "month": None, "test": False, "date": None,
            "started": 0,
            "result": None, "error": None}
AUTOFILL_LOCK = threading.Lock()
LOG_LOCK = threading.RLock()


def find_codex():
    found = shutil.which("codex", path=TOOL_PATH)
    if not found and os.access(CODEX_FALLBACK, os.X_OK):
        found = CODEX_FALLBACK
    return found


def past_weekdays(month):
    d, end = date.fromisoformat(month + "-01"), min(month_last(month), date.today())
    out = []
    while d <= end:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def is_empty_day(days, d):
    e = days.get(d)
    return not e or not (e["notes"] or e.get("skip") or e["id"])


def autofill_targets(month, test):
    """Real run: weekdays with nothing logged. Test run: every weekday that is
    not a day off, filled or not."""
    days = read_log(month)
    if test:
        return [d for d in past_weekdays(month)
                if not (days.get(d) or {}).get("skip")]
    return [d for d in past_weekdays(month) if is_empty_day(days, d)]


def example_days(month, test, limit=10, leave_out=()):
    """The most recent filled days, as (date, notes). A test run only looks at
    earlier months, so Codex cannot hand this month's entries back; a day that
    is being redone is left out for the same reason."""
    try:
        months = sorted(f[:-4] for f in os.listdir(LOG_DIR)
                        if re.fullmatch(r"\d{4}-\d{2}\.txt", f))
    except FileNotFoundError:
        months = []
    out = []
    for m in reversed(months):
        if m > month or (test and m == month):
            continue
        try:
            days = read_log(m)
        except ValueError:
            continue
        for d in sorted(days, reverse=True):
            if days[d]["notes"] and d not in leave_out:
                out.append((d, days[d]["notes"]))
                if len(out) >= limit:
                    return out[::-1]
    return out[::-1]


def autofill_prompt(cfg, month, targets, test=False, redo=False):
    parts = [
        "Work out what I did at work on each of the days below and write my "
        "timesheet activity lines for them.",
        "Days:\n" + "\n".join(f"- {d.isoformat()} ({d.strftime('%A')})"
                              for d in targets),
        "Where to look (use everything you can reach, and keep going if one "
        "source is unavailable):\n"
        "- Jira: issues I was assigned to, created, moved between statuses, "
        "commented on or logged against on those days.\n"
        "- OCI DevOps, only if it is reachable right now (it needs the VPN): "
        "pull requests I opened, updated, merged or reviewed, and my review "
        "comments, on those days. Use whatever you have for it (a connector or "
        "the `oci` CLI). If it does not answer, skip it and carry on.\n"
        "- Do not use GitHub or the `gh` CLI at all: this project is not "
        "there.\n"
        "- Local git activity. Find the project repositories on this machine: "
        "the folders my Codex sessions ran in, the projects listed in "
        "~/.codex/config.toml, and their worktrees (`git worktree list`). In "
        "each one, for each day, read my commits on every branch (`git log "
        "--all --author=<the repo's user.email> --since=... --until=... "
        "--date=iso`) and the reflog (`git reflog --date=iso`) for commits, "
        "branch checkouts, rebases and merges. Branch names and commit "
        "subjects usually carry the ticket key. This is local: do not fetch or "
        "pull, the remote may be unreachable.\n"
        "- Slack, if you have a tool for it: what I wrote or was asked about.\n"
        "- Codex sessions: the session files under ~/.codex/sessions/YYYY/MM/DD "
        "for each day show what I worked on with Codex.\n"
        "- Anything else related to the project that shows my activity on those "
        "days (calendar meetings, documents, notes).",
        "Format of each line:\n"
        "- starts with `- `, then the Jira key and a colon when the work belongs "
        "to a ticket: `- KEY-1234: short description`.\n"
        "- work with no ticket has no key: `- code review`.\n"
        "- short, plain, lower case after the key, saying what was done or is "
        "in progress (`merged ...`, `working on ...`, `sent to review`). No "
        "hours, no links, no names of people.\n"
        "- one to four lines a day, the most significant work first. One ticket "
        "can appear on several days and more than once in a day.",
    ]
    examples = example_days(month, test, leave_out=targets if redo else ())
    if examples:
        parts.append(
            "These are entries I wrote myself. Match their wording and level of "
            "detail:\n\n" + "\n\n".join(
                d.isoformat() + "\n" + "\n".join(notes) for d, notes in examples))
    hint = str(cfg.get("autofill_hint", "")).strip()
    if hint:
        parts.append("More from me:\n" + hint)
    rules = [
        "Rules:\n"
        "- Only read. Do not create, edit or delete any file, ticket, pull "
        "request or message.\n"
        "- Only count work on this project. Ignore repositories, pull "
        "requests and sessions that belong to something else.\n"
        "- Only write what you found evidence for on that specific day. If you "
        "find nothing for a day, return it with an empty `lines` list; do not "
        "guess or copy a neighbouring day.\n"
        "- Return every day listed above exactly once, dates as YYYY-MM-DD."]
    parts.append("\n".join(rules))
    return "\n\n".join(parts) + "\n"


def run_codex(prompt):
    codex = find_codex()
    if not codex:
        raise ValueError("Codex is not installed (no `codex` command found).")
    with tempfile.TemporaryDirectory(prefix="freshfreaks-") as tmp:
        schema, out = os.path.join(tmp, "schema.json"), os.path.join(tmp, "out.json")
        with open(schema, "w") as f:
            json.dump(AUTOFILL_SCHEMA, f)
        work = os.path.join(tmp, "work")
        os.mkdir(work)
        try:
            r = subprocess.run(
                [codex, "exec", "--ephemeral", "--skip-git-repo-check",
                 "-C", work, "-s", "workspace-write",
                 "-c", "sandbox_workspace_write.network_access=true",
                 "--color", "never", "--output-schema", schema, "-o", out, "-"],
                input=prompt, text=True, capture_output=True,
                timeout=CODEX_TIMEOUT, env={**os.environ, "PATH": TOOL_PATH})
        except subprocess.TimeoutExpired:
            raise ValueError(
                f"Codex did not finish in {CODEX_TIMEOUT // 60} minutes.")
        try:
            with open(out) as f:
                return json.load(f)
        except (OSError, ValueError):
            tail = (r.stderr or r.stdout or "").strip()[-600:]
            raise ValueError(
                f"Codex gave no usable answer (exit {r.returncode}). {tail}")


def clean_lines(lines):
    out = []
    for ln in lines if isinstance(lines, list) else []:
        for part in str(ln).splitlines():
            part = part.strip().lstrip("-*\u2022").strip()
            if part:
                out.append("- " + part)
    return out


def autofill_job(month, test, targets, prompt, redo=False):
    """redo: one day that already has notes is written again from scratch.
    Its old notes are kept from Codex the same way a test run does it."""
    result = error = None
    try:
        if test or redo:
            with LOG_LOCK:
                hold_log(month)
        got = run_codex(prompt)
        found = {}
        for item in got.get("days", []) if isinstance(got, dict) else []:
            try:
                d = date.fromisoformat(str(item.get("date")))
            except (ValueError, AttributeError):
                continue
            if d in targets:
                found[d] = clean_lines(item.get("lines"))
        if test:
            days = read_log(month)
            result = {"test": True, "month": month, "days": [{
                "date": d.isoformat(), "dow": d.strftime("%a"),
                "yours": "\n".join(days[d]["notes"]) if d in days else "",
                "codex": "\n".join(found.get(d, []))} for d in targets]}
        else:
            filled = []
            with LOG_LOCK:
                secs = default_secs(load_config())
                days = read_log(month)
                for d in targets:
                    cur = days.get(d)
                    if redo:
                        # Replace the notes; keep the hours. An uploaded day
                        # is marked to replace its FreshBooks entry.
                        if found.get(d) and not (cur or {}).get("skip"):
                            days[d] = {
                                "secs": cur["secs"] if cur else secs,
                                "id": cur["id"] if cur else None,
                                "notes": found[d], "skip": False,
                                "changed": bool(cur and cur["id"])}
                            filled.append(d)
                    # Never touch a day that was filled in while Codex ran.
                    elif found.get(d) and is_empty_day(days, d):
                        days[d] = {"secs": secs, "id": None, "notes": found[d],
                                   "skip": False}
                        filled.append(d)
                if filled:
                    write_log(month, days)
            result = {"test": False, "month": month, "redo": redo,
                      "filled": [d.isoformat() for d in filled],
                      "empty": [d.isoformat() for d in targets
                                if d not in filled]}
    except Exception as e:   # the page is the only place this can be reported
        error = str(e) or type(e).__name__
    finally:
        with LOG_LOCK:
            release_logs()
    with AUTOFILL_LOCK:
        AUTOFILL.update(running=False, result=result, error=error)


def autofill_status():
    with AUTOFILL_LOCK:
        st = dict(AUTOFILL)
    started = st.pop("started")
    st["elapsed"] = int(time.time() - started) if st["running"] else 0
    return st


def web_autofill(cfg, data):
    """Start a Codex run for the month, or dismiss the last result."""
    if data.get("dismiss"):
        with AUTOFILL_LOCK:
            if not AUTOFILL["running"]:
                AUTOFILL.update(result=None, error=None)
        return autofill_status()
    month, test = month_arg(data.get("month")), bool(data.get("test"))
    if not find_codex():
        raise ValueError("Codex is not installed (no `codex` command found).")
    redo = bool(data.get("date"))
    if redo:   # one day, written again whatever it holds now
        d = date.fromisoformat(str(data["date"]))
        if d > date.today():
            raise ValueError(f"{d} is in the future.")
        month, test, targets = d.strftime("%Y-%m"), False, [d]
        if (read_log(month).get(d) or {}).get("skip"):
            raise ValueError(f"{d} is a day off.")
    else:
        targets = autofill_targets(month, test)
    if not targets:
        raise ValueError("No days to fill in this month.")
    prompt = autofill_prompt(cfg, month, targets, test, redo)
    with AUTOFILL_LOCK:
        if AUTOFILL["running"]:
            raise ValueError("Codex is already running. Wait for it to finish.")
        AUTOFILL.update(running=True, month=month, test=test,
                        date=targets[0].isoformat() if redo else None,
                        started=time.time(), result=None, error=None)
    threading.Thread(target=autofill_job,
                     args=(month, test, targets, prompt, redo),
                     daemon=True).start()
    return autofill_status()


def web_hint(cfg, data):
    cfg["autofill_hint"] = str(data.get("hint", "")).strip()
    save_config(cfg)
    return {"ok": True}


# ---------- send the month's hours to my dashboard ----------

SOURCE = "freshfreaks"   # fixed for this app
SEND_TIMEOUT = 20
SEND_OFF = ("Sending is off. Set {} in ~/.config/freshfreaks/config.json: "
            '"dashboard": {{"url": "...", "key": "..."}}.')


def dashboard_cfg(cfg):
    """-> (url, key). Both live only in the settings file; neither is ever logged or shown."""
    d = cfg.get("dashboard") or {}
    return str(d.get("url") or "").strip(), str(d.get("key") or "").strip()


def send_state(cfg):
    """What the page may know: whether sending is on and what is missing. Never the values."""
    url, key = dashboard_cfg(cfg)
    missing = [n for n, v in (("dashboard.url", url), ("dashboard.key", key)) if not v]
    return {"ready": not missing,
            "off": SEND_OFF.format(" and ".join(missing)) if missing else ""}


def to_minutes(h):
    """The page's toMinutes: '40', '37:30' or '37.5' -> minutes."""
    if not h:
        return 0
    if ":" in h:
        a, b = h.split(":", 1)
        return int(a) * 60 + int(b)
    try:
        return round(float(h) * 60)
    except ValueError:
        return 0


def month_total(cfg, month):
    """-> (hours, logged days). The total to invoice, computed as the page's summary line does:
    the hours of every day of the month that has notes, here as a decimal number."""
    p = month_payload(cfg, month)
    logged = [d for d in p["days"] if d["notes"].strip()]
    mins = sum(to_minutes(d["hours"] or p["default_hours"]) for d in logged)
    hours = round(mins / 60, 2)
    return (int(hours) if hours == int(hours) else hours), len(logged)


def send_hours(cfg, month):
    """Sends the month's full total. -> {"ok": bool, "text": str}; never raises for the network
    or the server, and never puts the address or the key in the text."""
    url, key = dashboard_cfg(cfg)
    state = send_state(cfg)
    if not state["ready"]:
        return {"ok": False, "text": state["off"]}
    local = url.startswith(("http://127.0.0.1:", "http://localhost:"))
    if not (url.startswith("https://") or local):
        return {"ok": False, "text": "Not sent: dashboard.url must start with https://."}
    hours, logged = month_total(cfg, month)
    if not logged:
        return {"ok": False, "text": "Not sent: nothing is logged in this month."}
    body = json.dumps({"source": SOURCE, "month": month, "hours": hours}).encode()
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "Authorization": "Bearer " + key, "Content-Type": "application/json"})
    try:
        try:
            with urllib.request.urlopen(req, timeout=SEND_TIMEOUT) as r:
                status, raw = r.status, r.read()
        except urllib.error.HTTPError as e:
            status, raw = e.code, e.read()
    except (OSError, ValueError):
        # No detail from the exception: it can carry the address.
        return {"ok": False, "text": "Not sent: the dashboard could not be reached "
                                     "(network). Nothing else changed."}
    try:
        data = json.loads(raw or b"{}")
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    if status == 200:
        text = f"Sent, {hours:g} hours"
        if "replaced" in data:
            text += f" (replaced {data['replaced']:g})" if isinstance(
                data["replaced"], (int, float)) else " (replaced an earlier total)"
        return {"ok": True, "text": text + "."}
    if status == 409:
        return {"ok": False, "text": "Invoice already issued, number not changed."}
    if status in (400, 401):
        return {"ok": False, "text": f"Not sent ({status}): {data.get('error') or 'no reason given'}."}
    return {"ok": False, "text": f"Not sent: the dashboard answered {status}."}


def web_send(cfg, data):
    return send_hours(cfg, month_arg(data.get("month")))


WEB_ACTIONS = {"/api/app": web_app, "/api/login": web_login,
               "/api/business": web_business, "/api/template": web_template,
               "/api/push": web_push, "/api/autofill": web_autofill,
               "/api/hint": web_hint, "/api/send": web_send}

def serve(args):
    from http.server import BaseHTTPRequestHandler, HTTPServer
    # Kept across restarts so an open tab keeps working.
    cfg0 = load_config()
    if not cfg0.get("web_token"):
        cfg0["web_token"] = secrets.token_urlsafe(24)
        save_config(cfg0)
    token = cfg0["web_token"]
    release_logs()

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
                if self.command == "GET" and parsed.path == "/api/autofill":
                    return self.send(200, autofill_status())
                size = int(self.headers.get("Content-Length") or 0)
                data = json.loads(self.rfile.read(size) or b"{}")
                if self.command == "POST" and parsed.path == "/api/day":
                    with LOG_LOCK:
                        save_day(cfg, data)
                    return self.send(200, {"ok": True})
                if self.command == "POST" and parsed.path in WEB_ACTIONS:
                    with LOG_LOCK:
                        out = WEB_ACTIONS[parsed.path](cfg, data)
                    return self.send(200, out)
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
    --ok: #1a7f37; --ok-bg: #e9f7ec; --field: #fff;
  }
  @media (prefers-color-scheme: dark) {
    :root {
      --bg: #1c1c1e; --card: #2a2a2d; --text: #f2f2f4; --muted: #a0a0a6;
      --line: #3a3a3e; --accent: #6ea0ff; --warn: #ff9a5c; --warn-bg: #3a2a20;
      --ok: #5fd07f; --ok-bg: #1f3326; --field: #1f1f22;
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
  button.tool { font-size: 18px; line-height: 1; padding: 6px 9px; }
  button.primary { background: var(--accent); border-color: var(--accent); color: #fff; }
  #summary { color: var(--muted); margin: 10px 0 18px; }
  #summary b.missing { color: var(--warn); }
  #msg { margin: 0 0 16px; padding: 12px 14px; border-radius: 10px;
         background: var(--card); border: 1px solid var(--line); }
  #msg.error { border-color: var(--warn); color: var(--warn); }
  #msg .senderr { color: var(--warn); }
  #msg ul { margin: 8px 0; padding-left: 20px; }
  #msg .actions { display: flex; gap: 8px; margin-top: 10px; }
  .day {
    display: grid; grid-template-columns: 76px 1fr 138px; gap: 10px;
    align-items: start; padding: 10px 12px; margin-bottom: 6px;
    background: var(--card); border: 1px solid var(--line);
    border-left: 4px solid transparent; border-radius: 10px;
  }
  .day.missing { border-left-color: var(--warn); background: var(--warn-bg); }
  .day.uploaded { border-left-color: var(--ok); background: var(--ok-bg); }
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
  .state { display: flex; justify-content: flex-end; align-items: center;
           gap: 2px; min-height: 34px; }
  .pill { font-size: 12px; line-height: 1; padding: 5px 9px; border-radius: 999px;
          margin-left: 6px; white-space: nowrap; color: var(--muted);
          background: color-mix(in srgb, var(--muted) 14%, transparent); }
  .pill.edited { color: var(--accent); background: color-mix(in srgb, var(--accent) 15%, transparent); }
  button.icon { display: inline-flex; align-items: center; justify-content: center;
                width: 26px; height: 26px; padding: 0; border: 0; border-radius: 6px;
                background: none; color: var(--muted); opacity: .35; }
  .day:hover button.icon, .day:focus-within button.icon { opacity: 1; }
  button.icon:hover:not(:disabled) { color: var(--accent);
                background: color-mix(in srgb, var(--accent) 12%, transparent); }
  button.icon svg { width: 15px; height: 15px; fill: none; stroke: currentColor;
                    stroke-width: 1.6; stroke-linecap: round; stroke-linejoin: round; }
  .panel { margin: 0 0 16px; padding: 14px 16px; border-radius: 10px;
           background: var(--card); border: 1px solid var(--line); }
  .panel h2 { font-size: 17px; margin: 0 0 4px; }
  .panel h3 { font-size: 14px; margin: 16px 0 4px; }
  .panel .fields { display: flex; gap: 8px; flex-wrap: wrap; margin: 6px 0 8px; }
  .panel .fields input { flex: 1 1 200px; }
  .hint { color: var(--muted); font-size: 13px; margin: 4px 0; }
  .hint.error { color: var(--warn); }
  .hint.ok { color: var(--ok); }
  .cmp { display: grid; grid-template-columns: 70px 1fr 1fr; gap: 6px 14px;
         margin: 10px 0; font-size: 13px; }
  .cmp > div { white-space: pre-wrap; overflow-wrap: anywhere;
               border-top: 1px solid var(--line); padding-top: 6px; }
  .cmp .head { font-weight: 600; border-top: 0; padding-top: 0; }
  .cmp .none { color: var(--muted); }
  .panel textarea { margin: 6px 0 8px; }
  .panel .fields + button, .panel textarea + button { margin-right: 8px; }
  .cal { display: grid; grid-template-columns: repeat(5, 1fr); gap: 6px;
         max-width: 300px; margin: 10px 0 4px; }
  .cal .dowhead { text-align: center; font-size: 12px; color: var(--muted); }
  .cal button { padding: 9px 0; text-align: center; background: var(--field); }
  .cal button.today { border-color: var(--accent); font-weight: 600; }
  .cal button.off { background: var(--warn); border-color: var(--warn); color: #fff;
                    font-weight: 600; opacity: 1; }
  .cal button.filled:disabled { opacity: 1; color: var(--ok); border-style: dashed; }
  .key { display: inline-block; width: 10px; height: 10px; border-radius: 3px;
         margin: 0 4px 0 10px; border: 1px solid var(--line); }
  .key.off { background: var(--warn); border-color: var(--warn); margin-left: 0; }
  .key.filled { border: 1px dashed var(--ok); }
  @media (max-width: 560px) {
    .cmp { grid-template-columns: 1fr; }
    .cmp .head { display: none; }
    .cmp .date { font-weight: 600; }
    .cmp .yours::before { content: "Yours\A"; color: var(--muted); }
    .cmp .codex::before { content: "Codex\A"; color: var(--muted); }
    .cmp .yours, .cmp .codex { border-top: 0; padding-top: 0; }
    .day { grid-template-columns: 70px 1fr; }
    .state { grid-column: 1 / -1; justify-content: flex-start; min-height: 0; }
    .pill { margin-left: 0; margin-right: 6px; order: -1; }
    .state:empty { display: none; }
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
    <button id="setupBtn" class="tool" title="Setup" aria-label="Setup">⚙️</button>
    <button id="offBtn" class="tool" title="Days off: mark holidays or leave on a calendar, in any month" aria-label="Days off">🌴</button>
    <button id="autofill" class="tool" aria-label="Autofill with Codex">✨</button>
    <button id="send">Send hours</button>
    <button id="upload" class="primary">Upload to FreshBooks</button>
  </header>
  <p id="summary"></p>
  <div id="setup" class="panel" hidden></div>
  <div id="off" class="panel" hidden></div>
  <div id="msg" hidden></div>
  <div id="days"></div>
</main>
<script>
const TOKEN = "__TOKEN__";
let state = null;
let jobRunning = false;
const saving = new Set();   // saves that have not reached the server yet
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

// Days off are left out, and so are weekends unless one has something logged.
function isShown(d) { return !d.skipped && (!d.weekend || !!d.notes.trim() || !!d.id); }
function isMissing(d) { return !d.weekend && !d.future && !d.skipped && !d.notes.trim(); }

function toMinutes(h) {
  if (!h) return 0;
  if (h.includes(":")) { const [a, b] = h.split(":"); return a * 60 + +b; }
  return Math.round(parseFloat(h) * 60) || 0;
}

function renderSummary() {
  const logged = state.days.filter(d => d.notes.trim());
  const missing = state.days.filter(isMissing).length;
  // A day that is being typed in counts too, so Upload is ready before the save lands.
  const waiting = state.days.filter(d => d.draft || (d.notes.trim() && (!d.id || d.changed))).length;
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
  const sd = $("send");
  sd.textContent = state.send.ready ? "Send hours" : "Send hours (off)";
  sd.title = state.send.ready
    ? `Send this month's total, ${+(mins / 60).toFixed(2)} hours, to the dashboard`
    : state.send.off;
  const af = $("autofill");
  af.disabled = !missing || jobRunning || !state.setup.has_codex;
  af.title = "Autofill with Codex: " + (!state.setup.has_codex ? "the Codex CLI is not installed"
    : jobRunning ? "Codex is running"
    : !missing ? "no missing weekdays in this month"
    : `ask Codex to fill the ${missing} missing weekday(s) from Jira, pull requests, Slack and Codex sessions`);
  renderOff();
}

function showComparison(r) {
  const cells = [
    el("div", {className: "head", textContent: "Day"}),
    el("div", {className: "head", textContent: "Yours"}),
    el("div", {className: "head", textContent: "Codex"})];
  for (const d of r.days) {
    cells.push(
      el("div", {className: "date", textContent: `${d.date.slice(8)} ${d.dow}`}),
      el("div", {className: "yours" + (d.yours ? "" : " none"), textContent: d.yours || "nothing logged"}),
      el("div", {className: "codex" + (d.codex ? "" : " none"), textContent: d.codex || "nothing found"}));
  }
  const found = r.days.filter(d => d.codex).length;
  showMsg([
    el("strong", {textContent: `Test autofill for ${r.month}: Codex found activity on ${found} of ${r.days.length} day(s).`}),
    el("p", {className: "hint", textContent: "Nothing was saved. This month's entries were kept out of the prompt and moved out of the log folder while Codex ran."}),
    el("div", {className: "cmp"}, ...cells),
    el("div", {className: "actions"}, el("button", {textContent: "Close", onclick: async () => {
      hideMsg();
      try { await call("POST", "/api/autofill", {dismiss: true}); } catch (e) {}
    }}))]);
}

async function pollJob(initial) {
  let st;
  try { st = await call("GET", "/api/autofill"); }
  catch (e) { jobRunning = false; if (state) renderSummary(); return showMsg(e.message, true); }
  jobRunning = st.running;
  if (state) renderSummary();
  if (st.running) {
    const t = `${Math.floor(st.elapsed / 60)}:${String(st.elapsed % 60).padStart(2, "0")}`;
    showMsg(`Codex is ${st.date ? "redoing " + st.date : (st.test ? "regenerating " : "filling in ") + st.month}… ${t}. This takes a few minutes; you can keep working.`);
    return setTimeout(pollJob, 3000);
  }
  if (st.error) { if (!initial) showMsg(`Autofill failed: ${st.error}`, true); return; }
  const r = st.result;
  if (!r) return;
  if (r.test) return showComparison(r);
  if (initial) return;
  if (state && state.month === r.month) {
    if (document.activeElement) document.activeElement.blur();
    await load(state.month, true);
  }
  if (r.redo) {
    return showMsg(r.filled.length
      ? `Codex rewrote ${r.filled[0]}. Check it before you upload.`
      : `Codex found nothing for ${r.empty[0]}, so your notes were kept.`, !r.filled.length);
  }
  const parts = [`Codex filled ${r.filled.length} day(s)${r.filled.length ? ": " + r.filled.join(", ") : ""}.`];
  if (r.filled.length) parts.push(" Check them before you upload.");
  if (r.empty.length) parts.push(el("p", {className: "hint", textContent: `Nothing found for: ${r.empty.join(", ")}`}));
  showMsg(parts);
}

async function startAutofill(test, date) {
  if (document.activeElement) document.activeElement.blur();
  await call("POST", "/api/autofill", {month: state.month, test, date});
  await pollJob();
}
$("autofill").onclick = () => startAutofill(false).catch(e => showMsg(e.message, true));

function renderRow(d) {
  const row = el("div", {className: "day"});
  row.dataset.date = d.date;
  const notes = el("textarea", {value: d.notes, placeholder: "What did you do?",
                                ariaLabel: `Activities on ${d.date}`});
  const st = el("div", {className: "state"});

  function paint() {
    row.className = "day" + (d.weekend ? " weekend" : "") + (d.future ? " future" : "")
      + (d.today ? " today" : "") + (isMissing(d) ? " missing" : "")
      + (d.skipped ? " skipped" : "");
    notes.placeholder = d.skipped ? "Day off" : "What did you do?";
    notes.rows = Math.max(1, notes.value.split("\n").length);
    const locked = !!d.id && !d.changed;
    row.classList.toggle("uploaded", locked);
    notes.disabled = d.skipped;
    st.replaceChildren();
    const icon = (label, title, path, onclick) => el("button", {className: "icon",
      ariaLabel: label, title, onclick,
      innerHTML: `<svg viewBox="0 0 16 16" aria-hidden="true"><path d="${path}"/></svg>`});
    const pill = (text, kind, title) => el("span", {className: "pill " + kind,
      textContent: text, title: title || ""});
    const redo = () => state.setup.has_codex && !d.future ? [icon("Redo this day with Codex",
      "Redo with Codex: throw away these notes and have Codex write this day again from scratch",
      "M13 8a5 5 0 1 1-1.6-3.7M13.2 2.4v2.9h-2.9",
      () => startAutofill(false, d.date).catch(e => showMsg(e.message, true)))] : [];
    if (locked) st.append(...redo());
    else if (d.id) st.append(...redo(), pill("Edited", "edited",
      "Changed after it was uploaded. The next upload replaces its FreshBooks entry."));
    else if (d.skipped) st.append(pill("Day off", ""));
    else if (d.notes.trim()) st.append(...redo(), pill("Saved", ""));
  }

  let timer;
  function save() {
    clearTimeout(timer);
    const p = doSave().finally(() => saving.delete(p));
    saving.add(p);
    return p;
  }

  async function doSave() {
    d.draft = false;
    if (notes.value === d.notes) return renderSummary();
    try {
      await call("POST", "/api/day",
        // The hours are not shown: a day keeps what its log line says, or gets the template's.
        // Changing an uploaded day marks it to replace its FreshBooks entry.
        {date: d.date, hours: d.hours, notes: notes.value, reupload: !!d.id});
      d.notes = notes.value;
      if (d.id) d.changed = true;
      d.hours = notes.value.trim() ? (d.hours || state.default_hours) : "";
      hideMsg();
    } catch (e) {
      showMsg(`${d.date}: ${e.message}`, true);
      // An uploaded day cannot be emptied: put back what is saved.
      if (d.id) notes.value = d.notes;
    }
    paint();
    renderSummary();
  }

  notes.addEventListener("input", () => {
    notes.rows = Math.max(1, notes.value.split("\n").length);
    d.draft = notes.value !== d.notes && !!notes.value.trim();
    renderSummary();
    // Save shortly after the typing stops; an emptied day waits for the click away.
    clearTimeout(timer);
    if (notes.value.trim()) timer = setTimeout(save, 800);
  });
  notes.addEventListener("blur", save);
  row.append(
    el("div", {className: "when"}, String(d.day), el("span", {className: "dow", textContent: d.dow})),
    notes, st);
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
  const hint = el("textarea", {value: s.autofill_hint, rows: 3,
    placeholder: "Extra instructions for Codex (optional)", ariaLabel: "Extra instructions for Codex"});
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
    el("h3", {textContent: "4. Autofill with Codex"}),
    el("p", {className: "hint" + (s.has_codex ? "" : " error"), textContent: s.has_codex
      ? "Autofill asks Codex to work out what you did from Jira, pull requests, Slack and your "
        + "Codex sessions, and fills the missing weekdays. Anything you add here is sent along "
        + "(repository folders, Jira project, Slack channels, wording you want)."
      : "The Codex CLI was not found on this Mac, so autofill is off."}),
    hint,
    el("button", {textContent: "Save", onclick: () => run(async () => {
      await call("POST", "/api/hint", {hint: hint.value});
      state.setup.autofill_hint = hint.value;
      note.textContent = "Saved."; note.className = "hint ok";
    })}),
    el("button", {textContent: "Test autofill", disabled: !s.has_codex,
      title: "Regenerate this whole month with Codex and compare with what you wrote. Saves nothing.",
      onclick: () => run(async () => {
        await call("POST", "/api/hint", {hint: hint.value});
        await startAutofill(true);
        note.textContent = "";
      })}),
    note);
}

async function load(month, keepSetup) {
  try {
    state = await call("GET", "/api/month?m=" + (month || ""));
  } catch (e) { return showMsg(e.message, true); }
  $("title").textContent = state.title;
  $("days").replaceChildren(...state.days.filter(isShown).map(renderRow));
  renderSummary();
  renderSetup();
  const needs = !state.logged_in || !state.has_template;
  if (needs || !keepSetup) $("setup").hidden = !needs;
  const first = document.querySelector(".day.missing textarea");
  if (first && $("setup").hidden) first.focus();
}
$("setupBtn").onclick = () => { $("setup").hidden = !$("setup").hidden; };

function renderOff() {
  if (!state) return;
  const [y, m] = state.month.split("-").map(Number);
  const cells = ["Mon", "Tue", "Wed", "Thu", "Fri"].map(n =>
    el("div", {className: "dowhead", textContent: n}));
  // Monday to Friday only; a month that starts on a weekend starts on its Monday.
  for (let i = (new Date(y, m - 1, 1).getDay() + 6) % 7; i > 0 && i < 5; i--) cells.push(el("div"));
  for (const d of state.days.filter(d => !d.weekend)) {
    const filled = !!d.id || !!d.notes.trim();
    const b = el("button", {textContent: String(d.day),
      className: (d.skipped ? "off" : filled ? "filled" : "") + (d.today ? " today" : ""),
      disabled: !d.skipped && filled,
      ariaPressed: String(d.skipped),
      ariaLabel: `${d.date}${d.skipped ? ", day off" : ""}`,
      title: d.skipped ? "Day off. Click to undo" : filled ? "Already has notes"
        : "Click to mark as a day off",
      onclick: () => toggleOff(d)});
    b.dataset.date = d.date;
    cells.push(b);
  }
  $("off").replaceChildren(
    el("h2", {textContent: `Days off in ${state.title}`}),
    el("p", {className: "hint", textContent: "Click a day to mark it as a day off, click it again "
      + "to undo. It works for any month, past or future: change the month with the arrows "
      + "at the top."}),
    el("div", {className: "cal"}, ...cells),
    el("p", {className: "hint"}, el("span", {className: "key off"}), "day off",
      el("span", {className: "key filled"}), "has notes, cannot be a day off"));
}

async function toggleOff(d) {
  try {
    await call("POST", "/api/day", {date: d.date, skip: !d.skipped, hours: "", notes: ""});
    d.skipped = !d.skipped; d.notes = ""; d.hours = "";
    hideMsg();
  } catch (e) { showMsg(`${d.date}: ${e.message}`, true); }
  // Only this day's row: another row may hold text that is still being saved.
  const old = $("days").querySelector(`[data-date="${d.date}"]`);
  if (old) old.remove();
  if (isShown(d)) {
    const after = [...$("days").children].find(r => r.dataset.date > d.date);
    $("days").insertBefore(renderRow(d), after || null);
  }
  renderSummary();
  const b = $("off").querySelector(`[data-date="${d.date}"]`);
  if (b) b.focus();
}
$("offBtn").onclick = () => { $("off").hidden = !$("off").hidden; };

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
  $("upload").disabled = true;
  await Promise.all([...saving]);   // what was just typed goes up too
  showMsg("Uploading to FreshBooks…");
  try {
    const p = await call("POST", "/api/push", {month: state.month, confirm: true});
    await load(state.month);
    const parts = [p.done.length ? `Uploaded ${p.done.length} day(s), ${p.total} hours.` : "Nothing to upload."];
    if (p.skipped.length) parts.push(el("p", {className: "hint", textContent:
      `Skipped, FreshBooks already has entries: ${p.skipped.join(", ")}`}));
    if (p.sent) parts.push(el("p", {className: p.sent.ok ? "hint" : "senderr",
      textContent: "Dashboard: " + p.sent.text}));
    showMsg(parts);
  } catch (e) { await load(state.month); showMsg(e.message, true); }
};

// Sends the month's full total by hand. When sending is off, says what to set.
$("send").onclick = async () => {
  if (!state.send.ready) { showMsg(state.send.off, true); return; }
  $("send").disabled = true;
  await Promise.all([...saving]);   // what was just typed counts too
  showMsg("Sending the month's hours…");
  try {
    const r = await call("POST", "/api/send", {month: state.month});
    showMsg("Dashboard: " + r.text, !r.ok);
  } catch (e) { showMsg(e.message, true); }
  $("send").disabled = false;
};

load().then(() => pollJob(true));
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
