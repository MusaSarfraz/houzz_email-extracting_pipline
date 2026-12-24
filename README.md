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
- Each run produces these files:
  - `<name>_emails_<time>_final.csv` is **the one to use for outreach**. It has one row per email with company, website, email, contact name, `confidence` (high/medium) and `email_type`:
    - `company`: the email is on the company's own domain.
    - `brand`: the domain carries the company's name.
    - `freemail`: Gmail, Yahoo and similar.
  - `..._rejected.csv` lists every address the final pass dropped, with the reason. Check it if a lead you expected is missing.
  - `..._clean.csv` is the lightly cleaned list; the raw file has one row per company.
- **Social media:** every file also has `facebook`, `instagram`, `linkedin`, `twitter`, `youtube` and `tiktok` columns at the end, with one profile link per platform (blank if the site links none). They come from the same pages, so they don't slow the run.
  - Share buttons, single posts and videos, and website-builder or theme accounts (Wix, GoDaddy, WordPress, …) are skipped.
  - If a site links several accounts on one platform, the one matching the website's name is used, otherwise the one linked from the most pages.
  - If the company's website is itself a Facebook page, that page goes in `facebook`.
  - Only the raw file keeps companies without an email, so look there for social links of companies that had none.
- The final pass drops:
  - placeholder addresses (`john@company.com`) and fake domains made from page text (`x@u.s.news`)
  - third-party addresses (vendors, font credits, other companies)
  - news or directory sites that produced dozens of unrelated addresses
  - non-US businesses and gambling-spam listings
  - duplicates
- To re-clean an existing file: `python "email and name extractor/clean_leads.py" <file>_clean.csv` (options: `--max-per-company N`, `--allow-foreign`).

### 4. Consolidate (combine with other extractors)
Open **Consolidate** to merge our results with email lists from other tools, such as a bought list or another extractor's output, into one file to send.

- **Our email results:** tick the `_final` (or `_clean`) files to include. The newest one is ticked for you.
- **Other extractors:** drop in their files. A `.txt` with one email per line works, as does a `.csv` or `.xlsx` with an email column. Name, company and website columns are used when present.
- **Company names for bought emails (optional):** tick Houzz lead files or the master list. A bought email whose domain matches a company's website gets that company's name and site.
- **Leave out:** tick earlier send-ready lists so nobody gets emailed twice.
- **Emails per company:** keeps only the best N addresses for each company. Own-domain emails and emails with a contact name come first.

Every address goes through the same cleaning rules as Find emails. On top of that, it drops inboxes that never buy, such as `privacy@`, `careers@` or `abuse@`, plus platform addresses like Yelp or HomeAdvisor and non-US domains. The result is `send_ready_<date>_<time>.csv` with these columns: email, name, company_name, company_url, `confidence`, `email_type` and `sources` (which files each address came from). Bought emails that can't be tied to a company are kept as `unverified` with low confidence, so you can filter them out. A matching `_rejected.csv` lists everything that was dropped and why.

**Check that each domain can receive email** (ticked by default) looks up each domain's mail server through public DNS. No email is sent and no mailbox is contacted.
- Domains that don't exist or take no mail are removed.
- A domain with a website but no mail-server record is kept, with low confidence and a note.
- Answers are saved for 30 days in `email and name extractor/.mail_server_cache.json`, so repeat runs are faster.

A `notes` column flags possible typos, such as two addresses one letter apart on the same domain. Both are kept so you can choose.

From the command line:
`python "email and name extractor/consolidate.py" ours_final.csv bought.txt -o send_ready.csv [--leads houzz_leads.csv] [--exclude old_send_ready.csv] [--max-per-company 3]`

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
