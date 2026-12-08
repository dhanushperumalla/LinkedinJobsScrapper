"""Typer CLI entrypoint for the LinkedIn Job Scraping tool."""

from __future__ import annotations

import csv
import json
import logging
import os
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

from linkedin_jobs_scraper.exporters import _strip_known_extension, export_jobs
from linkedin_jobs_scraper.models import JobRecord, JobSearchParams, OutputFormat, SortBy, TimePosted
from linkedin_jobs_scraper.parsers import extract_job_id
from linkedin_jobs_scraper.scraper import backfill_job_descriptions_sync, scrape_jobs_sync

app = typer.Typer(
    name="linkedin-jobs",
    help="Scrape LinkedIn job listings by title, count, location, and EasyApply filter.",
    add_completion=False,
)
console = Console()


def _render_table(records: list[JobRecord], max_rows: int = 50) -> None:
    shown = records[:max_rows]
    title = (
        f"Scraped LinkedIn Jobs ({len(records)} total; showing first {len(shown)})"
        if len(records) > max_rows
        else f"Scraped LinkedIn Jobs ({len(records)})"
    )
    table = Table(title=title, show_lines=False)
    table.add_column("Role", style="bold white", max_width=30)
    table.add_column("Company", style="green", max_width=22)
    table.add_column("Location", style="yellow", max_width=22)
    table.add_column("Link", style="blue", max_width=40)
    table.add_column("JD", style="dim", max_width=44)

    for rec in shown:
        jd_preview = (rec.jd[:80] + "...") if len(rec.jd) > 80 else (rec.jd or "-")
        table.add_row(
            rec.title,
            rec.company,
            rec.location,
            rec.job_link,
            jd_preview,
        )

    console.print(table)


def _load_records_for_backfill(file_path: Path) -> list[JobRecord]:
    if file_path.suffix.lower() == ".json":
        raw = json.loads(file_path.read_text(encoding="utf-8"))
        return [JobRecord.model_validate(item) for item in raw]
    if file_path.suffix.lower() == ".csv":
        records: list[JobRecord] = []
        with file_path.open("r", encoding="utf-8-sig", newline="") as fh:
            for idx, row in enumerate(csv.DictReader(fh)):
                link = (row.get("Link") or row.get("job_link") or "").strip()
                jobid = (row.get("jobid") or "").strip() or extract_job_id(link) or f"row_{idx + 1}"
                records.append(
                    JobRecord(
                        jobid=jobid,
                        title=(row.get("Role") or row.get("title") or "").strip() or "N/A",
                        company=(row.get("Company") or row.get("company") or "").strip() or "N/A",
                        location=(row.get("Location") or row.get("location") or "").strip() or "N/A",
                        type=(row.get("type") or "N/A").strip() or "N/A",
                        job_link=link or f"https://www.linkedin.com/jobs/view/{jobid}/",
                        jd=(row.get("JD") or row.get("jd") or "").strip(),
                    )
                )
        return records
    raise typer.BadParameter("Backfill file must be a .json or .csv file.", param_hint="--backfill-file")


@app.command()
def main(
    job_title: Optional[str] = typer.Option(
        None, "--job-title", "-j", help="Job title or keywords to search."
    ),
    count: Optional[int] = typer.Option(
        None, "--count", "-n", min=1, max=25000, help="Number of jobs required (supports >1000 via query sharding)."
    ),
    location: Optional[str] = typer.Option(
        None, "--location", "-l", help="Job location (e.g. 'Bengaluru, India' or 'Remote')."
    ),
    easy_apply: Optional[bool] = typer.Option(
        None,
        "--easy-apply/--no-easy-apply",
        help="Filter to Easy Apply jobs only (--easy-apply) or skip Easy Apply jobs (--no-easy-apply).",
    ),
    exclude_easy_apply: bool = typer.Option(
        True,
        "--exclude-easy-apply/--include-easy-apply",
        help="When --no-easy-apply is used, strictly skip Easy Apply jobs.",
    ),
    time_posted: str = typer.Option(
        "24h",
        "--time-posted",
        "-t",
        help="Time posted filter: 24h (last 24 hours), week, month, or any.",
    ),
    output_format: str = typer.Option(
        "both",
        "--format",
        "-f",
        help="Output format: csv, json, or both.",
    ),
    output: str = typer.Option(
        "linkedin_jobs",
        "--output",
        "-o",
        help="Output file path or prefix.",
    ),
    fallback: bool = typer.Option(
        True,
        "--fallback/--no-fallback",
        help="Use Playwright browser fallback if guest HTTP scraping is blocked.",
    ),
    resolve_redirects: bool = typer.Option(
        True,
        "--resolve-redirects/--no-resolve-redirects",
        help="Follow LinkedIn externalApply redirects to resolve company portal URLs.",
    ),
    shard: bool = typer.Option(
        True,
        "--shard/--no-shard",
        help="Shard queries across US states/metros and filters to bypass LinkedIn's ~1,000 result limit.",
    ),
    sort_by: str = typer.Option(
        "recent",
        "--sort-by",
        help="LinkedIn search sort: recent (newest first) or relevant.",
    ),
    prioritize_fresh: bool = typer.Option(
        True,
        "--prioritize-fresh/--no-prioritize-fresh",
        help="Sort output with non-reposted jobs and fewer applicants first.",
    ),
    exclude_reposted: bool = typer.Option(
        False,
        "--exclude-reposted/--include-reposted",
        help="Skip reposted jobs so results prioritize freshly posted listings.",
    ),
    exact_match: bool = typer.Option(
        True,
        "--exact-match/--no-exact-match",
        help="Only keep jobs whose title matches the queried --job-title tokens.",
    ),
    concurrency: int = typer.Option(
        10,
        "--concurrency",
        "-c",
        min=1,
        max=20,
        help="Maximum concurrent detail requests against LinkedIn endpoints.",
    ),
    checkpoint: Optional[str] = typer.Option(
        None,
        "--checkpoint",
        help="JSONL checkpoint file for incremental saving/resuming (auto-enabled when count > 100).",
    ),
    resume: bool = typer.Option(
        True,
        "--resume/--no-resume",
        help="Resume from existing checkpoint file if present.",
    ),
    li_at: Optional[str] = typer.Option(
        None,
        "--li-at",
        help="Optional LinkedIn 'li_at' session cookie (or set LINKEDIN_LI_AT env var) to unlock login-gated company apply URLs.",
    ),
    backfill_file: Optional[Path] = typer.Option(
        None,
        "--backfill-file",
        help="Backfill missing JDs for an existing .json or .csv dataset file without re-scraping search.",
    ),
    domain: Optional[str] = typer.Option(
        None,
        "--domain",
        "-d",
        help="Optional quality domain profile ID (e.g. business_analyst, data_analyst, software_engineer, sap, cloud_engineer, security).",
    ),
    verbose: bool = typer.Option(
        False, "--verbose", "-v", help="Show detailed progress and debug logs."
    ),
) -> None:
    """Scrape LinkedIn jobs and export jobid, title, company, location, type, and job_link."""
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )

    fmt = output_format.strip().lower()
    if fmt not in {"csv", "json", "both"}:
        raise typer.BadParameter("Format must be one of: csv, json, both.", param_hint="--format")
    typed_format: OutputFormat = fmt  # type: ignore[assignment]

    def _progress(message: str) -> None:
        if verbose:
            console.log(message)

    if backfill_file is not None:
        if not backfill_file.exists():
            console.print(f"[red]Backfill file not found:[/red] {backfill_file}")
            raise typer.Exit(code=2)
        records = _load_records_for_backfill(backfill_file)
        missing_before = sum(1 for r in records if not r.jd.strip())
        if missing_before == 0:
            console.print("[green]All records already have JDs.[/green]")
            raise typer.Exit(code=0)

        out_target = _strip_known_extension(backfill_file) if output == "linkedin_jobs" else _strip_known_extension(output)
        with console.status(f"[bold cyan]Backfilling {missing_before} missing JDs...[/bold cyan]") as status:
            def _bf_progress(message: str) -> None:
                status.update(f"[bold cyan]{message}[/bold cyan]")
                _progress(message)

            records = backfill_job_descriptions_sync(
                records,
                max_concurrency=concurrency,
                li_at=li_at or os.environ.get("LINKEDIN_LI_AT"),
                resolve_redirects=resolve_redirects,
                checkpoint_path=checkpoint,
                on_progress=_bf_progress,
            )

        missing_after = sum(1 for r in records if not r.jd.strip())
        console.print(
            f"[green]Filled {missing_before - missing_after}/{missing_before} missing JDs.[/green]"
        )
        written_paths = export_jobs(records, output_prefix=out_target, output_format=typed_format)
        for path in written_paths:
            console.print(f"[green]Saved:[/green] {path}")
        raise typer.Exit(code=0)

    tp = time_posted.strip().lower()
    if tp not in {"24h", "week", "month", "any"}:
        raise typer.BadParameter(
            "Time posted must be one of: 24h, week, month, any.", param_hint="--time-posted"
        )
    typed_time_posted: TimePosted = tp  # type: ignore[assignment]

    sb = sort_by.strip().lower()
    if sb not in {"recent", "relevant"}:
        raise typer.BadParameter("Sort by must be one of: recent, relevant.", param_hint="--sort-by")
    typed_sort_by: SortBy = sb  # type: ignore[assignment]

    prompted = False
    if not job_title:
        job_title = typer.prompt("Job Title")
        prompted = True
    if count is None:
        count = typer.prompt("No of Jobs Required", type=int, default=10)
        prompted = True
    if not location:
        location = typer.prompt("Location")
        prompted = True
    if easy_apply is None:
        easy_apply = typer.confirm("Easy Apply only?", default=False) if prompted else False

    checkpoint_file = checkpoint
    if checkpoint_file is None and count > 100:
        checkpoint_file = str(_strip_known_extension(output).with_suffix(".checkpoint.jsonl"))

    try:
        params = JobSearchParams(
            job_title=job_title,
            num_jobs=count,
            location=location,
            easy_apply=easy_apply,
            exclude_easy_apply=exclude_easy_apply,
            time_posted=typed_time_posted,
            sort_by=typed_sort_by,
            prioritize_fresh=prioritize_fresh,
            exclude_reposted=exclude_reposted,
            exact_title_match=exact_match,
            use_playwright_fallback=fallback,
            resolve_redirects=resolve_redirects,
            use_sharding=shard,
            max_concurrency=concurrency,
            checkpoint_path=checkpoint_file,
            resume=resume,
            domain_id=domain,
            li_at=li_at or os.environ.get("LINKEDIN_LI_AT"),
        )
    except Exception as exc:
        console.print(f"[red]Invalid parameters:[/red] {exc}")
        raise typer.Exit(code=2) from exc

    with console.status("[bold cyan]Scraping LinkedIn jobs...[/bold cyan]") as status:
        def _status_progress(message: str) -> None:
            status.update(f"[bold cyan]{message}[/bold cyan]")
            _progress(message)

        try:
            records = scrape_jobs_sync(params, on_progress=_status_progress)
        except Exception as exc:
            console.print(f"[red]Scraping failed:[/red] {exc}")
            raise typer.Exit(code=1) from exc

    if not records:
        console.print("[yellow]No matching LinkedIn jobs were found.[/yellow]")
        raise typer.Exit(code=0)

    _render_table(records)
    written_paths = export_jobs(records, output_prefix=output, output_format=typed_format)
    for path in written_paths:
        console.print(f"[green]Saved:[/green] {path}")


if __name__ == "__main__":
    app()
