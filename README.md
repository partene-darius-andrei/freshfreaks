<p align="center"><img src="icon.svg" width="128" alt="FreshFreaks icon"></p>

# FreshFreaks

I have to log my work in FreshBooks every day, and I kept forgetting. So I
made myself a small Mac app: I type what I did into a simple page on my own
computer, and at the end of the month one button uploads everything to
FreshBooks as time entries.

I'm sharing it in case you have the same problem. Before you use it, please
read the warning below. I mean it.

![The FreshFreaks page: the days-off calendar on top, then one row per working day, uploaded days in green and a missing day highlighted](docs/screenshot.png)

> [!CAUTION]
> # ⚠️ THIS IS HEAVILY AI-GENERATED CODE. READ THIS FIRST.
>
> - **I did not write most of this code. An AI did** (Claude), while I told it
>   what I wanted in a chat session.
> - **I have not reviewed the code.** Nobody has read it line by line, me
>   included.
> - **There are no automated tests.**
> - **The only thing I actually tested** is the integration with FreshBooks, on
>   my own account, for my own use. I have not checked other account types,
>   other setups, or edge cases.
> - **It creates real time entries in your FreshBooks account**, which can end up
>   on invoices. Check what it uploaded, every time.
> - **It stores your FreshBooks app secret and access tokens in a plain file** on
>   your computer (`~/.config/freshfreaks/config.json`, readable only by your
>   user account).
> - I am not affiliated with FreshBooks, and they do not endorse or support
>   this.
>
> **You use this at your own risk.** I can't promise it works for you, and I'm
> not responsible for what it does to your FreshBooks data. If that makes you
> uncomfortable, please don't use it.

## Contents

- [What it does](#what-it-does)
- [Not technical? Let an AI help you](#not-technical-let-an-ai-help-you)
- [What you need](#what-you-need)
- [Install](#install)
- [Connect it to FreshBooks (once)](#connect-it-to-freshbooks-once)
- [Daily use](#daily-use)
- [Autofill with Codex (optional)](#autofill-with-codex-optional)
- [Upload at the end of the month](#upload-at-the-end-of-the-month)
- [Send the month's hours (optional, mine)](#send-the-months-hours-optional-mine)
- [Where your data lives](#where-your-data-lives)
- [Update, stop, uninstall](#update-stop-uninstall)
- [When something goes wrong](#when-something-goes-wrong)
- [Changes and contributions](#changes-and-contributions)

## What it does

- Shows the month as one row per working day, with a box for what you did.
  Weekends and days off are left out. It saves as you type.
- Highlights weekdays you forgot in red, and turns uploaded days green.
- **Days off** (🌴) opens a calendar where you click the holidays and leave
  days, for this month or ahead of time for the next ones.
- **Autofill with Codex** (✨) is optional: it asks Codex to work out what
  you did on the days you forgot.
- **Upload to FreshBooks** creates one time entry per day, using the project,
  service and billable setting you chose once during setup.

I built it for how I work: nearly all my days go to the same project and
service. Every upload uses that one combination; only the
description changes. If your days are split across several projects, this will
not fit you well.

## Not technical? Let an AI help you

You do not need to understand the rest of this page. I built this with an AI,
and you can install it with one too. An AI assistant that can run commands on
your Mac (for example Claude Code, or a similar coding assistant) can do the
installation with you. Copy this and paste it to the assistant:

```
I want to install FreshFreaks on my Mac. It is a small app that logs my daily
work and uploads it to FreshBooks as time entries.

The project is here: https://github.com/partene-darius-andrei/freshfreaks
Please read its README first and follow it exactly.

Then help me step by step, and explain each step in plain language before
doing it:

1. Check the prerequisites: that this is a Mac, that `python3 --version`
   shows 3.9 or newer, and that `git` is installed. If something is missing,
   tell me what it is and help me install it (the README says how).
2. Download the project into my home folder and run `./make-app.sh` to create
   the FreshFreaks app.
3. Open the app and walk me through the "Connect it to FreshBooks" section of
   the README: creating the FreshBooks developer app, what to type in each
   field, and the three steps in the Setup panel.

Rules: never ask me to paste my FreshBooks password, client secret or any
token into this chat. I will type those into the browser myself. Do not upload
anything to FreshBooks for me; I will press the upload button myself.
```

If your assistant can only chat and cannot run commands, it can still help:
paste this whole README to it and ask it to guide you through each step, one
at a time. You will then type the commands yourself in the **Terminal** app.

Questions I'd ask the assistant when you get stuck:

- "The README says to open Terminal. Where is that and what do I type?"
- "I see this error: (paste the error). What does it mean?"
- "FreshBooks is asking for a redirect URI. What do I enter?"

## What you need

| Requirement | How to check | If you do not have it |
|---|---|---|
| A Mac | | The page also runs on Windows or Linux, but the app launcher is Mac-only (see [Install](#install)) |
| Python 3.9 or newer | In Terminal: `python3 --version` | In Terminal: `xcode-select --install`, then accept the prompt |
| Git | In Terminal: `git --version` | Installed by the same `xcode-select --install` |
| A FreshBooks login that can track time | You can add a time entry by hand in FreshBooks | Ask whoever owns the FreshBooks account |
| A web browser | | |

That's all. I kept it free of extra packages, and the only account you need is
FreshBooks.

## Install

Open the **Terminal** app and run these three lines:

```
git clone https://github.com/partene-darius-andrei/freshfreaks.git ~/freshfreaks
cd ~/freshfreaks
./make-app.sh
```

This downloads the project into a `freshfreaks` folder in your home folder and
creates **FreshFreaks** in your personal Applications folder
(`~/Applications`).

To start it, open FreshFreaks with Spotlight (press Cmd+Space, type
"FreshFreaks", press Return). You can also drag it to the Dock. Your browser
opens a page at `http://127.0.0.1:8765/`. That address only exists on your own
computer.

Keep the `freshfreaks` folder where it is. The app is just a launcher for the
code in that folder. If you do move the folder, run `./make-app.sh` again from
its new place.

**Not on a Mac?** Skip `./make-app.sh` and start it with
`python3 freshfreaks.py` instead. I have never tried this, so expect surprises.

## Connect it to FreshBooks (once)

FreshBooks only lets outside tools in if you register them. You do this once.

### 1. Create a FreshBooks developer app

1. Sign in to FreshBooks and open `https://my.freshbooks.com/#/developer`.
2. Choose to create an app and fill it in like this:

   | Field | What to enter |
   |---|---|
   | Application name | `FreshFreaks` |
   | Application type | Private or test app, if it asks |
   | Description | `Personal tool for logging daily work activities and uploading them to FreshBooks as monthly time entries. Single user, runs locally.` |
   | Website URL | `https://github.com/partene-darius-andrei/freshfreaks` |
   | Redirect URI | `https://localhost/callback` |
   | Scopes | `user:profile:read`, `user:time_entries:read`, `user:time_entries:write` |

   I wrote these field names from memory, so they may be worded a little
   differently. The redirect URI and the three scopes are the parts that must
   be exact.
3. Save. FreshBooks now shows a **Client ID** and a **Client Secret**. Keep
   that page open.

### 2. Fill in the Setup panel in FreshFreaks

The Setup panel is open the first time you start the app. Later you can reach
it with the ⚙️ button (Setup).

1. **FreshBooks app.** Paste the Client ID and Client Secret, and make sure the
   redirect URI is exactly the one you gave FreshBooks. Click **Save and open
   FreshBooks**.
2. **Connect.** A new tab asks you to approve access. Approve it. The tab then
   lands on a page that fails to load. **That is expected.** Copy the whole
   address from the address bar of that broken page, paste it into the
   Connect box, and click **Connect**.
3. **Template.** First make sure one day in FreshBooks already has a time
   entry that is exactly right: correct project, service, hours and billable
   setting. Add one by hand if needed. Then pick that day in FreshFreaks and
   click **Use this day's entry**. Every upload copies those settings.

When all three steps are done, the Setup panel closes and the upload button
becomes available.

## Daily use

- Click into a day and type what you did. I write one line per activity,
  for example `- fixed the login bug`. It saves about a second after you
  stop typing, and when you click elsewhere.
- Every day gets the hours from your template. The page has no hours box;
  for the odd day that differs, change the hours on its line in the log file
  (see [Where your data lives](#where-your-data-lives)).
- Weekdays with nothing in them are highlighted in red and counted at the
  top.
- A small badge on the right of a day says **Saved** (not uploaded yet) or
  **Edited** (changed after it was uploaded). Uploaded days are green and
  have no badge.
- **Days off** (the 🌴 button at the top) opens a calendar of the month on
  screen, Monday to Friday. Click a day to mark it as a day off (a holiday,
  leave, nothing to bill), click it again to undo. A day off stops counting
  as missing, is never uploaded, and disappears from the list of days. A day
  that already has notes cannot be marked. Use the arrows to go to next
  month and enter days off ahead of time.
- Weekends are not shown. If I work on one, I add it to the log file by
  hand (see [Where your data lives](#where-your-data-lives)); a weekend day
  that has notes does show up.
- The arrows at the top move between months.

## Autofill with Codex (optional)

If I forgot a few days, I let [Codex](https://developers.openai.com/codex)
work out what I did.

- **Autofill with Codex** (the ✨ button at the top) fills every missing
  weekday of the month on screen. It never changes a day that already has text, is a day off
  or is uploaded.
- Codex runs in the background for a few minutes. It is asked to read Jira,
  my pull requests on OCI DevOps (only when it is reachable, so on the VPN),
  my local git commits and branch switches, Slack, my Codex sessions and
  anything else it can reach, and to write lines in the
  same style as the days I already filled. It is told to only read, and to
  leave a day empty when it finds nothing for it.
- The lines are saved like anything I type: nothing goes to FreshBooks until I
  click Upload. **I read them first.** It can get things wrong.
- **Setup → 4. Autofill with Codex** has a box for extra instructions
  (repository folders, Jira project, Slack channels) and a **Test autofill**
  button. The test regenerates the whole month and puts its lines next to
  mine. It saves nothing. So that Codex cannot just read my answers, that
  month is left out of the request and its file is moved out of the `log`
  folder (to `~/.config/freshfreaks/held/`) until Codex finishes.

It needs the Codex CLI installed and signed in. What Codex can see depends on
what is connected in my Codex: no Jira or Slack connector there, no Jira or
Slack here. My recent entries and the extra instructions are sent to Codex as
part of the request.

## Upload at the end of the month

Click **Upload to FreshBooks**. It uploads straight away, with no
confirmation step, and then says how many days and hours it sent.

What to know:

- Each day becomes one time entry in FreshBooks, with your notes as the
  description.
- Uploaded days turn green. They are never sent twice by accident.
- To change one afterwards, just edit its text. The day shows "Edited";
  click **Upload to FreshBooks** and it replaces that day's entry in FreshBooks
  with the new notes and the current template, instead of adding a second
  one. If you deleted the entry in FreshBooks, it is created again.
- To have Codex write a day again, click the circular arrow on that day
  (**Redo with Codex**; it starts straight away). It throws away the day's
  notes and writes them from scratch (the old notes are kept away from
  Codex), keeps the hours, and on an uploaded day sets it to "Edited". If
  Codex finds nothing, your notes stay as they were.
- A day that already has a time entry in FreshBooks is skipped, so entries you
  added by hand are not doubled.
- You can upload more than once a month. Only days that are new or edited
  are sent.
- **Open FreshBooks afterwards and check the result.** I do, and so should you.

## Send the month's hours (optional, mine)

I invoice from a small dashboard of my own, so freshfreaks can send it the
month's total hours, the number in the summary line as a decimal:

- after every successful **Upload to FreshBooks**, and
- by hand with **Send hours**, for the month on screen.

It is always the full total, never a difference: the dashboard overwrites the
earlier value for that month. Only the source (`freshfreaks`), the month and
the hours are sent; no notes, tickets or names. The result shows in the page
every time: "Sent, 104 hours" (and "replaced 96" when an earlier total was
overwritten), the dashboard's reason when it refuses, or "Invoice already
issued, number not changed". When the network fails it says so and nothing
else changes: what was uploaded stays uploaded.

The address and the key are in the settings file only
(`~/.config/freshfreaks/config.json`), never in the code or a log:

```json
"dashboard": {"url": "https://.../hours", "key": "..."}
```

While either is missing, sending is off, nothing is sent anywhere, and the
button says what to set. If you are not me, leave it off.

## Where your data lives

Everything stays on your computer. I don't collect anything, and nothing is
sent anywhere except to FreshBooks, and only when you connect or upload.

| What | Where |
|---|---|
| Your daily notes | `log/` inside the `freshfreaks` folder, one text file per month such as `2026-12.txt` |
| FreshBooks app secret, access tokens, template | `~/.config/freshfreaks/config.json`, readable only by your user account |

The monthly files are plain text you can read, back up or fix by hand:

```
2026-12-02  8:00
- fixed the login redirect bug
- reviewed two pull requests

2026-12-04  skip

2026-12-07  6:30  #123456
- pairing session on the reporting page
```

Each day starts with a line holding the date and the hours. `skip` means a day
off. A `#number` at the end means the day was uploaded; the number is the
FreshBooks entry. `#number  changed` means the day was changed after it was
uploaded and will replace that entry at the next upload.

## Update, stop, uninstall

**Update** to the newest version:

```
cd ~/freshfreaks
git pull
pkill -f "freshfreaks.py --serve"
```

Then open FreshFreaks again.

**Stop** it: FreshFreaks keeps a tiny helper running in the background after
you close the browser tab, until you log out of your Mac. To stop it sooner,
run `pkill -f "freshfreaks.py --serve"` in Terminal.

**Uninstall** completely:

1. Run `pkill -f "freshfreaks.py --serve"`.
2. Delete `FreshFreaks` from `~/Applications`.
3. Delete the `freshfreaks` folder. Your notes are inside it, in `log/`; copy
   them somewhere first if you want to keep them.
4. Delete the folder `~/.config/freshfreaks`.
5. In FreshBooks, delete the app you created on the developer page.

## When something goes wrong

| What you see | What to do |
|---|---|
| `python3: command not found`, or a popup about developer tools | Run `xcode-select --install`, wait for it to finish, try again |
| After approving in FreshBooks, the page will not load | Expected. Copy that page's address and paste it into step 2 of Setup |
| "Connect" gives an error | The code in that address works once and expires quickly. Click **Save and open FreshBooks** again and paste the new address straight away. Also check that the redirect URI is identical in FreshBooks and in Setup |
| The upload button is greyed out | Either Setup is not finished (hover the button to see which step), or there is nothing new to upload |
| "No time entries in FreshBooks on (date)" when choosing a template | Add a time entry by hand in FreshBooks for that day first |
| A day was skipped during upload | FreshBooks already had an entry that day. Check it there |
| The page says FreshFreaks is not running | Open FreshFreaks again, then reload the page |
| The app still shows a plain script icon | Remove it from the Dock and drag it back in |
| Uploads land on the wrong project or service | Fix one entry by hand in FreshBooks, then choose it again as the template in Setup |

If you are stuck, do what I would do: paste the error to an AI assistant along
with this README (see the [AI section](#not-technical-let-an-ai-help-you)
above).

## Changes and contributions

I made this for myself and I'm sharing it as it is.

- **Want it to work differently? Fork it** and change your own copy. That's
  how I'd like any modification to happen.
- I don't accept pull requests and I don't take feature requests.
- I don't offer support. If you open an issue, I may not answer.

If you want to read the code: it is one Python file, `freshfreaks.py`, using
only the standard library. It contains a small local web server, the
FreshBooks calls, and the page itself (HTML, CSS and JavaScript in one string
near the bottom). `make-app.sh` builds the Mac launcher, and `icon.svg` is the
icon.
