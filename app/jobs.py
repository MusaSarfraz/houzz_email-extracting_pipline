"""Background job runner for the control panel.

Every tool (Houzz scraper, master merge, daily send list, email finder) runs as
its own Python *process*, never inside the web server. That keeps a crash or a
`sys.exit` in a tool from taking the server down, lets several email jobs run
side by side without sharing state, and makes "Stop" a clean process kill.

Each job lives in data/jobs/<id>/:
    job.json   what was run, its status, and the files it produces
    log.txt    everything the process printed (stdout + stderr)
Job history therefore survives a restart of the app. A job that was still
running when the app stopped is marked "interrupted" and can be resumed: both
the scraper and the email finder pick up where they left off when re-run
with the same output paths.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
JOBS_DIR = DATA / "jobs"

ACTIVE = ("running", "stopping")


class JobManager:
    def __init__(self) -> None:
        JOBS_DIR.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._procs: dict[str, subprocess.Popen] = {}
        self.jobs: dict[str, dict] = {}
        self.on_finish: list = []      # callbacks(job) run when a job ends
        self._load()

    # ---- persistence ---------------------------------------------------
    def _load(self) -> None:
        for d in JOBS_DIR.iterdir():
            f = d / "job.json"
            if not f.is_file():
                continue
            try:
                job = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if job.get("status") in ACTIVE:
                # The app stopped while this was running; its process is gone
                # (or orphaned). Offer a resume instead of pretending it runs.
                job["status"] = "interrupted"
                job["finished"] = job.get("finished") or time.time()
                self._save(job)
            self.jobs[job["id"]] = job

    def _save(self, job: dict) -> None:
        d = JOBS_DIR / job["id"]
        d.mkdir(parents=True, exist_ok=True)
        tmp = d / "job.json.tmp"
        tmp.write_text(json.dumps(job, indent=2), encoding="utf-8")
        os.replace(tmp, d / "job.json")

    # ---- queries -------------------------------------------------------
    def list(self) -> list[dict]:
        return sorted(self.jobs.values(), key=lambda j: j["created"], reverse=True)

    def get(self, job_id: str) -> dict | None:
        return self.jobs.get(job_id)

    def running(self, kind: str) -> list[dict]:
        return [j for j in self.jobs.values()
                if j["kind"] == kind and j["status"] in ACTIVE]

    def log_path(self, job_id: str) -> Path:
        return JOBS_DIR / job_id / "log.txt"

    def job_dir(self, job_id: str) -> Path:
        return JOBS_DIR / job_id

    def tail(self, job_id: str, lines: int = 200) -> str:
        p = self.log_path(job_id)
        if not p.is_file():
            return ""
        with open(p, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - 256_000))
            data = fh.read().decode("utf-8", "replace")
        # A scraper progress line may use \r; show the latest state of each line.
        out = [ln.rsplit("\r", 1)[-1] for ln in data.splitlines()]
        return "\n".join(out[-lines:])

    # ---- lifecycle -----------------------------------------------------
    def new_id(self) -> str:
        return time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]

    def start(self, *, kind: str, title: str, args: list[str], cwd: Path,
              outputs: list[str] | None = None, meta: dict | None = None,
              job_id: str | None = None) -> dict:
        """Create (or re-run) a job and launch its process.

        `args` are the script and its arguments, run with this same Python.
        `outputs` are data-relative paths the job writes, shown as downloads.
        """
        job_id = job_id or self.new_id()
        job = self.jobs.get(job_id) or {
            "id": job_id, "kind": kind, "title": title, "args": args,
            "cwd": str(cwd), "outputs": outputs or [], "meta": meta or {},
            "created": time.time(), "runs": 0,
        }
        job.update(status="running", started=time.time(), finished=None,
                   exit_code=None, error=None, pid=None)
        job["runs"] = job.get("runs", 0) + 1
        self.jobs[job_id] = job

        Path(cwd).mkdir(parents=True, exist_ok=True)
        log = open(self._mk_log(job_id), "ab")
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        log.write(f"\n=== run {job['runs']} started {stamp} ===\n".encode())
        log.flush()

        env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
        kwargs: dict = {}
        if os.name == "nt":
            kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            kwargs["start_new_session"] = True
        try:
            proc = subprocess.Popen(
                [sys.executable, "-u", *args], cwd=str(cwd), env=env,
                stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                **kwargs)
        except OSError as exc:
            log.close()
            job.update(status="failed", error=f"Could not start: {exc}",
                       finished=time.time())
            self._save(job)
            return job
        job["pid"] = proc.pid
        self._procs[job_id] = proc
        self._save(job)
        threading.Thread(target=self._watch, args=(job_id, proc, log),
                         daemon=True).start()
        return job

    def _mk_log(self, job_id: str) -> Path:
        (JOBS_DIR / job_id).mkdir(parents=True, exist_ok=True)
        return self.log_path(job_id)

    def _watch(self, job_id: str, proc: subprocess.Popen, log) -> None:
        code = proc.wait()
        log.close()
        with self._lock:
            job = self.jobs.get(job_id)
            self._procs.pop(job_id, None)
            if not job:
                return
            job["exit_code"] = code
            job["finished"] = time.time()
            if job["status"] == "stopping":
                job["status"] = "stopped"
            elif code == 0:
                job["status"] = "done"
            else:
                job["status"] = "failed"
                job["error"] = self._last_error_line(job_id) or f"Exited with code {code}."
            self._save(job)
        for hook in self.on_finish:
            try:
                hook(job)
            except Exception:
                pass

    def _last_error_line(self, job_id: str) -> str:
        """The most useful line of a failed run's log, for the job card."""
        lines = [ln.strip() for ln in self.tail(job_id, 60).splitlines() if ln.strip()]
        for ln in reversed(lines):
            if ln.startswith("==="):
                break
            low = ln.lower()
            if any(k in low for k in ("error", "exception", "could not", "not found",
                                      "failed", "refus", "unknown")):
                return ln[:300]
        return lines[-1][:300] if lines and not lines[-1].startswith("===") else ""

    def stop(self, job_id: str) -> bool:
        job = self.jobs.get(job_id)
        proc = self._procs.get(job_id)
        if not job or not proc or proc.poll() is not None:
            return False
        job["status"] = "stopping"
        self._save(job)
        if os.name == "nt":
            # /T takes the whole tree: the scraper's Chromium and the email
            # finder's parse-worker processes go with it.
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                           capture_output=True)
        else:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except OSError:
                proc.terminate()
        return True

    def remove(self, job_id: str) -> bool:
        """Forget a finished job (its log and record). Output files are kept."""
        job = self.jobs.get(job_id)
        if not job or job["status"] in ACTIVE:
            return False
        self.jobs.pop(job_id, None)
        d = JOBS_DIR / job_id
        for f in d.glob("*"):
            try:
                f.unlink()
            except OSError:
                pass
        try:
            d.rmdir()
        except OSError:
            pass
        return True

    def stop_all(self) -> None:
        for jid in list(self._procs):
            self.stop(jid)
