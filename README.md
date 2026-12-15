# freshbooks-time

Log what you did each day with one command, catch up on missed days in a local
web page, and upload the whole month to FreshBooks as time entries.

One Python file, standard library only (Python 3.9+). The reminder is macOS-only;
everything else runs anywhere.

## Setup (once)

1. In FreshBooks, open the developer page (`https://my.freshbooks.com/#/developer`)
   and create an app with the scopes `user:profile:read`, `user:time_entries:read`
   and `user:time_entries:write`. Give it an https redirect URI, for example
   `https://localhost/callback`.
2. Log in. Paste the app's client ID, secret and redirect URI, open the printed
   link, approve, and paste back the address you are redirected to (the page
   itself will not load; only the code in the address matters).

   ```
   python3 fb_time.py login
   ```
3. Create one time entry by hand in FreshBooks with the right project, service,
   hours and billable flag, then use it as the template for every upload:

   ```
   python3 fb_time.py template 2026-12-02
   ```
4. Optional: a short alias in `~/.zshrc`.

   ```
   alias fb='python3 /path/to/fb_time.py'
   ```

## Daily

```
fb log "suggested improved public API"
fb log "set up streaming env" -d yesterday     # or -d 2026-12-02, or -d 2
fb log "half day" -t 4:00                      # override the hours
fb show                                        # the month so far
```

Each call adds a bullet to that day. Entries live in plain text files,
`log/YYYY-MM.txt`, which you can edit by hand.

## Missed days

```
fb web                      # the month at a glance; missing weekdays highlighted
fb status                   # what is missing or not uploaded
fb reminder install         # macOS: popup on weekdays at 17:30 if days are missing
fb reminder install --at 18:00
fb reminder uninstall
```

The web page saves a day when you leave its field, offers "Copy previous" on
empty days, and has an upload button. It listens on `127.0.0.1` only.

The reminder stays silent when nothing is missing. Its "Log now" button opens
the web page.

## Month end

```
fb push --dry-run
fb push
```

Uploads every day not yet uploaded, one time entry per day, after asking for
confirmation. Uploaded days are marked in the log file, so running it again
never duplicates. Days that already have entries in FreshBooks are skipped
unless you pass `--force`.

## Other

```
fb list 2026-12-02                               # a day's entries in FreshBooks
fb copy 2026-12-02 2026-12-03..2026-12-11        # copy a day's entries directly
```

## Where things are stored

- Credentials and tokens: `~/.config/freshbooks-time/config.json` (readable only
  by you, never in this folder).
- Your activity log: `log/`, ignored by git.
