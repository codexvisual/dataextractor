"""SQLite persistence layer."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Any

from .config import settings
from .models import Job, Record, Task


def _db_path(db_path: str | None = None) -> str:
    return db_path or settings.db_path


def _ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.commit()


def get_conn(db_path: str | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(_db_path(db_path), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    _ensure_schema(conn)
    return conn


SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL,
    params_json TEXT NOT NULL,
    total_tasks INTEGER NOT NULL DEFAULT 0,
    done_tasks INTEGER NOT NULL DEFAULT 0,
    error_count INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER NOT NULL,
    source TEXT NOT NULL,
    keyword TEXT NOT NULL,
    location TEXT NOT NULL,
    page_token TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    url TEXT,
    domain TEXT,
    FOREIGN KEY(job_id) REFERENCES jobs(id)
);
CREATE TABLE IF NOT EXISTS records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER NOT NULL,
    dedupe_key TEXT NOT NULL,
    name TEXT, category TEXT, address TEXT, city TEXT, country TEXT,
    phone TEXT, phone_e164 TEXT, email TEXT, website TEXT, google_maps_url TEXT,
    rating REAL, rating_count INTEGER, latitude REAL, longitude REAL,
    facebook TEXT, instagram TEXT, linkedin TEXT, twitter_x TEXT, youtube TEXT,
    tiktok TEXT, whatsapp TEXT, source TEXT, keyword TEXT, location_query TEXT,
    scraped_at TEXT, raw_json TEXT,
    FOREIGN KEY(job_id) REFERENCES jobs(id)
);
CREATE TABLE IF NOT EXISTS cache (
    key TEXT PRIMARY KEY,
    response_json TEXT NOT NULL,
    fetched_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS usage (
    date TEXT NOT NULL,
    source TEXT NOT NULL,
    request_count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(date, source)
);
"""


def init_db(db_path: str | None = None) -> None:
    conn = get_conn(db_path)
    try:
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()


def create_job(db_path: str | None, params: dict[str, Any]) -> int:
    init_db(db_path)
    conn = get_conn(db_path)
    try:
        cur = conn.execute(
            "INSERT INTO jobs(created_at,status,params_json,total_tasks,done_tasks,error_count) VALUES(?,?,?,?,?,?)",
            (datetime.now(UTC).isoformat(), "pending", json.dumps(params), 0, 0, 0),
        )
        conn.commit()
        return int(cur.lastrowid or 0)
    finally:
        conn.close()


def get_job(db_path: str | None, job_id: int) -> Job | None:
    conn = get_conn(db_path)
    try:
        row = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if row is None:
            return None
        return Job(
            id=row["id"],
            created_at=row["created_at"],
            status=row["status"],
            params=json.loads(row["params_json"]),
            total_tasks=row["total_tasks"],
            done_tasks=row["done_tasks"],
            error_count=row["error_count"],
        )
    finally:
        conn.close()


def list_jobs(db_path: str | None) -> list[Job]:
    conn = get_conn(db_path)
    try:
        rows = conn.execute("SELECT * FROM jobs ORDER BY id DESC").fetchall()
        return [
            Job(
                id=r["id"],
                created_at=r["created_at"],
                status=r["status"],
                params=json.loads(r["params_json"]),
                total_tasks=r["total_tasks"],
                done_tasks=r["done_tasks"],
                error_count=r["error_count"],
            )
            for r in rows
        ]
    finally:
        conn.close()


def update_job(db_path: str | None, job_id: int, **fields: Any) -> None:
    if not fields:
        return
    cols: list[str] = []
    vals: list[Any] = []
    for k, v in fields.items():
        if k == "params":
            cols.append("params_json=?")
            vals.append(json.dumps(v))
        elif k == "status":
            cols.append("status=?")
            vals.append(v)
        elif k == "total_tasks":
            cols.append("total_tasks=?")
            vals.append(v)
        elif k == "done_tasks":
            cols.append("done_tasks=?")
            vals.append(v)
        elif k == "error_count":
            cols.append("error_count=?")
            vals.append(v)
        else:
            raise ValueError(f"unknown field {k}")
    vals.append(job_id)
    conn = get_conn(db_path)
    try:
        conn.execute(f"UPDATE jobs SET {', '.join(cols)} WHERE id=?", vals)
        conn.commit()
    finally:
        conn.close()


def delete_job(db_path: str | None, job_id: int) -> None:
    conn = get_conn(db_path)
    try:
        conn.execute("DELETE FROM records WHERE job_id=?", (job_id,))
        conn.execute("DELETE FROM tasks WHERE job_id=?", (job_id,))
        conn.execute("DELETE FROM jobs WHERE id=?", (job_id,))
        conn.commit()
    finally:
        conn.close()


def create_task(db_path: str | None, task: Task) -> int:
    init_db(db_path)
    conn = get_conn(db_path)
    try:
        cur = conn.execute(
            """INSERT INTO tasks(job_id,source,keyword,location,page_token,status,attempts,last_error,updated_at,url,domain)
               VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (
                task.job_id,
                task.source,
                task.keyword,
                task.location,
                task.page_token,
                task.status,
                task.attempts,
                task.last_error,
                task.updated_at or datetime.now(UTC).isoformat(),
                task.url,
                task.domain,
            ),
        )
        conn.commit()
        return int(cur.lastrowid or 0)
    finally:
        conn.close()


def list_tasks(db_path: str | None, job_id: int, status: str | None = None) -> list[Task]:
    conn = get_conn(db_path)
    try:
        if status:
            rows = conn.execute(
                "SELECT * FROM tasks WHERE job_id=? AND status=?", (job_id, status)
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM tasks WHERE job_id=?", (job_id,)).fetchall()
        return [_row_to_task(r) for r in rows]
    finally:
        conn.close()


def _row_to_task(r: sqlite3.Row) -> Task:
    return Task(
        id=r["id"],
        job_id=r["job_id"],
        source=r["source"],
        keyword=r["keyword"],
        location=r["location"],
        page_token=r["page_token"],
        status=r["status"],
        attempts=r["attempts"],
        last_error=r["last_error"],
        updated_at=r["updated_at"],
        url=r["url"],
        domain=r["domain"],
    )


def update_task(db_path: str | None, task_id: int, **fields: Any) -> None:
    if not fields:
        return
    allowed = {"status", "attempts", "last_error", "page_token", "updated_at", "url", "domain"}
    cols: list[str] = []
    vals: list[Any] = []
    for k, v in fields.items():
        if k not in allowed:
            raise ValueError(f"unknown field {k}")
        cols.append(f"{k}=?")
        vals.append(v)
    if "updated_at" not in fields:
        cols.append("updated_at=?")
        vals.append(datetime.now(UTC).isoformat())
    vals.append(task_id)
    conn = get_conn(db_path)
    try:
        conn.execute(f"UPDATE tasks SET {', '.join(cols)} WHERE id=?", vals)
        conn.commit()
    finally:
        conn.close()


def insert_record(db_path: str | None, job_id: int, record: Record, dedupe_key: str) -> int:
    init_db(db_path)
    conn = get_conn(db_path)
    try:
        cur = conn.execute(
            """INSERT INTO records(job_id,dedupe_key,name,category,address,city,country,phone,phone_e164,email,website,
               google_maps_url,rating,rating_count,latitude,longitude,facebook,instagram,linkedin,twitter_x,youtube,tiktok,
               whatsapp,source,keyword,location_query,scraped_at,raw_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                job_id,
                dedupe_key,
                record.name,
                record.category,
                record.address,
                record.city,
                record.country,
                record.phone,
                record.phone_e164,
                record.email,
                record.website,
                record.google_maps_url,
                record.rating,
                record.rating_count,
                record.latitude,
                record.longitude,
                record.facebook,
                record.instagram,
                record.linkedin,
                record.twitter_x,
                record.youtube,
                record.tiktok,
                record.whatsapp,
                record.source,
                record.keyword,
                record.location_query,
                record.scraped_at,
                json.dumps(record.raw, ensure_ascii=False),
            ),
        )
        conn.commit()
        return int(cur.lastrowid or 0)
    finally:
        conn.close()


def list_records(db_path: str | None, job_id: int) -> list[Record]:
    conn = get_conn(db_path)
    try:
        rows = conn.execute("SELECT * FROM records WHERE job_id=?", (job_id,)).fetchall()
        out = []
        for r in rows:
            rec = Record(
                name=r["name"] or "",
                category=r["category"] or "",
                address=r["address"] or "",
                city=r["city"] or "",
                country=r["country"] or "",
                phone=r["phone"] or "",
                phone_e164=r["phone_e164"] or "",
                email=r["email"] or "",
                website=r["website"] or "",
                google_maps_url=r["google_maps_url"] or "",
                rating=r["rating"],
                rating_count=r["rating_count"],
                latitude=r["latitude"],
                longitude=r["longitude"],
                facebook=r["facebook"] or "",
                instagram=r["instagram"] or "",
                linkedin=r["linkedin"] or "",
                twitter_x=r["twitter_x"] or "",
                youtube=r["youtube"] or "",
                tiktok=r["tiktok"] or "",
                whatsapp=r["whatsapp"] or "",
                source=r["source"] or "",
                keyword=r["keyword"] or "",
                location_query=r["location_query"] or "",
                scraped_at=r["scraped_at"] or "",
                raw=json.loads(r["raw_json"]) if r["raw_json"] else {},
            )
            out.append(rec)
        return out
    finally:
        conn.close()


def count_records(db_path: str | None, job_id: int) -> int:
    conn = get_conn(db_path)
    try:
        row = conn.execute("SELECT COUNT(*) AS c FROM records WHERE job_id=?", (job_id,)).fetchone()
        return int(row["c"])
    finally:
        conn.close()


def delete_records_for_job(db_path: str | None, job_id: int) -> None:
    conn = get_conn(db_path)
    try:
        conn.execute("DELETE FROM records WHERE job_id=?", (job_id,))
        conn.commit()
    finally:
        conn.close()


def cache_get(db_path: str | None, key: str, ttl_days: int = 7) -> Any | None:
    conn = get_conn(db_path)
    try:
        row = conn.execute(
            "SELECT response_json,fetched_at FROM cache WHERE key=?", (key,)
        ).fetchone()
        if row is None:
            return None
        fetched = datetime.fromisoformat(row["fetched_at"])
        if fetched.tzinfo is None:
            fetched = fetched.replace(tzinfo=UTC)
        if datetime.now(UTC) - fetched > timedelta(days=ttl_days):
            return None
        return json.loads(row["response_json"])
    finally:
        conn.close()


def cache_set(db_path: str | None, key: str, value: Any) -> None:
    init_db(db_path)
    conn = get_conn(db_path)
    try:
        conn.execute(
            "INSERT OR REPLACE INTO cache(key,response_json,fetched_at) VALUES(?,?,?)",
            (key, json.dumps(value, ensure_ascii=False), datetime.now(UTC).isoformat()),
        )
        conn.commit()
    finally:
        conn.close()


def usage_get(db_path: str | None, date: str, source: str) -> int:
    conn = get_conn(db_path)
    try:
        row = conn.execute(
            "SELECT request_count FROM usage WHERE date=? AND source=?", (date, source)
        ).fetchone()
        return int(row["request_count"]) if row else 0
    finally:
        conn.close()


def usage_increment(db_path: str | None, date: str, source: str, count: int = 1) -> int:
    init_db(db_path)
    conn = get_conn(db_path)
    try:
        conn.execute(
            "INSERT INTO usage(date,source,request_count) VALUES(?,?,?) "
            "ON CONFLICT(date,source) DO UPDATE SET request_count=request_count+?",
            (date, source, count, count),
        )
        conn.commit()
        row = conn.execute(
            "SELECT request_count FROM usage WHERE date=? AND source=?", (date, source)
        ).fetchone()
        return int(row["request_count"])
    finally:
        conn.close()
