"""Tests for the FastAPI Web Dashboard API and static frontend serving."""

from __future__ import annotations

import json
import time
from pathlib import Path

from fastapi.testclient import TestClient

from linkedin_jobs_scraper.models import JobRecord
from linkedin_jobs_scraper.web import create_app


def test_web_index_and_datasets_and_scrape_flow(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)

    # Create a sample saved dataset in workspace.
    sample_json = [
        {
            "jobid": "777001",
            "title": "Data Analyst",
            "company": "Acme Corp",
            "location": "New York, NY",
            "type": "Full-time | Hybrid",
            "job_link": "https://careers.acme.com/777001",
        }
    ]
    (tmp_path / "saved_jobs.json").write_text(json.dumps(sample_json), encoding="utf-8")

    async def fake_scrape_jobs(params, on_progress=None):
        assert params.time_posted == "24h"
        assert params.easy_apply is False
        assert params.exact_title_match is True
        if on_progress:
            on_progress("Mocking 24h scrape...")
        return [
            JobRecord(
                jobid="888001",
                title="Senior Analyst",
                company="Globex",
                location="United States",
                type="Full-time | Remote",
                job_link="https://careers.globex.com/888001",
            )
        ]

    monkeypatch.setattr("linkedin_jobs_scraper.web.scrape_jobs", fake_scrape_jobs)

    app = create_app()
    with TestClient(app) as client:
        # 1. Index HTML serves cleanly
        home = client.get("/")
        assert home.status_code == 200
        assert "LinkedIn Job Radar" in home.text

        # 2. Datasets endpoint discovers saved_jobs.json
        ds_resp = client.get("/api/datasets")
        assert ds_resp.status_code == 200
        datasets = ds_resp.json()
        assert len(datasets) == 1
        assert datasets[0]["name"] == "saved_jobs.json"
        assert datasets[0]["count"] == 1

        # 3. Dataset download CSV uses Role,Company,Location,Link,JD schema
        csv_dl = client.get("/api/datasets/saved_jobs.json/download/csv")
        assert csv_dl.status_code == 200
        assert "Role,Company,Location,Link,JD" in csv_dl.text
        assert "Data Analyst" in csv_dl.text

        # 4. Launch 24h scrape run
        start_resp = client.post(
            "/api/scrape",
            json={
                "job_title": "analyst",
                "num_jobs": 5,
                "location": "United States",
                "easy_apply": False,
                "time_posted": "24h",
            },
        )
        assert start_resp.status_code == 200
        run_id = start_resp.json()["run_id"]

        # Poll until completed
        run_data = {}
        for _ in range(20):
            r = client.get(f"/api/runs/{run_id}")
            assert r.status_code == 200
            run_data = r.json()
            if run_data["status"] == "completed":
                break
            time.sleep(0.05)

        assert run_data["status"] == "completed"
        assert run_data["collected"] == 1
        assert run_data["time_posted"] == "24h"
        assert run_data["records"][0]["jobid"] == "888001"

        preview_resp = client.get(f"/api/runs/{run_id}?preview=1")
        assert preview_resp.status_code == 200
        assert preview_resp.json()["collected"] == 1

        run_json = client.get(f"/api/runs/{run_id}/download/json")
        assert run_json.status_code == 200
        assert "888001" in run_json.text

        # 5. Backfill missing JDs on saved_jobs.json
        captured_kwargs: dict = {}

        async def fake_backfill(records, **kwargs):
            captured_kwargs.update(kwargs)
            for rec in records:
                rec.jd = "Web backfilled JD"
            return records

        monkeypatch.setattr("linkedin_jobs_scraper.web.backfill_job_descriptions", fake_backfill)
        bf_resp = client.post("/api/datasets/saved_jobs.json/backfill-jd")
        assert bf_resp.status_code == 200
        bf_run_id = bf_resp.json()["run_id"]
        bf_data = {}
        for _ in range(20):
            r = client.get(f"/api/runs/{bf_run_id}")
            bf_data = r.json()
            if bf_data["status"] == "completed":
                break
            time.sleep(0.05)

        assert bf_data["status"] == "completed"
        assert captured_kwargs["max_concurrency"] == 16
        assert captured_kwargs["resolve_redirects"] is False
        assert bf_data["records"][0]["jd"] == "Web backfilled JD"
        saved_updated = json.loads((tmp_path / "saved_jobs.json").read_text(encoding="utf-8"))
        assert saved_updated[0]["jd"] == "Web backfilled JD"


def test_web_settings_custom_domain_and_domain_scrape(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    captured_params = []

    async def fake_scrape_jobs(params, on_progress=None):
        captured_params.append(params)
        return [
            JobRecord(
                jobid="999001",
                title="Business Systems Analyst",
                company="DirectCo",
                location="Austin, TX",
                type="Full-time",
                job_link="https://careers.directco.com/999001",
                jd="Requirements gathering, UAT, user stories.",
                domain="Business Analyst",
                role_tier="Core",
                quality_score=125,
                matched_skills=["requirements gathering", "UAT", "user stories"],
            )
        ]

    monkeypatch.setattr("linkedin_jobs_scraper.web.scrape_jobs", fake_scrape_jobs)

    app = create_app()
    with TestClient(app) as client:
        # 1. Default settings list all 6 domains
        s_resp = client.get("/api/settings")
        assert s_resp.status_code == 200
        settings = s_resp.json()
        assert len(settings["domains"]) == 6
        assert any(d["id"] == "business_analyst" for d in settings["domains"])

        # 2. Add custom domain
        add_resp = client.post(
            "/api/domains",
            json={
                "name": "AI Engineer",
                "core_roles": ["AI Engineer", "LLM Engineer"],
                "confirming_skills": ["Python", "PyTorch", "LLM"],
            },
        )
        assert add_resp.status_code == 200
        created_id = add_resp.json()["domain"]["id"]
        assert created_id == "ai_engineer"

        # 3. Update settings and persist
        settings_updated = add_resp.json()["settings"]
        settings_updated["rules"]["reject_manager"] = True
        put_resp = client.put("/api/settings", json=settings_updated)
        assert put_resp.status_code == 200
        assert put_resp.json()["rules"]["reject_manager"] is True

        # 4. Built-in domain cannot be deleted; custom domain can
        del_builtin = client.delete("/api/domains/business_analyst")
        assert del_builtin.status_code == 400
        del_custom = client.delete(f"/api/domains/{created_id}")
        assert del_custom.status_code == 200
        assert all(d["id"] != created_id for d in del_custom.json()["domains"])

        # 5. Scrape using domain_id without manual job_title
        r_dom = client.post(
            "/api/scrape",
            json={
                "domain_id": "business_analyst",
                "num_jobs": 10,
                "location": "United States",
            },
        )
        assert r_dom.status_code == 200
        dom_run_id = r_dom.json()["run_id"]
        for _ in range(20):
            rr = client.get(f"/api/runs/{dom_run_id}")
            if rr.json()["status"] == "completed":
                break
            time.sleep(0.05)

        assert captured_params[0].domain_id == "business_analyst"
        assert captured_params[0].job_title == "Business Analyst"

        csv_dl = client.get(f"/api/runs/{dom_run_id}/download/csv")
        assert csv_dl.status_code == 200
        assert "Domain,Match Tier,Quality Score,Matched Skills" in csv_dl.text
        assert "Core" in csv_dl.text

        # 6. Scrape using manual custom domain
        r_custom = client.post(
            "/api/scrape",
            json={
                "domain_id": "custom",
                "custom_domain": "Salesforce Developer",
                "num_jobs": 5,
                "location": "United States",
            },
        )
        assert r_custom.status_code == 200
        assert captured_params[1].job_title == "Salesforce Developer"
        assert captured_params[1].domain_id == "custom"

        # 7. Reset settings restores defaults
        reset_resp = client.post("/api/settings/reset")
        assert reset_resp.status_code == 200
        assert reset_resp.json()["rules"]["reject_manager"] is False
