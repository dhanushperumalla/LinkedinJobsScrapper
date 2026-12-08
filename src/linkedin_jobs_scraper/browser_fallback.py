"""Playwright Chromium fallback scraper for LinkedIn public job pages."""

from __future__ import annotations

import logging
from typing import Callable
from urllib.parse import urlencode

from linkedin_jobs_scraper.domain_rules import (
    ScraperSettings,
    build_domain_context,
    normalize_dedupe_key,
)
from linkedin_jobs_scraper.models import (
    SORT_BY_TO_PARAM,
    TIME_POSTED_TO_TPR,
    JobRecord,
    JobSearchParams,
)
from linkedin_jobs_scraper.parsers import (
    ParsedSearchCard,
    canonical_linkedin_job_url,
    is_external_company_url,
    parse_applicant_info,
    parse_job_detail,
    parse_search_cards,
    prioritize_job_records,
    title_matches_query,
    unwrap_apply_url,
)

logger = logging.getLogger(__name__)


class PlaywrightUnavailableError(RuntimeError):
    """Raised when Playwright or its Chromium browser binary is not installed."""


def build_search_url(params: JobSearchParams) -> str:
    """Build the public LinkedIn jobs search URL from JobSearchParams."""
    query: dict[str, str] = {
        "keywords": params.job_title,
        "location": params.location,
    }
    if params.easy_apply:
        query["f_AL"] = "true"
    sort_param = SORT_BY_TO_PARAM.get(params.sort_by)
    if sort_param:
        query["sortBy"] = sort_param
    tpr = TIME_POSTED_TO_TPR.get(params.time_posted)
    if tpr:
        query["f_TPR"] = tpr
    return f"https://www.linkedin.com/jobs/search?{urlencode(query)}"


async def scrape_with_playwright(
    params: JobSearchParams,
    *,
    existing_ids: set[str] | None = None,
    needed_count: int | None = None,
    on_progress: Callable[[str], None] | None = None,
    domain_settings: ScraperSettings | None = None,
) -> list[JobRecord]:
    """Scrape LinkedIn job listings using headless Chromium via Playwright."""
    try:
        from playwright.async_api import Error as PlaywrightError
        from playwright.async_api import async_playwright
    except ImportError as exc:
        raise PlaywrightUnavailableError(
            "Playwright is not installed. Install with `pip install playwright` and run `playwright install chromium`."
        ) from exc

    evaluator, _ = build_domain_context(
        domain_id=params.domain_id,
        custom_domain=params.custom_domain or params.job_title,
        use_domain_filter=params.use_domain_filter,
        settings=domain_settings,
    )
    seen_dedupe_keys: set[tuple[str, str, str]] = set()
    seen_ids = set(existing_ids or set())
    skip_easy_apply = not params.easy_apply and params.exclude_easy_apply
    target_new = needed_count if needed_count is not None else params.num_jobs
    if target_new <= 0:
        return []

    search_url = build_search_url(params)
    records: list[JobRecord] = []

    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            context = await browser.new_context(
                viewport={"width": 1366, "height": 900},
                user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/131.0.0.0 Safari/537.36"
                ),
                locale="en-US",
            )
            if params.li_at:
                await context.add_cookies(
                    [
                        {
                            "name": "li_at",
                            "value": params.li_at,
                            "domain": ".linkedin.com",
                            "path": "/",
                            "secure": True,
                        }
                    ]
                )
            page = await context.new_page()

            if on_progress:
                on_progress("Playwright fallback: loading LinkedIn search page...")
            await page.goto(search_url, wait_until="domcontentloaded", timeout=30000)
            await page.wait_for_timeout(1500)

            # Dismiss public sign-in modal if present.
            for dismiss_sel in (
                "button.modal__dismiss",
                "button[data-tracking-control-name*='dismiss']",
                "button[aria-label='Dismiss']",
            ):
                btn = page.locator(dismiss_sel).first
                if await btn.count() > 0 and await btn.is_visible():
                    try:
                        await btn.click(timeout=2000)
                        await page.wait_for_timeout(400)
                    except Exception:
                        pass

            # Scroll and click "See more jobs" until enough cards are present.
            cards: list[ParsedSearchCard] = []
            stagnant_rounds = 0
            while stagnant_rounds < 4:
                html = await page.content()
                parsed = parse_search_cards(html)
                fresh: list[ParsedSearchCard] = []
                for c in parsed:
                    if c.jobid in seen_ids:
                        continue
                    if evaluator is not None:
                        ok_card, _ = evaluator.pre_check_card(
                            title=c.title,
                            location=c.location,
                            posted_time=c.posted_time_text,
                            time_posted=params.time_posted,
                        )
                        if not ok_card:
                            seen_ids.add(c.jobid)
                            continue
                        if (
                            evaluator.is_unconfigured_custom
                            and params.exact_title_match
                            and not title_matches_query(c.title, params.job_title)
                        ):
                            seen_ids.add(c.jobid)
                            continue
                    elif params.exact_title_match and not title_matches_query(c.title, params.job_title):
                        seen_ids.add(c.jobid)
                        continue
                    if skip_easy_apply and c.is_easy_apply:
                        seen_ids.add(c.jobid)
                        continue
                    fresh.append(c)
                if len(fresh) >= target_new:
                    cards = fresh[:target_new]
                    break
                if len(fresh) > len(cards):
                    cards = fresh
                    stagnant_rounds = 0
                else:
                    stagnant_rounds += 1

                await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                await page.wait_for_timeout(1000)
                see_more = page.locator("button.infinite-scroller__show-more-button").first
                if await see_more.count() > 0 and await see_more.is_visible():
                    try:
                        await see_more.click(timeout=2000)
                        await page.wait_for_timeout(1200)
                    except Exception:
                        pass

            cards = cards[:target_new]
            import asyncio

            sem = asyncio.Semaphore(3)
            indexed_results: list[tuple[int, JobRecord]] = []

            async def _fetch_detail(idx: int, card: ParsedSearchCard) -> None:
                async with sem:
                    if on_progress:
                        on_progress(
                            f"Playwright fallback: inspecting job {idx + 1}/{len(cards)} ({card.jobid})"
                        )
                    detail_page = await context.new_page()
                    try:
                        await detail_page.goto(
                            canonical_linkedin_job_url(card.jobid),
                            wait_until="domcontentloaded",
                            timeout=25000,
                        )
                        try:
                            await detail_page.wait_for_selector(
                                ".show-more-less-html__markup, .description__text, script[type='application/ld+json'], h2:has-text('About the job'), h3:has-text('About the job')",
                                timeout=2500,
                            )
                        except Exception:
                            await detail_page.wait_for_timeout(400)
                        # Expand truncated 'Show more' / '... more' button under About the job when present.
                        for more_sel in (
                            "button.show-more-less-html__button--more",
                            "button[aria-label*='Show more']",
                            "button:has-text('more')",
                        ):
                            more_btn = detail_page.locator(more_sel).first
                            if await more_btn.count() > 0 and await more_btn.is_visible():
                                try:
                                    await more_btn.click(timeout=1200)
                                    await detail_page.wait_for_timeout(200)
                                    break
                                except Exception:
                                    pass
                        detail_html = await detail_page.content()
                        detail = parse_job_detail(detail_html, fallback_location=card.location)
                        if skip_easy_apply and (card.is_easy_apply or detail.is_easy_apply):
                            if on_progress:
                                on_progress(
                                    f"Playwright fallback: skipped Easy Apply job ({card.jobid})"
                                )
                            return

                        job_link = card.linkedin_url
                        if detail.company_portal_url:
                            job_link = detail.company_portal_url
                        elif detail.external_redirect_url and params.resolve_redirects:
                            try:
                                resp = await detail_page.goto(
                                    detail.external_redirect_url,
                                    wait_until="domcontentloaded",
                                    timeout=12000,
                                )
                                if resp and is_external_company_url(resp.url):
                                    job_link = resp.url
                                else:
                                    company_url, _ = unwrap_apply_url(detail_page.url)
                                    if company_url:
                                        job_link = company_url
                            except Exception:
                                pass

                        posted_time = detail.posted_time_text or card.posted_time_text
                        is_reposted = detail.is_reposted or card.is_reposted
                        app_count = detail.applicant_count
                        is_early = detail.is_early_applicant or card.is_early_applicant
                        applicants_label = detail.applicants_text
                        if not applicants_label and is_early:
                            app_count, is_early, applicants_label = parse_applicant_info(
                                "", card_early=True
                            )

                        rec = JobRecord(
                            jobid=card.jobid,
                            title=card.title,
                            company=card.company,
                            location=card.location,
                            type=detail.combined_type,
                            job_link=job_link,
                            jd=detail.jd,
                            posted_time=posted_time,
                            applicants=applicants_label,
                            applicant_count=app_count,
                            is_early_applicant=is_early,
                            is_reposted=is_reposted,
                        )
                        if evaluator is not None:
                            eval_res = evaluator.evaluate_record(rec, time_posted=params.time_posted)
                            if not eval_res.accepted:
                                return
                            if evaluator.rules.dedupe_by_company_title_location:
                                dkey = normalize_dedupe_key(rec.company, rec.title, rec.location)
                                if dkey in seen_dedupe_keys:
                                    return
                                seen_dedupe_keys.add(dkey)
                            rec = rec.model_copy(
                                update={
                                    "domain": eval_res.domain_name,
                                    "role_tier": eval_res.role_tier or "",
                                    "quality_score": eval_res.score,
                                    "matched_skills": eval_res.matched_skills or [],
                                }
                            )
                        indexed_results.append((idx, rec))
                    except Exception as exc:
                        logger.debug("Playwright detail failed for %s: %s", card.jobid, exc)
                        if not skip_easy_apply:
                            indexed_results.append(
                                (
                                    idx,
                                    JobRecord(
                                        jobid=card.jobid,
                                        title=card.title,
                                        company=card.company,
                                        location=card.location,
                                        type="N/A",
                                        job_link=card.linkedin_url,
                                    ),
                                )
                            )
                    finally:
                        await detail_page.close()

            await asyncio.gather(*(_fetch_detail(i, c) for i, c in enumerate(cards)))
            indexed_results.sort(key=lambda item: item[0])
            for _, rec in indexed_results:
                seen_ids.add(rec.jobid)
                records.append(rec)

            await browser.close()
    except PlaywrightError as exc:
        msg = str(exc)
        if "Executable doesn't exist" in msg or "playwright install" in msg.lower():
            raise PlaywrightUnavailableError(
                "Playwright Chromium browser is not installed. Run `playwright install chromium`."
            ) from exc
        raise

    if params.prioritize_fresh:
        records = prioritize_job_records(records, time_posted=params.time_posted)
    if params.exclude_reposted:
        records = [r for r in records if not r.is_reposted]
    return records
