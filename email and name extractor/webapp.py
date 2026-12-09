"""Local / internal-network web UI for Email Extractor Pro (FastAPI).

Run it:
    python webapp.py
    # or:  python -m uvicorn webapp:app --host 0.0.0.0 --port 8000

Open http://<this-machine-ip>:8000 from any computer on the same network.
Upload a CSV (columns: company name + website/url in any common naming),
click Start, watch progress, and download the results.

Design for this deployment:
  * No authentication  -> intended for a trusted internal network only.
  * No database / no Redis  -> job state lives in memory; result files live in
    a per-job temp directory and are AUTO-DELETED on a TTL after the job finishes
    (JOB_TTL_SECONDS). The uploaded CSV is deleted immediately after crawling.
  * Multi-job  -> several teammates can run jobs at the same time.

Configuration via environment variables:
  EXTRACTOR_HOST (default 0.0.0.0), EXTRACTOR_PORT (default 8000),
  EXTRACTOR_JOB_TTL (seconds, default 1800).
"""
from __future__ import annotations

import asyncio
import csv
import os
import shutil
import tempfile
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Form, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

import batch_extract
import clean_emails

MAX_UPLOAD = 64 * 1024 * 1024  # 64 MB
JOB_TTL_SECONDS = int(os.environ.get("EXTRACTOR_JOB_TTL", "1800"))  # 30 min
SWEEP_EVERY = 120  # seconds between cleanup sweeps

# job_id -> state. In-memory only; nothing is persisted across a restart.
JOBS: dict[str, dict] = {}


def _new_job() -> tuple[str, dict]:
    job_id = uuid.uuid4().hex[:8]
    job = {
        "id": job_id, "status": "queued", "counters": {}, "error": None,
        "raw": None, "clean": None, "clean_stats": None,
        "started": time.time(), "finished": None, "dir": tempfile.mkdtemp(prefix="eep_"),
    }
    JOBS[job_id] = job
    return job_id, job


def _purge_job(job_id: str) -> None:
    job = JOBS.pop(job_id, None)
    if job and job.get("dir"):
        shutil.rmtree(job["dir"], ignore_errors=True)


async def _sweeper():
    """Delete result files + job state once a finished job's TTL elapses."""
    while True:
        await asyncio.sleep(SWEEP_EVERY)
        now = time.time()
        for jid in list(JOBS):
            j = JOBS.get(jid)
            if not j:
                continue
            fin = j.get("finished")
            if fin and (now - fin) > JOB_TTL_SECONDS:
                _purge_job(jid)
                print(f"[job {jid}] expired — files deleted", flush=True)


@asynccontextmanager
async def lifespan(app: FastAPI):
    task = asyncio.create_task(_sweeper())
    try:
        yield
    finally:
        task.cancel()
        for jid in list(JOBS):
            _purge_job(jid)


app = FastAPI(title="Email Extractor Pro", lifespan=lifespan)


async def _run_pipeline(job_id: str, input_csv: str, concurrency: int):
    job = JOBS.get(job_id)
    if not job:
        return
    raw_out = os.path.join(job["dir"], "raw.csv")
    clean_out = os.path.join(job["dir"], "clean.csv")
    t0 = time.time()

    def on_progress(counters: dict):
        job["counters"] = counters
        done, total = counters.get("done", 0), counters.get("total", 0)
        if total:
            pct = 100 * done / total
            bar = "#" * int(pct // 4) + "-" * (25 - int(pct // 4))
            print(f"\r  [job {job_id}] [{bar}] {done}/{total} ({pct:4.1f}%) | "
                  f"{counters.get('with_email', 0)} w/ email | "
                  f"{counters.get('emails', 0)} emails | {int(time.time()-t0)}s   ",
                  end="", flush=True)

    try:
        job["status"] = "extracting"
        print(f"\n[job {job_id}] crawling (concurrency {concurrency}) ...", flush=True)
        await batch_extract.run(input_csv, raw_out, None, concurrency,
                                progress_cb=on_progress)
        print(flush=True)
        job["raw"] = raw_out
        job["status"] = "cleaning"
        print(f"[job {job_id}] cleaning ...", flush=True)
        stats = await asyncio.to_thread(_clean_and_count, raw_out, clean_out)
        job["clean"] = clean_out
        job["clean_stats"] = stats
        job["status"] = "done"
        job["finished"] = time.time()
        print(f"[job {job_id}] DONE: {stats['unique']} unique emails, "
              f"{stats['companies']} companies ({int(time.time()-t0)}s). "
              f"Auto-deletes in {JOB_TTL_SECONDS//60} min.\n", flush=True)
    except Exception as exc:  # pragma: no cover
        job["status"] = "error"
        job["error"] = f"{type(exc).__name__}: {exc}"
        job["finished"] = time.time()
        print(f"\n[job {job_id}] ERROR: {job['error']}\n", flush=True)
    finally:
        # The uploaded CSV is no longer needed — delete it right away.
        try:
            os.remove(input_csv)
        except OSError:
            pass


def _clean_and_count(raw_out: str, clean_out: str) -> dict:
    clean_emails.run(raw_out, clean_out)
    rows = list(csv.DictReader(open(clean_out, newline="", encoding="utf-8-sig")))
    uniq = {r["email"].strip().lower() for r in rows if r.get("email")}
    companies = {r["company_name"] for r in rows if r.get("company_name")}
    named = sum(1 for r in rows if (r.get("name") or "").strip())
    return {"rows": len(rows), "unique": len(uniq),
            "companies": len(companies), "named": named}


PAGE = """
<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Email Extractor Pro</title>
<style>
  :root { color-scheme: light dark; }
  body { font-family: system-ui, sans-serif; max-width: 720px; margin: 40px auto;
         padding: 0 16px; line-height: 1.5; }
  h1 { margin-bottom: 4px; }
  .sub { color: #888; margin-top: 0; }
  .card { border: 1px solid #8884; border-radius: 12px; padding: 20px; margin: 18px 0; }
  label { font-weight: 600; display: block; margin-bottom: 6px; }
  input[type=file], input[type=number] { width: 100%; padding: 8px; box-sizing: border-box; }
  button { background: #0d9488; color: #fff; border: 0; padding: 10px 20px;
           border-radius: 8px; font-size: 15px; cursor: pointer; }
  button:disabled { opacity: .5; cursor: default; }
  .bar { height: 14px; background: #8883; border-radius: 7px; overflow: hidden; }
  .fill { height: 100%; width: 0; background: #0d9488; transition: width .4s; }
  .stat { display: inline-block; margin-right: 18px; }
  .big { font-size: 22px; font-weight: 700; }
  a.dl { display: inline-block; margin-right: 12px; margin-top: 10px; }
  .muted { color: #888; font-size: 13px; }
</style></head><body>
<h1>Email Extractor Pro</h1>
<p class="sub">Internal tool — upload a company CSV, get their emails and contact names. Results auto-delete after the job finishes.</p>

<div class="card" id="form-card">
  <form id="f">
    <label for="file">Company CSV (needs a name column + a website/url column)</label>
    <input type="file" id="file" name="file" accept=".csv" required>
    <p></p>
    <label for="concurrency">Concurrency (sites at once)</label>
    <input type="number" id="concurrency" name="concurrency" value="24" min="1" max="100">
    <p></p>
    <button type="submit" id="go">Start extraction</button>
  </form>
</div>

<div class="card" id="progress-card" style="display:none">
  <div id="phase" class="big">Starting…</div>
  <div class="bar"><div class="fill" id="fill"></div></div>
  <p>
    <span class="stat"><span class="big" id="done">0</span><br><span class="muted">of <span id="total">?</span> sites</span></span>
    <span class="stat"><span class="big" id="with">0</span><br><span class="muted">with emails</span></span>
    <span class="stat"><span class="big" id="emails">0</span><br><span class="muted">emails found</span></span>
    <span class="stat"><span class="big" id="names">0</span><br><span class="muted">names found</span></span>
  </p>
  <p class="muted" id="elapsed"></p>
</div>

<div class="card" id="done-card" style="display:none">
  <div class="big">Done ✓</div>
  <p id="summary"></p>
  <a class="dl" id="dl-clean" href="#"><button>Download clean list</button></a>
  <a class="dl" id="dl-raw" href="#"><button>Download raw results</button></a>
  <p class="muted" id="ttlnote"></p>
</div>

<div class="card" id="error-card" style="display:none; border-color:#d33">
  <div class="big">Error</div><p id="errmsg"></p>
</div>

<footer class="muted" style="text-align:center; margin-top:36px; border-top:1px solid #8882; padding-top:16px">
  Created by Musa Sarfraz
</footer>

<script>
const $ = id => document.getElementById(id);
let t0 = null, jobId = null;
$("f").addEventListener("submit", async (e) => {
  e.preventDefault();
  $("go").disabled = true;
  const fd = new FormData($("f"));
  const r = await fetch("/start", {method:"POST", body: fd});
  const j = await r.json();
  if (!r.ok) { showError(j.error || "upload failed"); return; }
  jobId = j.id;
  $("form-card").style.display = "none";
  $("progress-card").style.display = "block";
  t0 = Date.now();
  poll();
});
function showError(m){ $("error-card").style.display="block"; $("errmsg").textContent=m; $("go").disabled=false; }
function fmtTime(s){ const m=Math.floor(s/60), ss=s%60; return m+"m "+ss+"s"; }
async function poll(){
  const r = await fetch("/progress/" + jobId); const j = await r.json();
  if (!r.ok){ showError("job not found (it may have expired)"); return; }
  const c = j.counters || {};
  if (c.total){ $("total").textContent=c.total; $("fill").style.width=(100*(c.done||0)/c.total)+"%"; }
  $("done").textContent=c.done||0; $("with").textContent=c.with_email||0; $("emails").textContent=c.emails||0;
  $("names").textContent=c.names||0;
  $("phase").textContent = j.status==="extracting" ? "Crawling sites…" :
       j.status==="cleaning" ? "Cleaning results…" : j.status;
  if (t0) $("elapsed").textContent = "Elapsed: " + fmtTime(Math.floor((Date.now()-t0)/1000));
  if (j.status==="done"){
    $("progress-card").style.display="none"; $("done-card").style.display="block";
    const s=j.clean_stats||{};
    $("summary").innerHTML = `<b>${s.unique||0}</b> unique emails across <b>${s.companies||0}</b> companies (${s.rows||0} rows), <b>${s.named||0}</b> with a person name.`;
    $("dl-clean").href="/download/"+jobId+"/clean"; $("dl-raw").href="/download/"+jobId+"/raw";
    $("ttlnote").textContent = "These files auto-delete from the server after " + (j.ttl_min||30) + " minutes.";
    return;
  }
  if (j.status==="error"){ $("progress-card").style.display="none"; showError(j.error); return; }
  setTimeout(poll, 1000);
}
</script>
</body></html>
"""


@app.get("/", response_class=HTMLResponse)
async def index():
    return PAGE


@app.post("/start")
async def start(file: UploadFile, concurrency: int = Form(24)):
    if not file or not file.filename:
        return JSONResponse({"error": "No file uploaded."}, status_code=400)
    data = await file.read()
    if len(data) > MAX_UPLOAD:
        return JSONResponse({"error": "File too large (max 64 MB)."}, status_code=413)

    concurrency = max(1, min(100, int(concurrency)))
    job_id, job = _new_job()
    safe_name = os.path.basename(file.filename).replace("\\", "_").replace("/", "_")
    saved = os.path.join(job["dir"], f"input_{safe_name}")
    with open(saved, "wb") as fh:
        fh.write(data)

    asyncio.create_task(_run_pipeline(job_id, saved, concurrency))
    return {"ok": True, "id": job_id}


@app.get("/progress/{job_id}")
async def progress(job_id: str):
    job = JOBS.get(job_id)
    if not job:
        return JSONResponse({"error": "Job not found."}, status_code=404)
    out = {k: job[k] for k in ("id", "status", "counters", "error", "clean_stats")}
    out["ttl_min"] = JOB_TTL_SECONDS // 60
    return out


@app.get("/download/{job_id}/{which}")
async def download(job_id: str, which: str):
    job = JOBS.get(job_id)
    if not job:
        return JSONResponse({"error": "Job not found or expired."}, status_code=404)
    path = job.get("clean") if which == "clean" else job.get("raw")
    if not path or not os.path.isfile(path):
        return JSONResponse({"error": "Not ready."}, status_code=404)
    name = "emails_clean.csv" if which == "clean" else "emails_raw.csv"
    return FileResponse(path, media_type="text/csv", filename=name)


if __name__ == "__main__":
    import socket

    import uvicorn

    host = os.environ.get("EXTRACTOR_HOST", "0.0.0.0")
    port = int(os.environ.get("EXTRACTOR_PORT", "8000"))
    # Show the LAN address so teammates know where to connect.
    try:
        ip = socket.gethostbyname(socket.gethostname())
    except OSError:
        ip = "127.0.0.1"
    print(f"\n  Email Extractor Pro — internal UI")
    print(f"  This machine:  http://127.0.0.1:{port}")
    print(f"  On network:    http://{ip}:{port}")
    print(f"  Results auto-delete {JOB_TTL_SECONDS // 60} min after each job.\n")
    uvicorn.run(app, host=host, port=port, log_level="warning")
