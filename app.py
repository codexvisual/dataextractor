"""Streamlit entry point."""

from __future__ import annotations

import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "src"))

import streamlit as st

from extractor import config, db, export, pipeline
from extractor.cleaning import deduplicate

st.set_page_config(page_title="Keyword Data Extractor", layout="wide", page_icon="🔎")

st.markdown(
    """
    <style>
    .main .block-container { padding-top: 1.5rem; padding-bottom: 2rem; max-width: 1400px; }
    .hero { background: linear-gradient(135deg, #0f172a 0%, #1e3a8a 100%); color: white; padding: 1.5rem 2rem; border-radius: 16px; margin-bottom: 1.5rem; }
    .hero h1 { margin: 0; font-size: 2rem; }
    .hero p { margin: 0.25rem 0 0; opacity: 0.85; }
    .metric-card { background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 12px; padding: 1rem; text-align: center; }
    .metric-card h3 { margin: 0; font-size: 1.5rem; color: #1e3a8a; }
    .metric-card span { color: #64748b; font-size: 0.85rem; }
    div[data-testid="stSidebar"] { background: #f1f5f9; }
    @media (max-width: 768px) {
        .hero h1 { font-size: 1.4rem; }
        .main .block-container { padding-left: 0.75rem; padding-right: 0.75rem; }
    }
    </style>
    """,
    unsafe_allow_html=True,
)

st.markdown('<div class="hero"><h1>Keyword Data Extractor</h1><p>Collect, dedupe and export business data from Google Places, OSM and websites.</p></div>', unsafe_allow_html=True)

db.init_db(config.settings.db_path)

# session state init
if "job_id" not in st.session_state:
    st.session_state.job_id = None
if "running" not in st.session_state:
    st.session_state.running = False

# Title rendered in hero above

# Sidebar
with st.sidebar:
    st.header("API Keys (session only)")
    google_key = st.text_input(
        "Google Places API Key", type="password", value=st.session_state.get("google_key", "")
    )
    youtube_key = st.text_input(
        "YouTube API Key", type="password", value=st.session_state.get("youtube_key", "")
    )
    st.session_state.google_key = google_key
    st.session_state.youtube_key = youtube_key
    st.caption("Keys are kept in memory for this session only.")

    st.header("Limits")
    speed_preset = st.selectbox("Speed preset", ["Safe", "Normal", "Fast"], index=0)
    workers = st.number_input(
        "Parallel workers", min_value=1, max_value=8, value=config.settings.max_workers
    )
    max_results = st.number_input("Max results per keyword", min_value=1, max_value=500, value=60)
    max_pages = st.number_input(
        "Max pages per domain",
        min_value=1,
        max_value=20,
        value=config.settings.max_pages_per_domain,
    )
    max_billable = st.number_input(
        "Max billable requests this run (Google)",
        min_value=1,
        max_value=10000,
        value=config.settings.max_billable_requests_this_run,
    )

    st.subheader("Requests per minute")
    gp_rpm = st.number_input("Google Places RPM", min_value=1, value=30)
    osm_nom_rpm = st.number_input("Nominatim RPM", min_value=1, value=50)
    osm_ov_rpm = st.number_input("Overpass RPM", min_value=1, value=6)
    web_rpm = st.number_input("Website per domain RPM", min_value=1, value=12)

    st.subheader("Google field profile")
    field_profile = st.selectbox("Field profile", ["Basic", "Full"], index=0)
    if field_profile == "Full":
        st.warning("Full profile may use higher-priced billing SKUs. See Google pricing.")

    st.subheader("Jitter (seconds)")
    jitter_min = st.number_input("Jitter min", min_value=0.0, value=2.0)
    jitter_max = st.number_input("Jitter max", min_value=0.0, value=6.0)

    st.subheader("Daily caps")
    gp_cap = st.number_input("Google daily cap", min_value=1, value=1000)
    osm_cap = st.number_input("OSM daily cap", min_value=1, value=2000)

# Main
tab_main, tab_history = st.tabs(["Run", "History"])

with tab_main:
    keywords_text = st.text_area("Keywords (one per line)", height=120)
    location = st.text_input("Location (city or country)")
    radius = st.number_input("Radius (km, optional)", min_value=0, value=0)
    website_urls_text = st.text_area("Optional website URLs (one per line)", height=80)

    st.subheader("Sources")
    col1, col2, col3, col4 = st.columns(4)
    src_google = col1.checkbox("Google Places", value=bool(google_key), disabled=not bool(google_key))
    if not google_key:
        col1.caption("Add a Google key to enable")
    src_osm = col2.checkbox("OpenStreetMap", value=True)
    src_website = col3.checkbox("Website Crawler", value=True)
    src_youtube = col4.checkbox("YouTube", value=False, disabled=not bool(youtube_key))
    src_websearch = False
    if config.settings.searxng_url:
        src_websearch = st.checkbox("Web search (SearXNG)", value=False)

    sources = []
    if src_google:
        sources.append("google_places")
    if src_osm:
        sources.append("osm")
    if src_website:
        sources.append("website")
    if src_youtube:
        sources.append("youtube")
    if src_websearch:
        sources.append("web_search")

    # Pre-run summary
    keywords = [k.strip() for k in keywords_text.splitlines() if k.strip()]
    website_urls = [u.strip() for u in website_urls_text.splitlines() if u.strip()]
    task_count = len(keywords) * len(sources)
    if src_website and website_urls:
        task_count += (
            len(keywords) * 0
        )  # website tasks from results; plus pasted urls handled in expansion
    est_google_reqs = 0
    if src_google:
        est_google_reqs = len(keywords) * max(1, -(-max_results // 20))
    st.info(
        f"Tasks: {task_count} | Estimated Google requests: {est_google_reqs} | Workers: {workers}"
    )

    # Cost estimate warning
    if src_google and field_profile == "Full":
        st.warning(
            "Full profile may use higher-priced billing SKUs with smaller free monthly caps. See https://developers.google.com/maps/billing-and-pricing/pricing"
        )

    limits = {
        "google_places": {
            "requests_per_minute": int(gp_rpm),
            "jitter_min": float(jitter_min),
            "jitter_max": float(jitter_max),
            "daily_cap": int(gp_cap),
            "min_gap_seconds": 0.0,
        },
        "osm_nominatim": {
            "requests_per_minute": int(osm_nom_rpm),
            "jitter_min": float(jitter_min),
            "jitter_max": float(jitter_max),
            "daily_cap": int(osm_cap),
            "min_gap_seconds": 1.0,
        },
        "osm_overpass": {
            "requests_per_minute": int(osm_ov_rpm),
            "jitter_min": 8.0,
            "jitter_max": 12.0,
            "daily_cap": int(osm_cap),
            "min_gap_seconds": 8.0,
        },
        "website": {
            "requests_per_minute": int(web_rpm),
            "jitter_min": float(jitter_min),
            "jitter_max": float(jitter_max),
            "daily_cap": 5000,
            "min_gap_seconds": 0.0,
        },
        "web_search": {
            "requests_per_minute": 6,
            "jitter_min": 5.0,
            "jitter_max": 10.0,
            "daily_cap": 300,
            "min_gap_seconds": 0.0,
        },
        "youtube": {
            "requests_per_minute": 60,
            "jitter_min": 0.5,
            "jitter_max": 2.0,
            "daily_cap": 10000,
            "min_gap_seconds": 0.0,
        },
    }

    btn_cols = st.columns(4)
    start_clicked = btn_cols[0].button("Start", disabled=st.session_state.running)
    pause_clicked = btn_cols[1].button("Pause", disabled=not st.session_state.running)
    resume_clicked = btn_cols[2].button("Resume", disabled=not st.session_state.running)
    cancel_clicked = btn_cols[3].button("Cancel", disabled=not st.session_state.running)

    if start_clicked:
        if not keywords:
            st.error("Enter at least one keyword.")
        elif not location and not website_urls:
            st.error("Enter a location or website URLs.")
        else:
            params = {
                "keywords": keywords,
                "location": location,
                "radius": radius,
                "sources": sources,
                "website_urls": website_urls,
                "speed_preset": speed_preset,
                "workers": int(workers),
                "max_results_per_keyword": int(max_results),
                "max_pages_per_domain": int(max_pages),
                "max_billable_requests_this_run": int(max_billable),
                "google_field_profile": field_profile,
                "google_api_key": google_key,
                "youtube_api_key": youtube_key,
                "default_region": config.settings.default_region,
                "user_agent_contact": config.settings.user_agent_contact,
                "searxng_url": config.settings.searxng_url,
                "limits": limits,
            }
            job_id = pipeline.start_job(params, config.settings.db_path)
            st.session_state.job_id = job_id
            st.session_state.running = True
            st.success(f"Started job {job_id}")

    if pause_clicked and st.session_state.job_id:
        pipeline.pause_job(st.session_state.job_id, config.settings.db_path)
        st.session_state.running = False
    if resume_clicked and st.session_state.job_id:
        pipeline.resume_job(st.session_state.job_id, None, config.settings.db_path)
        st.session_state.running = True
    if cancel_clicked and st.session_state.job_id:
        pipeline.cancel_job(st.session_state.job_id, config.settings.db_path)
        st.session_state.running = False

    # Progress
    job_id = st.session_state.job_id
    if job_id is not None:
        prog = pipeline.get_progress(job_id)
        job = db.get_job(config.settings.db_path, job_id)
        if prog is None and job:
            prog = None
        if job:
            st.subheader(f"Job {job_id} — {job.status}")
            total = job.total_tasks or 1
            done = job.done_tasks
            st.progress(min(1.0, done / total) if total else 0.0)
            st.write(
                f"Done tasks: {done}/{job.total_tasks} | Records: {db.count_records(config.settings.db_path, job_id)} | Errors: {job.error_count}"
            )
            if prog:
                st.write(f"Current source: {prog.current_source}")
                if prog.errors:
                    st.error("; ".join(prog.errors))
            if prog and prog.cooldown:
                st.warning(f"Cooldown: {prog.cooldown}")
            # auto-stop running flag
            if job.status in ("completed", "cancelled", "failed", "paused"):
                if job.status != "paused":
                    st.session_state.running = False

        # Results table
        recs = db.list_records(config.settings.db_path, job_id)
        from extractor.cleaning import normalize_record

        normed = []
        for r in recs:
            normalize_record(r)
            normed.append(r)
        deduped, removed = deduplicate(normed)
        st.write(f"Records: {len(recs)} raw, {len(deduped)} after dedupe ({removed} removed)")
        if deduped:
            import pandas as pd

            df = pd.DataFrame([r.to_dict() for r in deduped])
            st.dataframe(df, use_container_width=True, height=300)

        # Export panel
        st.subheader("Export")
        all_cols = config.RECORD_FIELDS
        chosen = st.multiselect(
            "Columns",
            all_cols,
            default=[
                "name",
                "phone",
                "phone_e164",
                "email",
                "website",
                "address",
                "city",
                "rating",
                "source",
                "keyword",
            ],
        )
        if st.button("Download CSV"):
            data = export.to_csv_bytes(deduped, chosen)
            st.download_button(
                "Save CSV", data=data, file_name=f"results_{job_id}.csv", mime="text/csv"
            )
        if st.button("Download XLSX"):
            data = export.to_xlsx_bytes(
                deduped, chosen, job_params=job.params if job else {}, duplicates_removed=removed
            )
            st.download_button(
                "Save XLSX",
                data=data,
                file_name=f"results_{job_id}.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )

    # auto-refresh
    if st.session_state.running:
        time.sleep(1)
        st.rerun()

with tab_history:
    jobs = pipeline.list_jobs(config.settings.db_path)
    for j in jobs:
        st.write(
            f"Job {j.id} | {j.status} | tasks {j.done_tasks}/{j.total_tasks} | errors {j.error_count} | {j.created_at}"
        )
        c1, c2, c3 = st.columns(3)
        if c1.button(f"Reopen {j.id}"):
            st.session_state.job_id = j.id
            st.session_state.running = j.status == "running"
            st.rerun()
        if c2.button(f"Delete {j.id}"):
            db.delete_job(config.settings.db_path, j.id)
            st.rerun()
        if c3.button(f"Export {j.id}"):
            st.session_state.job_id = j.id
            st.rerun()

st.markdown("---")
st.caption(
    "Footer: You are responsible for complying with source terms and applicable privacy laws when collecting phone numbers and emails."
)
