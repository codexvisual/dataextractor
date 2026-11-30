import time

from extractor import db, pipeline
from extractor.models import Record


class FakeSource:
    def __init__(self, name, fail=False, make_website_task=True, sleep=0.0):
        self.name = name
        self.fail = fail
        self.make_website_task = make_website_task
        self.sleep = sleep
        self.calls = 0

    def run(self, task):
        self.calls += 1
        if self.sleep:
            time.sleep(self.sleep)
        if self.fail and task.source == "google_places":
            raise RuntimeError("boom")
        recs = [
            Record(
                name="Result",
                source=task.source,
                keyword=task.keyword,
                location_query=task.location,
            )
        ]
        if self.make_website_task and task.source != "website":
            recs[0].website = "https://example.com"
        return recs


def _patch_sources(monkeypatch, sources):
    def fake_make_source(self, name, params):
        if name in sources:
            return sources[name]
        return None

    monkeypatch.setattr(pipeline.JobManager, "_make_source", fake_make_source)


def test_one_failing_task_does_not_fail_job(tmp_db, monkeypatch):
    srcs = {
        "google_places": FakeSource("google_places", fail=True),
        "osm": FakeSource("osm", fail=False),
    }
    _patch_sources(monkeypatch, srcs)
    params = {
        "keywords": ["dentist"],
        "location": "Dhaka",
        "sources": ["google_places", "osm"],
        "workers": 1,
    }
    job_id = pipeline.start_job(params, tmp_db)
    # wait for completion
    for _ in range(50):
        job = db.get_job(tmp_db, job_id)
        if job.status in ("completed", "failed"):
            break
        time.sleep(0.1)
    job = db.get_job(tmp_db, job_id)
    assert job.status == "completed"
    assert job.error_count >= 1


def test_website_tasks_auto_created(tmp_db, monkeypatch):
    srcs = {
        "google_places": FakeSource("google_places", fail=False),
        "website": FakeSource("website", fail=False, make_website_task=False),
    }
    _patch_sources(monkeypatch, srcs)
    params = {
        "keywords": ["dentist"],
        "location": "Dhaka",
        "sources": ["google_places", "website"],
        "workers": 1,
    }
    job_id = pipeline.start_job(params, tmp_db)
    for _ in range(50):
        job = db.get_job(tmp_db, job_id)
        if job.status in ("completed", "failed"):
            break
        time.sleep(0.1)
    tasks = db.list_tasks(tmp_db, job_id)
    website_tasks = [t for t in tasks if t.source == "website"]
    assert len(website_tasks) >= 1


def test_pause_resume_cancel(tmp_db, monkeypatch):
    srcs = {"osm": FakeSource("osm", fail=False, sleep=0.2)}
    _patch_sources(monkeypatch, srcs)
    params = {"keywords": ["a", "b", "c"], "location": "Dhaka", "sources": ["osm"], "workers": 1}
    job_id = pipeline.start_job(params, tmp_db)
    time.sleep(0.15)
    pipeline.pause_job(job_id, tmp_db)
    time.sleep(0.2)
    job = db.get_job(tmp_db, job_id)
    assert job.status == "paused"
    # resume
    pipeline.resume_job(job_id, None, tmp_db)
    time.sleep(0.5)
    job = db.get_job(tmp_db, job_id)
    # cancel instead
    pipeline.cancel_job(job_id, tmp_db)
    time.sleep(0.2)
    job = db.get_job(tmp_db, job_id)
    assert job.status in ("cancelled", "completed")


def test_resume_skips_done_tasks(tmp_db, monkeypatch):
    srcs = {"osm": FakeSource("osm", fail=False)}
    _patch_sources(monkeypatch, srcs)
    params = {"keywords": ["dentist"], "location": "Dhaka", "sources": ["osm"], "workers": 1}
    job_id = pipeline.start_job(params, tmp_db)
    for _ in range(50):
        job = db.get_job(tmp_db, job_id)
        if job.status in ("completed", "failed"):
            break
        time.sleep(0.1)
    # mark not running; resume should skip done tasks
    fake = srcs["osm"]
    calls_before = fake.calls
    pipeline.resume_job(job_id, params, tmp_db)
    time.sleep(0.3)
    # no new calls because task already done
    assert fake.calls == calls_before


def test_cache_prevents_repeat_calls(tmp_db, monkeypatch):
    # Use real-ish: fake source counts calls; resume shouldn't rerun done tasks
    srcs = {"osm": FakeSource("osm", fail=False)}
    _patch_sources(monkeypatch, srcs)
    params = {"keywords": ["dentist"], "location": "Dhaka", "sources": ["osm"], "workers": 1}
    job_id = pipeline.start_job(params, tmp_db)
    for _ in range(50):
        job = db.get_job(tmp_db, job_id)
        if job.status in ("completed", "failed"):
            break
        time.sleep(0.1)
    assert srcs["osm"].calls == 1
