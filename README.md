# Lead Desk

Lead Desk finds contractor leads and their email addresses. It runs in your browser, on your own computer.

1. **Scrape Houzz.** Collect company names and websites from the Houzz pro directory, one US state at a time.
2. **Build a send list.** Take only the companies you haven't sent before, and record them so they never go out twice.
3. **Find emails.** Visit each company's website, collect its email addresses, and pair a contact name where the site shows one.

You can also skip step 1 and upload any CSV of companies with a website column.

## Getting started

You need **Python 3.10 or newer** ([python.org/downloads](https://www.python.org/downloads/)). On Windows, tick **"Add python.exe to PATH"** during install.

Open a terminal in this folder and run:

```
python start.py
```

(On macOS / Linux, use `python3 start.py` if `python` isn't found.) On Windows you can also just double-click `start.bat`, and on macOS / Linux run `./start.sh`. Both simply run `start.py`.

The first start takes a few minutes. It creates a private `.venv` folder, installs the packages, and downloads the Chromium browser the Houzz scraper uses (about 500 MB). After that, it starts in seconds and opens Lead Desk in your browser at `http://127.0.0.1:8765`.

**Keep the terminal window open while jobs run.** Closing it (or pressing Ctrl+C) stops Lead Desk and any running job. A stopped scrape or email search can be resumed later.

Before your first real scrape, click **Check setup** on the Scrape Houzz page. It confirms the browser works, that Houzz loads from your connection, and that every category link is still valid.

## Using it

### 1. Scrape Houzz
Pick one or more states, leave **All categories** ticked (or choose some), and click **Start scrape**.

- **Cities per category** sets how far the scrape reaches. 25 is a good day's run; `0` means every city Houzz lists, which can take all night.
- **Result pages per city** is how deep to go in each city. The scrape stops early when a page adds nothing new.
- A full state takes hours. You can watch the count climb, open the log, or **Stop** at any time. **Resume** picks up where it stopped without repeating companies.
- **Run one scrape per internet connection.** Houzz blocks a second browser on the same connection, so Lead Desk only allows one at a time.
- If Houzz starts showing challenge pages, the scrape stops on its own and the run says so. Wait a while and resume, or open **More options** and tick **Show the browser window** to solve the challenge by hand.

Each state is saved as `houzz_leads_<state>.csv`.

### 2. Build a send list
When a scrape finishes, click **Build send list** on it (or use the Send list panel). Lead Desk writes `send_all_<date>.csv` with only the companies that have never been sent, and records them in `sent.csv`.

- **Count new leads** shows how many there would be, without writing or recording anything.
- **Add to master list** merges a scrape into `master_leads.csv`, one de-duplicated list of every company across all states. You can build a send list from the master list instead of a single scrape.
- Building a second send list on the same day keeps the earlier file under a time-stamped name, so nothing is lost.

### 3. Find emails
Click **Find emails for these** on a send list, or open **Find emails** and pick or upload a CSV. The file needs a website column (`website`, `company_url`, `url`, …). A company name column is optional.

- **Sites at once:** 24 suits most connections. Lower it on a slow connection.
- **Test on the first** N sites to try a file quickly before the full run.
- Each run produces two files: `<name>_emails_<time>_clean.csv` with one row per email (company, website, email, contact name), and the raw file with one row per company.

### Files
The **Files** page lists everything produced, with row counts. You can preview, download, delete, or send any company list to the email finder.

## Where things are kept

Everything Lead Desk produces is in the `data/` folder:

```
data/houzz/    scrapes, master_leads.csv, send lists, sent.csv
data/emails/   email results
data/uploads/  CSVs you uploaded
data/jobs/     each run's log and settings
```

`data/` is never committed to git. **Back up `data/houzz/sent.csv`**: it is the only record of which companies have already been sent.

## Optional: stealth browser for blocked sites

Some company websites block automated visits. If the optional [Scrapling](https://github.com/D4Vinci/Scrapling) package is installed, the email finder retries those sites in a stealth browser:

```
.venv\Scripts\python -m pip install "scrapling[fetchers]"     (Windows)
.venv/bin/python -m pip install "scrapling[fetchers]"         (macOS / Linux)
```

Then tick **Retry sites that block bots in a stealth browser** on the Find emails page. This is slower, but it finds emails on more sites.

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `LEADDESK_PORT` | `8765` | Port to listen on. The next free port is used if it's taken. |
| `LEADDESK_HOST` | `127.0.0.1` | Set to `0.0.0.0` to let others on your network use it. There is no login, so do this only on a network you trust. |

Run `python start.py --no-browser` to start without opening a browser tab.

## Project layout

```
app/                       Lead Desk (FastAPI server + the web page)
houzz scraper/             Houzz scraper, master merge, daily send list (also usable from the command line)
email and name extractor/  email + contact-name finder (also usable from the command line, see its README)
gmaps us/                  shared stealth-browser helpers used by the email finder
start.py                   launcher: sets everything up on first run, then starts the app
start.bat, start.sh        double-click / shell shortcuts for start.py
```

Each tool still works on its own from the command line. Lead Desk runs the same scripts, each in its own process.

## Use responsibly

Respect each website's terms of use and the laws that apply to you, including anti-spam rules (such as CAN-SPAM in the US) for any emails you send to these leads.
