"""Background analysis jobs: one at a time (a local model uses the whole CPU).

A job prepares the page images, then asks the model page by page. Its state
(per page: phase, output tokens, seconds) is polled by the UI; pages whose
stored answer was made for the same input are skipped (cached) unless the
user asks again. Cancelling stops after the current token.
"""

from __future__ import annotations

import threading
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path

from . import engine, ollama
from .prepare import prepare


@dataclass
class PageJob:
    number: int
    phase: str = "queued"  # queued | preparing | reading | writing | done | cached | failed | cancelled
    tokens: int = 0
    started: float | None = None
    finished: float | None = None
    error: str | None = None
    regions: int | None = None

    def dump(self, now: float) -> dict:
        return {
            "number": self.number,
            "phase": self.phase,
            "tokens": self.tokens,
            "seconds": round((self.finished or now) - self.started, 1) if self.started else 0.0,
            "error": self.error,
            "regions": self.regions,
        }


@dataclass
class Job:
    document_id: str
    model: str
    pages: list[PageJob]
    force: bool = False
    state: str = "running"  # running | done | failed | cancelled
    error: str | None = None
    started: float = field(default_factory=time.time)
    finished: float | None = None
    cancel: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None

    def dump(self) -> dict:
        now = time.time()
        done = [p for p in self.pages if p.phase == "done" and p.started and p.finished]
        per_page = sum(p.finished - p.started for p in done) / len(done) if done else sum(engine.timing_hint().values())
        left = [p for p in self.pages if p.phase in ("queued", "preparing", "reading", "writing")]
        eta = 0.0
        for p in left:
            spent = now - p.started if p.started else 0.0
            eta += max(5.0, per_page - spent)
        return {
            "document_id": self.document_id,
            "model": self.model,
            "state": self.state,
            "error": self.error,
            "elapsed": round((self.finished or now) - self.started, 1),
            "eta_seconds": round(eta) if self.state == "running" else 0,
            "seconds_per_page": round(per_page),
            "pages": [p.dump(now) for p in self.pages],
        }


_lock = threading.Lock()
_jobs: dict[str, Job] = {}  # document id -> latest job


def current(document_id: str) -> Job | None:
    return _jobs.get(document_id)


def running() -> Job | None:
    with _lock:
        return next((j for j in _jobs.values() if j.state == "running"), None)


class Busy(RuntimeError):
    pass


def start(document_id: str, doc_dir: Path, extraction_dir: Path, model: str, pages: list[int], force: bool = False, family: str = "") -> Job:
    with _lock:
        other = next((j for j in _jobs.values() if j.state == "running"), None)
        if other is not None:
            raise Busy(f"An analysis is already running ({other.model}, document {other.document_id[:8]}). Wait for it or cancel it first.")
        job = Job(document_id, model, [PageJob(n) for n in pages], force)
        _jobs[document_id] = job
    job.thread = threading.Thread(target=_run, args=(job, doc_dir, extraction_dir, family), daemon=True, name=f"ai-{document_id[:8]}")
    job.thread.start()
    return job


def cancel(document_id: str) -> bool:
    job = _jobs.get(document_id)
    if job is None or job.state != "running":
        return False
    job.cancel.set()
    return True


def _run(job: Job, doc_dir: Path, extraction_dir: Path, family: str) -> None:
    try:
        for p in job.pages:
            p.phase = "preparing"
        numbers = [p.number for p in job.pages]
        P = prepare(extraction_dir, pages=numbers)
        for p in job.pages:
            p.phase = "queued"
        for p in job.pages:
            if job.cancel.is_set():
                p.phase = "cancelled"
                continue
            pin = P.pages[p.number - 1]
            rec = engine.load_record(doc_dir, p.number)
            if not job.force and rec and rec.get("key") == pin.key(job.model) and rec.get("regions"):
                p.phase, p.regions = "cached", len(rec["regions"])
                continue
            p.started = time.time()
            p.phase = "reading"  # loading the model and reading the image (no output yet)

            def progress(phase: str, n: int, p=p) -> None:
                if phase == "writing":
                    p.phase, p.tokens = "writing", n

            try:
                rec = engine.analyze_page(doc_dir, pin, job.model, family, progress, job.cancel)
                p.phase, p.regions = "done", len(rec["regions"])
                if not rec["regions"]:
                    p.phase, p.error = "failed", "The model's answer has no regions in the expected format."
            except ollama.Cancelled:
                p.phase = "cancelled"
            except Exception as exc:  # one page failing does not stop the others
                p.phase, p.error = "failed", f"{type(exc).__name__}: {exc}"
            finally:
                p.finished = time.time()
        job.state = "cancelled" if job.cancel.is_set() else "done"
    except Exception as exc:
        job.state, job.error = "failed", f"{type(exc).__name__}: {exc}"
        traceback.print_exc()
        for p in job.pages:
            if p.phase not in ("done", "cached", "failed"):
                p.phase = "failed"
    finally:
        job.finished = time.time()
