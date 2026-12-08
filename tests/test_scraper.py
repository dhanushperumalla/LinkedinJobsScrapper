"""Async integration tests for GuestJobClient and scrape_jobs orchestration."""

from __future__ import annotations

import httpx
import pytest
import respx

from linkedin_jobs_scraper.exporters import CheckpointStore
from linkedin_jobs_scraper.guest_client import (
    GUEST_DETAIL_URL,
    GUEST_SEARCH_URL,
    VOYAGER_DETAIL_URL,
    GuestJobClient,
)
from linkedin_jobs_scraper.models import JobRecord, JobSearchParams
from linkedin_jobs_scraper.scraper import backfill_job_descriptions, scrape_jobs
from linkedin_jobs_scraper.sharding import generate_search_shards


def _search_card_html(jobid: str, title: str, company: str, location: str) -> str:
    return f"""
    <li>
      <div class="base-card" data-entity-urn="urn:li:jobPosting:{jobid}">
        <a class="base-card__full-link" href="https://www.linkedin.com/jobs/view/{jobid}"></a>
        <h3 class="base-search-card__title">{title}</h3>
        <h4 class="base-search-card__subtitle">{company}</h4>
        <span class="job-search-card__location">{location}</span>
      </div>
    </li>
    """


@pytest.mark.asyncio
async def test_guest_client_easy_apply_flag_pagination_and_redirect_resolution() -> None:
    with respx.mock(assert_all_called=True) as mock_http:
        search_route = mock_http.get(GUEST_SEARCH_URL).mock(
            side_effect=[
                httpx.Response(
                    200,
                    text=_search_card_html("101", "Python Dev", "Acme", "Remote")
                    + _search_card_html("102", "Backend Dev", "Globex", "Bengaluru"),
                ),
                httpx.Response(
                    200,
                    text=_search_card_html("103", "Platform Eng", "Initech", "Hyderabad"),
                ),
            ]
        )

        # Job 101: Easy Apply only (no external link -> keeps LinkedIn URL)
        mock_http.get(GUEST_DETAIL_URL.format(jobid="101")).mock(
            return_value=httpx.Response(
                200,
                text="""
                <ul class="description__job-criteria-list">
                  <li class="description__job-criteria-item">
                    <h3 class="description__job-criteria-subheader">Employment type</h3>
                    <span class="description__job-criteria-text">Full-time</span>
                  </li>
                  <li class="description__job-criteria-item">
                    <h3 class="description__job-criteria-subheader">Workplace type</h3>
                    <span class="description__job-criteria-text">Remote</span>
                  </li>
                </ul>
                """,
            )
        )

        # Job 102: External apply redirect -> resolves to company ATS URL
        mock_http.get(GUEST_DETAIL_URL.format(jobid="102")).mock(
            return_value=httpx.Response(
                200,
                text="""
                <ul class="description__job-criteria-list">
                  <li class="description__job-criteria-item">
                    <h3 class="description__job-criteria-subheader">Employment type</h3>
                    <span class="description__job-criteria-text">Contract</span>
                  </li>
                </ul>
                <a class="apply-button" href="https://www.linkedin.com/jobs/view/externalApply/102">Apply</a>
                """,
            )
        )
        mock_http.get("https://www.linkedin.com/jobs/view/externalApply/102").mock(
            return_value=httpx.Response(
                302,
                headers={"Location": "https://jobs.globex.io/positions/102"},
            )
        )

        # Job 103: Direct company URL embedded in code#applyUrl
        mock_http.get(GUEST_DETAIL_URL.format(jobid="103")).mock(
            return_value=httpx.Response(
                200,
                text="""
                <code id="applyUrl"><!--"https://careers.initech.com/apply/103"--></code>
                <span class="topcard__flavor--bullet">On-site</span>
                """,
            )
        )

        client = GuestJobClient(delay_range=(0.0, 0.0))
        params = JobSearchParams(
            job_title="Python Developer",
            num_jobs=3,
            location="India",
            easy_apply=True,
            exact_title_match=False,
            use_playwright_fallback=False,
        )
        results = await scrape_jobs(params, guest_client=client)

        assert search_route.call_count == 2
        first_request = search_route.calls[0].request
        assert first_request.url.params["f_AL"] == "true"
        assert first_request.url.params["f_TPR"] == "r86400"
        assert first_request.url.params["keywords"] == "Python Developer"
        assert first_request.url.params["location"] == "India"

        assert len(results) == 3
        assert results[0].jobid == "101"
        assert results[0].type == "Full-time | Remote"
        assert results[0].job_link == "https://www.linkedin.com/jobs/view/101/"

        assert results[1].jobid == "102"
        assert results[1].type == "Contract"
        assert results[1].job_link == "https://jobs.globex.io/positions/102"

        assert results[2].jobid == "103"
        assert results[2].type == "On-site"
        assert results[2].job_link == "https://careers.initech.com/apply/103"


@pytest.mark.asyncio
async def test_easy_apply_false_omits_f_al_and_falls_back_on_999() -> None:
    with respx.mock(assert_all_called=True) as mock_http:
        search_route = mock_http.get(GUEST_SEARCH_URL).mock(
            return_value=httpx.Response(999, text="Blocked")
        )

        async def fake_playwright(
            params: JobSearchParams,
            *,
            existing_ids: set[str] | None = None,
            needed_count: int | None = None,
            on_progress=None,
        ) -> list[JobRecord]:
            return [
                JobRecord(
                    jobid="9001",
                    title="Data Engineer",
                    company="Fallback Co",
                    location="Remote",
                    type="Full-time | Remote",
                    job_link="https://careers.fallback.co/9001",
                )
            ]

        client = GuestJobClient(delay_range=(0.0, 0.0), max_retries=0)
        params = JobSearchParams(
            job_title="Data Engineer",
            num_jobs=1,
            location="Remote",
            easy_apply=False,
            use_playwright_fallback=True,
        )
        results = await scrape_jobs(params, guest_client=client, playwright_fn=fake_playwright)

        assert "f_AL" not in search_route.calls[0].request.url.params
        assert len(results) == 1
        assert results[0].jobid == "9001"
        assert results[0].job_link == "https://careers.fallback.co/9001"


@pytest.mark.asyncio
async def test_li_at_cookie_enriches_company_apply_url_and_workplace_via_voyager() -> None:
    with respx.mock(assert_all_called=True) as mock_http:
        mock_http.get(GUEST_SEARCH_URL).mock(
            return_value=httpx.Response(
                200,
                text=_search_card_html("555", "Cloud Engineer", "Amazon", "Seattle, WA"),
            )
        )
        mock_http.get(GUEST_DETAIL_URL.format(jobid="555")).mock(
            return_value=httpx.Response(
                200,
                text="""
                <ul class="description__job-criteria-list">
                  <li class="description__job-criteria-item">
                    <h3 class="description__job-criteria-subheader">Employment type</h3>
                    <span class="description__job-criteria-text">Full-time</span>
                  </li>
                </ul>
                """,
            )
        )
        mock_http.get(VOYAGER_DETAIL_URL.format(jobid="555")).mock(
            return_value=httpx.Response(
                200,
                json={
                    "applyMethod": {
                        "com.linkedin.voyager.jobs.OffsiteApply": {
                            "companyApplyUrl": "https://www.amazon.jobs/en/jobs/555"
                        }
                    },
                    "workplaceTypes": ["urn:li:fs_workplaceType:3"],
                    "description": {"text": "Cloud infrastructure engineering JD via Voyager."},
                },
            )
        )

        client = GuestJobClient(delay_range=(0.0, 0.0))
        params = JobSearchParams(
            job_title="Cloud Engineer",
            num_jobs=1,
            location="Seattle, WA",
            easy_apply=False,
            use_playwright_fallback=False,
            li_at="dummy_li_at_token",
        )
        results = await scrape_jobs(params, guest_client=client)

        assert len(results) == 1
        assert results[0].type == "Full-time | Hybrid"
        assert results[0].job_link == "https://www.amazon.jobs/en/jobs/555"
        assert results[0].jd == "Cloud infrastructure engineering JD via Voyager."


@pytest.mark.asyncio
async def test_sharding_checkpoint_and_graceful_detail_429_fallback(tmp_path) -> None:
    shards = generate_search_shards("analyst", "United States")
    assert shards[0].label == "primary"
    assert any(s.keywords == "data analyst" for s in shards)
    assert any("New York" in s.location for s in shards)

    ckpt_path = tmp_path / "run.checkpoint.jsonl"
    # Pre-seed 1 job in checkpoint to test resume deduplication.
    CheckpointStore(ckpt_path).append_many(
        [
            JobRecord(
                jobid="1000",
                title="Preloaded Analyst",
                company="Seed Co",
                location="Remote",
                type="Full-time",
                job_link="https://www.linkedin.com/jobs/view/1000/",
                jd="Seed JD",
            )
        ]
    )

    with respx.mock(assert_all_called=False) as mock_http:
        # Primary shard returns 1 new job + duplicate 1000, then empty; second shard returns 2 more jobs.
        mock_http.get(GUEST_SEARCH_URL).mock(
            side_effect=[
                httpx.Response(
                    200,
                    text=_search_card_html("1000", "Preloaded Analyst", "Seed Co", "Remote")
                    + _search_card_html("1001", "Data Analyst (Remote)", "Alpha", "New York, NY"),
                ),
                httpx.Response(200, text=""),
                httpx.Response(200, text=""),
                httpx.Response(
                    200,
                    text=_search_card_html("1002", "Business Analyst", "Beta", "Austin, TX"),
                ),
            ]
        )
        # Simulate detail endpoint returning 429 and /jobs/view returning 429 so graceful card fallback preserves all jobs.
        mock_http.get(GUEST_DETAIL_URL.format(jobid="1001")).mock(
            return_value=httpx.Response(429, text="")
        )
        mock_http.get("https://www.linkedin.com/jobs/view/1001/").mock(
            return_value=httpx.Response(429, text="")
        )
        mock_http.get(GUEST_DETAIL_URL.format(jobid="1002")).mock(
            return_value=httpx.Response(429, text="")
        )
        mock_http.get("https://www.linkedin.com/jobs/view/1002/").mock(
            return_value=httpx.Response(429, text="")
        )

        client = GuestJobClient(delay_range=(0.0, 0.0), max_retries=0, batch_size=2)
        params = JobSearchParams(
            job_title="analyst",
            num_jobs=3,
            location="United States",
            easy_apply=False,
            use_playwright_fallback=False,
            use_sharding=True,
            checkpoint_path=str(ckpt_path),
            resume=True,
        )
        results = await scrape_jobs(params, guest_client=client)

        assert [r.jobid for r in results] == ["1000", "1001", "1002"]
        assert results[1].type == "Remote"
        assert results[1].job_link == "https://www.linkedin.com/jobs/view/1001/"
        # Checkpoint now contains all 3 records.
        assert len(CheckpointStore(ckpt_path).load()) == 3


@pytest.mark.asyncio
async def test_time_posted_any_omits_f_tpr_and_24h_preserves_r86400() -> None:
    shards_24h = generate_search_shards("developer", "Bengaluru", time_posted="24h")
    assert all("f_TPR" not in s.extra_params for s in shards_24h)

    with respx.mock(assert_all_called=True) as mock_http:
        route = mock_http.get(GUEST_SEARCH_URL).mock(
            side_effect=[httpx.Response(200, text=""), httpx.Response(200, text="")]
        )
        client = GuestJobClient(delay_range=(0.0, 0.0))
        params = JobSearchParams(
            job_title="developer",
            num_jobs=5,
            location="Bengaluru",
            time_posted="any",
            use_sharding=False,
            use_playwright_fallback=False,
        )
        await scrape_jobs(params, guest_client=client)
        assert "f_TPR" not in route.calls[0].request.url.params


@pytest.mark.asyncio
async def test_guest_detail_429_falls_back_to_canonical_view_for_jd() -> None:
    with respx.mock(assert_all_called=True) as mock_http:
        mock_http.get(GUEST_SEARCH_URL).mock(
            side_effect=[
                httpx.Response(
                    200,
                    text=_search_card_html("444", "Data Analyst", "Stripe", "San Francisco, CA"),
                ),
                httpx.Response(200, text=""),
                httpx.Response(200, text=""),
            ]
        )
        mock_http.get(GUEST_DETAIL_URL.format(jobid="444")).mock(
            return_value=httpx.Response(429, text="")
        )
        mock_http.get("https://www.linkedin.com/jobs/view/444/").mock(
            return_value=httpx.Response(
                200,
                text="""
                <span class="topcard__flavor--bullet">Remote</span>
                <div class="show-more-less-html__markup">
                  SQL, Python, and Looker dashboarding experience required.
                </div>
                """,
            )
        )

        client = GuestJobClient(delay_range=(0.0, 0.0), max_retries=0)
        params = JobSearchParams(
            job_title="Data Analyst",
            num_jobs=1,
            location="San Francisco, CA",
            use_sharding=False,
            use_playwright_fallback=False,
        )
        results = await scrape_jobs(params, guest_client=client)
        assert len(results) == 1
        assert results[0].location == "San Francisco, CA (Remote)"
        assert "SQL, Python, and Looker" in results[0].jd


@pytest.mark.asyncio
async def test_non_bulk_run_retries_and_backfills_missing_jds_after_429() -> None:
    with respx.mock(assert_all_called=False) as mock_http:
        mock_http.get(GUEST_SEARCH_URL).mock(
            side_effect=[
                httpx.Response(
                    200,
                    text=_search_card_html("701", "Analyst 1", "Co A", "Austin, TX")
                    + _search_card_html("702", "Analyst 2", "Co B", "Chicago, IL"),
                ),
                httpx.Response(200, text=""),
                httpx.Response(200, text=""),
            ]
        )
        # Job 701 succeeds immediately.
        mock_http.get(GUEST_DETAIL_URL.format(jobid="701")).mock(
            return_value=httpx.Response(
                200,
                text='<div class="show-more-less-html__markup">JD for 701</div>',
            )
        )
        # Job 702 fails all initial attempts (guest 429 + view 429), then succeeds during backfill.
        mock_http.get(GUEST_DETAIL_URL.format(jobid="702")).mock(
            side_effect=[
                httpx.Response(429, text=""),
                httpx.Response(429, text=""),
                httpx.Response(429, text=""),
                httpx.Response(200, text='<div class="show-more-less-html__markup">JD for 702</div>'),
            ]
        )
        mock_http.get("https://www.linkedin.com/jobs/view/702/").mock(
            return_value=httpx.Response(429, text="")
        )

        client = GuestJobClient(delay_range=(0.0, 0.0), max_retries=2)
        params = JobSearchParams(
            job_title="analyst",
            num_jobs=2,
            location="United States",
            use_sharding=False,
            use_playwright_fallback=False,
        )
        results = await scrape_jobs(params, guest_client=client)
        assert [r.jd for r in results] == ["JD for 701", "JD for 702"]


@pytest.mark.asyncio
async def test_bulk_run_above_500_still_fetches_and_backfills_missing_jds() -> None:
    with respx.mock(assert_all_called=False) as mock_http:
        mock_http.get(GUEST_SEARCH_URL).mock(
            side_effect=[
                httpx.Response(
                    200,
                    text=_search_card_html("801", "Bulk Analyst 1", "Co A", "Austin, TX")
                    + _search_card_html("802", "Bulk Analyst 2", "Co B", "Chicago, IL"),
                ),
                httpx.Response(200, text=""),
                httpx.Response(200, text=""),
            ]
        )
        # Guest detail endpoint returns 429 for both; canonical /jobs/view/ serves JD.
        mock_http.get(GUEST_DETAIL_URL.format(jobid="801")).mock(
            return_value=httpx.Response(429, text="")
        )
        mock_http.get("https://www.linkedin.com/jobs/view/801/").mock(
            return_value=httpx.Response(
                200,
                text='<div class="show-more-less-html__markup">Bulk JD 801</div>',
            )
        )
        # Job 802 fails both on initial pass, then succeeds during backfill.
        mock_http.get(GUEST_DETAIL_URL.format(jobid="802")).mock(
            return_value=httpx.Response(429, text="")
        )
        mock_http.get("https://www.linkedin.com/jobs/view/802/").mock(
            side_effect=[
                httpx.Response(429, text=""),
                httpx.Response(
                    200,
                    text='<script type="application/ld+json">{"description": "<p>Bulk JD 802</p>"}</script>',
                ),
            ]
        )

        client = GuestJobClient(delay_range=(0.0, 0.0), max_retries=0)
        params = JobSearchParams(
            job_title="analyst",
            num_jobs=600,
            location="United States",
            use_sharding=False,
            use_playwright_fallback=False,
        )
        results = await scrape_jobs(params, guest_client=client)
        assert [r.jd for r in results] == ["Bulk JD 801", "Bulk JD 802"]


@pytest.mark.asyncio
async def test_backfill_job_descriptions_preserves_portal_links_and_clears_tracking_cookies() -> None:
    seen_cookies: list[str] = []

    def _view_handler(request: httpx.Request) -> httpx.Response:
        seen_cookies.append(request.headers.get("cookie", ""))
        return httpx.Response(
            200,
            headers={"Set-Cookie": "bcookie=tracking123; Path=/"},
            text='<div class="show-more-less-html__markup">Backfilled JD</div>',
        )

    with respx.mock(assert_all_called=True) as mock_http:
        mock_http.get(GUEST_DETAIL_URL.format(jobid="901")).mock(
            return_value=httpx.Response(
                429,
                headers={"Set-Cookie": "liap=true; Path=/"},
                text="",
            )
        )
        mock_http.get("https://www.linkedin.com/jobs/view/901/").mock(side_effect=_view_handler)
        mock_http.get(GUEST_DETAIL_URL.format(jobid="902")).mock(
            return_value=httpx.Response(429, text="")
        )
        mock_http.get("https://www.linkedin.com/jobs/view/902/").mock(side_effect=_view_handler)

        existing = [
            JobRecord(
                jobid="901",
                title="Data Analyst",
                company="Acme",
                location="Remote",
                type="Full-time",
                job_link="https://careers.acme.com/jobs/901",
                jd="",
            ),
            JobRecord(
                jobid="902",
                title="BI Analyst",
                company="Globex",
                location="New York, NY",
                type="N/A",
                job_link="https://www.linkedin.com/jobs/view/902/",
                jd="",
            ),
        ]
        client = GuestJobClient(delay_range=(0.0, 0.0), max_retries=0)
        updated = await backfill_job_descriptions(existing, guest_client=client)

        assert [r.jd for r in updated] == ["Backfilled JD", "Backfilled JD"]
        assert updated[0].job_link == "https://careers.acme.com/jobs/901"
        assert all(cookie == "" for cookie in seen_cookies)


@pytest.mark.asyncio
async def test_scrape_uses_sort_by_recent_prioritizes_low_applicants_and_can_exclude_reposts() -> None:
    search_html = """
    <ul>
      <li>
        <div class="base-card" data-entity-urn="urn:li:jobPosting:4495000101">
          <a class="base-card__full-link" href="https://www.linkedin.com/jobs/view/4495000101"></a>
          <h3 class="base-search-card__title">Reposted Analyst</h3>
          <h4 class="base-search-card__subtitle">Co R</h4>
          <span class="job-search-card__location">Austin, TX</span>
          <time class="job-search-card__listdate">Reposted 1 hour ago</time>
        </div>
      </li>
      <li>
        <div class="base-card" data-entity-urn="urn:li:jobPosting:4495000102">
          <a class="base-card__full-link" href="https://www.linkedin.com/jobs/view/4495000102"></a>
          <h3 class="base-search-card__title">Crowded Analyst</h3>
          <h4 class="base-search-card__subtitle">Co C</h4>
          <span class="job-search-card__location">Chicago, IL</span>
          <time class="job-search-card__listdate--new">4 hours ago</time>
        </div>
      </li>
      <li>
        <div class="base-card" data-entity-urn="urn:li:jobPosting:4495000103">
          <a class="base-card__full-link" href="https://www.linkedin.com/jobs/view/4495000103"></a>
          <h3 class="base-search-card__title">Early Analyst</h3>
          <h4 class="base-search-card__subtitle">Co E</h4>
          <span class="job-search-card__location">Remote</span>
          <span class="job-posting-benefits__text">Be an early applicant</span>
          <time class="job-search-card__listdate--new">2 hours ago</time>
        </div>
      </li>
    </ul>
    """
    with respx.mock(assert_all_called=False) as mock_http:
        search_route = mock_http.get(GUEST_SEARCH_URL).mock(
            side_effect=[
                httpx.Response(200, text=search_html),
                httpx.Response(200, text=""),
                httpx.Response(200, text=""),
            ]
        )
        mock_http.get(GUEST_DETAIL_URL.format(jobid="4495000101")).mock(
            return_value=httpx.Response(
                200,
                text='<span class="num-applicants__caption">12 applicants</span><div class="show-more-less-html__markup">JD R</div>',
            )
        )
        mock_http.get(GUEST_DETAIL_URL.format(jobid="4495000102")).mock(
            return_value=httpx.Response(
                200,
                text='<span class="num-applicants__caption">140 applicants</span><div class="show-more-less-html__markup">JD C</div>',
            )
        )
        mock_http.get(GUEST_DETAIL_URL.format(jobid="4495000103")).mock(
            return_value=httpx.Response(
                200,
                text='<span class="num-applicants__caption">Be among the first 25 applicants</span><div class="show-more-less-html__markup">JD E</div>',
            )
        )

        client = GuestJobClient(delay_range=(0.0, 0.0), max_retries=0)
        params = JobSearchParams(
            job_title="analyst",
            num_jobs=3,
            location="United States",
            use_sharding=False,
            use_playwright_fallback=False,
            prioritize_fresh=True,
            exclude_reposted=False,
        )
        results = await scrape_jobs(params, guest_client=client)
        assert search_route.calls[0].request.url.params["sortBy"] == "DD"
        assert [r.jobid for r in results] == ["4495000103", "4495000102", "4495000101"]

    with respx.mock(assert_all_called=False) as mock_http2:
        mock_http2.get(GUEST_SEARCH_URL).mock(
            side_effect=[
                httpx.Response(200, text=search_html),
                httpx.Response(200, text=""),
                httpx.Response(200, text=""),
            ]
        )
        mock_http2.get(GUEST_DETAIL_URL.format(jobid="4495000102")).mock(
            return_value=httpx.Response(
                200,
                text='<span class="num-applicants__caption">140 applicants</span><div class="show-more-less-html__markup">JD C</div>',
            )
        )
        mock_http2.get(GUEST_DETAIL_URL.format(jobid="4495000103")).mock(
            return_value=httpx.Response(
                200,
                text='<span class="num-applicants__caption">Be among the first 25 applicants</span><div class="show-more-less-html__markup">JD E</div>',
            )
        )

        client2 = GuestJobClient(delay_range=(0.0, 0.0), max_retries=0)
        params2 = JobSearchParams(
            job_title="analyst",
            num_jobs=3,
            location="United States",
            use_sharding=False,
            use_playwright_fallback=False,
            prioritize_fresh=True,
            exclude_reposted=True,
        )
        filtered = await scrape_jobs(params2, guest_client=client2)
        assert [r.jobid for r in filtered] == ["4495000103", "4495000102"]


@pytest.mark.asyncio
async def test_strictly_skips_easy_apply_jobs_from_cards_and_detail_pages() -> None:
    page1_html = (
        """
        <li>
          <div class="base-card" data-entity-urn="urn:li:jobPosting:2001">
            <a class="base-card__full-link" href="https://www.linkedin.com/jobs/view/2001"></a>
            <h3 class="base-search-card__title">Easy Card Analyst</h3>
            <h4 class="base-search-card__subtitle">Co Easy</h4>
            <span class="job-search-card__location">Remote</span>
            <span class="job-search-card__easy-apply-label">Easy Apply</span>
          </div>
        </li>
        """
        + _search_card_html("2002", "Hidden Easy Detail Analyst", "Co Hidden", "Austin, TX")
        + _search_card_html("2003", "Hybrid Easy+Link Analyst", "Co Both", "Denver, CO")
        + _search_card_html("2004", "Real External Analyst 1", "Co Ext1", "Chicago, IL")
    )
    page2_html = _search_card_html("2005", "Real External Analyst 2", "Co Ext2", "Seattle, WA")

    with respx.mock(assert_all_called=True) as mock_http:
        mock_http.get(GUEST_SEARCH_URL).mock(
            side_effect=[
                httpx.Response(200, text=page1_html),
                httpx.Response(200, text=page2_html),
            ]
        )
        # Note: job 2001 is skipped on the search card, so its detail endpoint is NEVER called.
        # Job 2002 has an Easy Apply button in detail HTML -> skipped.
        mock_http.get(GUEST_DETAIL_URL.format(jobid="2002")).mock(
            return_value=httpx.Response(
                200,
                text='<button class="apply-button">Easy Apply</button><div class="show-more-less-html__markup">JD 2002</div>',
            )
        )
        # Job 2003 has an Easy Apply onsite link AND external URL -> still skipped straight away.
        mock_http.get(GUEST_DETAIL_URL.format(jobid="2003")).mock(
            return_value=httpx.Response(
                200,
                text=(
                    '<a class="apply-button" data-tracking-control-name="public_jobs_apply-link-onsite" '
                    'href="https://www.linkedin.com/jobs/view/easyApply/2003">Easy Apply</a>'
                    '<code id="applyUrl"><!--"https://careers.both.com/2003"--></code>'
                    '<div class="show-more-less-html__markup">JD 2003</div>'
                ),
            )
        )
        # Jobs 2004 and 2005 are genuine non-Easy-Apply jobs.
        mock_http.get(GUEST_DETAIL_URL.format(jobid="2004")).mock(
            return_value=httpx.Response(
                200,
                text='<code id="applyUrl"><!--"https://careers.ext1.com/2004"--></code><div class="show-more-less-html__markup">JD 2004</div>',
            )
        )
        mock_http.get(GUEST_DETAIL_URL.format(jobid="2005")).mock(
            return_value=httpx.Response(
                200,
                text='<code id="applyUrl"><!--"https://careers.ext2.com/2005"--></code><div class="show-more-less-html__markup">JD 2005</div>',
            )
        )

        client = GuestJobClient(delay_range=(0.0, 0.0), max_retries=0)
        params = JobSearchParams(
            job_title="analyst",
            num_jobs=2,
            location="United States",
            easy_apply=False,
            use_sharding=False,
            use_playwright_fallback=False,
        )
        results = await scrape_jobs(params, guest_client=client)
        assert [r.jobid for r in results] == ["2004", "2005"]
        assert results[0].job_link == "https://careers.ext1.com/2004"
        assert results[1].job_link == "https://careers.ext2.com/2005"


@pytest.mark.asyncio
async def test_li_at_voyager_onsite_easy_apply_is_skipped() -> None:
    with respx.mock(assert_all_called=True) as mock_http:
        mock_http.get(GUEST_SEARCH_URL).mock(
            side_effect=[
                httpx.Response(
                    200,
                    text=_search_card_html("3001", "Voyager Easy", "Co V1", "Remote")
                    + _search_card_html("3002", "Voyager Offsite", "Co V2", "Remote"),
                ),
            ]
        )
        mock_http.get(GUEST_DETAIL_URL.format(jobid="3001")).mock(
            return_value=httpx.Response(200, text='<div class="show-more-less-html__markup">JD 3001</div>')
        )
        mock_http.get(VOYAGER_DETAIL_URL.format(jobid="3001")).mock(
            return_value=httpx.Response(
                200,
                json={"applyMethod": {"com.linkedin.voyager.jobs.SimpleOnsiteApply": {}}},
            )
        )
        mock_http.get(GUEST_DETAIL_URL.format(jobid="3002")).mock(
            return_value=httpx.Response(200, text='<div class="show-more-less-html__markup">JD 3002</div>')
        )
        mock_http.get(VOYAGER_DETAIL_URL.format(jobid="3002")).mock(
            return_value=httpx.Response(
                200,
                json={
                    "applyMethod": {
                        "com.linkedin.voyager.jobs.OffsiteApply": {
                            "companyApplyUrl": "https://careers.v2.com/3002"
                        }
                    }
                },
            )
        )

        client = GuestJobClient(delay_range=(0.0, 0.0), max_retries=0)
        params = JobSearchParams(
            job_title="analyst",
            num_jobs=1,
            location="United States",
            easy_apply=False,
            exact_title_match=False,
            use_sharding=False,
            use_playwright_fallback=False,
            li_at="dummy_token",
        )
        results = await scrape_jobs(params, guest_client=client)
        assert [r.jobid for r in results] == ["3002"]
        assert results[0].job_link == "https://careers.v2.com/3002"


@pytest.mark.asyncio
async def test_backfill_drops_easy_apply_and_unverified_jobs_and_tops_up(tmp_path) -> None:
    ckpt_path = tmp_path / "backfill_easy.checkpoint.jsonl"
    page1_html = (
        _search_card_html("4001", "Easy After 429", "Co E", "Remote")
        + _search_card_html("4002", "External After 429", "Co X", "Austin, TX")
    )
    page2_html = (
        _search_card_html("4003", "Still 429 Unverified", "Co U", "Chicago, IL")
        + _search_card_html("4004", "Topup External", "Co T", "Seattle, WA")
    )

    with respx.mock(assert_all_called=False) as mock_http:
        mock_http.get(GUEST_SEARCH_URL).mock(
            side_effect=[
                httpx.Response(200, text=page1_html),
                httpx.Response(200, text=page2_html),
                httpx.Response(200, text=""),
                httpx.Response(200, text=""),
            ]
        )
        # 4001: 429 on initial pass (guest+view), then Easy Apply during backfill.
        mock_http.get(GUEST_DETAIL_URL.format(jobid="4001")).mock(
            side_effect=[
                httpx.Response(429, text=""),
                httpx.Response(
                    200,
                    text=(
                        '<button class="apply-button" data-tracking-control-name="public_jobs_apply-link-simple_onsite">Apply</button>'
                        '<div class="show-more-less-html__markup">Easy Apply JD 4001</div>'
                    ),
                ),
            ]
        )
        mock_http.get("https://www.linkedin.com/jobs/view/4001/").mock(
            return_value=httpx.Response(429, text="")
        )

        # 4002: 429 on initial pass, then External Apply during backfill.
        mock_http.get(GUEST_DETAIL_URL.format(jobid="4002")).mock(
            side_effect=[
                httpx.Response(429, text=""),
                httpx.Response(
                    200,
                    text=(
                        '<a data-tracking-control-name="public_jobs_apply-link-offsite_join">Join</a>'
                        '<div class="show-more-less-html__markup">External JD 4002</div>'
                    ),
                ),
            ]
        )
        mock_http.get("https://www.linkedin.com/jobs/view/4002/").mock(
            return_value=httpx.Response(429, text="")
        )

        # 4003: always 429 -> dropped as unverified once other details resolve.
        mock_http.get(GUEST_DETAIL_URL.format(jobid="4003")).mock(
            return_value=httpx.Response(429, text="")
        )
        mock_http.get("https://www.linkedin.com/jobs/view/4003/").mock(
            return_value=httpx.Response(429, text="")
        )

        # 4004: External Apply on top-up pass.
        mock_http.get(GUEST_DETAIL_URL.format(jobid="4004")).mock(
            return_value=httpx.Response(
                200,
                text='<div class="show-more-less-html__markup">External JD 4004</div>',
            )
        )

        client = GuestJobClient(delay_range=(0.0, 0.0), max_retries=0, batch_size=1)
        params = JobSearchParams(
            job_title="analyst",
            num_jobs=2,
            location="United States",
            easy_apply=False,
            exclude_easy_apply=True,
            exact_title_match=False,
            use_sharding=False,
            use_playwright_fallback=False,
            checkpoint_path=str(ckpt_path),
            resume=False,
        )
        results = await scrape_jobs(params, guest_client=client)

        assert [r.jobid for r in results] == ["4002", "4004"]
        assert [r.jd for r in results] == ["External JD 4002", "External JD 4004"]
        saved_ckpt = CheckpointStore(ckpt_path).load()
        assert set(saved_ckpt.keys()) == {"4002", "4004"}


@pytest.mark.asyncio
async def test_exact_title_match_skips_unrelated_jobs_without_detail_fetches_and_returns_available() -> None:
    page1_html = (
        _search_card_html("5001", "Data Analyst", "Co A", "Remote")
        + _search_card_html("5002", "GTM Manager - Remote Work", "Co B", "Austin, TX")
        + _search_card_html("5003", "Commercial Reporting & Analytics", "Co C", "New York, NY")
        + _search_card_html("5004", "Senior Financial Analyst", "Co D", "Chicago, IL")
    )

    with respx.mock(assert_all_called=True) as mock_http:
        mock_http.get(GUEST_SEARCH_URL).mock(
            side_effect=[
                httpx.Response(200, text=page1_html),
                httpx.Response(200, text=""),
                httpx.Response(200, text=""),
            ]
        )
        # Only 5001 and 5004 match "Analyst"; 5002 and 5003 must NEVER trigger detail calls.
        mock_http.get(GUEST_DETAIL_URL.format(jobid="5001")).mock(
            return_value=httpx.Response(
                200,
                text='<div class="show-more-less-html__markup">JD 5001</div>',
            )
        )
        mock_http.get(GUEST_DETAIL_URL.format(jobid="5004")).mock(
            return_value=httpx.Response(
                200,
                text='<div class="show-more-less-html__markup">JD 5004</div>',
            )
        )

        client = GuestJobClient(delay_range=(0.0, 0.0), max_retries=0)
        params = JobSearchParams(
            job_title="Analyst",
            num_jobs=100,
            location="United States",
            use_sharding=False,
            use_playwright_fallback=False,
        )
        results = await scrape_jobs(params, guest_client=client)
        assert [r.jobid for r in results] == ["5001", "5004"]
        assert [r.jd for r in results] == ["JD 5001", "JD 5004"]


@pytest.mark.asyncio
async def test_concurrent_sharding_returns_available_exact_jobs_without_stalling() -> None:
    def _search_handler(request: httpx.Request) -> httpx.Response:
        kw = request.url.params.get("keywords", "").lower()
        loc = request.url.params.get("location", "").lower()
        start = int(request.url.params.get("start", "0"))
        if start > 0:
            return httpx.Response(200, text="")
        if kw == "analyst" and loc == "united states":
            cards = "".join(
                _search_card_html(str(6000 + i), f"Analyst {i}", f"Co {i}", "Remote")
                for i in range(10)
            )
            return httpx.Response(200, text=cards)
        if kw == "data analyst":
            cards = "".join(
                _search_card_html(str(6100 + i), f"Data Analyst {i}", f"Co {i}", "Remote")
                for i in range(5)
            )
            return httpx.Response(200, text=cards)
        if kw == "business analyst":
            return httpx.Response(
                200,
                text=_search_card_html("6200", "GTM Manager", "Unrelated Co", "Remote"),
            )
        return httpx.Response(200, text="")

    with respx.mock(assert_all_called=False) as mock_http:
        mock_http.get(GUEST_SEARCH_URL).mock(side_effect=_search_handler)
        mock_http.get(url__regex=r"https://www\.linkedin\.com/jobs-guest/jobs/api/jobPosting/\d+").mock(
            return_value=httpx.Response(
                200,
                text='<div class="show-more-less-html__markup">Matched Analyst JD</div>',
            )
        )

        client = GuestJobClient(delay_range=(0.001, 0.002), max_retries=0)
        params = JobSearchParams(
            job_title="Analyst",
            num_jobs=100,
            location="United States",
            use_sharding=True,
            use_playwright_fallback=False,
            max_concurrency=6,
        )
        results = await scrape_jobs(params, guest_client=client)
        assert len(results) == 15
        assert all("analyst" in r.title.lower() for r in results)
        assert all(r.jd == "Matched Analyst JD" for r in results)


@pytest.mark.asyncio
async def test_backfill_skips_redirects_for_external_links_circuit_breaks_authwall_and_retries_429() -> None:
    view_calls = 0
    redirect_calls = 0

    def _guest_handler(request: httpx.Request) -> httpx.Response:
        jobid = request.url.path.rsplit("/", 1)[-1]
        # Jobs 9101..9104 fail guest once with 429 (triggering view authwall), then succeed on retry pass.
        # Jobs 9105..9106 succeed immediately on guest (with externalApply href that should NOT be followed when link is already external).
        if jobid in {"9105", "9106"}:
            return httpx.Response(
                200,
                text=(
                    '<a class="apply-button" href="https://www.linkedin.com/jobs/view/externalApply/9105">Apply</a>'
                    f'<div class="show-more-less-html__markup">Fast JD {jobid}</div>'
                ),
            )
        state_key = f"seen_{jobid}"
        count = getattr(_guest_handler, state_key, 0) + 1
        setattr(_guest_handler, state_key, count)
        if count == 1:
            return httpx.Response(429, text="")
        return httpx.Response(
            200,
            text=f'<div class="show-more-less-html__markup">Retried JD {jobid}</div>',
        )

    def _view_handler(request: httpx.Request) -> httpx.Response:
        nonlocal view_calls
        view_calls += 1
        return httpx.Response(
            302,
            headers={"Location": "https://www.linkedin.com/authwall"},
        )

    def _authwall_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>Sign in to LinkedIn</html>")

    def _redirect_handler(request: httpx.Request) -> httpx.Response:
        nonlocal redirect_calls
        redirect_calls += 1
        return httpx.Response(302, headers={"Location": "https://careers.example.com/job"})

    with respx.mock(assert_all_called=False) as mock_http:
        mock_http.get(url__regex=r"https://www\.linkedin\.com/jobs-guest/jobs/api/jobPosting/\d+").mock(
            side_effect=_guest_handler
        )
        mock_http.get(url__regex=r"https://www\.linkedin\.com/jobs/view/\d+/?$").mock(
            side_effect=_view_handler
        )
        mock_http.get("https://www.linkedin.com/authwall").mock(side_effect=_authwall_handler)
        mock_http.get(url__regex=r"https://www\.linkedin\.com/jobs/view/externalApply/\d+").mock(
            side_effect=_redirect_handler
        )

        records = [
            JobRecord(
                jobid=str(9101 + i),
                title=f"Analyst {i}",
                company="Co",
                location="Remote",
                type="Full-time",
                job_link=(
                    "https://careers.already-external.com/apply"
                    if i == 4
                    else f"https://www.linkedin.com/jobs/view/{9101 + i}/"
                ),
                jd="",
            )
            for i in range(6)
        ]

        client = GuestJobClient(delay_range=(0.001, 0.002), max_retries=2)
        updated = await backfill_job_descriptions(
            records,
            guest_client=client,
            max_concurrency=1,
            resolve_redirects=True,
        )

        assert all(r.jd for r in updated)
        # 9105 had an already-external link so externalApply redirect was skipped; 9106 resolved once.
        assert redirect_calls == 1
        # View authwall guard trips after 4 authwall responses instead of hitting view on every retry.
        assert view_calls == 4
