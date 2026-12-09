"""One-stop runner — just edit the SETTINGS below, then run:  python run.py

You don't need any command-line arguments. Put your file paths between the
quotes in the SETTINGS section, choose what to do with MODE, and run the file.
"""
from __future__ import annotations

import asyncio
import os

# ======================================================================
#  SETTINGS  —  edit these, then run:  python run.py
# ======================================================================

# 1) The CSV of companies to extract emails FROM.
#    Must have columns: company_name, company_url
INPUT_FILE = r"send_all_2026-11-02.csv"

# 2) Where the raw extraction result is written (one row per company).
EXTRACTED_FILE = r"emails_found.csv"

# 3) Where the cleaned list is written (one email per row + company name).
CLEAN_FILE = r"emails_clean.csv"

# 4) What do you want to do?
#      "extract"  -> only crawl sites and find emails (INPUT_FILE -> EXTRACTED_FILE)
#      "clean"    -> only clean an already-extracted file (EXTRACTED_FILE -> CLEAN_FILE)
#      "both"     -> extract, then clean (the usual choice)
MODE = "both"

# 5) How many sites to crawl at once. 24 is a sensible default.
CONCURRENCY = 24

# 6) Only process the first N sites (handy for a quick test). Use 0 for ALL.
LIMIT = 0

# ======================================================================
#  (You normally don't need to edit anything below this line.)
# ======================================================================

import batch_extract
import clean_emails


def _check_input(path: str) -> None:
    if not os.path.isfile(path):
        raise SystemExit(
            f"\n[!] Input file not found:\n    {os.path.abspath(path)}\n"
            f"    Fix INPUT_FILE / EXTRACTED_FILE at the top of run.py.\n"
        )


def main() -> None:
    mode = MODE.strip().lower()

    if mode in ("extract", "both"):
        _check_input(INPUT_FILE)
        print(f"[1/2] Extracting emails from: {os.path.abspath(INPUT_FILE)}")
        print(f"      Writing raw results to: {os.path.abspath(EXTRACTED_FILE)}\n")
        asyncio.run(
            batch_extract.run(
                INPUT_FILE,
                EXTRACTED_FILE,
                LIMIT or None,
                CONCURRENCY,
            )
        )

    if mode in ("clean", "both"):
        source = EXTRACTED_FILE
        _check_input(source)
        print(f"\n[2/2] Cleaning: {os.path.abspath(source)}")
        print(f"      Writing clean list to: {os.path.abspath(CLEAN_FILE)}\n")
        clean_emails.run(source, CLEAN_FILE)

    if mode not in ("extract", "clean", "both"):
        raise SystemExit(f'[!] MODE must be "extract", "clean", or "both" (got "{MODE}").')

    print("\nAll done.")


if __name__ == "__main__":
    main()
