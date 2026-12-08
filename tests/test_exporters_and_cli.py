"""Tests for CSV/JSON exporters and Typer CLI invocation."""

from __future__ import annotations

import csv
import json
from pathlib import Path

from typer.testing import CliRunner

from linkedin_jobs_scraper.cli import app
from linkedin_jobs_scraper.exporters import CSV_FIELDNAMES, export_jobs
from linkedin_jobs_scraper.models import JobRecord


def _sample_records() -> list[JobRecord]:
    return [
        JobRecord(
            jobid="111222",
            title="Python Engineer",
            company="Acme",
            location="Bengaluru, India (Hybrid)",
            type="Full-time | Hybrid",
            job_link="https://careers.acme.com/jobs/111222",
            jd="Build backend APIs with Python, FastAPI, and PostgreSQL.",
        ),
        JobRecord(
            jobid="333444",
            title="ML Engineer",
            company="Globex",
            location="Remote",
            type="Full-time | Remote",
            job_link="https://www.linkedin.com/jobs/view/333444/",
            jd="Train and deploy ML pipelines in production.",
        ),
    ]


def test_export_jobs_writes_exact_csv_and_json_schema(tmp_path: Path) -> None:
    records = _sample_records()
    prefix = tmp_path / "out_jobs"
    paths = export_jobs(records, output_prefix=prefix, output_format="both")

    assert len(paths) == 2
    csv_path = tmp_path / "out_jobs.csv"
    json_path = tmp_path / "out_jobs.json"
    assert csv_path.exists()
    assert json_path.exists()

    with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        assert tuple(reader.fieldnames or []) == CSV_FIELDNAMES == ("Role", "Company", "Location", "Link", "JD")
        rows = list(reader)
        assert len(rows) == 2
        assert rows[0]["Role"] == "Python Engineer"
        assert rows[0]["Company"] == "Acme"
        assert rows[0]["Location"] == "Bengaluru, India (Hybrid)"
        assert rows[0]["Link"] == "https://careers.acme.com/jobs/111222"
        assert "FastAPI" in rows[0]["JD"]

    loaded_json = json.loads(json_path.read_text(encoding="utf-8"))
    assert len(loaded_json) == 2
    assert loaded_json[0]["jd"] == "Build backend APIs with Python, FastAPI, and PostgreSQL."
    assert loaded_json[1]["job_link"] == "https://www.linkedin.com/jobs/view/333444/"


def test_cli_runs_and_exports_files(monkeypatch, tmp_path: Path) -> None:
    sample = _sample_records()

    def fake_scrape_sync(params, on_progress=None):
        assert params.job_title == "Python Engineer"
        assert params.num_jobs == 2
        assert params.location == "India"
        assert params.easy_apply is False
        return sample

    monkeypatch.setattr("linkedin_jobs_scraper.cli.scrape_jobs_sync", fake_scrape_sync)

    runner = CliRunner()
    out_prefix = tmp_path / "cli_jobs"
    result = runner.invoke(
        app,
        [
            "--job-title",
            "Python Engineer",
            "--count",
            "2",
            "--location",
            "India",
            "--no-easy-apply",
            "--format",
            "both",
            "--output",
            str(out_prefix),
        ],
    )

    assert result.exit_code == 0, result.output
    assert (tmp_path / "cli_jobs.csv").exists()
    assert (tmp_path / "cli_jobs.json").exists()


def test_cli_backfill_file_updates_missing_jds_in_csv(monkeypatch, tmp_path: Path) -> None:
    csv_path = tmp_path / "missing_jds.csv"
    csv_path.write_text(
        "Role,Company,Location,Link,JD\n"
        "Data Analyst,Acme,Remote,https://www.linkedin.com/jobs/view/12345/,\n",
        encoding="utf-8-sig",
    )

    def fake_backfill_sync(records, **kwargs):
        assert len(records) == 1
        assert records[0].jobid == "12345"
        records[0].jd = "Filled via CLI backfill"
        return records

    monkeypatch.setattr("linkedin_jobs_scraper.cli.backfill_job_descriptions_sync", fake_backfill_sync)

    runner = CliRunner()
    result = runner.invoke(app, ["--backfill-file", str(csv_path), "--format", "csv"])
    assert result.exit_code == 0, result.output
    updated_text = csv_path.read_text(encoding="utf-8-sig")
    assert "Filled via CLI backfill" in updated_text
