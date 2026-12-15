# freshbooks-time

Log what you did each day with one command, catch up on missed days in a local
web page, and upload the whole month to FreshBooks as time entries.

One Python file, standard library only (Python 3.9+). The reminder is macOS-only;
everything else runs anywhere.

## Setup (once)

1. Create the app launcher, then open **Time Log** from `~/Applications`
   (Spotlight finds it; drag it to the Dock if you like):

   ```
   python3 fb_time.py app install
   ```

   It opens the page at `http://127.0.0.1:8765/`. The launcher points at this
   folder, so run the command again if you move the folder.
2. In FreshBooks, open the developer page (`https://my.freshbooks.com/#/developer`)
   and create an app with the scopes `user:profile:read`, `user:time_entries:read`
   and `user:time_entries:write`, and an https redirect URI, for example
   `https://localhost/callback`.
3. In the page's **Setup** panel: enter the client ID, secret and redirect URI,
   approve access in the tab that opens, and paste back the address it lands on
   (that page will not load; only the code in the address matters).
4. Still in Setup, pick a day that already has a time entry in FreshBooks with
   the right project, service, hours and billable flag. Every upload copies
   those settings.

The same steps exist as terminal commands (`login`, `template <date>`), and
`alias fb='python3 /path/to/fb_time.py'` in `~/.zshrc` gives the short name
used below.

## Daily

Type into the page, or use the terminal:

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
fb web                      # same page the Time Log app opens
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
