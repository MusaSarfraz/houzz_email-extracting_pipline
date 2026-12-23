"""Lead Desk: one local web app for the whole lead pipeline.

    1. Scrape Houzz       houzz scraper/scraper.py   -> data/houzz/houzz_leads_<state>.csv
       Merge to master    houzz scraper/clean.py     -> data/houzz/master_leads.csv
       Build send list    houzz scraper/daily.py     -> data/houzz/send_all_<date>.csv
    2. Find emails        email and name extractor/extract_clean.py
                                                     -> data/emails/<name>_emails[_clean].csv

Start it with start.bat / start.sh, or:  python -m app
It listens on 127.0.0.1 only. There is no login, and the app can start
processes and delete files in data/, so only set LEADDESK_HOST=0.0.0.0 on a
network you trust.
"""
from __future__ import annotations

import csv
import importlib.util
import json
import os
import re
import socket
import sys
import threading
import time
import webbrowser
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .jobs import ACTIVE, DATA, ROOT, JobManager

HOUZZ_DIR = ROOT / "houzz scraper"
EMAIL_DIR = ROOT / "email and name extractor"
HOUZZ_DATA = DATA / "houzz"
EMAIL_DATA = DATA / "emails"
UPLOADS = DATA / "uploads"
STATIC = Path(__file__).resolve().parent / "static"
LOCK_FILE = HOUZZ_DIR / ".scraper.lock"
MAX_UPLOAD = 64 * 1024 * 1024

for d in (HOUZZ_DATA, EMAIL_DATA, UPLOADS):
    d.mkdir(parents=True, exist_ok=True)


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# The scraper's own tables are the source of truth for states and categories.
scraper = _load_module("houzz_scraper", HOUZZ_DIR / "scraper.py")
sys.path.insert(0, str(EMAIL_DIR))
import batch_extract  # noqa: E402  (needs EMAIL_DIR on sys.path)

STATES = sorted(s.title().replace(" Of ", " of ") for s in scraper.STATE_ABBR)
CATEGORIES = list(scraper.CATEGORY_SLUGS)

jobs = JobManager()


def _release_dead_scraper_lock(job: dict) -> None:
    """A killed scraper can't run its exit hook, so its lock file would block
    the next run for 3 minutes. Remove it if it belongs to that process."""
    if job["kind"] != "houzz" or not LOCK_FILE.exists():
        return
    try:
        owner = LOCK_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return
    if owner == str(job.get("pid")):
        try:
            LOCK_FILE.unlink()
        except OSError:
            pass


def _restore_send_list(job: dict) -> None:
    """Undo the safety rename when a send-list run wrote no new file."""
    moved = job["kind"] == "daily" and job["meta"].get("moved")
    if moved and not (HOUZZ_DATA / moved[0]).exists() and (HOUZZ_DATA / moved[1]).exists():
        (HOUZZ_DATA / moved[1]).rename(HOUZZ_DATA / moved[0])
        job["outputs"] = []           # the file shown would be the earlier run's
        jobs._save(job)


jobs.on_finish.append(_release_dead_scraper_lock)
jobs.on_finish.append(_restore_send_list)


@asynccontextmanager
async def lifespan(app: FastAPI):
    yield
    jobs.stop_all()


app = FastAPI(title="Lead Desk", lifespan=lifespan)


# --------------------------------------------------------------------------- #
# Files
# --------------------------------------------------------------------------- #
_row_cache: dict[str, tuple[float, int, int]] = {}


def count_rows(p: Path) -> int | None:
    try:
        st = p.stat()
    except OSError:
        return None
    key = str(p)
    hit = _row_cache.get(key)
    if hit and hit[0] == st.st_mtime and hit[1] == st.st_size:
        return hit[2]
    try:
        with open(p, newline="", encoding="utf-8-sig", errors="replace") as fh:
            n = max(0, sum(1 for _ in csv.reader(fh)) - 1)
    except OSError:
        return None
    _row_cache[key] = (st.st_mtime, st.st_size, n)
    return n


def file_kind(rel: str) -> str:
    name = rel.rsplit("/", 1)[-1].lower()
    if rel.startswith("uploads/"):
        return "Uploaded"
    if rel.startswith("emails/"):
        if name.startswith("send_ready_"):
            return "Emails, rejected" if name.endswith("_rejected.csv") else "Send-ready"
        if name.endswith("_final.csv"):
            return "Emails, final"
        if name.endswith("_rejected.csv"):
            return "Emails, rejected"
        return "Emails, cleaned" if name.endswith("_clean.csv") else "Emails, raw"
    if "_backup_" in name:
        return "Backup"
    if name.startswith("houzz_leads_"):
        return "Houzz leads"
    if name.startswith("send_"):
        return "Send list"
    if name == "master_leads.csv":
        return "Master list"
    if name == "sent.csv":
        return "Sent ledger"
    return "Other"


def safe_data_path(rel: str) -> Path:
    """Resolve a data-relative path, refusing anything outside data/."""
    p = (DATA / rel).resolve()
    if DATA.resolve() not in p.parents or not p.is_file():
        raise HTTPException(404, "File not found.")
    if p.is_relative_to((DATA / "jobs").resolve()):
        raise HTTPException(404, "File not found.")
    return p


def rel(p: Path) -> str:
    return p.resolve().relative_to(DATA.resolve()).as_posix()


@app.get("/api/files")
def list_files():
    out = []
    for p in DATA.rglob("*.csv"):
        r = rel(p)
        if r.startswith("jobs/"):
            continue
        st = p.stat()
        out.append({"path": r, "name": p.name, "kind": file_kind(r),
                    "size": st.st_size, "modified": st.st_mtime,
                    "rows": count_rows(p)})
    out.sort(key=lambda f: f["modified"], reverse=True)
    return out


@app.get("/api/files/download")
def download(path: str):
    p = safe_data_path(path)
    return FileResponse(p, media_type="text/csv", filename=p.name)


@app.get("/api/files/preview")
def preview(path: str, rows: int = 15):
    p = safe_data_path(path)
    with open(p, newline="", encoding="utf-8-sig", errors="replace") as fh:
        reader = csv.reader(fh)
        header = next(reader, [])
        body = []
        for i, row in enumerate(reader):
            if i >= rows:
                break
            body.append(row)
    return {"header": header, "rows": body, "total": count_rows(p)}


@app.delete("/api/files")
def delete_file(path: str):
    p = safe_data_path(path)
    busy = {o for j in jobs.list() if j["status"] in ACTIVE for o in j["outputs"]}
    if rel(p) in busy:
        raise HTTPException(409, "A running job is writing this file. Stop the job first.")
    p.unlink()
    return {"ok": True}


# --------------------------------------------------------------------------- #
# Jobs
# --------------------------------------------------------------------------- #
def _activity(job: dict) -> str:
    """Last meaningful log line, without the logger's timestamp."""
    for ln in reversed(jobs.tail(job["id"], 15).splitlines()):
        ln = ln.strip()
        if ln and not ln.startswith("==="):
            ln = re.sub(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d+ (INFO|WARNING|ERROR) ", "", ln)
            return ln[:240]
    return ""


def _view(job: dict) -> dict:
    v = dict(job)
    v.pop("args", None)
    v.pop("cwd", None)
    # Short tools (merge, send list, setup check) end with a one-line verdict
    # worth keeping on the card; long ones only need it while running.
    show = (job["status"] in ACTIVE or job["status"] == "failed"
            or job["kind"] in ("merge", "daily", "preflight"))
    live: dict = {"activity": _activity(job) if show else ""}
    files = []
    for o in job["outputs"]:
        p = DATA / o
        files.append({"path": o, "name": p.name, "exists": p.is_file(),
                      "rows": count_rows(p) if p.is_file() else None})
    live["files"] = files
    if job["kind"] == "emails":
        prog = jobs.job_dir(job["id"]) / "progress.json"
        if prog.is_file():
            try:
                live["progress"] = json.loads(prog.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass
    if job["kind"] == "houzz":
        states = []
        for st in job["meta"].get("states", []):
            sp = HOUZZ_DATA / f"houzz_leads_{scraper.state_slug(st)}_status.json"
            info = None
            if sp.is_file() and sp.stat().st_mtime >= job.get("started", 0) - 1:
                try:
                    info = json.loads(sp.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    info = None
            states.append({"state": st, "status": info})
        live["states"] = states
    v["live"] = live
    return v


@app.get("/api/jobs")
def list_jobs():
    return [_view(j) for j in jobs.list()]


@app.get("/api/jobs/{job_id}/log")
def job_log(job_id: str, lines: int = 400):
    if not jobs.get(job_id):
        raise HTTPException(404, "Job not found.")
    return {"log": jobs.tail(job_id, min(lines, 5000))}


@app.post("/api/jobs/{job_id}/stop")
def stop_job(job_id: str):
    if not jobs.stop(job_id):
        raise HTTPException(409, "This job isn't running.")
    return {"ok": True}


@app.post("/api/jobs/{job_id}/resume")
def resume_job(job_id: str):
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(404, "Job not found.")
    if job["status"] in ACTIVE:
        raise HTTPException(409, "This job is already running.")
    if job["kind"] in ("daily",):
        raise HTTPException(409, "Build a new send list instead of re-running this one.")
    _guard(job["kind"])
    return _view(jobs.start(kind=job["kind"], title=job["title"], args=job["args"],
                            cwd=Path(job["cwd"]), job_id=job_id))


@app.delete("/api/jobs/{job_id}")
def remove_job(job_id: str):
    if not jobs.remove(job_id):
        raise HTTPException(409, "Stop the job before removing it.")
    return {"ok": True}


def _guard(kind: str) -> None:
    """One browser-driven Houzz job at a time: two on one IP get blocked."""
    if kind in ("houzz", "preflight") and (jobs.running("houzz") or jobs.running("preflight")):
        raise HTTPException(409, "A Houzz scrape or setup check is already running. "
                                 "Houzz blocks a second browser on the same connection, "
                                 "so wait for it to finish or stop it first.")
    if kind in ("merge", "daily") and (jobs.running("merge") or jobs.running("daily")):
        raise HTTPException(409, "The master list is being updated. Try again when that job finishes.")


class HouzzRequest(BaseModel):
    states: list[str] = Field(min_length=1)
    categories: list[str] = []          # empty = all
    max_cities: int = Field(25, ge=0)
    pages_per_city: int = Field(20, ge=1, le=100)
    max_listings: int = Field(0, ge=0)
    headful: bool = False
    block_abort: int = Field(5, ge=0)


@app.post("/api/houzz/scrape")
def houzz_scrape(req: HouzzRequest):
    _guard("houzz")
    bad = [s for s in req.states if s.lower() not in scraper.STATE_ABBR]
    if bad:
        raise HTTPException(400, f"Unknown state: {', '.join(bad)}")
    cats = [c for c in req.categories if c in scraper.CATEGORY_SLUGS]
    args = [str(HOUZZ_DIR / "scraper.py"), ",".join(req.states),
            "--out", str(HOUZZ_DATA / "houzz_leads.csv"),
            "--max-cities", str(req.max_cities),
            "--pages-per-city", str(req.pages_per_city),
            "--block-abort", str(req.block_abort)]
    if req.max_listings:
        args += ["--max-listings", str(req.max_listings)]
    if cats and len(cats) < len(CATEGORIES):
        args += ["--only", ";".join(cats)]
    if req.headful:
        args.append("--headful")
    outputs = [f"houzz/houzz_leads_{scraper.state_slug(s)}.csv" for s in req.states]
    scope = "all categories" if not cats or len(cats) == len(CATEGORIES) \
        else f"{len(cats)} categor{'y' if len(cats) == 1 else 'ies'}"
    title = f"Scrape {', '.join(req.states)} ({scope})"
    job = jobs.start(kind="houzz", title=title, args=args, cwd=HOUZZ_DATA,
                     outputs=outputs, meta={"states": req.states})
    return _view(job)


@app.post("/api/houzz/preflight")
def houzz_preflight():
    _guard("preflight")
    job = jobs.start(kind="preflight", title="Check Houzz setup",
                     args=[str(HOUZZ_DIR / "preflight.py")], cwd=HOUZZ_DIR)
    return _view(job)


class FileRequest(BaseModel):
    path: str


@app.post("/api/houzz/merge")
def houzz_merge(req: FileRequest):
    _guard("merge")
    src = safe_data_path(req.path)
    job = jobs.start(kind="merge", title=f"Add {src.name} to the master list",
                     args=[str(HOUZZ_DIR / "clean.py"), str(src),
                           "--master", "master_leads.csv"],
                     cwd=HOUZZ_DATA, outputs=["houzz/master_leads.csv"])
    return _view(job)


class DailyRequest(BaseModel):
    path: str = ""            # a scrape file; empty = the whole master list
    limit: int = Field(0, ge=0)
    dry_run: bool = False


@app.post("/api/houzz/send-list")
def houzz_send_list(req: DailyRequest):
    _guard("daily")
    args = [str(HOUZZ_DIR / "daily.py"), "--sent", "sent.csv",
            "--master", "master_leads.csv"]
    if req.path:
        src = safe_data_path(req.path)
        args += ["--from", str(src)]
        source = src.name
    else:
        if not (HOUZZ_DATA / "master_leads.csv").is_file():
            raise HTTPException(400, "There is no master list yet. Add a scrape to it first, "
                                     "or build the send list straight from a scrape file.")
        source = "the master list"
    if req.limit:
        args += ["--limit", str(req.limit)]
    today = date.today().isoformat()
    out = HOUZZ_DATA / f"send_all_{today}.csv"
    moved = None
    if req.dry_run:
        args.append("--dry-run")
        title, outputs = f"Count new leads in {source}", []
    else:
        # daily.py overwrites today's file, and the leads in it are already
        # marked as sent, so a second run the same day would lose them. Keep
        # the earlier file under the time it was made; if this run turns out
        # to have nothing new, _restore_send_list() puts it back.
        if out.exists():
            stamp = time.strftime("%H%M", time.localtime(out.stat().st_mtime))
            keep = HOUZZ_DATA / f"send_all_{today}_{stamp}.csv"
            n = 2
            while keep.exists():
                keep = HOUZZ_DATA / f"send_all_{today}_{stamp}_{n}.csv"
                n += 1
            out.rename(keep)
            moved = [out.name, keep.name]
        title, outputs = f"Build send list from {source}", [f"houzz/{out.name}"]
    job = jobs.start(kind="daily", title=title, args=args, cwd=HOUZZ_DATA,
                     outputs=outputs, meta={"moved": moved} if not req.dry_run else {})
    if job["status"] == "failed":       # never started, so no finish hook runs
        _restore_send_list(job)
    return _view(job)


@app.post("/api/emails/find")
async def emails_find(file: UploadFile | None = File(None), path: str = Form(""),
                      concurrency: int = Form(24), stealth: bool = Form(False),
                      sites: int = Form(0)):
    if file is not None and file.filename:
        data = await file.read()
        if len(data) > MAX_UPLOAD:
            raise HTTPException(413, "That file is over 64 MB. Split it and upload the parts.")
        safe = re.sub(r"[^A-Za-z0-9._ -]+", "_", os.path.basename(file.filename)) or "upload.csv"
        src = UPLOADS / f"{time.strftime('%Y%m%d-%H%M%S')}_{safe}"
        src.write_bytes(data)
    elif path:
        src = safe_data_path(path)
    else:
        raise HTTPException(400, "Choose a CSV of companies first.")

    # Check the columns now, so a wrong file fails here and not in the log.
    try:
        with open(src, newline="", encoding="utf-8-sig") as fh:
            reader = csv.DictReader(fh)
            sample = [r for _, r in zip(range(50), reader)]
            fields = reader.fieldnames
        _, url_col = batch_extract._detect_columns(fields, sample)
    except (OSError, UnicodeDecodeError, csv.Error) as exc:
        raise HTTPException(400, f"Couldn't read that file as a CSV: {exc}")
    if not fields or url_col is None:
        if file is not None and file.filename:
            src.unlink(missing_ok=True)
        raise HTTPException(400, "That CSV has no website column. Add a column named "
                                 "\"website\" or \"company_url\" holding each company's site.")

    stem = re.sub(r"^\d{8}-\d{6}_", "", src.stem)
    raw = EMAIL_DATA / f"{stem}_emails_{time.strftime('%m%d-%H%M')}.csv"
    clean = raw.with_name(raw.stem + "_clean.csv")
    final = raw.with_name(raw.stem + "_final.csv")
    rejected = raw.with_name(raw.stem + "_rejected.csv")
    job_id = jobs.new_id()
    args = [str(EMAIL_DIR / "extract_clean.py"), str(src), "-o", str(raw),
            "--concurrency", str(max(1, min(100, concurrency))),
            "--progress-file", str(jobs.job_dir(job_id) / "progress.json")]
    if sites:
        args += ["--sites", str(sites)]
    if not stealth:
        args.append("--no-stealth")
    total = count_rows(src) or 0
    n = min(total, sites) if sites else total
    title = f"Find emails for {src.name.split('_', 1)[-1] if src.parent == UPLOADS else src.name}"
    job = jobs.start(kind="emails", title=title, args=args, cwd=EMAIL_DATA,
                     outputs=[rel(final), rel(rejected), rel(clean), rel(raw)], meta={"sites": n},
                     job_id=job_id)
    return _view(job)


# --------------------------------------------------------------------------- #
# Meta + static
# --------------------------------------------------------------------------- #
async def _save_upload(file: UploadFile) -> Path:
    data = await file.read()
    if len(data) > MAX_UPLOAD:
        raise HTTPException(413, f"{file.filename} is over 64 MB. Split it and upload the parts.")
    safe = re.sub(r"[^A-Za-z0-9._ -]+", "_", os.path.basename(file.filename or "")) or "upload.csv"
    dest = UPLOADS / f"{time.strftime('%Y%m%d-%H%M%S')}_{safe}"
    n = 1
    while dest.exists():
        dest = dest.with_name(f"{dest.stem}_{n}{dest.suffix}"); n += 1
    dest.write_bytes(data)
    return dest


CONSOLIDATE_TYPES = (".csv", ".txt", ".xlsx", ".xlsm", ".tsv")


@app.post("/api/emails/consolidate")
async def emails_consolidate(files: list[UploadFile] = File([]), paths: list[str] = Form([]),
                             leads: list[str] = Form([]), exclude: list[str] = Form([]),
                             max_per_company: int = Form(0), allow_foreign: bool = Form(False),
                             check_dns: bool = Form(True)):
    inputs = [safe_data_path(p) for p in paths if p]
    for f in files:
        if not f.filename:
            continue
        if not f.filename.lower().endswith(CONSOLIDATE_TYPES):
            raise HTTPException(400, f"{f.filename}: use a .csv, .txt or .xlsx file.")
        inputs.append(await _save_upload(f))
    if not inputs:
        raise HTTPException(400, "Choose at least one email file, or upload one.")
    out = EMAIL_DATA / f"send_ready_{time.strftime('%Y-%m-%d_%H%M')}.csv"
    rejected = out.with_name(out.stem + "_rejected.csv")
    args = [str(EMAIL_DIR / "consolidate.py"), *map(str, inputs), "-o", str(out)]
    lead_paths = [str(safe_data_path(p)) for p in leads if p]
    excl_paths = [str(safe_data_path(p)) for p in exclude if p]
    if lead_paths:
        args += ["--leads", *lead_paths]
    if excl_paths:
        args += ["--exclude", *excl_paths]
    if max_per_company > 0:
        args += ["--max-per-company", str(max_per_company)]
    if allow_foreign:
        args.append("--allow-foreign")
    if not check_dns:
        args.append("--no-dns")
    title = f"Consolidate {len(inputs)} file{'s' if len(inputs) != 1 else ''}"
    job = jobs.start(kind="consolidate", title=title, args=args, cwd=EMAIL_DATA,
                     outputs=[rel(out), rel(rejected)], meta={"inputs": [p.name for p in inputs]})
    return _view(job)


@app.get("/api/meta")
def meta():
    return {
        "states": STATES,
        "categories": CATEGORIES,
        "playwright": importlib.util.find_spec("playwright") is not None,
        "scrapling": importlib.util.find_spec("scrapling") is not None,
        "today": date.today().isoformat(),
        "sent_today": (HOUZZ_DATA / f"send_all_{date.today().isoformat()}.csv").exists(),
    }


app.mount("/", StaticFiles(directory=STATIC, html=True), name="static")


def _free_port(host: str, start: int) -> int:
    for port in range(start, start + 20):
        with socket.socket() as s:
            try:
                s.bind((host, port))
                return port
            except OSError:
                continue
    return start


def main() -> None:
    import uvicorn

    host = os.environ.get("LEADDESK_HOST", "127.0.0.1")
    port = _free_port(host, int(os.environ.get("LEADDESK_PORT", "8765")))
    url = f"http://127.0.0.1:{port}"
    print(f"\n  Lead Desk is running at {url}")
    if host not in ("127.0.0.1", "localhost"):
        print(f"  Also on your network at http://{socket.gethostbyname(socket.gethostname())}:{port}")
    print("  Keep this window open while jobs run. Press Ctrl+C to quit.\n")
    if "--no-browser" not in sys.argv:
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host=host, port=port, log_level="warning")


if __name__ == "__main__":
    main()
