"""High-level orchestration combining Guest HTTP scraping and Playwright fallback."""

from __future__ import annotations

import asyncio
import logging
from typing import Callable

from linkedin_jobs_scraper.browser_fallback import (
    PlaywrightUnavailableError,
    scrape_with_playwright,
)
from linkedin_jobs_scraper.domain_rules import ScraperSettings
from linkedin_jobs_scraper.exporters import CheckpointStore
from linkedin_jobs_scraper.guest_client import GuestBlockedError, GuestJobClient
from linkedin_jobs_scraper.models import JobRecord, JobSearchParams

logger = logging.getLogger(__name__)


async def scrape_jobs(
    params: JobSearchParams,
    *,
    guest_client: GuestJobClient | None = None,
    playwright_fn: Callable[..., object] | None = None,
    on_progress: Callable[[str], None] | None = None,
    domain_settings: ScraperSettings | None = None,
) -> list[JobRecord]:
    """Scrape LinkedIn jobs matching params, falling back to Playwright if needed."""
    client = guest_client or GuestJobClient()
    fallback_runner = playwright_fn or scrape_with_playwright

    records: list[JobRecord] = []
    guest_blocked = False

    try:
        if domain_settings is not None:
            records = await client.scrape(params, on_progress=on_progress, domain_settings=domain_settings)
        else:
            records = await client.scrape(params, on_progress=on_progress)
    except GuestBlockedError as exc:
        guest_blocked = True
        logger.warning("Guest HTTP client blocked (%s).", exc)
        if on_progress:
            on_progress(f"Guest HTTP blocked ({exc}); checking Playwright fallback...")

    # Only invoke Playwright fallback when guest scraping got blocked or returned zero records.
    if params.use_playwright_fallback and (guest_blocked or len(records) == 0):
        needed = min(params.num_jobs - len(records), 100) if len(records) > 0 else params.num_jobs
        if needed > 0 and (guest_blocked or params.num_jobs <= 100):
            if on_progress and not guest_blocked:
                on_progress(
                    f"Guest HTTP returned 0/{params.num_jobs} jobs; trying Playwright fallback for {needed}..."
                )
            existing_ids = {r.jobid for r in records}
            checkpoint = CheckpointStore(params.checkpoint_path) if params.checkpoint_path else None
            try:
                extra = await fallback_runner(
                    params,
                    existing_ids=existing_ids,
                    needed_count=needed,
                    on_progress=on_progress,
                )
                added: list[JobRecord] = []
                for item in extra:
                    if item.jobid not in existing_ids:
                        existing_ids.add(item.jobid)
                        records.append(item)
                        added.append(item)
                if checkpoint and added:
                    checkpoint.append_many(added)
            except PlaywrightUnavailableError as exc:
                if guest_blocked and not records:
                    raise RuntimeError(
                        f"Guest HTTP scraping was blocked and Playwright fallback is unavailable: {exc}"
                    ) from exc
                logger.warning("Playwright fallback skipped: %s", exc)
                if on_progress:
                    on_progress(f"Playwright fallback unavailable: {exc}")

    return records[: params.num_jobs]


def scrape_jobs_sync(
    params: JobSearchParams,
    *,
    on_progress: Callable[[str], None] | None = None,
) -> list[JobRecord]:
    """Synchronous convenience wrapper around :func:`scrape_jobs`."""
    return asyncio.run(scrape_jobs(params, on_progress=on_progress))


async def backfill_job_descriptions(
    records: list[JobRecord],
    *,
    guest_client: GuestJobClient | None = None,
    max_concurrency: int = 16,
    li_at: str | None = None,
    resolve_redirects: bool = True,
    checkpoint_path: str | None = None,
    skip_easy_apply: bool = False,
    on_progress: Callable[[str], None] | None = None,
) -> list[JobRecord]:
    """Backfill missing JDs for existing JobRecord entries."""
    client = guest_client or GuestJobClient()
    checkpoint = CheckpointStore(checkpoint_path) if checkpoint_path else None
    return await client.backfill_missing_jds(
        records,
        max_concurrency=max_concurrency,
        li_at=li_at,
        resolve_redirects=resolve_redirects,
        on_progress=on_progress,
        checkpoint=checkpoint,
        skip_easy_apply=skip_easy_apply,
    )


def backfill_job_descriptions_sync(
    records: list[JobRecord],
    *,
    max_concurrency: int = 16,
    li_at: str | None = None,
    resolve_redirects: bool = True,
    checkpoint_path: str | None = None,
    skip_easy_apply: bool = False,
    on_progress: Callable[[str], None] | None = None,
) -> list[JobRecord]:
    """Synchronous convenience wrapper around :func:`backfill_job_descriptions`."""
    return asyncio.run(
        backfill_job_descriptions(
            records,
            max_concurrency=max_concurrency,
            li_at=li_at,
            resolve_redirects=resolve_redirects,
            checkpoint_path=checkpoint_path,
            skip_easy_apply=skip_easy_apply,
            on_progress=on_progress,
        )
    )
