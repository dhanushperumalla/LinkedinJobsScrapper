"""Async HTTP client for LinkedIn's public guest job search and detail endpoints."""

from __future__ import annotations

import asyncio
from collections import deque
import logging
import random
import time
from typing import Callable, Literal
from urllib.parse import urljoin

import httpx

from linkedin_jobs_scraper.domain_rules import (
    ScraperSettings,
    build_domain_context,
    normalize_dedupe_key,
)
from linkedin_jobs_scraper.exporters import CheckpointStore
from linkedin_jobs_scraper.models import (
    SORT_BY_TO_PARAM,
    TIME_POSTED_TO_TPR,
    JobRecord,
    JobSearchParams,
)
from linkedin_jobs_scraper.parsers import (
    ParsedJobDetail,
    ParsedSearchCard,
    canonical_linkedin_job_url,
    infer_type_from_card,
    is_external_company_url,
    parse_applicant_info,
    parse_job_detail,
    parse_search_cards,
    prioritize_job_records,
    title_matches_query,
    unwrap_apply_url,
)
from linkedin_jobs_scraper.sharding import SearchShard, generate_search_shards

logger = logging.getLogger(__name__)

GUEST_SEARCH_URL = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
GUEST_DETAIL_URL = "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{jobid}"
VOYAGER_DETAIL_URL = "https://www.linkedin.com/voyager/api/jobs/jobPostings/{jobid}"

_USER_AGENTS = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
)

DEFAULT_HEADERS = {
    "User-Agent": _USER_AGENTS[0],
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.linkedin.com/jobs/search",
}

EndpointKind = Literal["guest", "view"]


class GuestBlockedError(RuntimeError):
    """Raised when LinkedIn blocks or rate-limits guest HTTP requests."""


class _AdaptiveRateLimiter:
    """Independent rate limiter for search, guest detail API, and canonical job view pages."""

    def __init__(self, base_delay_range: tuple[float, float]) -> None:
        self._base_delay_range = base_delay_range
        self._extra_delay: float = 0.0
        self._search_cooldown_until: float = 0.0
        self._search_streak: int = 0
        self._cooldown_until: dict[EndpointKind, float] = {"guest": 0.0, "view": 0.0}
        self._streak: dict[EndpointKind, int] = {"guest": 0, "view": 0}
        self._lock = asyncio.Lock()

    @property
    def has_delay(self) -> bool:
        return self._base_delay_range[1] > 0

    async def wait_search(self) -> None:
        async with self._lock:
            wait = max(0.0, self._search_cooldown_until - time.monotonic())
            extra = self._extra_delay * 0.5
        if wait > 0:
            await asyncio.sleep(wait)
        low, high = self._base_delay_range
        if high > 0:
            await asyncio.sleep(random.uniform(low * 0.25, high * 0.55) + extra)

    async def record_search_success(self) -> None:
        async with self._lock:
            self._search_streak = 0
            self._extra_delay = max(0.0, self._extra_delay * 0.85 - 0.005)

    async def record_search_rate_limit(self) -> float:
        async with self._lock:
            self._search_streak += 1
            if not self.has_delay:
                return 0.0
            wait_s = min(15.0, 1.5 * (2 ** min(self._search_streak - 1, 3))) + random.uniform(0.2, 0.8)
            self._search_cooldown_until = max(self._search_cooldown_until, time.monotonic() + wait_s)
            self._extra_delay = min(0.45, self._extra_delay + 0.03)
            return wait_s

    async def choose_primary_endpoint(self) -> EndpointKind:
        """Prefer guest API when healthy, shifting to the endpoint with shorter cooldown if throttled."""
        async with self._lock:
            now = time.monotonic()
            guest_cd = self._cooldown_until["guest"]
            view_cd = self._cooldown_until["view"]
            if now < guest_cd and view_cd < guest_cd:
                return "view"
            return "guest"

    async def is_cooling_down(self, endpoint: EndpointKind) -> bool:
        async with self._lock:
            return time.monotonic() < self._cooldown_until[endpoint]

    async def wait_detail(self, endpoint: EndpointKind) -> None:
        async with self._lock:
            now = time.monotonic()
            wait = max(0.0, self._cooldown_until[endpoint] - now)
            other: EndpointKind = "view" if endpoint == "guest" else "guest"
            other_wait = max(0.0, self._cooldown_until[other] - now)
            # If the chosen endpoint is cooling down while both were throttled, wait for the shorter one.
            if wait > 0 and other_wait < wait:
                wait = other_wait
            extra = self._extra_delay
        if wait > 0:
            # Stagger concurrent workers waking from cooldown to avoid thundering-herd 429s.
            await asyncio.sleep(wait + random.uniform(0.05, 0.35))
        low, high = self._base_delay_range
        if high > 0:
            await asyncio.sleep(random.uniform(low * 0.2, high * 0.55) + extra)

    async def record_detail_success(self, endpoint: EndpointKind) -> None:
        async with self._lock:
            self._streak[endpoint] = 0
            self._cooldown_until[endpoint] = 0.0
            self._extra_delay = max(0.0, self._extra_delay * 0.7 - 0.01)

    async def record_detail_rate_limit(self, endpoint: EndpointKind) -> float:
        async with self._lock:
            if not self.has_delay:
                self._streak[endpoint] += 1
                return 0.0
            now = time.monotonic()
            # Avoid escalating streak multiple times for the same concurrent burst window.
            if now < self._cooldown_until[endpoint]:
                return 0.0
            self._streak[endpoint] += 1
            streak = self._streak[endpoint]
            if streak == 1:
                cooldown = 0.8
            elif streak == 2:
                cooldown = 2.0
            else:
                cooldown = min(8.0, 2.0 * streak)
            self._cooldown_until[endpoint] = now + cooldown
            other: EndpointKind = "view" if endpoint == "guest" else "guest"
            # If the alternate endpoint is healthy, don't sleep here so we fail over immediately.
            if now >= self._cooldown_until[other] and self._streak[other] == 0:
                return 0.0
            self._extra_delay = min(0.12, self._extra_delay + 0.015)
            return min(2.5, 0.6 * streak) + random.uniform(0.05, 0.25)


class _RedirectGuard:
    """Disables repeated externalApply redirect probes when LinkedIn login-gates them."""

    def __init__(self, *, threshold: int = 8) -> None:
        self.enabled: bool = True
        self._streak: int = 0
        self._threshold = threshold

    def record_result(self, resolved_url: str | None) -> None:
        if resolved_url:
            self._streak = 0
            return
        self._streak += 1
        if self._streak >= self._threshold:
            self.enabled = False


class _ViewAuthwallGuard:
    """Disables unauthenticated /jobs/view/ fallback after repeated authwall redirects."""

    def __init__(self, *, threshold: int = 4) -> None:
        self.enabled: bool = True
        self._streak: int = 0
        self._threshold = threshold

    @property
    def had_authwall(self) -> bool:
        return self._streak > 0

    def record_success(self) -> None:
        self._streak = 0

    def record_authwall(self) -> None:
        self._streak += 1
        if self._streak >= self._threshold:
            self.enabled = False


def _format_location_with_workplace(location: str, workplace_type: str) -> str:
    """Include (Remote)/(Hybrid) in Location to match manual_jobs_template.csv when known."""
    if not workplace_type or workplace_type not in {"Remote", "Hybrid"}:
        return location
    if workplace_type.lower() in location.lower():
        return location
    return f"{location} ({workplace_type})"


def _merge_card_type(card: ParsedSearchCard, shard_inferred_type: str) -> str:
    inferred = infer_type_from_card(card.title, card.location)
    parts: list[str] = []
    for candidate in (inferred, shard_inferred_type):
        if not candidate or candidate == "N/A":
            continue
        for token in candidate.split("|"):
            cleaned = token.strip()
            if cleaned and cleaned.lower() not in {p.lower() for p in parts}:
                parts.append(cleaned)
    return " | ".join(parts) if parts else "N/A"


def _detail_request_headers(rotate: bool) -> dict[str, str]:
    if not rotate:
        return {}
    return {
        "User-Agent": random.choice(_USER_AGENTS),
        "Accept-Language": "en-US,en;q=0.9",
    }


class GuestJobClient:
    """Scrapes LinkedIn public guest job endpoints using async httpx."""

    def __init__(
        self,
        *,
        timeout: float = 20.0,
        max_retries: int = 3,
        delay_range: tuple[float, float] = (0.03, 0.09),
        batch_size: int = 25,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._timeout = timeout
        self._max_retries = max_retries
        self._delay_range = delay_range
        self._batch_size = max(1, batch_size)
        self._transport = transport

    def _build_async_client(
        self,
        *,
        li_at: str | None = None,
    ) -> tuple[httpx.AsyncClient, str | None]:
        cookies: dict[str, str] = {}
        csrf_token: str | None = None
        if li_at:
            cookies["li_at"] = li_at
            cookies["JSESSIONID"] = '"ajax:0000000000000000000"'
            csrf_token = "ajax:0000000000000000000"

        client_holder: list[httpx.AsyncClient] = []

        async def _clear_tracking_cookies(response: httpx.Response) -> None:
            # Keep unauthenticated requests stateless like Apps Script UrlFetchApp
            # so LinkedIn tracking cookies do not trigger session authwalls.
            if not li_at and client_holder:
                client_holder[0].cookies.clear()

        client = httpx.AsyncClient(
            headers=DEFAULT_HEADERS,
            cookies=cookies,
            timeout=self._timeout,
            follow_redirects=True,
            limits=httpx.Limits(max_connections=80, max_keepalive_connections=50),
            event_hooks={"response": [_clear_tracking_cookies]},
            transport=self._transport,
        )
        client_holder.append(client)
        return client, csrf_token

    async def _get_search_with_retries(
        self,
        client: httpx.AsyncClient,
        url: str,
        *,
        params: dict[str, str] | None = None,
        limiter: _AdaptiveRateLimiter | None = None,
    ) -> httpx.Response:
        last_status: int | None = None
        for attempt in range(self._max_retries + 1):
            if limiter:
                await limiter.wait_search()
            try:
                response = await client.get(url, params=params)
            except httpx.HTTPError as exc:
                if attempt >= self._max_retries:
                    raise GuestBlockedError(f"Network error requesting {url}: {exc}") from exc
                if limiter and limiter.has_delay:
                    await asyncio.sleep(float(2**attempt))
                continue

            last_status = response.status_code
            if response.status_code == 200:
                body_lower = response.text[:1500].lower()
                if "authwall" in str(response.url).lower() or "security verification" in body_lower:
                    raise GuestBlockedError("LinkedIn returned an authwall or security check.")
                if limiter:
                    await limiter.record_search_success()
                return response

            if response.status_code == 999:
                raise GuestBlockedError("LinkedIn returned HTTP 999 (anti-bot block).")

            if response.status_code in {429, 500, 502, 503, 504}:
                if attempt >= self._max_retries:
                    raise GuestBlockedError(
                        f"LinkedIn returned HTTP {response.status_code} after {self._max_retries + 1} attempts."
                    )
                backoff = (
                    await limiter.record_search_rate_limit()
                    if limiter
                    else ((2**attempt) + random.uniform(0.3, 1.0) if self._delay_range[1] > 0 else 0.0)
                )
                logger.debug("Search HTTP %s on %s; backing off %.2fs", response.status_code, url, backoff)
                if backoff > 0:
                    await asyncio.sleep(backoff)
                continue

            return response

        raise GuestBlockedError(f"Failed request to {url} (last status={last_status}).")

    async def fetch_search_page(
        self,
        client: httpx.AsyncClient,
        *,
        keywords: str,
        location: str,
        start: int,
        easy_apply: bool,
        time_posted: str = "24h",
        sort_by: str = "recent",
        extra_params: dict[str, str] | None = None,
        limiter: _AdaptiveRateLimiter | None = None,
    ) -> list[ParsedSearchCard]:
        """Fetch and parse one page of guest job search cards."""
        params: dict[str, str] = {
            "keywords": keywords,
            "location": location,
            "start": str(start),
        }
        if easy_apply:
            params["f_AL"] = "true"
        sort_param = SORT_BY_TO_PARAM.get(sort_by)
        if sort_param:
            params["sortBy"] = sort_param
        if extra_params:
            params.update(extra_params)
        tpr = TIME_POSTED_TO_TPR.get(time_posted)
        if tpr:
            params["f_TPR"] = tpr

        response = await self._get_search_with_retries(
            client, GUEST_SEARCH_URL, params=params, limiter=limiter
        )
        if response.status_code != 200 or not response.text.strip():
            return []
        return parse_search_cards(response.text)

    async def resolve_external_redirect(
        self,
        client: httpx.AsyncClient,
        redirect_url: str,
        *,
        max_hops: int = 3,
    ) -> str | None:
        """Follow LinkedIn externalApply redirects to discover the company portal URL."""
        current = redirect_url
        for _ in range(max_hops):
            company_url, next_redirect = unwrap_apply_url(current)
            if company_url:
                return company_url
            if is_external_company_url(current):
                return current

            target = next_redirect or current
            try:
                response = await client.get(target, follow_redirects=False, timeout=4.0)
            except httpx.HTTPError:
                return None

            location = response.headers.get("location")
            if not location:
                return None

            resolved = urljoin(str(response.url), location)
            company_url, next_redirect = unwrap_apply_url(resolved)
            if company_url:
                return company_url
            if is_external_company_url(resolved):
                return resolved
            if next_redirect:
                current = next_redirect
                continue
            return None
        return None

    async def _fetch_voyager_detail(
        self,
        client: httpx.AsyncClient,
        jobid: str,
        csrf_token: str,
    ) -> tuple[str | None, str | None, str, bool]:
        """Use authenticated Voyager jobPosting JSON to read companyApplyUrl, workplace type, JD, and Easy Apply flag."""
        url = VOYAGER_DETAIL_URL.format(jobid=jobid)
        try:
            resp = await client.get(
                url,
                headers={"csrf-token": csrf_token, "accept": "application/json"},
                timeout=15.0,
            )
            if resp.status_code != 200:
                return None, None, "", False
            data = resp.json()
        except Exception:
            return None, None, "", False

        company_url: str | None = None
        is_easy_apply = False
        apply_method = data.get("applyMethod")
        if isinstance(apply_method, dict):
            offsite = apply_method.get("com.linkedin.voyager.jobs.OffsiteApply") or apply_method.get(
                "offsiteApply"
            )
            if isinstance(offsite, dict):
                raw_url = offsite.get("companyApplyUrl")
                if isinstance(raw_url, str) and is_external_company_url(raw_url):
                    company_url = raw_url
            if any(
                key in apply_method
                for key in (
                    "com.linkedin.voyager.jobs.SimpleOnsiteApply",
                    "com.linkedin.voyager.jobs.ComplexOnsiteApply",
                    "simpleOnsiteApply",
                    "complexOnsiteApply",
                    "onsiteApply",
                )
            ):
                is_easy_apply = True

        workplace: str | None = None
        wp_types = data.get("workplaceTypes")
        if isinstance(wp_types, list) and wp_types:
            wp_str = " ".join(str(x) for x in wp_types).lower()
            if "remote" in wp_str or "urn:li:fs_workplacetype:2" in wp_str:
                workplace = "Remote"
            elif "hybrid" in wp_str or "urn:li:fs_workplacetype:3" in wp_str:
                workplace = "Hybrid"
            elif "on-site" in wp_str or "onsite" in wp_str or "urn:li:fs_workplacetype:1" in wp_str:
                workplace = "On-site"

        jd_text = ""
        desc_obj = data.get("description")
        if isinstance(desc_obj, dict):
            raw_desc = desc_obj.get("text")
            if isinstance(raw_desc, str):
                jd_text = raw_desc.strip()
        elif isinstance(desc_obj, str):
            jd_text = desc_obj.strip()

        return company_url, workplace, jd_text, is_easy_apply

    async def _try_endpoint(
        self,
        client: httpx.AsyncClient,
        *,
        endpoint: EndpointKind,
        url: str,
        fallback_location: str,
        limiter: _AdaptiveRateLimiter | None,
        skip_easy_apply: bool = False,
        need_apply_links: bool = True,
        view_guard: _ViewAuthwallGuard | None = None,
    ) -> tuple[ParsedJobDetail | None, bool, bool]:
        """Fetch one detail endpoint. Returns (detail_if_useful, rate_limited, transient_error)."""
        rotate_headers = bool(limiter and limiter.has_delay)
        try:
            response = await client.get(
                url,
                headers=_detail_request_headers(rotate_headers),
                timeout=min(self._timeout, 10.0),
            )
        except httpx.HTTPError as exc:
            logger.debug("Detail HTTP error (%s) for %s: %s", endpoint, url, exc)
            return None, False, True

        if response.status_code == 200 and response.text.strip():
            if endpoint == "view" and "authwall" in str(response.url).lower():
                if view_guard is not None:
                    view_guard.record_authwall()
                return None, True, False
            detail = parse_job_detail(
                response.text,
                fallback_location=fallback_location,
                need_easy_apply=skip_easy_apply,
                need_apply_links=need_apply_links,
            )
            if (skip_easy_apply and detail.is_easy_apply) or detail.jd or detail.employment_type or detail.workplace_type:
                if endpoint == "view" and view_guard is not None:
                    view_guard.record_success()
                if limiter:
                    await limiter.record_detail_success(endpoint)
                return detail, False, False
            return None, False, False

        if response.status_code in {429, 999}:
            if limiter:
                await limiter.record_detail_rate_limit(endpoint)
            return None, True, False

        if response.status_code in {500, 502, 503, 504}:
            return None, False, True

        return None, False, False

    async def _fetch_job_record_with_status(
        self,
        client: httpx.AsyncClient,
        card: ParsedSearchCard,
        *,
        resolve_redirects: bool = True,
        csrf_token: str | None = None,
        limiter: _AdaptiveRateLimiter | None = None,
        shard_inferred_type: str = "",
        prefer_view_first: bool = False,
        fast_fail_on_429: bool = False,
        skip_easy_apply: bool = False,
        need_apply_links: bool = True,
        redirect_guard: _RedirectGuard | None = None,
        view_guard: _ViewAuthwallGuard | None = None,
    ) -> tuple[JobRecord, bool, bool]:
        """Enrich a search card and return (JobRecord, detail_fetched, is_easy_apply)."""
        detail = ParsedJobDetail()
        detail_fetched = False
        guest_url = GUEST_DETAIL_URL.format(jobid=card.jobid)
        view_url = card.linkedin_url

        has_delay = bool(limiter and limiter.has_delay)
        max_attempts = 1 if (fast_fail_on_429 and has_delay) else (max(self._max_retries, 2) + 1)
        view_allowed = bool(csrf_token) or view_guard is None or view_guard.enabled

        for attempt in range(max_attempts):
            if prefer_view_first and view_allowed:
                primary: EndpointKind = "view"
            elif limiter:
                primary = await limiter.choose_primary_endpoint()
                if primary == "view" and (
                    not view_allowed
                    or (not csrf_token and view_guard is not None and view_guard.had_authwall)
                ):
                    primary = "guest"
            else:
                primary = "guest"
            secondary: EndpointKind = "view" if primary == "guest" else "guest"

            if limiter:
                await limiter.wait_detail(primary)

            primary_url = view_url if primary == "view" else guest_url
            parsed, rate_limited, transient = await self._try_endpoint(
                client,
                endpoint=primary,
                url=primary_url,
                fallback_location=card.location,
                limiter=limiter,
                skip_easy_apply=skip_easy_apply,
                need_apply_links=need_apply_links,
                view_guard=view_guard if not csrf_token else None,
            )
            if parsed is not None:
                detail = parsed
                detail_fetched = True
                break

            # Fall back to the alternate endpoint (canonical /jobs/view/ or guest API)
            # whenever the primary endpoint is throttled, empty, or missing JD/metadata.
            can_try_secondary = secondary == "guest" or bool(csrf_token) or view_guard is None or view_guard.enabled
            try_secondary = (rate_limited or parsed is None) and can_try_secondary
            if try_secondary and (
                not limiter or not await limiter.is_cooling_down(secondary) or not has_delay
            ):
                secondary_url = view_url if secondary == "view" else guest_url
                sec_parsed, sec_rl, sec_transient = await self._try_endpoint(
                    client,
                    endpoint=secondary,
                    url=secondary_url,
                    fallback_location=card.location,
                    limiter=limiter,
                    skip_easy_apply=skip_easy_apply,
                    need_apply_links=need_apply_links,
                    view_guard=view_guard if not csrf_token else None,
                )
                if sec_parsed is not None:
                    detail = sec_parsed
                    detail_fetched = True
                    break
                rate_limited = rate_limited or sec_rl
                transient = transient or sec_transient

            if (rate_limited or transient) and attempt < max_attempts - 1:
                if has_delay:
                    await asyncio.sleep(min(2.5, 0.5 * (attempt + 1)))
                continue
            break

        if csrf_token and not (skip_easy_apply and detail.is_easy_apply) and (
            not detail.company_portal_url or not detail.workplace_type or not detail.jd
        ):
            voyager_url, voyager_wp, voyager_jd, voyager_easy_apply = await self._fetch_voyager_detail(
                client, card.jobid, csrf_token
            )
            if voyager_easy_apply:
                detail.is_easy_apply = True
            if voyager_url and not detail.company_portal_url:
                detail.company_portal_url = voyager_url
            if voyager_wp and not detail.workplace_type:
                detail.workplace_type = voyager_wp
            if voyager_jd and not detail.jd:
                detail.jd = voyager_jd
                detail_fetched = True

        is_easy_apply = card.is_easy_apply or detail.is_easy_apply
        if skip_easy_apply and is_easy_apply:
            placeholder = JobRecord(
                jobid=card.jobid,
                title=card.title,
                company=card.company,
                location=card.location,
                type="N/A",
                job_link=card.linkedin_url,
            )
            return placeholder, detail_fetched, True

        job_link = card.linkedin_url
        if detail.company_portal_url:
            job_link = detail.company_portal_url
        elif (
            detail.external_redirect_url
            and resolve_redirects
            and (csrf_token or redirect_guard is None or redirect_guard.enabled)
        ):
            resolved = await self.resolve_external_redirect(client, detail.external_redirect_url)
            if not csrf_token and redirect_guard is not None:
                redirect_guard.record_result(resolved)
            if resolved:
                job_link = resolved

        if detail_fetched or detail.employment_type or detail.workplace_type:
            combined_type = detail.combined_type
            if shard_inferred_type and shard_inferred_type.lower() not in combined_type.lower():
                combined_type = (
                    f"{combined_type} | {shard_inferred_type}"
                    if combined_type != "N/A"
                    else shard_inferred_type
                )
        else:
            combined_type = _merge_card_type(card, shard_inferred_type)

        formatted_location = _format_location_with_workplace(
            card.location, detail.workplace_type or shard_inferred_type
        )

        posted_time = detail.posted_time_text or card.posted_time_text
        is_reposted = detail.is_reposted or card.is_reposted
        app_count = detail.applicant_count
        is_early = detail.is_early_applicant or card.is_early_applicant
        applicants_label = detail.applicants_text
        if not applicants_label and is_early:
            app_count, is_early, applicants_label = parse_applicant_info("", card_early=True)

        record = JobRecord(
            jobid=card.jobid,
            title=card.title,
            company=card.company,
            location=formatted_location,
            type=combined_type,
            job_link=job_link,
            jd=detail.jd,
            posted_time=posted_time,
            applicants=applicants_label,
            applicant_count=app_count,
            is_early_applicant=is_early,
            is_reposted=is_reposted,
        )
        return record, detail_fetched, is_easy_apply

    async def fetch_job_record(
        self,
        client: httpx.AsyncClient,
        card: ParsedSearchCard,
        *,
        resolve_redirects: bool = True,
        csrf_token: str | None = None,
        limiter: _AdaptiveRateLimiter | None = None,
        shard_inferred_type: str = "",
    ) -> JobRecord:
        """Enrich a search card with job detail metadata and resolved job_link."""
        record, _, _ = await self._fetch_job_record_with_status(
            client,
            card,
            resolve_redirects=resolve_redirects,
            csrf_token=csrf_token,
            limiter=limiter,
            shard_inferred_type=shard_inferred_type,
        )
        return record

    async def backfill_missing_jds(
        self,
        records: list[JobRecord],
        *,
        max_concurrency: int = 16,
        li_at: str | None = None,
        resolve_redirects: bool = True,
        on_progress: Callable[[str], None] | None = None,
        checkpoint: CheckpointStore | None = None,
        target_ids: set[str] | None = None,
        skip_easy_apply: bool = False,
        assume_details_healthy: bool = False,
    ) -> list[JobRecord]:
        """Fetch missing JDs from LinkedIn detail/view endpoints."""
        indices_to_fill = [
            idx
            for idx, rec in enumerate(records)
            if not rec.jd.strip() and (target_ids is None or rec.jobid in target_ids)
        ]
        if not indices_to_fill:
            return records

        limiter = _AdaptiveRateLimiter(self._delay_range)
        redirect_guard = _RedirectGuard()
        view_guard = _ViewAuthwallGuard()
        worker_count = min(max(1, max_concurrency), 20) if limiter.has_delay else 1
        semaphore = asyncio.Semaphore(worker_count)

        updated_records = list(records)
        removed_easy_ids: set[str] = set()
        verified_ids: set[str] = set()
        consecutive_failures = 0
        stop_early = False
        state_lock = asyncio.Lock()
        pending_ckpt: list[JobRecord] = []
        done_count = 0
        filled_count = 0

        client, csrf_token = self._build_async_client(li_at=li_at)
        async with client:
            async def _run_pass(pass_indices: list[int], pass_label: str) -> list[int]:
                nonlocal consecutive_failures, stop_early, done_count, filled_count
                retry_indices: list[int] = []
                total_in_pass = len(pass_indices)
                done_count = 0

                async def _fill_one(list_idx: int) -> None:
                    nonlocal consecutive_failures, stop_early, done_count, filled_count
                    async with semaphore:
                        if stop_early:
                            return
                        rec = updated_records[list_idx]
                        already_external = is_external_company_url(rec.job_link)
                        async with state_lock:
                            done_count += 1
                            current_num = done_count
                        if on_progress:
                            on_progress(
                                f"{pass_label} {current_num}/{total_in_pass} "
                                f"(filled {filled_count}): {rec.title} ({rec.jobid})"
                            )
                        card = ParsedSearchCard(
                            jobid=rec.jobid,
                            title=rec.title,
                            company=rec.company,
                            location=rec.location,
                            linkedin_url=canonical_linkedin_job_url(rec.jobid),
                        )
                        fetched, detail_fetched, is_easy_apply = await self._fetch_job_record_with_status(
                            client,
                            card,
                            resolve_redirects=resolve_redirects and not already_external,
                            csrf_token=csrf_token,
                            limiter=limiter,
                            prefer_view_first=False,
                            fast_fail_on_429=True,
                            skip_easy_apply=skip_easy_apply,
                            need_apply_links=not already_external,
                            redirect_guard=redirect_guard,
                            view_guard=view_guard,
                        )
                        async with state_lock:
                            if skip_easy_apply and is_easy_apply:
                                consecutive_failures = 0
                                removed_easy_ids.add(rec.jobid)
                                if on_progress:
                                    on_progress(
                                        f"Skipped Easy Apply job during backfill: {rec.title} ({rec.jobid})"
                                    )
                            elif fetched.jd.strip():
                                consecutive_failures = 0
                                verified_ids.add(rec.jobid)
                                filled_count += 1
                                merged_link = (
                                    rec.job_link
                                    if already_external
                                    else (
                                        fetched.job_link
                                        if is_external_company_url(fetched.job_link)
                                        else rec.job_link
                                    )
                                )
                                merged = JobRecord(
                                    jobid=rec.jobid,
                                    title=rec.title,
                                    company=rec.company,
                                    location=fetched.location or rec.location,
                                    type=fetched.type if fetched.type != "N/A" else rec.type,
                                    job_link=merged_link,
                                    jd=fetched.jd,
                                    posted_time=fetched.posted_time or rec.posted_time,
                                    applicants=fetched.applicants or rec.applicants,
                                    applicant_count=(
                                        fetched.applicant_count
                                        if fetched.applicant_count is not None
                                        else rec.applicant_count
                                    ),
                                    is_early_applicant=(
                                        fetched.is_early_applicant or rec.is_early_applicant
                                    ),
                                    is_reposted=fetched.is_reposted or rec.is_reposted,
                                )
                                updated_records[list_idx] = merged
                                if checkpoint:
                                    pending_ckpt.append(merged)
                                    if len(pending_ckpt) >= self._batch_size:
                                        checkpoint.append_many(pending_ckpt)
                                        pending_ckpt.clear()
                            elif detail_fetched:
                                consecutive_failures = 0
                                verified_ids.add(rec.jobid)
                            else:
                                consecutive_failures += 1
                                retry_indices.append(list_idx)
                                if limiter.has_delay and consecutive_failures >= 25:
                                    stop_early = True

                await asyncio.gather(*(_fill_one(idx) for idx in pass_indices))
                return retry_indices

            retry_queue = await _run_pass(indices_to_fill, "Backfilling JD")
            if (
                retry_queue
                and not stop_early
                and limiter.has_delay
                and (verified_ids or removed_easy_ids)
            ):
                await asyncio.sleep(1.0)
                consecutive_failures = 0
                await _run_pass(retry_queue, "Retrying missing JD")

            if checkpoint and pending_ckpt:
                checkpoint.append_many(pending_ckpt)
                pending_ckpt.clear()

        if skip_easy_apply:
            target_set = {records[idx].jobid for idx in indices_to_fill}
            any_detail_resolved = bool(assume_details_healthy or verified_ids or removed_easy_ids)
            filtered_records: list[JobRecord] = []
            for rec in updated_records:
                if rec.jobid in removed_easy_ids:
                    continue
                # If detail endpoints worked during backfill, drop still-unverified target records
                # because guest search cards do not expose Easy Apply status.
                if (
                    any_detail_resolved
                    and rec.jobid in target_set
                    and rec.jobid not in verified_ids
                ):
                    continue
                filtered_records.append(rec)

            if len(filtered_records) != len(updated_records):
                updated_records = filtered_records
                if checkpoint:
                    checkpoint.save_all(updated_records)

        return updated_records

    async def scrape(
        self,
        params: JobSearchParams,
        *,
        on_progress: Callable[[str], None] | None = None,
        domain_settings: ScraperSettings | None = None,
    ) -> list[JobRecord]:
        """Collect up to params.num_jobs records using pipelined search + detail enrichment."""
        evaluator, domain_keywords = build_domain_context(
            domain_id=params.domain_id,
            custom_domain=params.custom_domain or params.job_title,
            use_domain_filter=params.use_domain_filter,
            settings=domain_settings,
        )

        records_by_id: dict[str, JobRecord] = {}
        needs_backfill_ids: set[str] = set()
        seen_dedupe_keys: set[tuple[str, str, str]] = set()
        checkpoint = CheckpointStore(params.checkpoint_path) if params.checkpoint_path else None
        if checkpoint and params.resume:
            loaded = checkpoint.load()
            for jid, rec in loaded.items():
                if evaluator is None and params.exact_title_match and not title_matches_query(rec.title, params.job_title):
                    continue
                if evaluator is not None:
                    ok_card, _ = evaluator.pre_check_card(
                        title=rec.title,
                        location=rec.location,
                        posted_time=rec.posted_time,
                        time_posted=params.time_posted,
                    )
                    if not ok_card:
                        continue
                    if evaluator.rules.dedupe_by_company_title_location:
                        dkey = normalize_dedupe_key(rec.company, rec.title, rec.location)
                        if dkey in seen_dedupe_keys:
                            continue
                        seen_dedupe_keys.add(dkey)
                records_by_id[jid] = rec
                if not rec.jd.strip():
                    needs_backfill_ids.add(rec.jobid)
            if records_by_id and on_progress:
                on_progress(f"Resumed {len(records_by_id)} jobs from checkpoint.")

        if len(records_by_id) >= params.num_jobs and not needs_backfill_ids:
            return list(records_by_id.values())[: params.num_jobs]

        shards: list[SearchShard] = (
            generate_search_shards(
                params.job_title,
                params.location,
                time_posted=params.time_posted,
                domain_keywords=domain_keywords,
            )
            if params.use_sharding
            else [SearchShard(keywords=params.job_title, location=params.location)]
        )

        skip_easy_apply = not params.easy_apply and params.exclude_easy_apply
        limiter = _AdaptiveRateLimiter(self._delay_range)
        redirect_guard = _RedirectGuard()
        view_guard = _ViewAuthwallGuard()
        seen_card_ids: set[str] = set(records_by_id.keys())
        max_seen_id: int = max((int(jid) for jid in seen_card_ids if jid.isdigit()), default=0)
        worker_count = params.max_concurrency if limiter.has_delay else 1
        shard_cursor = 0
        shard_start = 0
        shards_exhausted = False
        any_detail_fetched_in_run = False
        buffered_cards: list[tuple[ParsedSearchCard, str]] = []
        max_passes = 4 if (skip_easy_apply or evaluator is not None) else 1

        def _mark_seen(jobid: str) -> None:
            nonlocal max_seen_id
            seen_card_ids.add(jobid)
            if jobid.isdigit():
                val = int(jobid)
                if val > max_seen_id:
                    max_seen_id = val

        client, csrf_token = self._build_async_client(li_at=params.li_at)
        async with client:
            for pass_num in range(max_passes):
                if (len(records_by_id) < params.num_jobs) and (
                    not shards_exhausted or buffered_cards
                ):
                    queue: asyncio.Queue[tuple[int, ParsedSearchCard, str] | None] = asyncio.Queue(
                        maxsize=max(60, worker_count * 10)
                    )
                    completed_items: list[tuple[int, JobRecord, bool]] = []
                    pending_ckpt: list[JobRecord] = []
                    ckpt_lock = asyncio.Lock()
                    in_flight_count = 0
                    accepted_count = 0
                    queued_count = 0
                    enriched_count = len(records_by_id)
                    next_order_idx = 0
                    search_blocked_count = 0
                    dry_micro_shards = 0

                    async def _enqueue_card(card: ParsedSearchCard, inferred_type: str) -> bool:
                        nonlocal in_flight_count, queued_count, next_order_idx
                        if card.jobid in seen_card_ids:
                            return False
                        _mark_seen(card.jobid)
                        if evaluator is not None:
                            ok_card, _ = evaluator.pre_check_card(
                                title=card.title,
                                location=card.location,
                                posted_time=card.posted_time_text,
                                time_posted=params.time_posted,
                            )
                            if not ok_card:
                                return False
                            if (
                                evaluator.is_unconfigured_custom
                                and params.exact_title_match
                                and not title_matches_query(card.title, params.job_title)
                            ):
                                return False
                            if evaluator.rules.dedupe_by_company_title_location:
                                dkey = normalize_dedupe_key(card.company, card.title, card.location)
                                if dkey in seen_dedupe_keys:
                                    return False
                        elif params.exact_title_match and not title_matches_query(
                            card.title, params.job_title
                        ):
                            return False
                        if skip_easy_apply and card.is_easy_apply:
                            return False
                        if params.exclude_reposted:
                            if card.is_reposted:
                                return False
                            if (
                                params.time_posted == "24h"
                                and max_seen_id >= 1_000_000_000
                                and len(seen_card_ids) >= 15
                                and card.jobid.isdigit()
                                and (max_seen_id - int(card.jobid)) > 3_500_000
                            ):
                                return False
                        async with ckpt_lock:
                            in_flight_count += 1
                            my_order = next_order_idx
                            next_order_idx += 1
                        await queue.put((my_order, card, inferred_type))
                        queued_count += 1
                        return True

                    async def _run_shard(
                        shard: SearchShard,
                        shard_idx: int,
                        initial_start: int,
                        *,
                        concurrent_mode: bool,
                    ) -> tuple[bool, int]:
                        nonlocal search_blocked_count, shards_exhausted, dry_micro_shards, shard_start
                        start = initial_start
                        consecutive_empty = 0
                        consecutive_low_yield = 0
                        stopped_mid_shard = False
                        shard_enqueued = 0
                        empty_limit = 2
                        low_yield_limit = 3 if limiter.has_delay else 4

                        while consecutive_empty < empty_limit and consecutive_low_yield < low_yield_limit:
                            if shards_exhausted:
                                break
                            async with ckpt_lock:
                                if len(records_by_id) + accepted_count >= params.num_jobs:
                                    stopped_mid_shard = True
                                    break
                                pending_total = (
                                    len(records_by_id) + accepted_count + in_flight_count
                                )
                            if pending_total >= params.num_jobs:
                                if concurrent_mode:
                                    await asyncio.sleep(0.05)
                                else:
                                    await queue.join()
                                continue

                            if on_progress:
                                on_progress(
                                    f"Searching [{shard.label}] offset={start} "
                                    f"(matched={len(records_by_id) + accepted_count}/{params.num_jobs})..."
                                )
                            try:
                                page_cards = await self.fetch_search_page(
                                    client,
                                    keywords=shard.keywords,
                                    location=shard.location,
                                    start=start,
                                    easy_apply=params.easy_apply,
                                    time_posted=params.time_posted,
                                    sort_by=params.sort_by,
                                    extra_params=shard.extra_params,
                                    limiter=limiter,
                                )
                                search_blocked_count = 0
                            except GuestBlockedError as exc:
                                search_blocked_count += 1
                                if (
                                    pass_num == 0
                                    and len(records_by_id) == 0
                                    and queued_count == 0
                                ):
                                    raise
                                logger.warning(
                                    "Search shard [%s] offset=%d throttled (%s); moving on.",
                                    shard.label,
                                    start,
                                    exc,
                                )
                                if search_blocked_count >= 5:
                                    shards_exhausted = True
                                    break
                                if limiter.has_delay:
                                    await asyncio.sleep(2.0)
                                break

                            unseen_count = 0
                            enqueued_on_page = 0
                            idx_in_page = 0
                            while idx_in_page < len(page_cards):
                                card = page_cards[idx_in_page]
                                idx_in_page += 1
                                if card.jobid in seen_card_ids:
                                    continue
                                unseen_count += 1
                                if await _enqueue_card(card, shard.inferred_type):
                                    enqueued_on_page += 1
                                    shard_enqueued += 1
                                async with ckpt_lock:
                                    if len(records_by_id) + accepted_count >= params.num_jobs:
                                        stopped_mid_shard = True
                                        break
                                    reached_target = (
                                        len(records_by_id) + accepted_count + in_flight_count
                                        >= params.num_jobs
                                    )
                                if not concurrent_mode and reached_target:
                                    await queue.join()
                                    async with ckpt_lock:
                                        done_enough = (
                                            len(records_by_id) + accepted_count
                                            >= params.num_jobs
                                        )
                                    if done_enough:
                                        stopped_mid_shard = True
                                        break

                            if stopped_mid_shard:
                                if idx_in_page < len(page_cards):
                                    buffered_cards.extend(
                                        (c, shard.inferred_type)
                                        for c in page_cards[idx_in_page:]
                                    )
                                next_start = start + max(len(page_cards), 10)
                                return True, next_start

                            if limiter.has_delay and (not page_cards or len(page_cards) < 10):
                                break

                            yield_metric = enqueued_on_page if limiter.has_delay else unseen_count
                            if not page_cards or yield_metric == 0:
                                consecutive_empty += 1
                            else:
                                consecutive_empty = 0

                            if yield_metric <= 1 and len(page_cards) >= 5:
                                consecutive_low_yield += 1
                            else:
                                consecutive_low_yield = 0

                            start += max(len(page_cards), 10)
                            if not concurrent_mode:
                                shard_start = start
                            if start >= 1000:
                                break

                        if concurrent_mode:
                            if shard_enqueued > 0:
                                dry_micro_shards = 0
                            elif shard_idx >= 25:
                                dry_micro_shards += 1
                                if dry_micro_shards >= 12:
                                    shards_exhausted = True

                        return False, 0

                    async def _producer() -> None:
                        nonlocal shard_cursor, shard_start, shards_exhausted
                        try:
                            while buffered_cards:
                                async with ckpt_lock:
                                    if len(records_by_id) + accepted_count >= params.num_jobs:
                                        break
                                    pending_total = (
                                        len(records_by_id) + accepted_count + in_flight_count
                                    )
                                if pending_total >= params.num_jobs:
                                    await queue.join()
                                    continue
                                b_card, b_type = buffered_cards.pop(0)
                                await _enqueue_card(b_card, b_type)
                                async with ckpt_lock:
                                    reached_target = (
                                        len(records_by_id) + accepted_count + in_flight_count
                                        >= params.num_jobs
                                    )
                                if reached_target:
                                    await queue.join()

                            use_concurrent_shards = (
                                limiter.has_delay
                                and params.use_sharding
                                and params.num_jobs > 50
                                and len(shards) > 1
                                and pass_num == 0
                            )

                            if use_concurrent_shards:
                                if shard_cursor == 0:
                                    stopped_mid, next_st = await _run_shard(
                                        shards[0], 0, shard_start, concurrent_mode=False
                                    )
                                    if stopped_mid:
                                        if next_st >= 1000:
                                            shard_cursor = 1
                                            shard_start = 0
                                        else:
                                            shard_start = next_st
                                        return
                                    shard_cursor = 1
                                    shard_start = 0

                                async with ckpt_lock:
                                    need_more = len(records_by_id) + accepted_count < params.num_jobs
                                if need_more and not shards_exhausted and shard_cursor < len(shards):
                                    pending_indices = deque(range(shard_cursor, len(shards)))

                                    async def _shard_worker() -> None:
                                        while pending_indices and not shards_exhausted:
                                            async with ckpt_lock:
                                                if len(records_by_id) + accepted_count >= params.num_jobs:
                                                    return
                                            idx = pending_indices.popleft()
                                            stopped_mid, _ = await _run_shard(
                                                shards[idx], idx, 0, concurrent_mode=True
                                            )
                                            if stopped_mid:
                                                return

                                    s_workers = [
                                        asyncio.create_task(_shard_worker())
                                        for _ in range(min(4, len(pending_indices)))
                                    ]
                                    await asyncio.gather(*s_workers)
                                    shard_cursor = len(shards) - len(pending_indices)
                                    if not pending_indices:
                                        shards_exhausted = True
                            else:
                                while shard_cursor < len(shards) and not shards_exhausted:
                                    async with ckpt_lock:
                                        if len(records_by_id) + accepted_count >= params.num_jobs:
                                            break
                                    stopped_mid, next_st = await _run_shard(
                                        shards[shard_cursor],
                                        shard_cursor,
                                        shard_start,
                                        concurrent_mode=False,
                                    )
                                    if stopped_mid:
                                        if next_st >= 1000:
                                            shard_cursor += 1
                                            shard_start = 0
                                        else:
                                            shard_start = next_st
                                        break
                                    shard_cursor += 1
                                    shard_start = 0

                                if shard_cursor >= len(shards):
                                    shards_exhausted = True
                        finally:
                            for _ in range(worker_count):
                                await queue.put(None)

                    async def _worker() -> None:
                        nonlocal accepted_count, enriched_count, in_flight_count, any_detail_fetched_in_run
                        fast_fail = params.num_jobs > 150
                        while True:
                            item = await queue.get()
                            try:
                                if item is None:
                                    return
                                order_idx, card, shard_type = item
                                async with ckpt_lock:
                                    already_full = (
                                        len(records_by_id) + accepted_count >= params.num_jobs
                                    )
                                if already_full:
                                    async with ckpt_lock:
                                        in_flight_count -= 1
                                    continue

                                record, detail_fetched, is_easy_apply = (
                                    await self._fetch_job_record_with_status(
                                        client,
                                        card,
                                        resolve_redirects=params.resolve_redirects,
                                        csrf_token=csrf_token,
                                        limiter=limiter,
                                        shard_inferred_type=shard_type,
                                        fast_fail_on_429=fast_fail,
                                        skip_easy_apply=skip_easy_apply,
                                        redirect_guard=redirect_guard,
                                        view_guard=view_guard,
                                    )
                                )
                                async with ckpt_lock:
                                    in_flight_count -= 1
                                    if detail_fetched:
                                        any_detail_fetched_in_run = True
                                    if len(records_by_id) + accepted_count >= params.num_jobs:
                                        continue
                                    if skip_easy_apply and is_easy_apply:
                                        if on_progress:
                                            on_progress(
                                                f"Skipped Easy Apply job: {card.title} ({card.jobid})"
                                            )
                                    else:
                                        accepted_record = record
                                        should_keep = True
                                        if evaluator is not None and (record.jd.strip() or detail_fetched):
                                            eval_res = evaluator.evaluate_record(
                                                record, time_posted=params.time_posted
                                            )
                                            if not eval_res.accepted:
                                                should_keep = False
                                                if on_progress:
                                                    on_progress(
                                                        f"Filtered ({eval_res.reason}): {card.title} ({card.jobid})"
                                                    )
                                            else:
                                                if evaluator.rules.dedupe_by_company_title_location:
                                                    dkey = normalize_dedupe_key(
                                                        record.company, record.title, record.location
                                                    )
                                                    if dkey in seen_dedupe_keys:
                                                        should_keep = False
                                                    else:
                                                        seen_dedupe_keys.add(dkey)
                                                if should_keep:
                                                    accepted_record = record.model_copy(
                                                        update={
                                                            "domain": eval_res.domain_name,
                                                            "role_tier": eval_res.role_tier or "",
                                                            "quality_score": eval_res.score,
                                                            "matched_skills": eval_res.matched_skills or [],
                                                        }
                                                    )
                                        if should_keep:
                                            completed_items.append((order_idx, accepted_record, detail_fetched))
                                            accepted_count += 1
                                            enriched_count += 1
                                            if on_progress:
                                                on_progress(
                                                    f"Enriching {enriched_count}/{params.num_jobs}: {card.title} ({card.jobid})"
                                                )
                                            if checkpoint:
                                                pending_ckpt.append(accepted_record)
                                                if len(pending_ckpt) >= self._batch_size:
                                                    checkpoint.append_many(pending_ckpt)
                                                    pending_ckpt.clear()
                            finally:
                                queue.task_done()

                    worker_tasks = [asyncio.create_task(_worker()) for _ in range(worker_count)]
                    try:
                        await _producer()
                        await asyncio.gather(*worker_tasks)
                    except Exception:
                        for task in worker_tasks:
                            task.cancel()
                        await asyncio.gather(*worker_tasks, return_exceptions=True)
                        raise

                    if checkpoint and pending_ckpt:
                        checkpoint.append_many(pending_ckpt)
                        pending_ckpt.clear()

                    completed_items.sort(key=lambda entry: entry[0])
                    for _, rec, detail_fetched in completed_items:
                        records_by_id[rec.jobid] = rec
                        if not rec.jd.strip() and not detail_fetched:
                            needs_backfill_ids.add(rec.jobid)

                removed_in_backfill = 0
                current_list = list(records_by_id.values())
                if needs_backfill_ids and any(
                    not r.jd.strip() and r.jobid in needs_backfill_ids for r in current_list
                ):
                    before_count = len(current_list)
                    backfilled_list = await self.backfill_missing_jds(
                        current_list,
                        max_concurrency=params.max_concurrency,
                        li_at=params.li_at,
                        resolve_redirects=params.resolve_redirects,
                        on_progress=on_progress,
                        checkpoint=checkpoint,
                        target_ids=needs_backfill_ids,
                        skip_easy_apply=skip_easy_apply,
                        assume_details_healthy=any_detail_fetched_in_run,
                    )
                    if any(
                        r.jd.strip() for r in backfilled_list if r.jobid in needs_backfill_ids
                    ) or len(backfilled_list) < before_count:
                        any_detail_fetched_in_run = True
                    records_by_id = {r.jobid: r for r in backfilled_list}
                    if evaluator is not None:
                        kept_after_eval: dict[str, JobRecord] = {}
                        for jid, rec in records_by_id.items():
                            if rec.role_tier:
                                kept_after_eval[jid] = rec
                                continue
                            eval_res = evaluator.evaluate_record(rec, time_posted=params.time_posted)
                            if not eval_res.accepted:
                                continue
                            if evaluator.rules.dedupe_by_company_title_location:
                                dkey = normalize_dedupe_key(rec.company, rec.title, rec.location)
                                if dkey in seen_dedupe_keys:
                                    continue
                                seen_dedupe_keys.add(dkey)
                            kept_after_eval[jid] = rec.model_copy(
                                update={
                                    "domain": eval_res.domain_name,
                                    "role_tier": eval_res.role_tier or "",
                                    "quality_score": eval_res.score,
                                    "matched_skills": eval_res.matched_skills or [],
                                }
                            )
                        if len(kept_after_eval) != len(records_by_id):
                            records_by_id = kept_after_eval
                            if checkpoint:
                                checkpoint.save_all(list(records_by_id.values()))
                    removed_in_backfill = max(0, before_count - len(records_by_id))
                    needs_backfill_ids.clear()

                if not (
                    (skip_easy_apply or evaluator is not None)
                    and removed_in_backfill > 0
                    and len(records_by_id) < params.num_jobs
                    and (not shards_exhausted or buffered_cards)
                ):
                    break

        result_list = list(records_by_id.values())[: params.num_jobs]

        if params.prioritize_fresh:
            result_list = prioritize_job_records(result_list, time_posted=params.time_posted)
        if params.exclude_reposted:
            result_list = [r for r in result_list if not r.is_reposted]

        return result_list
