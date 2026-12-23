# Houzz lead scraper (US)

Scrapes Houzz pro listings state by state for contractor leads (`company_name` + `company_url`),
then cleans and dedupes them into one daily send file of **new** leads. The trade categories
and the original brief are in `plan.md`. Instance setup and run steps are in `commands.md`.

## Files

- `scraper.py`: the scraper (Playwright). Writes `houzz_leads_<state>.csv` plus
  `_progress.json` / `_status.json`. Resuming seeds the "seen" set from the existing output
  file, so already-saved companies are skipped.
- `daily.py`: builds `send_all_<date>.csv` from a scrape, excludes everything in `sent.csv`,
  and logs the new leads into `sent.csv`.
- `clean.py`: dedupes and merges into `master_leads.csv` (about 11k rows after NJ). Don't run it
  on the RDP.
- `preflight.py` / `validate_slugs.py`: check Chromium and every category slug. Never add or
  guess a category slug without running `validate_slugs.py` first, because a bad slug can
  silently land on an unrelated category.

## How to run (from the user's own PowerShell, so it survives shutdowns)

```powershell
cd "C:\Users\Musa Sarfraz\Desktop\us hous"
.\.venv\Scripts\python.exe scraper.py "Ohio" --max-cities 25 --pages-per-city 20   # this PC
python scraper.py "Pennsylvania" --max-cities 0 --pages-per-city 20               # RDP instance, overnight
.\.venv\Scripts\python.exe daily.py --from houzz_leads_ohio.csv                     # once, after the scrape is done
```

- State names need their normal spacing (`"New York"`, not `"NewYork"`).
- `--max-cities 0` means no cap. `--max-cities ""` crashes, because the flag is an integer.
- On the RDP box the user runs plain `python` (no venv), and the folder path there is the same.

## Rules and gotchas

- **Only one scraper stream per IP**: two or more on one IP get HTTP 403. The PC and the RDP
  instance each run one state.
- The scraper has no lock file of its own. Lead Desk starts and resumes scrapes, and it refuses
  a second Houzz scrape while one is running. If you run `scraper.py` by hand, make sure nothing
  else is scraping.
- Free tools only: no paid scraping APIs or proxies.
- `daily.py` **overwrites** its output and only writes leads that haven't been sent yet, so
  re-running it mid-day shrinks the day's file. Run it once per day. To rebuild a day's file,
  filter by `sent_date` in `sent.csv`.
- A CSV copied from the RDP can show up as 0 bytes while the copy is still going: wait and
  re-check before treating it as empty.
- "No name/URL" rows are missing a company name or website. They are dropped, and that's
  expected.

## Status (last updated 29 Oct 2026)

- States done or in progress: California, Florida, Ohio, NJ (merged), New York (11,458 rows,
  merged into `send_combined_2026-10-29.csv`).
- Send files so far: `send_all_2026-10-28.csv`, `send_all_2026-10-29.csv` (1,413 leads) and
  `send_combined_2026-10-29.csv`.
- Next runs the user started on 29 Oct: **Michigan on this PC** (`houzz_leads_michigan.csv`)
  and **Pennsylvania on the RDP instance**. When each one finishes, run `daily.py` on its output.
