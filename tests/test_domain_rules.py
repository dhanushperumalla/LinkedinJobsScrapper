"""Tests for domain quality rules, scoring, overlap resolution, exceptions, and scraper integration."""

from __future__ import annotations

import csv
from pathlib import Path

import httpx
import pytest
import respx

from linkedin_jobs_scraper.domain_rules import (
    DomainEvaluator,
    default_scraper_settings,
    is_usa_location,
    load_settings,
    normalize_dedupe_key,
    reset_settings,
    save_settings,
)
from linkedin_jobs_scraper.exporters import export_jobs
from linkedin_jobs_scraper.guest_client import GUEST_DETAIL_URL, GUEST_SEARCH_URL, GuestJobClient
from linkedin_jobs_scraper.models import JobRecord, JobSearchParams
from linkedin_jobs_scraper.scraper import scrape_jobs
from linkedin_jobs_scraper.sharding import generate_search_shards


def _make_record(
    *,
    jobid: str = "1001",
    title: str,
    company: str = "Acme Corp",
    location: str = "Austin, TX",
    jd: str = "",
    posted_time: str = "2 hours ago",
    applicant_count: int | None = 10,
    is_early_applicant: bool = True,
) -> JobRecord:
    return JobRecord(
        jobid=jobid,
        title=title,
        company=company,
        location=location,
        type="Full-time",
        job_link=f"https://careers.acme.com/{jobid}",
        jd=jd,
        posted_time=posted_time,
        applicant_count=applicant_count,
        is_early_applicant=is_early_applicant,
    )


def test_settings_persistence_and_reset(tmp_path: Path) -> None:
    cfg_path = tmp_path / ".domain_settings.json"
    settings = load_settings(cfg_path)
    assert len(settings.domains) == 6
    assert settings.rules.min_quality_score == 75

    ba = settings.get_domain("business_analyst")
    assert ba is not None
    ba.core_roles.append("Enterprise Business Analyst")
    settings.rules.reject_manager = True
    save_settings(settings, cfg_path)

    reloaded = load_settings(cfg_path)
    assert reloaded.rules.reject_manager is True
    assert "Enterprise Business Analyst" in reloaded.get_domain("business_analyst").core_roles

    reset = reset_settings(cfg_path)
    assert reset.rules.reject_manager is False
    assert "Enterprise Business Analyst" not in reset.get_domain("business_analyst").core_roles


def test_universal_rules_usa_age_seniority_and_dedupe() -> None:
    settings = default_scraper_settings()
    ba = settings.get_domain("business_analyst")
    evaluator = DomainEvaluator(ba, settings.rules)

    # Director+ rejected
    ok, reason = evaluator.pre_check_card(title="Director of Business Analysis", location="Austin, TX")
    assert not ok
    assert "Director" in reason

    # Older than 24h rejected in 24h mode
    ok, reason = evaluator.pre_check_card(
        title="Business Analyst", location="Austin, TX", posted_time="3 days ago", time_posted="24h"
    )
    assert not ok
    assert "24h" in reason

    # Non-USA rejected
    assert is_usa_location("Austin, TX") is True
    assert is_usa_location("Remote") is True
    assert is_usa_location("London, United Kingdom") is False
    assert is_usa_location("Bengaluru, India") is False

    ok, reason = evaluator.pre_check_card(title="Business Analyst", location="London, United Kingdom")
    assert not ok
    assert "Outside USA" in reason

    # Deduplication key normalization
    k1 = normalize_dedupe_key("Acme Corp Inc.", "Senior Business Analyst (Remote)", "Austin, TX, United States")
    k2 = normalize_dedupe_key("Acme Corp", "Senior Business Analyst", "Austin, TX")
    assert k1 == k2


def test_business_analyst_quality_scoring_and_payroll_exception() -> None:
    settings = default_scraper_settings()
    ba = settings.get_domain("business_analyst")
    evaluator = DomainEvaluator(ba, settings.rules)

    # Core match with confirming skills + direct employer + salary + <25 applicants
    core_rec = _make_record(
        title="Senior Business Systems Analyst",
        jd="Lead requirements gathering, user stories, BRD, UAT, and JIRA workflows. Base salary $115,000.",
    )
    res = evaluator.evaluate_record(core_rec)
    assert res.accepted is True
    assert res.role_tier == "Core"
    assert res.score == 100 + 25 + 10 + 5 + 5  # 145
    assert len(res.matched_skills) == 5

    # False match: title matches Business Analyst, JD has NO BA skills
    false_rec = _make_record(
        title="Business Analyst",
        jd="Manage office reception, calendar scheduling, and travel bookings.",
    )
    false_res = evaluator.evaluate_record(false_rec)
    assert false_res.accepted is False
    assert "no confirming" in false_res.reason.lower()

    # Blacklisted role rejected
    fin_rec = _make_record(
        title="Senior Financial Analyst",
        jd="FP&A budgeting, forecasting, variance analysis.",
    )
    assert evaluator.evaluate_record(fin_rec).accepted is False

    # Payroll Systems Analyst exception: kept if BA skills (requirements, UAT, user stories) present
    payroll_good = _make_record(
        title="Payroll Systems Analyst",
        jd="Gather requirements, write user stories, and coordinate UAT testing for Workday payroll.",
    )
    pg_res = evaluator.evaluate_record(payroll_good)
    assert pg_res.accepted is True
    assert pg_res.role_tier == "Related"

    payroll_bad = _make_record(
        title="Payroll Analyst",
        jd="Process biweekly payroll taxes and garnishments.",
    )
    assert evaluator.evaluate_record(payroll_bad).accepted is False


def test_data_analyst_exceptions_and_overlap_resolution() -> None:
    settings = default_scraper_settings()
    da = settings.get_domain("data_analyst")
    ba = settings.get_domain("business_analyst")
    da_eval = DomainEvaluator(da, settings.rules)
    ba_eval = DomainEvaluator(ba, settings.rules)

    # Exception: Financial Analyst kept under Data Analyst ONLY if 3+ data skills appear
    fin_data_rich = _make_record(
        title="Financial Analyst",
        jd="Build automated reporting using SQL, Power BI, Tableau, and Python ETL pipelines.",
    )
    res = da_eval.evaluate_record(fin_data_rich)
    assert res.accepted is True
    assert res.role_tier == "Related"

    fin_no_data = _make_record(
        title="Financial Analyst",
        jd="Prepare GAAP balance sheets and Excel forecasts.",
    )
    assert da_eval.evaluate_record(fin_no_data).accepted is False

    # Non-junior Data Scientist rejected under Data Analyst; Junior Data Scientist allowed
    assert da_eval.evaluate_record(
        _make_record(title="Data Scientist", jd="SQL, Python, statistics, Tableau")
    ).accepted is False
    assert da_eval.evaluate_record(
        _make_record(title="Junior Data Scientist", jd="SQL, Python, statistics, Tableau")
    ).accepted is True

    # Overlap: Business Intelligence Analyst with SQL/Power BI/Tableau/dashboards -> Data Analyst, not BA
    bi_data_rec = _make_record(
        title="Business Intelligence Analyst",
        jd="Develop SQL queries, Power BI dashboards, and Tableau visualizations.",
    )
    assert da_eval.evaluate_record(bi_data_rec).accepted is True
    assert ba_eval.evaluate_record(bi_data_rec).accepted is False

    # Overlap: Business Intelligence Analyst with requirements/UAT/stakeholders -> BA, not Data Analyst
    bi_ba_rec = _make_record(
        title="Business Intelligence Analyst",
        jd="Lead requirements gathering, UAT sign-off, stakeholder management, and user stories.",
    )
    assert ba_eval.evaluate_record(bi_ba_rec).accepted is True
    assert da_eval.evaluate_record(bi_ba_rec).accepted is False


def test_software_sap_cloud_and_security_domain_rules() -> None:
    settings = default_scraper_settings()
    sw_eval = DomainEvaluator(settings.get_domain("software_engineer"), settings.rules)
    sap_eval = DomainEvaluator(settings.get_domain("sap"), settings.rules)
    cloud_eval = DomainEvaluator(settings.get_domain("cloud_engineer"), settings.rules)
    sec_eval = DomainEvaluator(settings.get_domain("security"), settings.rules)

    # Software Engineer rejects Sales Engineer and SDET by default
    assert sw_eval.evaluate_record(
        _make_record(title="Software Sales Engineer", jd="Java, Python, REST APIs")
    ).accepted is False
    assert sw_eval.evaluate_record(
        _make_record(title="SDET", jd="Java, Python, CI/CD")
    ).accepted is False
    assert sw_eval.evaluate_record(
        _make_record(title="Senior Full Stack Engineer", jd="TypeScript, React, Node, Python, REST APIs")
    ).accepted is True

    # Toggle include_testing_roles allows SDET
    settings.rules.include_testing_roles = True
    sw_eval_qa = DomainEvaluator(settings.get_domain("software_engineer"), settings.rules)
    assert sw_eval_qa.evaluate_record(
        _make_record(title="SDET", jd="Java, Python, CI/CD, Git")
    ).accepted is True

    # SAP rejects Accountant / generic Oracle ERP / non-word-boundary SAP
    assert sap_eval.evaluate_record(
        _make_record(title="Staff Accountant", jd="SAP experience preferred for AP/AR.")
    ).accepted is False
    assert sap_eval.evaluate_record(
        _make_record(title="SAP FICO Functional Consultant", jd="Configure S/4HANA FICO, IDocs, BAPI.")
    ).accepted is True

    # Cloud Security Engineer goes to Security by default, not Cloud
    cloud_sec = _make_record(
        title="Cloud Security Engineer",
        jd="AWS IAM, Terraform, SIEM, Splunk, NIST, incident response.",
    )
    assert cloud_eval.evaluate_record(cloud_sec).accepted is False
    assert sec_eval.evaluate_record(cloud_sec).accepted is True

    # Security rejects Security Guard / Fraud Analyst
    assert sec_eval.evaluate_record(
        _make_record(title="Armed Security Officer", jd="Patrol building perimeter.")
    ).accepted is False
    assert sec_eval.evaluate_record(
        _make_record(title="SOC Analyst", jd="Monitor Splunk SIEM, EDR, incident response, NIST.")
    ).accepted is True


def test_quality_score_threshold_75_rejects_low_scoring_staffing_related_role() -> None:
    settings = default_scraper_settings()
    ba_eval = DomainEvaluator(settings.get_domain("business_analyst"), settings.rules)

    # Related role (+70) + 0 bonus (staffing agency +0, 0 salary +0, >25 apps +0) + 0 skills -> rejected
    # Related role (+70) + 0 extra bonus (staffing agency) + 0 salary + 50 applicants + 0 skills -> rejected
    # Related role (+70) + 1 skill (+5) + staffing (+0) = 75 -> kept;
    # If min_quality_score is 80, Related (70) + 1 skill (5) = 75 < 80 -> rejected!
    settings.rules.min_quality_score = 80
    strict_eval = DomainEvaluator(settings.get_domain("business_analyst"), settings.rules)
    rec = _make_record(
        title="Process Analyst",
        company="Apex Systems Staffing",
        jd="Responsible for UAT coordination.",
        applicant_count=60,
        is_early_applicant=False,
    )
    res = strict_eval.evaluate_record(rec)
    assert res.accepted is False
    assert "score 75 below threshold 80" in res.reason.lower()


@pytest.mark.asyncio
async def test_scrape_jobs_with_domain_profile_filters_and_tags_csv(tmp_path: Path) -> None:
    def _card(jobid: str, title: str, company: str, location: str) -> str:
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

    search_html = (
        _card("101", "Senior Financial Analyst", "BankCo", "New York, NY")  # blacklisted on card!
        + _card("102", "Director of Business Analysis", "BigCo", "Austin, TX")  # universal reject on card!
        + _card("103", "Business Analyst", "BadMatchCo", "Chicago, IL")  # false match in JD
        + _card("104", "Business Systems Analyst", "GoodCo", "Austin, TX")  # Core match
        + _card("105", "Process Analyst", "GreatCo", "Remote")  # Related match
    )

    with respx.mock(assert_all_called=True) as mock_http:
        mock_http.get(GUEST_SEARCH_URL).mock(
            side_effect=[
                httpx.Response(200, text=search_html),
                httpx.Response(200, text=""),
                httpx.Response(200, text=""),
            ]
        )
        # 101 and 102 must NEVER trigger detail fetches!
        mock_http.get(GUEST_DETAIL_URL.format(jobid="103")).mock(
            return_value=httpx.Response(
                200,
                text='<div class="show-more-less-html__markup">Office scheduling and filing only.</div>',
            )
        )
        mock_http.get(GUEST_DETAIL_URL.format(jobid="104")).mock(
            return_value=httpx.Response(
                200,
                text='<div class="show-more-less-html__markup">Requirements gathering, BRD, UAT, JIRA, Agile. Salary $110,000.</div>',
            )
        )
        mock_http.get(GUEST_DETAIL_URL.format(jobid="105")).mock(
            return_value=httpx.Response(
                200,
                text='<div class="show-more-less-html__markup">Process mapping, user stories, stakeholder management.</div>',
            )
        )

        client = GuestJobClient(delay_range=(0.0, 0.0), max_retries=0)
        params = JobSearchParams(
            job_title="Business Analyst",
            domain_id="business_analyst",
            num_jobs=10,
            location="United States",
            use_sharding=False,
            use_playwright_fallback=False,
        )
        results = await scrape_jobs(params, guest_client=client, domain_settings=default_scraper_settings())

        assert [r.jobid for r in results] == ["104", "105"]
        assert results[0].role_tier == "Core"
        assert results[0].domain == "Business Analyst"
        assert results[0].quality_score is not None and results[0].quality_score >= 100
        assert results[1].role_tier == "Related"
        assert results[1].quality_score is not None and results[1].quality_score >= 75

        out_csv = tmp_path / "ba_jobs.csv"
        export_jobs(results, output_prefix=out_csv, output_format="csv")
        with out_csv.open("r", encoding="utf-8-sig", newline="") as fh:
            rows = list(csv.DictReader(fh))
        assert rows[0]["Domain"] == "Business Analyst"
        assert rows[0]["Match Tier"] == "Core"
        assert rows[1]["Match Tier"] == "Related"


def test_domain_sharding_expands_domain_roles_instead_of_unrelated_analyst_roles() -> None:
    shards = generate_search_shards(
        "Business Analyst",
        "United States",
        domain_keywords=["Business Analyst", "Business Systems Analyst", "Systems Analyst"],
    )
    kw_list = [s.keywords for s in shards]
    assert "Business Systems Analyst" in kw_list
    assert "Systems Analyst" in kw_list
    assert "financial analyst" not in [k.lower() for k in kw_list]


@pytest.mark.asyncio
async def test_analyst_group_domain_combines_business_and_data_analyst() -> None:
    def _card(jobid: str, title: str, company: str, location: str) -> str:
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

    search_html = (
        _card("201", "Business Systems Analyst", "Co BA", "Austin, TX")
        + _card("202", "Power BI Developer", "Co DA", "Chicago, IL")
        + _card("203", "Payroll Specialist", "Co HR", "New York, NY")
    )

    with respx.mock(assert_all_called=True) as mock_http:
        mock_http.get(GUEST_SEARCH_URL).mock(
            side_effect=[
                httpx.Response(200, text=search_html),
                httpx.Response(200, text=""),
                httpx.Response(200, text=""),
            ]
        )
        mock_http.get(GUEST_DETAIL_URL.format(jobid="201")).mock(
            return_value=httpx.Response(
                200,
                text='<div class="show-more-less-html__markup">Requirements gathering, BRD, UAT, JIRA.</div>',
            )
        )
        mock_http.get(GUEST_DETAIL_URL.format(jobid="202")).mock(
            return_value=httpx.Response(
                200,
                text='<div class="show-more-less-html__markup">SQL, Power BI dashboards, ETL.</div>',
            )
        )

        client = GuestJobClient(delay_range=(0.0, 0.0), max_retries=0)
        params = JobSearchParams(
            job_title="Analyst",
            domain_id="analyst",
            num_jobs=10,
            location="United States",
            use_sharding=False,
            use_playwright_fallback=False,
        )
        results = await scrape_jobs(params, guest_client=client, domain_settings=default_scraper_settings())

        assert [r.jobid for r in results] == ["201", "202"]
        assert results[0].domain == "Business Analyst"
        assert results[0].role_tier == "Core"
        assert results[1].domain == "Data Analyst"
        assert results[1].role_tier == "Related"
