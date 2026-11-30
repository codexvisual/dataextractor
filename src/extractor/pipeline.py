"""Job pipeline: expansion, worker pool, pause/resume/cancel."""

from __future__ import annotations

import collections
import contextlib
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from .cleaning import dedupe_key
from .config import apply_preset, load_profile, settings
from .db import (
    count_records,
    create_job,
    create_task,
    get_job,
    list_tasks,
    update_job,
    update_task,
)
from .db import (
    list_jobs as db_list_jobs,
)
from .http import HttpClient
from .models import FatalJobError, Job, ProgressEvent, Task
from .ratelimit import RateLimiter
from .sources.google_places import GooglePlacesSource
from .sources.osm import OSMSource
from .sources.searxng import SearXNGSource
from .sources.website import WebsiteSource
from .sources.youtube import YouTubeSource

# Source name mapping
SOURCE_NAMES = {
    "google_places": "google_places",
    "osm": "osm",
    "website": "website",
    "web_search": "web_search",
    "youtube": "youtube",
}


class JobManager:
    def __init__(self, db_path: str | None = None) -> None:
        self.db_path = db_path or settings.db_path
        self._threads: dict[int, threading.Thread] = {}
        self._control: dict[int, dict[str, threading.Event]] = {}
        self._progress: dict[int, ProgressEvent] = {}
        self._lock = threading.RLock()
        self._limiter: RateLimiter | None = None
        self._http: HttpClient | None = None

    def _ensure_clients(self, params: dict[str, Any]) -> None:
        if self._http is None:
            self._http = HttpClient(
                user_agent_contact=params.get("user_agent_contact", settings.user_agent_contact),
                proxy=params.get("proxy"),
                timeout=settings.page_timeout_seconds,
            )
        if self._limiter is None:
            profile = load_profile("default")
            profile = apply_preset(profile, params.get("speed_preset", "Safe"))
            # apply user overrides
            for src, lim in list(profile.items()):
                # allow override rpm/jitter/daily
                overrides = params.get("limits", {}).get(src, {})
                if overrides:
                    from .config import SourceLimit

                    profile[src] = SourceLimit(
                        requests_per_minute=overrides.get(
                            "requests_per_minute", lim.requests_per_minute
                        ),
                        jitter_min=overrides.get("jitter_min", lim.jitter_min),
                        jitter_max=overrides.get("jitter_max", lim.jitter_max),
                        daily_cap=overrides.get("daily_cap", lim.daily_cap),
                        min_gap_seconds=overrides.get("min_gap_seconds", lim.min_gap_seconds),
                    )
            self._limiter = RateLimiter(profile=profile, db_path=self.db_path)

    def _make_source(self, name: str, params: dict[str, Any]) -> Any | None:
        assert self._http is not None and self._limiter is not None
        if name == "google_places":
            return GooglePlacesSource(
                http=self._http,
                limiter=self._limiter,
                api_key=params.get("google_api_key", ""),
                field_profile=params.get("google_field_profile", "Basic"),
                max_results_per_keyword=params.get("max_results_per_keyword", 60),
                db_path=self.db_path,
                cache_ttl_days=settings.cache_ttl_days,
                max_billable_requests=params.get(
                    "max_billable_requests_this_run", settings.max_billable_requests_this_run
                ),
            )
        if name == "osm":
            return OSMSource(
                http=self._http,
                limiter=self._limiter,
                db_path=self.db_path,
                cache_ttl_days=settings.cache_ttl_days,
                max_results=params.get("max_results_per_keyword", 60),
                region=params.get("default_region", settings.default_region),
            )
        if name == "website":
            return WebsiteSource(
                http=self._http,
                limiter=self._limiter,
                db_path=self.db_path,
                max_pages_per_domain=params.get(
                    "max_pages_per_domain", settings.max_pages_per_domain
                ),
                region=params.get("default_region", settings.default_region),
                user_agent_contact=params.get("user_agent_contact", settings.user_agent_contact),
            )
        if name == "web_search":
            base = params.get("searxng_url", settings.searxng_url)
            if not base:
                return None
            return SearXNGSource(
                http=self._http, limiter=self._limiter, base_url=base, db_path=self.db_path
            )
        if name == "youtube":
            if not params.get("youtube_api_key"):
                return None
            return YouTubeSource(
                http=self._http,
                limiter=self._limiter,
                api_key=params.get("youtube_api_key", ""),
                db_path=self.db_path,
                max_results=params.get("max_results_per_keyword", 25),
                daily_unit_cap=settings.youtube_daily_unit_cap,
            )
        return None

    def _expand_tasks(self, job_id: int, params: dict[str, Any]) -> list[Task]:
        keywords = [k.strip() for k in params.get("keywords", []) if k.strip()]
        location = params.get("location", "")
        sources = params.get("sources", [])
        tasks: list[Task] = []
        for kw in keywords:
            for src in sources:
                if src == "website":
                    # website tasks created from results; but also user-pasted urls
                    for u in params.get("website_urls", []):
                        t = Task(
                            job_id=job_id,
                            source="website",
                            keyword=kw,
                            location=location,
                            url=u,
                            domain=None,
                        )
                        tid = create_task(self.db_path, t)
                        t.id = tid
                        tasks.append(t)
                    continue
                t = Task(job_id=job_id, source=src, keyword=kw, location=location)
                tid = create_task(self.db_path, t)
                t.id = tid
                tasks.append(t)
        update_job(self.db_path, job_id, total_tasks=len(tasks))
        return tasks

    def start_job(self, params: dict[str, Any]) -> int:
        self._ensure_clients(params)
        job_id = create_job(self.db_path, params)
        update_job(self.db_path, job_id, status="running")
        self._progress[job_id] = ProgressEvent(job_id=job_id, status="running")
        ctrl = {
            "pause": threading.Event(),
            "resume": threading.Event(),
            "cancel": threading.Event(),
        }
        ctrl["resume"].set()  # running
        self._control[job_id] = ctrl
        thread = threading.Thread(target=self._run_job, args=(job_id, params), daemon=True)
        self._threads[job_id] = thread
        thread.start()
        return job_id

    def resume_job(self, job_id: int, params: dict[str, Any] | None = None) -> None:
        job = get_job(self.db_path, job_id)
        if job is None:
            return
        if params is None:
            params = job.params
        self._ensure_clients(params)
        update_job(self.db_path, job_id, status="running")
        prog = self._progress.get(job_id) or ProgressEvent(job_id=job_id, status="running")
        prog.status = "running"
        self._progress[job_id] = prog
        ctrl = self._control.get(job_id)
        if ctrl is None:
            ctrl = {
                "pause": threading.Event(),
                "resume": threading.Event(),
                "cancel": threading.Event(),
            }
            ctrl["resume"].set()
            self._control[job_id] = ctrl
        else:
            ctrl["resume"].set()
            ctrl["pause"].clear()
        thread = threading.Thread(target=self._run_job, args=(job_id, params), daemon=True)
        self._threads[job_id] = thread
        thread.start()

    def pause_job(self, job_id: int) -> None:
        ctrl = self._control.get(job_id)
        if ctrl:
            ctrl["resume"].clear()
            ctrl["pause"].set()
        job = get_job(self.db_path, job_id)
        if job:
            update_job(self.db_path, job_id, status="paused")

    def cancel_job(self, job_id: int) -> None:
        ctrl = self._control.get(job_id)
        if ctrl:
            ctrl["cancel"].set()
            ctrl["resume"].set()
        job = get_job(self.db_path, job_id)
        if job:
            update_job(self.db_path, job_id, status="cancelled")

    def get_progress(self, job_id: int) -> ProgressEvent | None:
        return self._progress.get(job_id)

    def _run_job(self, job_id: int, params: dict[str, Any]) -> None:
        ctrl = self._control[job_id]
        prog = self._progress[job_id]
        # tasks
        tasks = list_tasks(self.db_path, job_id)
        if not tasks:
            tasks = self._expand_tasks(job_id, params)
        # pending queue
        pending = collections.deque([t for t in tasks if t.status in ("pending", "running")])
        # reset running to pending
        for t in pending:
            if t.status == "running":
                update_task(self.db_path, t.id or 0, status="pending")
        total = len(list_tasks(self.db_path, job_id))
        job = get_job(self.db_path, job_id)
        if job:
            update_job(self.db_path, job_id, total_tasks=total)
        prog.total_tasks = total

        queue_lock = threading.Lock()
        fatal_error: list[str] = []

        def process_one(task: Task) -> None:
            nonlocal fatal_error
            if ctrl["cancel"].is_set():
                return
            # pause wait
            ctrl["resume"].wait()
            if ctrl["cancel"].is_set():
                return
            update_task(self.db_path, task.id or 0, status="running")
            prog.current_source = task.source
            source = self._make_source(task.source, params)
            if source is None:
                update_task(self.db_path, task.id or 0, status="done", last_error="source disabled")
                self._bump_done(job_id, prog)
                return
            try:
                records = source.run(task)
            except FatalJobError as e:
                msg = str(e)
                fatal_error.append(msg)
                update_task(self.db_path, task.id or 0, status="failed", last_error=msg)
                self._bump_error(job_id)
                ctrl["cancel"].set()
                ctrl["resume"].set()
                return
            except Exception as e:
                from .config import redact_secrets

                msg = redact_secrets(str(e))
                update_task(self.db_path, task.id or 0, status="failed", last_error=msg)
                self._bump_error(job_id)
                # auto-pause after many errors
                j = get_job(self.db_path, job_id)
                if j and j.error_count >= 10:
                    self.pause_job(job_id)
                    prog.status = "paused"
                return
            # success
            if self._limiter is not None:
                with contextlib.suppress(Exception):
                    self._limiter.record_success(task.source)
            for rec in records:
                if not rec.keyword:
                    rec.keyword = task.keyword
                if not rec.location_query:
                    rec.location_query = task.location
                from .cleaning import normalize_record

                normalize_record(rec, params.get("default_region", settings.default_region))
                db_key = dedupe_key(rec)
                from .db import insert_record

                insert_record(self.db_path, job_id, rec, db_key)
            # auto-chain website tasks
            if task.source in (
                "google_places",
                "osm",
                "web_search",
                "youtube",
            ) and "website" in params.get("sources", []):
                for rec in records:
                    if rec.website:
                        domain = rec.website.split("//")[-1].split("/")[0]
                        new_task = Task(
                            job_id=job_id,
                            source="website",
                            keyword=task.keyword,
                            location=task.location,
                            url=rec.website,
                            domain=domain,
                        )
                        tid = create_task(self.db_path, new_task)
                        new_task.id = tid
                        with queue_lock:
                            pending.append(new_task)
            update_task(self.db_path, task.id or 0, status="done")
            self._bump_done(job_id, prog)
            prog.records_found = count_records(self.db_path, job_id)
            _job = get_job(self.db_path, job_id)
            if _job is not None:
                prog.done_tasks = _job.done_tasks
            total_now = len(list_tasks(self.db_path, job_id))
            if total_now > prog.total_tasks:
                prog.total_tasks = total_now
                j = get_job(self.db_path, job_id)
                if j:
                    update_job(self.db_path, job_id, total_tasks=total_now)

        workers = max(1, int(params.get("workers", settings.max_workers)))
        from concurrent.futures import FIRST_COMPLETED, wait

        running: set[Any] = set()
        with ThreadPoolExecutor(max_workers=workers) as executor:
            while True:
                if ctrl["cancel"].is_set():
                    break
                ctrl["resume"].wait()
                with queue_lock:
                    while len(running) < workers and pending:
                        task = pending.popleft()
                        fut = executor.submit(process_one, task)
                        running.add(fut)
                if not running and not pending:
                    break
                if running:
                    done, running = wait(running, return_when=FIRST_COMPLETED, timeout=0.1)
                    for f in done:
                        with contextlib.suppress(Exception):
                            f.result()
                else:
                    time.sleep(0.05)
        with queue_lock:
            remaining = list(pending)
            pending.clear()
        for t in remaining:
            if ctrl["cancel"].is_set():
                break
            ctrl["resume"].wait()
            process_one(t)

        # finalize
        if fatal_error:
            update_job(
                self.db_path,
                job_id,
                status="failed",
                error_count=getattr(get_job(self.db_path, job_id), "error_count", 0),
            )
            prog.status = "failed"
            if fatal_error:
                prog.errors = fatal_error
        else:
            job = get_job(self.db_path, job_id)
            if job and job.status not in ("cancelled", "paused"):
                if ctrl["cancel"].is_set():
                    update_job(self.db_path, job_id, status="cancelled")
                    prog.status = "cancelled"
                else:
                    update_job(self.db_path, job_id, status="completed")
                    prog.status = "completed"
        # mark remaining pending tasks cancelled if cancelled
        if ctrl["cancel"].is_set():
            for t in list_tasks(self.db_path, job_id):
                if t.status in ("pending", "running"):
                    update_task(self.db_path, t.id or 0, status="cancelled")

    def _bump_done(self, job_id: int, prog: ProgressEvent) -> None:
        job = get_job(self.db_path, job_id)
        if job is not None:
            update_job(self.db_path, job_id, done_tasks=job.done_tasks + 1)
            prog.done_tasks = job.done_tasks + 1

    def _bump_error(self, job_id: int) -> None:
        job = get_job(self.db_path, job_id)
        if job:
            update_job(self.db_path, job_id, error_count=job.error_count + 1)


# Singleton
_manager: JobManager | None = None


def get_manager(db_path: str | None = None) -> JobManager:
    global _manager
    if _manager is None or (db_path is not None and _manager.db_path != db_path):
        _manager = JobManager(db_path=db_path)
    return _manager


def start_job(params: dict[str, Any], db_path: str | None = None) -> int:
    return get_manager(db_path).start_job(params)


def resume_job(
    job_id: int, params: dict[str, Any] | None = None, db_path: str | None = None
) -> None:
    get_manager(db_path).resume_job(job_id, params)


def pause_job(job_id: int, db_path: str | None = None) -> None:
    get_manager(db_path).pause_job(job_id)


def cancel_job(job_id: int, db_path: str | None = None) -> None:
    get_manager(db_path).cancel_job(job_id)


def get_progress(job_id: int, db_path: str | None = None) -> ProgressEvent | None:
    return get_manager(db_path).get_progress(job_id)


def list_jobs(db_path: str | None = None) -> list[Job]:
    return db_list_jobs(db_path or settings.db_path)
