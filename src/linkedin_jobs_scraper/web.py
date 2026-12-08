"""FastAPI Web Dashboard backend for the LinkedIn Job Scraping tool."""

from __future__ import annotations

import asyncio
import csv
import io
import json
import os
import re
import uuid
import webbrowser
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

import typer
import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from linkedin_jobs_scraper.domain_rules import (
    DEFAULT_SETTINGS_FILENAME,
    DomainProfile,
    ScraperSettings,
    load_settings,
    reset_settings,
    save_settings,
    slugify_domain_id,
)
from linkedin_jobs_scraper.exporters import (
    CSV_FIELDNAMES,
    DOMAIN_CSV_FIELDNAMES,
    CheckpointStore,
    export_jobs,
)
from linkedin_jobs_scraper.models import JobRecord, JobSearchParams, SortBy, TimePosted
from linkedin_jobs_scraper.scraper import backfill_job_descriptions, scrape_jobs

STATIC_DIR = Path(__file__).resolve().parent / "static"
_SAFE_NAME_RE = re.compile(r"[^a-zA-Z0-9_-]+")


class ScrapeRequest(BaseModel):
    """API payload for launching a scrape run from the Web UI."""

    job_title: str = ""
    num_jobs: int = Field(default=25, ge=1, le=25000)
    location: str = Field(..., min_length=1)
    easy_apply: bool = False
    exclude_easy_apply: bool = True
    time_posted: TimePosted = "24h"
    sort_by: SortBy = "recent"
    prioritize_fresh: bool = True
    exclude_reposted: bool = False
    exact_title_match: bool = True
    max_concurrency: int = Field(default=10, ge=1, le=20)
    li_at: str | None = None
    output_name: str | None = None
    domain_id: str | None = None
    custom_domain: str | None = None
    use_domain_filter: bool = True


class CreateDomainRequest(BaseModel):
    """API payload for adding a custom domain profile in Settings."""

    name: str = Field(..., min_length=1)
    search_keywords: str | None = None
    core_roles: list[str] = Field(default_factory=list)
    related_roles: list[str] = Field(default_factory=list)
    confirming_skills: list[str] = Field(default_factory=list)
    non_related_roles: list[str] = Field(default_factory=list)


@dataclass
class RunState:
    """In-memory state for a background Web UI scraping run."""

    run_id: str
    params: JobSearchParams
    output_prefix: Path
    checkpoint_path: Path
    status: Literal["running", "completed", "cancelled", "failed"] = "running"
    progress: str = "Starting scrape..."
    started_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    finished_at: str | None = None
    records: list[JobRecord] = field(default_factory=list)
    error: str | None = None
    task: asyncio.Task[None] | None = None
    _ckpt_cache_sig: tuple[int, int] | None = None
    _ckpt_cache_records: list[JobRecord] = field(default_factory=list)

    def current_records(self) -> list[JobRecord]:
        if self.records:
            return self.records
        if self.checkpoint_path.exists():
            stat = self.checkpoint_path.stat()
            sig = (stat.st_mtime_ns, stat.st_size)
            if self._ckpt_cache_sig != sig:
                self._ckpt_cache_records = list(
                    CheckpointStore(self.checkpoint_path).load().values()
                )[: self.params.num_jobs]
                self._ckpt_cache_sig = sig
            return self._ckpt_cache_records
        return []


def _slugify(text: str) -> str:
    cleaned = _SAFE_NAME_RE.sub("_", text.strip().lower()).strip("_")
    return cleaned[:40] or "jobs"


def _workspace_dir() -> Path:
    return Path.cwd()


def _settings_path() -> Path:
    return _workspace_dir() / DEFAULT_SETTINGS_FILENAME


def _safe_dataset_path(filename: str) -> Path:
    if Path(filename).name != filename or not filename.endswith(".json"):
        raise HTTPException(status_code=400, detail="Invalid dataset filename.")
    target = (_workspace_dir() / filename).resolve()
    if target.parent != _workspace_dir().resolve() or not target.exists():
        raise HTTPException(status_code=404, detail="Dataset not found.")
    return target


def _records_to_csv_bytes(records: list[JobRecord]) -> bytes:
    buf = io.StringIO()
    has_domain_tags = any(r.role_tier or r.domain for r in records)
    fieldnames = list(DOMAIN_CSV_FIELDNAMES if has_domain_tags else CSV_FIELDNAMES)
    writer = csv.DictWriter(buf, fieldnames=fieldnames)
    writer.writeheader()
    for rec in records:
        writer.writerow(
            rec.to_domain_template_row() if has_domain_tags else rec.to_template_row()
        )
    return buf.getvalue().encode("utf-8-sig")


def create_app() -> FastAPI:
    """Create and configure the FastAPI application."""
    app = FastAPI(title="LinkedIn Job Radar", version="0.1.0")
    runs: dict[str, RunState] = {}
    app.state.runs = runs

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/api/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/settings")
    async def get_settings() -> dict[str, Any]:
        return load_settings(_settings_path()).model_dump()

    @app.put("/api/settings")
    async def update_settings(payload: ScraperSettings) -> dict[str, Any]:
        if not payload.domains:
            raise HTTPException(status_code=400, detail="At least one domain profile is required.")
        save_settings(payload, _settings_path())
        return payload.model_dump()

    @app.post("/api/settings/reset")
    async def reset_settings_endpoint() -> dict[str, Any]:
        return reset_settings(_settings_path()).model_dump()

    @app.post("/api/domains")
    async def create_custom_domain(req: CreateDomainRequest) -> dict[str, Any]:
        settings = load_settings(_settings_path())
        base_id = slugify_domain_id(req.name)
        dom_id = base_id
        suffix = 2
        existing_ids = {d.id.lower() for d in settings.domains}
        while dom_id.lower() in existing_ids:
            dom_id = f"{base_id}_{suffix}"
            suffix += 1
        new_domain = DomainProfile(
            id=dom_id,
            name=req.name.strip(),
            search_keywords=(req.search_keywords or req.name).strip(),
            core_roles=req.core_roles or [req.name.strip()],
            related_roles=req.related_roles,
            confirming_skills=req.confirming_skills,
            non_related_roles=req.non_related_roles,
            is_builtin=False,
        )
        settings.domains.append(new_domain)
        save_settings(settings, _settings_path())
        return {"domain": new_domain.model_dump(), "settings": settings.model_dump()}

    @app.delete("/api/domains/{domain_id}")
    async def delete_custom_domain(domain_id: str) -> dict[str, Any]:
        settings = load_settings(_settings_path())
        target = settings.get_domain(domain_id)
        if not target:
            raise HTTPException(status_code=404, detail="Domain not found.")
        if target.is_builtin:
            raise HTTPException(status_code=400, detail="Built-in domains cannot be deleted; edit their roles or reset defaults instead.")
        settings.domains = [d for d in settings.domains if d.id != target.id]
        save_settings(settings, _settings_path())
        return settings.model_dump()

    @app.get("/api/datasets")
    async def list_datasets() -> list[dict[str, Any]]:
        datasets: list[dict[str, Any]] = []
        for path in sorted(
            _workspace_dir().glob("*.json"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        ):
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(raw, list):
                    continue
                if raw and not (isinstance(raw[0], dict) and "jobid" in raw[0] and "job_link" in raw[0]):
                    continue
                datasets.append(
                    {
                        "name": path.name,
                        "count": len(raw),
                        "modified": datetime.fromtimestamp(
                            path.stat().st_mtime, tz=timezone.utc
                        ).isoformat(),
                    }
                )
            except Exception:
                continue
        return datasets

    @app.get("/api/datasets/{filename}")
    async def get_dataset(filename: str) -> dict[str, Any]:
        target = _safe_dataset_path(filename)
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Failed to read dataset: {exc}") from exc
        if not isinstance(raw, list):
            raise HTTPException(status_code=400, detail="Dataset JSON must be a list.")
        return {"name": filename, "count": len(raw), "records": raw}

    @app.get("/api/datasets/{filename}/download/{fmt}")
    async def download_dataset(filename: str, fmt: Literal["csv", "json"]) -> Response:
        target = _safe_dataset_path(filename)
        raw = json.loads(target.read_text(encoding="utf-8"))
        records = [JobRecord.model_validate(item) for item in raw]
        stem = target.stem
        if fmt == "json":
            content = json.dumps([r.model_dump() for r in records], indent=2, ensure_ascii=False)
            return Response(
                content=content.encode("utf-8"),
                media_type="application/json",
                headers={"Content-Disposition": f'attachment; filename="{stem}.json"'},
            )
        return StreamingResponse(
            io.BytesIO(_records_to_csv_bytes(records)),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{stem}.csv"'},
        )

    @app.post("/api/datasets/{filename}/backfill-jd")
    async def backfill_dataset_jd(filename: str) -> dict[str, Any]:
        target = _safe_dataset_path(filename)
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
            records = [JobRecord.model_validate(item) for item in raw]
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Failed to read dataset: {exc}") from exc

        run_id = uuid.uuid4().hex[:10]
        output_prefix = target.with_suffix("")
        checkpoint_path = output_prefix.with_suffix(".checkpoint.jsonl")
        params = JobSearchParams(
            job_title="backfill",
            num_jobs=max(1, len(records)),
            location="United States",
            checkpoint_path=str(checkpoint_path),
            resume=False,
            li_at=os.environ.get("LINKEDIN_LI_AT") or None,
        )
        state = RunState(
            run_id=run_id,
            params=params,
            output_prefix=output_prefix,
            checkpoint_path=checkpoint_path,
            progress=f"Backfilling missing JDs in {filename}...",
            records=records,
        )
        runs[run_id] = state

        async def _backfill_runner() -> None:
            def _on_progress(msg: str) -> None:
                state.progress = msg

            try:
                updated = await backfill_job_descriptions(
                    records,
                    max_concurrency=16,
                    li_at=params.li_at,
                    resolve_redirects=False,
                    checkpoint_path=str(checkpoint_path),
                    on_progress=_on_progress,
                )
                state.records = updated
                export_jobs(updated, output_prefix=output_prefix, output_format="both")
                filled = sum(1 for r in updated if r.jd.strip())
                state.status = "completed"
                state.progress = f"Completed JD backfill ({filled}/{len(updated)} jobs now have JD)."
            except asyncio.CancelledError:
                ckpt_records = (
                    CheckpointStore(checkpoint_path).load()
                    if checkpoint_path.exists()
                    else {}
                )
                partial = [
                    ckpt_records[r.jobid]
                    if r.jobid in ckpt_records and ckpt_records[r.jobid].jd.strip()
                    else r
                    for r in records
                ]
                state.records = partial
                if partial:
                    export_jobs(partial, output_prefix=output_prefix, output_format="both")
                filled = sum(1 for r in partial if r.jd.strip())
                state.status = "cancelled"
                state.progress = f"Stopped early ({filled}/{len(partial)} jobs with JD saved)."
                raise
            except Exception as exc:
                state.status = "failed"
                state.error = str(exc)
                state.progress = f"Backfill failed: {exc}"
            finally:
                state.finished_at = datetime.now(timezone.utc).isoformat()

        state.task = asyncio.create_task(_backfill_runner())
        return {
            "run_id": run_id,
            "status": state.status,
            "output_name": output_prefix.name,
        }

    @app.post("/api/scrape")
    async def start_scrape(req: ScrapeRequest) -> dict[str, Any]:
        cfg = load_settings(_settings_path())
        effective_title = (req.job_title or "").strip()
        if req.domain_id == "custom":
            effective_title = (req.custom_domain or effective_title).strip()
        elif req.domain_id and not effective_title:
            dom = cfg.get_domain(req.domain_id)
            if dom:
                effective_title = dom.search_keywords
            else:
                group_matches = [
                    d for d in cfg.domains if d.group and d.group.strip().lower() == req.domain_id.strip().lower()
                ]
                if group_matches:
                    effective_title = group_matches[0].group

        if not effective_title:
            raise HTTPException(
                status_code=422,
                detail="Please select a job domain or enter a custom domain / job title.",
            )

        run_id = uuid.uuid4().hex[:10]
        slug_source = req.output_name or (
            req.domain_id if (req.domain_id and req.domain_id != "custom") else effective_title
        )
        base_name = _slugify(req.output_name) if req.output_name else (
            f"{_slugify(slug_source)}_{_slugify(req.location)}_{req.time_posted}_{run_id}"
        )
        output_prefix = _workspace_dir() / base_name
        checkpoint_path = output_prefix.with_suffix(".checkpoint.jsonl")

        params = JobSearchParams(
            job_title=effective_title,
            num_jobs=req.num_jobs,
            location=req.location,
            easy_apply=req.easy_apply,
            exclude_easy_apply=req.exclude_easy_apply,
            time_posted=req.time_posted,
            sort_by=req.sort_by,
            prioritize_fresh=req.prioritize_fresh,
            exclude_reposted=req.exclude_reposted,
            exact_title_match=req.exact_title_match,
            max_concurrency=req.max_concurrency,
            checkpoint_path=str(checkpoint_path),
            resume=False,
            domain_id=req.domain_id,
            custom_domain=req.custom_domain,
            use_domain_filter=req.use_domain_filter,
            li_at=(req.li_at or os.environ.get("LINKEDIN_LI_AT") or None),
        )

        state = RunState(
            run_id=run_id,
            params=params,
            output_prefix=output_prefix,
            checkpoint_path=checkpoint_path,
        )
        runs[run_id] = state

        async def _runner() -> None:
            def _on_progress(msg: str) -> None:
                state.progress = msg

            try:
                records = await scrape_jobs(params, on_progress=_on_progress)
                state.records = records
                export_jobs(records, output_prefix=output_prefix, output_format="both")
                state.status = "completed"
                state.progress = f"Completed ({len(records)} jobs saved)."
            except asyncio.CancelledError:
                partial = state.current_records()
                state.records = partial
                if partial:
                    export_jobs(partial, output_prefix=output_prefix, output_format="both")
                state.status = "cancelled"
                state.progress = f"Stopped early ({len(partial)} jobs saved)."
                raise
            except Exception as exc:
                partial = state.current_records()
                state.records = partial
                if partial:
                    export_jobs(partial, output_prefix=output_prefix, output_format="both")
                state.status = "failed"
                state.error = str(exc)
                state.progress = f"Failed: {exc}"
            finally:
                state.finished_at = datetime.now(timezone.utc).isoformat()

        state.task = asyncio.create_task(_runner())
        return {
            "run_id": run_id,
            "status": state.status,
            "output_name": output_prefix.name,
        }

    @app.get("/api/runs/{run_id}")
    async def get_run(run_id: str, preview: int | None = None) -> dict[str, Any]:
        state = runs.get(run_id)
        if not state:
            raise HTTPException(status_code=404, detail="Run not found.")
        current = state.current_records()
        shown = current[-preview:] if (preview is not None and preview > 0 and state.status == "running") else current
        return {
            "run_id": state.run_id,
            "status": state.status,
            "progress": state.progress,
            "collected": len(current),
            "target": state.params.num_jobs,
            "time_posted": state.params.time_posted,
            "easy_apply": state.params.easy_apply,
            "output_name": state.output_prefix.name,
            "error": state.error,
            "records": [r.model_dump() for r in shown],
        }

    @app.post("/api/runs/{run_id}/cancel")
    async def cancel_run(run_id: str) -> dict[str, Any]:
        state = runs.get(run_id)
        if not state:
            raise HTTPException(status_code=404, detail="Run not found.")
        if state.task and not state.task.done():
            state.task.cancel()
            try:
                await state.task
            except asyncio.CancelledError:
                pass
        return {
            "run_id": state.run_id,
            "status": state.status,
            "collected": len(state.current_records()),
        }

    @app.get("/api/runs/{run_id}/download/{fmt}")
    async def download_run(run_id: str, fmt: Literal["csv", "json"]) -> Response:
        state = runs.get(run_id)
        if not state:
            raise HTTPException(status_code=404, detail="Run not found.")
        records = state.current_records()
        stem = state.output_prefix.name
        if fmt == "json":
            content = json.dumps([r.model_dump() for r in records], indent=2, ensure_ascii=False)
            return Response(
                content=content.encode("utf-8"),
                media_type="application/json",
                headers={"Content-Disposition": f'attachment; filename="{stem}.json"'},
            )
        return StreamingResponse(
            io.BytesIO(_records_to_csv_bytes(records)),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{stem}.csv"'},
        )

    return app


app = create_app()


def _run_server(
    host: str = typer.Option("127.0.0.1", "--host", help="Bind host address."),
    port: int = typer.Option(8000, "--port", help="Bind port."),
    open_browser: bool = typer.Option(
        True, "--open/--no-open", help="Open the dashboard in the default browser."
    ),
) -> None:
    """Launch the LinkedIn Job Radar Web Dashboard."""
    url = f"http://{host}:{port}"
    typer.echo(f"Starting LinkedIn Job Radar UI at {url}")
    if open_browser:
        webbrowser.open(url)
    uvicorn.run(app, host=host, port=port, log_level="info")


def main() -> None:
    typer.run(_run_server)


if __name__ == "__main__":
    main()
