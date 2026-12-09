# Houzz Scraper — Instance Commands

Drop this whole folder (`scraper.py`, `clean.py`, `requirements.txt`, this file)
onto a fresh instance and follow the sections below in order. Covers both a
**Linux cloud instance** (most common — AWS/DigitalOcean/etc.) and a
**Windows instance/RDP**. Use whichever section matches your box.

Everything here is designed to run **unattended, headless, overnight** — no
one needs to click through a browser or solve a CAPTCHA for it to work.

---

## 1. One-time setup

### Linux
```bash
# System Python + venv (skip if python3 already present)
sudo apt update && sudo apt install -y python3 python3-venv python3-pip

cd /path/to/this/folder
python3 -m venv .venv
source .venv/bin/activate

pip install -r requirements.txt

# Installs the actual Chromium browser binary + its OS-level libraries
# (--with-deps pulls the system packages Chromium needs; skip it only if
# you've already got them, e.g. a desktop Linux box)
python -m playwright install --with-deps chromium
```

### Windows
```powershell
cd C:\path\to\this\folder

py -m venv .venv
.venv\Scripts\Activate.ps1

pip install -r requirements.txt

python -m playwright install chromium
```

**Expect this step to take a few minutes and ~500MB of disk** (Chromium +
dependencies).

---

## 2. Check the setup actually works

Run this before any real scrape, and again after setting up any new
instance:

```bash
python preflight.py
```
It (1) launches Chromium and loads a real Houzz page — confirming the
instance isn't immediately blocked and has working outbound internet — and
(2) runs `validate_slugs.py`, which checks every category slug the scraper
is configured to use and reports any that are broken. Takes about a minute.

**Why step 2 matters, concretely:** a bad slug does not always fail with a
clean error. In testing, a broken slug silently landed on a real but
completely unrelated Houzz category and produced real-looking rows under
the wrong label (architects/designers labeled as "General Engineering").
The scraper now hard-rejects any non-2xx HTTP response before this can
happen again, but still — never add or guess a new category slug without
running `validate_slugs.py` against it first. See the `CATEGORY_SLUGS`
comments at the top of `scraper.py` for the full, currently-verified
mapping (and which categories are honest best-effort fallbacks, because
Houzz simply has no dedicated category for some commercial/niche trades).

---

## 3. Start the run (background, survives you disconnecting)

Pick your state(s) and, optionally, specific cities. If `--cities` is
omitted it scrapes every city Houzz surfaces (much larger, much longer).

### Linux — `nohup` (simplest, no extra tool needed)
```bash
nohup python scraper.py "California" \
  --cities "Los Angeles,San Diego,San Jose,San Francisco,Fresno,Sacramento,Long Beach,Oakland,Bakersfield" \
  --out houzz_leads.csv \
  > run.log 2>&1 &

echo "Started with PID $!"
```
This keeps running even after you close the SSH session, because `nohup`
detaches it from the terminal.

### Linux — `screen` / `tmux` (if you want to reattach and watch live)
```bash
screen -S houzz
python scraper.py "California" --cities "..." --out houzz_leads.csv
# Ctrl+A then D to detach; `screen -r houzz` to reattach later.
```

### Windows — background process
```powershell
Start-Process -NoNewWindow python `
  -ArgumentList 'scraper.py "California" --cities "Los Angeles,San Diego,San Jose,San Francisco,Fresno,Sacramento,Long Beach,Oakland,Bakersfield" --out houzz_leads.csv' `
  -RedirectStandardOutput run.log -RedirectStandardError run_err.log
```
This detaches from your interactive shell; closing the PowerShell window
does not kill it as long as you don't log off the session entirely. For a
true "survives logoff" run on Windows, use Task Scheduler
(`schtasks /create ...`) with "Run whether user is logged on or not."

**Multiple states in one run** (writes one CSV per state automatically):
```bash
python scraper.py "California,Texas,Arizona" --cities "Los Angeles,Houston,Phoenix" ...
```

**Useful flags** (see `scraper.py`'s header for the full list):
| Flag | Purpose |
|---|---|
| `--cities "A,B,C"` | Only scrape these metros (fast, recommended) |
| `--only "Cat1,Cat2"` | Only these categories (good for a quick test) |
| `--max-cities N` | Cap cities visited per category |
| `--max-listings N` | Cap listings per category |
| `--block-abort N` | Stop after N consecutive challenge pages (default 5) |
| `--headful` | Show the browser — only works with a display; not for a headless instance |

---

## 4. Check on it

```bash
tail -n 30 run.log          # recent progress
wc -l houzz_leads_*.csv     # rows collected so far, per state
```

Look for lines like:
```
===== California done: 2840 rows | 310 blank websites (11%) | 0 challenge pages =====
```
If you instead see `ABORTED ... [stopped on blocks]`, Houzz's anti-bot
clamped down — see **Troubleshooting** below before restarting.

**Is it still running?**
```bash
ps aux | grep scraper.py          # Linux
Get-Process python                # Windows (PowerShell)
```

---

## 5. Stop it (if you need to)

```bash
kill <PID>                        # Linux, PID from `ps aux` or the `$!` above
taskkill /PID <pid> /F             # Windows
```
Whatever's already written to the CSV is valid and safe to clean — the
script flushes to disk after every row.

---

## 6. Clean + merge into the master CSV

Run this after each scrape (or each state, if you ran several). It removes
duplicates within that file **and** merges the new unique companies into one
running master file that accumulates across every run you've ever done.

```bash
python clean.py houzz_leads_california.csv
python clean.py houzz_leads_texas.csv       # adds to the SAME master, skips repeats
```

This produces:
- `houzz_leads_california_clean.csv` — that state's file, de-duped internally.
- `master_leads.csv` — every unique company across all runs so far. Re-run
  `clean.py` on new scraper output anytime and it only adds genuinely new
  companies; nothing already in the master is duplicated.

Check the printed summary each time, e.g.:
```
Master before:     2840
Already in master: 410 skipped
New added:         2430
Master total:      5270  -> master_leads.csv
```

To use a different/named master (e.g. one per client or project):
```bash
python clean.py houzz_leads_texas.csv --master texas_project_leads.csv
```

---

## Troubleshooting

**Run shows `ABORTED ... [stopped on blocks]`**
Houzz's anti-bot served 5+ challenge pages in a row. Don't restart
immediately — it'll likely get blocked again right away. Wait a few hours,
then run the *exact same command* again. It will automatically **resume**:
categories that fully finished before the block are skipped (logged as
"already completed in a prior attempt"), and only the remaining categories
are scraped and appended to the same CSV — nothing is overwritten, and you
don't need to merge backups by hand. (The one category that was interrupted
mid-way gets redone from scratch, which can leave a few duplicate rows for
that one category — harmless, `clean.py` removes them.) A `*_progress.json`
file next to the CSV is what tracks this; it's deleted automatically once a
state finishes completely, so a later re-run of an already-finished state is
treated as a deliberate fresh start (old CSV backed up with a timestamp, kept
to `--keep-backups`-worth — default 5 — automatically).

**Lots of blank `company_url` values**
Normal — some Houzz pros simply don't list a site on their profile. Typical
rate is 10–20%. The run summary line (and the `*_status.json` file written
next to each state's CSV) shows the exact percentage.

**A whole category logs "no cities on national page" or an HTTP error**
That category's Houzz URL slug (`CATEGORY_SLUGS` in `scraper.py`) is broken.
Run `python validate_slugs.py` to confirm which slug and see the current,
live-verified mapping's comments in `scraper.py` for context — some
categories are intentional best-effort fallbacks because Houzz has no
dedicated listing for that trade. This now fails loudly (an explicit error +
zero rows for that category) rather than silently producing mislabeled data.

**Getting a notification when a run finishes**
Pass `--notify-webhook <url>` to POST a JSON summary (rows, blanks, blocks,
bad categories) to any webhook URL (Slack/Discord incoming webhook, or your
own endpoint) when each state finishes. A `*_status.json` file is always
written next to the CSV regardless, so you can check completion without
any webhook set up — just look for that file / read it.

**A specific requested city never shows up / logs "requested cities not
found"**
That city isn't linked from Houzz's own city-to-city network within the
discovery budget. It usually still exists on Houzz; this script just can't
reach it through link-following alone. Not fixable by retrying — would need
a different discovery method (e.g. Houzz's sitemap).
