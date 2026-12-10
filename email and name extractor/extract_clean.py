"""Extract emails + contact names from a CSV, then clean, in one step.

Runs batch_extract.py's logic (emails AND a person name paired to each), then
clean_emails.py's, then clean_leads.py's final pass, producing these files
(plus <output>_final.csv, the outreach-ready list, and <output>_rejected.csv,
every row the final pass dropped with its reason):
  <output>            raw:  company_name, company_url, emails, names, email_count
  <output>_clean.csv  tidy: company_name, company_url, email, name
                      (no-email rows dropped, junk/false-positive addresses
                      removed, de-duplicated, names precision-gated)

The control panel launches this (not batch_extract directly) so the
downloadable result is already cleaned and carries contact names. Named rows
route to the `contacts` master; nameless rows route to `leadsnoname`.

    python extract_clean.py input.csv -o raw_output.csv [--concurrency N] [--sites N]
"""
from __future__ import annotations

import argparse
import sys

import batch_extract
import clean_emails
import clean_leads


def clean_path(output_csv: str) -> str:
    return (output_csv[:-4] if output_csv.lower().endswith(".csv") else output_csv) + "_clean.csv"


def main(argv=None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    p = argparse.ArgumentParser(description="Extract emails + names from a CSV, then clean.")
    p.add_argument("input")
    p.add_argument("-o", "--output", required=True, help="raw output CSV path")
    p.add_argument("--concurrency", type=int, default=24)
    p.add_argument("--sites", type=int, default=None, help="only first N sites (testing)")
    p.add_argument("--parse-workers", type=int, default=None, help="passed to batch_extract")
    p.add_argument("--no-stealth", action="store_true", help="passed to batch_extract")
    p.add_argument("--progress-file", default=None, help="passed to batch_extract")
    args = p.parse_args(argv)

    raw = args.output
    be_args = [args.input, "-o", raw, "--concurrency", str(args.concurrency)]
    if args.sites:
        be_args += ["--sites", str(args.sites)]
    if args.parse_workers is not None:
        be_args += ["--parse-workers", str(args.parse_workers)]
    if args.no_stealth:
        be_args += ["--no-stealth"]
    if args.progress_file:
        be_args += ["--progress-file", args.progress_file]
    rc = batch_extract.main(be_args)          # runs the full async crawl
    if rc not in (0, None):
        return rc or 1

    clean = clean_path(raw)
    clean_emails.run(raw, clean)              # drop empties, junk, dedupe, gate names
    clean_leads.run(clean, clean_leads.default_output(clean))   # -> _final + _rejected
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
