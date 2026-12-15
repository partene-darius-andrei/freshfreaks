# FreshFreaks

A local web page for logging what you did each day and uploading the
month to FreshBooks as time entries.

One Python file, standard library only (Python 3.9+).

## Run

Open **FreshFreaks** from `~/Applications` (Spotlight or the Dock). It starts a
small local server in the background, if it is not already running, and opens
the page at `http://127.0.0.1:8765/`. Everything else happens in the page.

The app is a tiny launcher that runs `freshfreaks.py` from this folder. To
create it again (new Mac, or after moving this folder), run this once from
this folder:

```
osacompile -o ~/Applications/FreshFreaks.app \
  -e "do shell script \"'$(command -v python3)' '$PWD/freshfreaks.py' > /dev/null 2>&1 &\""
```

## First-time setup (in the page's Setup panel)

1. In FreshBooks, open the developer page (`https://my.freshbooks.com/#/developer`)
   and create an app with the scopes `user:profile:read`, `user:time_entries:read`
   and `user:time_entries:write`, and an https redirect URI, for example
   `https://localhost/callback`.
2. Enter the client ID, secret and redirect URI, approve access in the tab that
   opens, and paste back the address it lands on (that page will not load; only
   the code in the address matters).
3. Pick a day that already has a time entry in FreshBooks with the right
   project, service, hours and billable flag. Every upload copies those settings.

## Using it

- Type into a day's row; it saves when you leave the field.
- Weekdays with nothing logged are highlighted. "Copy previous" fills an empty
  day from the last logged one.
- "Day off" marks a holiday or a day with nothing to bill: it stops counting
  as missing and is never uploaded. "Undo" reverses it.
- "Upload to FreshBooks" shows what it will send, then creates one time entry
  per day. Uploaded days are marked and never sent twice; days that already
  have entries in FreshBooks are skipped.

## Where things are stored

- Your activity log: `log/YYYY-MM.txt` next to the script (plain text, ignored
  by git).
- Credentials and tokens: `~/.config/freshfreaks/config.json`, readable
  only by you.

The server listens on `127.0.0.1` only and keeps running until you log out.
