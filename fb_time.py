#!/usr/bin/env python3
"""Log daily activities locally and upload them to FreshBooks as time entries.

One-time setup:
  fb_time.py login                    OAuth setup
  fb_time.py template 2026-12-02      use that day's existing FreshBooks entry
                                      as the default project/service/hours

Daily:
  fb_time.py log "suggested improved public API"
  fb_time.py log "set up streaming env" -d yesterday      (or -d 2026-12-02, -d 2)
  fb_time.py log "half day" -t 4:00                       (override hours)
  fb_time.py show [2026-12]           month so far, with missing weekdays

Catching up on missed days:
  fb_time.py web                      local page: the month at a glance, missing
                                      weekdays highlighted, fill in and upload
  fb_time.py app install              put "Time Log" in ~/Applications: double-click
                                      to open the page, no terminal needed
  fb_time.py status                   what is missing or not uploaded
  fb_time.py reminder install [--at 17:30]
                                      macOS: weekday popup when days are missing
  fb_time.py reminder uninstall

Month end:
  fb_time.py push [2026-12]           upload days not yet uploaded
      --dry-run  show only     --yes  no confirmation
      --force    also upload days that already have entries in FreshBooks

Other:
  fb_time.py list 2026-12-02          show a day's entries in FreshBooks
  fb_time.py copy 2026-12-02 2026-12-03..2026-12-11 [--note TEXT] [--weekends]
                                      [--force] [--dry-run] [--yes]

The log is plain text in ~/freshbooks-time/log/YYYY-MM.txt and can be edited
by hand. Python 3.9+, standard library only.
"""
import argparse
import json
import os
import plistlib
import re
import secrets
import shlex
import shutil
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
CONFIG_DIR = os.path.expanduser("~/.config/freshbooks-time")
CONFIG_FILE = os.path.join(CONFIG_DIR, "config.json")
LOG_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "log")
TEMPLATE_FIELDS = ("client_id", "project_id", "service_id", "task_id",
                   "billable", "internal", "identity_id")
DAY_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:\s+(\d+(?:[:.]\d+)?))?(?:\s+#(\d+))?\s*$")

# Fields carried over from the source entry when they are present.
COPY_FIELDS = ("duration", "note", "client_id", "project_id", "service_id",
               "task_id", "billable", "internal", "identity_id")


# ---------- config ----------

def load_config(require_login=False):
    try:
        with open(CONFIG_FILE) as f:
            cfg = json.load(f)
    except FileNotFoundError:
        cfg = {}
    if require_login and not ("refresh_token" in cfg and "business_id" in cfg):
        sys.exit("Not logged in. Run: fb_time.py login")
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
        sys.exit("Not logged in. Run: fb_time.py login")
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


def expand_targets(specs, weekends):
    days = []
    for spec in specs:
        if ".." in spec:
            a, b = (date.fromisoformat(x) for x in spec.split("..", 1))
            if b < a:
                sys.exit(f"Bad range: {spec}")
            d = a
            while d <= b:
                if weekends or d.weekday() < 5:
                    days.append(d)
                d += timedelta(days=1)
        else:
            days.append(date.fromisoformat(spec))
    return sorted(set(days))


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


def fmt(e):
    secs = e.get("duration") or 0
    note = (e.get("note") or "").replace("\n", " / ")
    return (f"{secs // 3600}:{secs % 3600 // 60:02d}  "
            f"project={e.get('project_id')} service={e.get('service_id')} "
            f"billable={e.get('billable')}  {note}")


# ---------- commands ----------

def cmd_login(_args):
    cfg = load_config()
    for key, label in (("client_id", "Client ID"),
                       ("client_secret", "Client secret"),
                       ("redirect_uri", "Redirect URI (exactly as in the app)")):
        cur = cfg.get(key)
        val = input(f"{label}{' [keep current]' if cur else ''}: ").strip()
        if val:
            cfg[key] = val
        elif not cur:
            sys.exit(f"{label} is required.")
    save_config(cfg)

    url = AUTH_URL + "?" + urllib.parse.urlencode({
        "response_type": "code", "client_id": cfg["client_id"],
        "redirect_uri": cfg["redirect_uri"], "scope": SCOPES})
    print("\nOpen this URL, approve access, then copy the address you are "
          "redirected to\n(the page itself may fail to load, that is fine):\n")
    print(url + "\n")
    pasted = input("Paste the redirected URL (or just the code): ").strip()
    code = pasted
    if "code=" in pasted:
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(pasted).query)
        code = qs["code"][0]

    tok = http("POST", TOKEN_URL, {
        "grant_type": "authorization_code",
        "client_id": cfg["client_id"],
        "client_secret": cfg["client_secret"],
        "code": code,
        "redirect_uri": cfg["redirect_uri"],
    })
    store_tokens(cfg, tok)

    me = api(cfg, "GET", "/auth/api/v1/users/me")["response"]
    members = me.get("business_memberships", [])
    if not members:
        sys.exit("No businesses found on this account.")
    choice = 0
    if len(members) > 1:
        for i, m in enumerate(members, 1):
            print(f"  {i}. {m['business']['name']} ({m.get('role')})")
        choice = int(input("Which business? ")) - 1
    cfg["business_id"] = members[choice]["business"]["id"]
    cfg["identity_id"] = me.get("id")
    save_config(cfg)
    print(f"Logged in. Business: {members[choice]['business']['name']}")


def cmd_list(args):
    cfg = load_config(require_login=True)
    entries = entries_for_day(cfg, date.fromisoformat(args.day))
    if not entries:
        print("No entries.")
    for e in entries:
        print(f"#{e['id']}  {fmt(e)}")


def cmd_copy(args):
    cfg = load_config(require_login=True)
    src_day = date.fromisoformat(args.source)
    source = entries_for_day(cfg, src_day)
    if not source:
        sys.exit(f"No entries on {src_day}.")
    targets = [d for d in expand_targets(args.targets, args.weekends)
               if d != src_day]
    if not targets:
        sys.exit("No target days.")

    print(f"Source {src_day}:")
    for e in source:
        print("  " + fmt(e))

    plan = []
    for d in targets:
        if not args.force and entries_for_day(cfg, d):
            print(f"{d} ({d:%a}): already has entries, skipping")
            continue
        for e in source:
            body = {k: e[k] for k in COPY_FIELDS if e.get(k) is not None}
            body.setdefault("identity_id", cfg.get("identity_id"))
            if args.note is not None:
                body["note"] = args.note
            local_start = parse_utc(e["started_at"]).astimezone()
            body["started_at"] = utc_iso(
                datetime.combine(d, local_start.time()).astimezone())
            body["is_logged"] = True
            plan.append((d, body))

    if not plan:
        print("Nothing to create.")
        return
    print(f"\nWill create {len(plan)} entr{'y' if len(plan) == 1 else 'ies'}:")
    for d, body in plan:
        print(f"  {d} ({d:%a})  {fmt(body)}")
    if args.dry_run:
        return
    if not args.yes and input("Create them? [y/N] ").strip().lower() != "y":
        print("Cancelled.")
        return

    path = f"/timetracking/business/{cfg['business_id']}/time_entries"
    for d, body in plan:
        r = api(cfg, "POST", path, {"time_entry": body})
        print(f"  created {d}  #{r.get('time_entry', {}).get('id')}")


# ---------- local log ----------

def parse_hours(text):
    """'8', '8:30' or '7.5' -> seconds."""
    if ":" in text:
        h, m = text.split(":", 1)
        return int(h) * 3600 + int(m) * 60
    return round(float(text) * 3600)


def fmt_hours(secs):
    return f"{secs // 3600}:{secs % 3600 // 60:02d}"


def parse_day_arg(text):
    today = date.today()
    if not text or text == "today":
        return today
    if text == "yesterday":
        return today - timedelta(days=1)
    if text.isdigit():
        return today.replace(day=int(text))
    return date.fromisoformat(text)


def month_arg(text):
    if not text:
        return date.today().strftime("%Y-%m")
    datetime.strptime(text, "%Y-%m")
    return text


def log_path(month):
    return os.path.join(LOG_DIR, month + ".txt")


def read_log(month):
    """-> {date: {"secs": int|None, "id": str|None, "notes": [str]}}"""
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
                sys.exit(f"{log_path(month)}:{n}: {d} appears twice")
            cur = days[d] = {"secs": parse_hours(m.group(2)) if m.group(2)
                             else default_secs(load_config()),
                             "id": m.group(3), "notes": []}
        elif line.strip():
            if cur is None:
                sys.exit(f"{log_path(month)}:{n}: text before the first date line")
            cur["notes"].append(line.rstrip())
    return days


def write_log(month, days):
    os.makedirs(LOG_DIR, exist_ok=True)
    out = []
    for d in sorted(days):
        e = days[d]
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


def cmd_log(args):
    cfg = load_config()
    d = parse_day_arg(args.day)
    month = d.strftime("%Y-%m")
    days = read_log(month)
    e = days.setdefault(d, {"secs": None, "id": None, "notes": []})
    if args.hours:
        e["secs"] = parse_hours(args.hours)
    elif e["secs"] is None:
        e["secs"] = default_secs(cfg)
    for d2 in days.values():
        if d2["secs"] is None:
            d2["secs"] = default_secs(cfg)
    for text in args.text:
        text = text.strip()
        e["notes"].append(text if text.startswith("-") else "- " + text)
    write_log(month, days)
    print(f"{d} ({d:%a})  {fmt_hours(e['secs'])}")
    for line in e["notes"]:
        print("  " + line)
    if e["id"]:
        print(f"Warning: {d} was already uploaded (#{e['id']}); this change "
              "will not reach FreshBooks. Edit it there too.")


def cmd_show(args):
    cfg = load_config()
    month = month_arg(args.month)
    days = read_log(month)
    first = date.fromisoformat(month + "-01")
    last = (first.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    last = min(last, date.today())
    total, missing, d = 0, [], first
    while d <= last:
        e = days.get(d)
        if e:
            secs = e["secs"] if e["secs"] is not None else default_secs(cfg)
            total += secs
            state = f"uploaded #{e['id']}" if e["id"] else "not uploaded"
            print(f"{d} ({d:%a})  {fmt_hours(secs)}  [{state}]")
            for line in e["notes"]:
                print("  " + line)
        elif d.weekday() < 5:
            missing.append(d)
        d += timedelta(days=1)
    print(f"\nTotal: {fmt_hours(total)} over {len(days)} day(s)")
    if missing:
        print("Weekdays with nothing logged: "
              + ", ".join(f"{m.day} ({m:%a})" for m in missing))


def cmd_template(args):
    cfg = load_config(require_login=True)
    d = date.fromisoformat(args.day)
    entries = entries_for_day(cfg, d)
    if not entries:
        sys.exit(f"No entries in FreshBooks on {d}.")
    e = entries[0]
    if len(entries) > 1:
        for i, x in enumerate(entries, 1):
            print(f"  {i}. {fmt(x)}")
        e = entries[int(input("Which one? ")) - 1]
    tpl = {k: e[k] for k in TEMPLATE_FIELDS if e.get(k) is not None}
    tpl.setdefault("identity_id", cfg.get("identity_id"))
    tpl["duration"] = e.get("duration") or 8 * 3600
    tpl["start_time"] = parse_utc(e["started_at"]).astimezone().strftime("%H:%M")
    cfg["template"] = tpl
    save_config(cfg)
    print("Template saved:")
    for k, v in tpl.items():
        print(f"  {k}: {v}")
    absent = [k for k in ("project_id", "service_id", "billable") if k not in tpl]
    if absent:
        print("Warning: FreshBooks did not return: " + ", ".join(absent)
              + ". Uploaded entries will lack these.")


def month_last(month):
    first = date.fromisoformat(month + "-01")
    return (first.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)


def missing_days(month, days, upto):
    """Weekdays of the month, up to `upto`, with nothing logged."""
    out, d = [], date.fromisoformat(month + "-01")
    end = min(upto, month_last(month))
    while d <= end:
        if d.weekday() < 5 and not (d in days and days[d]["notes"]):
            out.append(d)
        d += timedelta(days=1)
    return out


def build_plan(cfg, month, force=False):
    """-> (days, plan, skipped). plan is [(date, request body)]."""
    tpl = cfg.get("template")
    if not tpl:
        sys.exit("No template. Run: fb_time.py template <a day that has an entry>")
    days = read_log(month)
    hh, mm = (int(x) for x in tpl.get("start_time", "09:00").split(":"))
    plan, skipped = [], []
    for d in sorted(days):
        e = days[d]
        if e["id"] or not e["notes"]:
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


def cmd_push(args):
    cfg = load_config(require_login=True)
    month = month_arg(args.month)
    days, plan, skipped = build_plan(cfg, month, args.force)
    for d in skipped:
        print(f"{d} ({d:%a}): FreshBooks already has entries, skipping "
              "(use --force to upload anyway)")
    if not plan:
        print(f"Nothing to upload for {month}.")
        return
    total = sum(b["duration"] for _, b in plan)
    print(f"Will upload {len(plan)} day(s), {fmt_hours(total)} total:")
    for d, body in plan:
        print(f"  {d} ({d:%a})  {fmt(body)}")
    if args.dry_run:
        return
    if not args.yes and input("Upload them? [y/N] ").strip().lower() != "y":
        print("Cancelled.")
        return
    execute_plan(cfg, month, days, plan,
                 lambda d, i: print(f"  uploaded {d}  #{i}"))


# ---------- reminder ----------

LABEL = "com.fbtime.reminder"
PLIST = os.path.expanduser(f"~/Library/LaunchAgents/{LABEL}.plist")


def pending_lines():
    """Human-readable list of what still needs doing; empty if nothing."""
    today = date.today()
    month = today.strftime("%Y-%m")
    lines = []

    def day_list(ds):
        return ", ".join(f"{d.day} ({d:%a})" for d in ds)

    days = read_log(month)
    miss = missing_days(month, days, today)
    if miss:
        lines.append(f"{today:%B}: {len(miss)} weekday(s) not logged: {day_list(miss)}")
    unsent = [d for d in days if days[d]["notes"] and not days[d]["id"]]
    remaining_weekdays = [d for d in missing_days(month, {}, month_last(month))
                          if d > today]
    if unsent and not remaining_weekdays:
        lines.append(f"{today:%B}: month is ending, {len(unsent)} day(s) "
                     "ready to upload to FreshBooks")

    prev = (today.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
    if os.path.exists(log_path(prev)):
        pdays = read_log(prev)
        pname = date.fromisoformat(prev + "-01").strftime("%B")
        pmiss = missing_days(prev, pdays, month_last(prev))
        if pmiss:
            lines.append(f"{pname}: {len(pmiss)} weekday(s) not logged: {day_list(pmiss)}")
        punsent = [d for d in pdays if pdays[d]["notes"] and not pdays[d]["id"]]
        if punsent:
            lines.append(f"{pname}: {len(punsent)} day(s) not uploaded to FreshBooks")
    return lines


def cmd_status(_args):
    lines = pending_lines()
    print("\n".join(lines) if lines else "All caught up.")


def cmd_remind(_args):
    lines = pending_lines()
    if not lines:
        return
    r = subprocess.run(
        ["osascript",
         "-e", "on run argv",
         "-e", 'display dialog (item 1 of argv) with title "Time log" '
               'buttons {"Later", "Log now"} default button "Log now" '
               "giving up after 300",
         "-e", "end run", "\n\n".join(lines)],
        capture_output=True, text=True)
    if "button returned:Log now" in r.stdout:
        subprocess.Popen(
            [sys.executable, os.path.abspath(__file__), "web"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True)


def cmd_reminder(args):
    domain = f"gui/{os.getuid()}"
    subprocess.run(["launchctl", "bootout", f"{domain}/{LABEL}"],
                   capture_output=True)
    if args.action == "uninstall":
        if os.path.exists(PLIST):
            os.remove(PLIST)
        print("Reminder removed.")
        return
    hh, mm = (int(x) for x in args.at.split(":"))
    os.makedirs(os.path.dirname(PLIST), exist_ok=True)
    with open(PLIST, "wb") as f:
        plistlib.dump({
            "Label": LABEL,
            "ProgramArguments": [sys.executable, os.path.abspath(__file__), "remind"],
            "StartCalendarInterval": [{"Weekday": wd, "Hour": hh, "Minute": mm}
                                      for wd in range(1, 6)],
        }, f)
    r = subprocess.run(["launchctl", "bootstrap", domain, PLIST],
                       capture_output=True, text=True)
    if r.returncode:
        sys.exit(f"launchctl failed: {r.stderr.strip()}")
    print(f"Reminder installed: weekdays at {hh:02d}:{mm:02d}, only when "
          "something is missing.")


# ---------- local web page ----------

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
            "hours": fmt_hours(e["secs"]) if e else "",
            "notes": "\n".join(e["notes"]) if e else "",
            "id": e["id"] if e else None,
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
    if notes:
        days[d] = {"secs": parse_hours(hours) if hours else default_secs(cfg),
                   "id": None, "notes": notes}
    else:
        days.pop(d, None)
    write_log(month, days)


def web_push(cfg, data):
    month = month_arg(data.get("month"))
    if not (cfg.get("refresh_token") and cfg.get("business_id")):
        raise ValueError("Not logged in. Run `fb_time.py login` in a terminal.")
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

APP_PATH = os.path.expanduser("~/Applications/Time Log.app")


def cmd_app(args):
    """Create (or remove) a double-clickable launcher in ~/Applications."""
    if os.path.exists(APP_PATH):
        shutil.rmtree(APP_PATH)
    if args.action == "uninstall":
        print("App removed.")
        return
    shell = (f"{shlex.quote(sys.executable)} {shlex.quote(os.path.abspath(__file__))} "
             "web > /dev/null 2>&1 &")
    script = 'do shell script "%s"' % shell.replace("\\", "\\\\").replace('"', '\\"')
    os.makedirs(os.path.dirname(APP_PATH), exist_ok=True)
    r = subprocess.run(["osacompile", "-o", APP_PATH, "-e", script],
                       capture_output=True, text=True)
    if r.returncode:
        sys.exit(f"osacompile failed: {r.stderr.strip()}")
    print(f"Created {APP_PATH}")


def cmd_web(args):
    from http.server import BaseHTTPRequestHandler, HTTPServer
    # Kept across restarts so an open tab keeps working.
    cfg0 = load_config()
    if not cfg0.get("web_token"):
        cfg0["web_token"] = secrets.token_urlsafe(24)
        save_config(cfg0)
    token = cfg0["web_token"]
    url = f"http://127.0.0.1:{args.port}/"
    last_hit = [time.time()]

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
            last_hit[0] = time.time()
            # Only this machine's browser, only this page: blocks other
            # websites from reaching the local server.
            if self.headers.get("Host") not in (f"127.0.0.1:{args.port}",
                                                f"localhost:{args.port}"):
                return self.send(403, {"error": "bad host"})
            parsed = urllib.parse.urlparse(self.path)
            if self.command == "GET" and parsed.path == "/":
                page = PAGE.replace("__TOKEN__", token)
                return self.send(200, page.encode(), "text/html; charset=utf-8")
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
            except (ApiError, ValueError, KeyError, SystemExit) as e:
                return self.send(400, {"error": str(e)})

        do_GET = do_POST = handle_any

    try:
        server = HTTPServer(("127.0.0.1", args.port), Handler)
    except OSError:
        # Already running: just bring the page up.
        webbrowser.open(url)
        return
    if not args.no_open:
        webbrowser.open(url)
    print(f"Time log at {url}  (Ctrl+C to stop)")
    server.timeout = 5
    try:
        while not args.idle_exit or time.time() - last_hit[0] < args.idle_exit:
            server.handle_request()
    except KeyboardInterrupt:
        pass


PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Time log</title>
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
  .day.weekend, .day.future { opacity: .55; }
  .day.weekend:focus-within, .day.future:focus-within { opacity: 1; }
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
    throw new Error("Time Log is not running. Open it again, then reload this page.");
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

function isMissing(d) { return !d.weekend && !d.future && !d.notes.trim(); }

function toMinutes(h) {
  if (!h) return 0;
  if (h.includes(":")) { const [a, b] = h.split(":"); return a * 60 + +b; }
  return Math.round(parseFloat(h) * 60) || 0;
}

function renderSummary() {
  const logged = state.days.filter(d => d.notes.trim());
  const missing = state.days.filter(isMissing).length;
  const waiting = logged.filter(d => !d.id).length;
  const mins = logged.reduce((t, d) => t + toMinutes(d.hours || state.default_hours), 0);
  const s = $("summary");
  s.replaceChildren(
    `${logged.length} day(s) logged, ${Math.floor(mins / 60)}:${String(mins % 60).padStart(2, "0")} hours. `,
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
      + (d.today ? " today" : "") + (isMissing(d) ? " missing" : "");
    notes.rows = Math.max(1, notes.value.split("\n").length);
    hours.disabled = notes.disabled = !!d.id;
    st.className = "state" + (d.id ? " uploaded" : isMissing(d) ? " missing" : "");
    st.replaceChildren();
    if (d.id) st.textContent = "Uploaded";
    else if (d.notes.trim()) st.textContent = "Saved";
    else if (isMissing(d)) {
      st.append("Missing");
      const prev = [...state.days].reverse().find(p => p.date < d.date && p.notes.trim());
      if (prev) {
        st.append(el("br"), el("button", {className: "link", textContent: "Copy previous",
          title: `Copy from ${prev.date}`,
          onclick: () => { notes.value = prev.notes; hours.value = prev.hours; save(); }}));
      }
    }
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


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawTextHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("login").set_defaults(fn=cmd_login)
    s = sub.add_parser("list")
    s.add_argument("day")
    s.set_defaults(fn=cmd_list)
    s = sub.add_parser("copy")
    s.add_argument("source")
    s.add_argument("targets", nargs="+")
    s.add_argument("--note")
    s.add_argument("--weekends", action="store_true")
    s.add_argument("--force", action="store_true")
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--yes", action="store_true")
    s.set_defaults(fn=cmd_copy)
    s = sub.add_parser("log")
    s.add_argument("text", nargs="+")
    s.add_argument("-d", "--day")
    s.add_argument("-t", "--hours")
    s.set_defaults(fn=cmd_log)
    s = sub.add_parser("show")
    s.add_argument("month", nargs="?")
    s.set_defaults(fn=cmd_show)
    s = sub.add_parser("template")
    s.add_argument("day")
    s.set_defaults(fn=cmd_template)
    s = sub.add_parser("push")
    s.add_argument("month", nargs="?")
    s.add_argument("--force", action="store_true")
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--yes", action="store_true")
    s.set_defaults(fn=cmd_push)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    sub.add_parser("remind").set_defaults(fn=cmd_remind)
    s = sub.add_parser("reminder")
    s.add_argument("action", choices=("install", "uninstall"))
    s.add_argument("--at", default="17:30")
    s.set_defaults(fn=cmd_reminder)
    s = sub.add_parser("app")
    s.add_argument("action", choices=("install", "uninstall"))
    s.set_defaults(fn=cmd_app)
    s = sub.add_parser("web")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--no-open", action="store_true")
    s.add_argument("--idle-exit", type=int, default=0)
    s.set_defaults(fn=cmd_web)
    args = p.parse_args()
    try:
        args.fn(args)
    except ApiError as e:
        sys.exit(f"FreshBooks API error: {e}")


if __name__ == "__main__":
    main()
