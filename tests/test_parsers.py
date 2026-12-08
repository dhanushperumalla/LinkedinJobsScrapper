"""Unit tests for HTML parsing and company portal URL extraction."""

from linkedin_jobs_scraper.models import JobRecord
from linkedin_jobs_scraper.parsers import (
    canonical_linkedin_job_url,
    parse_job_detail,
    parse_search_cards,
    prioritize_job_records,
    title_matches_query,
    unwrap_apply_url,
)


def test_parse_search_cards_extracts_fields_and_dedupes() -> None:
    html = """
    <ul>
      <li>
        <div class="base-card job-search-card" data-entity-urn="urn:li:jobPosting:4100112233">
          <a class="base-card__full-link" href="https://www.linkedin.com/jobs/view/python-dev-4100112233?trk=public">
            <span class="sr-only">Senior Python Developer</span>
          </a>
          <h3 class="base-search-card__title">Senior Python Developer</h3>
          <h4 class="base-search-card__subtitle"><a href="#">Acme Corp</a></h4>
          <span class="job-search-card__location">Bengaluru, Karnataka, India</span>
          <span class="job-search-card__easy-apply-label">Easy Apply</span>
        </div>
      </li>
      <li>
        <div class="base-card job-search-card" data-entity-urn="urn:li:jobPosting:4100112233">
          <a class="base-card__full-link" href="https://www.linkedin.com/jobs/view/python-dev-4100112233"></a>
          <h3 class="base-search-card__title">Senior Python Developer</h3>
          <h4 class="base-search-card__subtitle">Acme Corp</h4>
          <span class="job-search-card__location">Bengaluru, Karnataka, India</span>
        </div>
      </li>
      <li>
        <div class="base-card job-search-card">
          <a class="base-card__full-link" href="https://www.linkedin.com/jobs/view/backend-engineer-at-globex-5566778899?position=2"></a>
          <h3 class="base-search-card__title">Backend Engineer</h3>
          <h4 class="base-search-card__subtitle">Globex</h4>
          <span class="job-search-card__location">Remote</span>
        </div>
      </li>
    </ul>
    """
    cards = parse_search_cards(html)
    assert len(cards) == 2

    assert cards[0].jobid == "4100112233"
    assert cards[0].title == "Senior Python Developer"
    assert cards[0].company == "Acme Corp"
    assert cards[0].location == "Bengaluru, Karnataka, India"
    assert cards[0].linkedin_url == canonical_linkedin_job_url("4100112233")
    assert cards[0].is_easy_apply is True

    assert cards[1].jobid == "5566778899"
    assert cards[1].title == "Backend Engineer"
    assert cards[1].company == "Globex"
    assert cards[1].is_easy_apply is False


def test_parse_job_detail_combines_employment_and_workplace_types() -> None:
    html = """
    <div class="topcard">
      <span class="topcard__flavor--bullet">Hybrid</span>
    </div>
    <ul class="description__job-criteria-list">
      <li class="description__job-criteria-item">
        <h3 class="description__job-criteria-subheader">Employment type</h3>
        <span class="description__job-criteria-text">Full-time</span>
      </li>
      <li class="description__job-criteria-item">
        <h3 class="description__job-criteria-subheader">Workplace type</h3>
        <span class="description__job-criteria-text">Hybrid</span>
      </li>
    </ul>
    """
    detail = parse_job_detail(html)
    assert detail.employment_type == "Full-time"
    assert detail.workplace_type == "Hybrid"
    assert detail.combined_type == "Full-time | Hybrid"


def test_parse_job_detail_prefers_company_portal_when_both_easy_apply_and_company_present() -> None:
    html = """
    <div>
      <button class="apply-button" data-tracking-control-name="public_jobs_apply-link-onsite">Easy Apply</button>
      <code id="applyUrl" style="display:none"><!--"https://www.linkedin.com/redir/redirect?url=https%3A%2F%2Fcareers.globex.com%2Fapply%2F99"--></code>
      <a class="apply-button" href="https://www.linkedin.com/jobs/view/externalApply/5566778899?url=https%3A%2F%2Fcareers.globex.com%2Fapply%2F99">Apply on company website</a>
    </div>
    """
    detail = parse_job_detail(html)
    assert detail.company_portal_url == "https://careers.globex.com/apply/99"
    assert detail.is_easy_apply is True


def test_parse_job_detail_detects_easy_apply_and_external_apply_correctly() -> None:
    easy_link_html = """
    <a class="apply-button" href="https://www.linkedin.com/jobs/view/easyApply/123">Easy Apply</a>
    """
    assert parse_job_detail(easy_link_html).is_easy_apply is True

    voyager_onsite_html = """
    <code>{"applyMethod":{"com.linkedin.voyager.jobs.SimpleOnsiteApply":{}}}</code>
    """
    assert parse_job_detail(voyager_onsite_html).is_easy_apply is True

    offsite_html = """
    <a class="apply-button" href="https://www.linkedin.com/jobs/view/externalApply/456">Apply</a>
    <div class="show-more-less-html__markup">Standard non-easy-apply role.</div>
    """
    assert parse_job_detail(offsite_html).is_easy_apply is False

    simple_onsite_html = """
    <button class="apply-button top-card-layout__cta" data-tracking-control-name="public_jobs_apply-link-simple_onsite">Apply</button>
    """
    assert parse_job_detail(simple_onsite_html).is_easy_apply is True

    generic_sdui_btn_html = """
    <button class="artdeco-button artdeco-button--primary">Easy Apply</button>
    """
    assert parse_job_detail(generic_sdui_btn_html).is_easy_apply is True


def test_parse_job_detail_extracts_external_redirect_for_follow() -> None:
    html = """
    <a class="apply-button" href="https://www.linkedin.com/jobs/view/externalApply/123456789?trk=public_jobs_apply-link-offsite">Apply</a>
    """
    detail = parse_job_detail(html)
    assert detail.company_portal_url is None
    assert (
        detail.external_redirect_url
        == "https://www.linkedin.com/jobs/view/externalApply/123456789?trk=public_jobs_apply-link-offsite"
    )


def test_unwrap_apply_url_ignores_authwall_and_unwraps_session_redirect() -> None:
    assert unwrap_apply_url("https://www.linkedin.com/uas/login?trk=guest_job") == (None, None)
    company, redirect = unwrap_apply_url(
        "https://www.linkedin.com/uas/login?session_redirect=https%3A%2F%2Fwww.linkedin.com%2Fjobs%2Fview%2FexternalApply%2F777"
    )
    assert company is None
    assert redirect == "https://www.linkedin.com/jobs/view/externalApply/777"


def test_parse_job_detail_extracts_ats_url_from_description_fallback() -> None:
    html = """
    <h1 class="top-card-layout__title">Senior Backend Engineer (Remote)</h1>
    <div class="show-more-less-html__markup">
      <p>5+ years building distributed Python services.</p>
      <p>Apply directly on our portal: <a href="https://boards.greenhouse.io/acme/jobs/998877">Greenhouse</a></p>
    </div>
    """
    detail = parse_job_detail(html)
    assert detail.workplace_type == "Remote"
    assert detail.company_portal_url == "https://boards.greenhouse.io/acme/jobs/998877"
    assert "5+ years building distributed Python services." in detail.jd


def test_parse_job_detail_extracts_jd_from_json_ld_regex_and_preserves_paragraphs() -> None:
    html = """
    <html>
      <script type="application/ld+json">
      {
        "@type": "JobPosting",
        "employmentType": "FULL_TIME",
        "description": "<p>Analyze business metrics &amp; KPIs.</p><br/><p>Requirements:</p><ul><li>SQL &amp; Python</li></ul>"
      }
      </script>
    </html>
    """
    detail = parse_job_detail(html)
    assert detail.employment_type == "Full-Time"
    assert "Analyze business metrics & KPIs." in detail.jd
    assert "Requirements:" in detail.jd
    assert "SQL & Python" in detail.jd
    assert "\n" in detail.jd


def test_parse_job_detail_extracts_jd_from_malformed_json_ld_via_regex_fallback() -> None:
    html = """
    <html>
      <script type="application/ld+json">
      { invalid_json_prefix: true, "description": "<p>Data Analyst role</p><p>Build dashboards in Tableau.</p>" }
      </script>
    </html>
    """
    detail = parse_job_detail(html)
    assert "Data Analyst role" in detail.jd
    assert "Build dashboards in Tableau." in detail.jd


def test_parse_and_prioritize_fresh_and_low_applicant_jobs_first() -> None:
    search_html = """
    <ul>
      <li>
        <div class="base-card job-search-card" data-entity-urn="urn:li:jobPosting:4495000010">
          <a class="base-card__full-link" href="https://www.linkedin.com/jobs/view/4495000010"></a>
          <h3 class="base-search-card__title">Analyst High Apps</h3>
          <h4 class="base-search-card__subtitle">Co A</h4>
          <span class="job-search-card__location">Remote</span>
          <time class="job-search-card__listdate--new">5 hours ago</time>
        </div>
      </li>
      <li>
        <div class="base-card job-search-card" data-entity-urn="urn:li:jobPosting:4495000020">
          <a class="base-card__full-link" href="https://www.linkedin.com/jobs/view/4495000020"></a>
          <h3 class="base-search-card__title">Analyst Early</h3>
          <h4 class="base-search-card__subtitle">Co B</h4>
          <span class="job-search-card__location">Remote</span>
          <span class="job-posting-benefits__text">Be an early applicant</span>
          <time class="job-search-card__listdate--new">3 hours ago</time>
        </div>
      </li>
      <li>
        <div class="base-card job-search-card" data-entity-urn="urn:li:jobPosting:4495000030">
          <a class="base-card__full-link" href="https://www.linkedin.com/jobs/view/4495000030"></a>
          <h3 class="base-search-card__title">Analyst Reposted</h3>
          <h4 class="base-search-card__subtitle">Co C</h4>
          <span class="job-search-card__location">Remote</span>
          <time class="job-search-card__listdate">Reposted 1 hour ago</time>
        </div>
      </li>
    </ul>
    """
    cards = parse_search_cards(search_html)
    assert cards[0].posted_time_text == "5 hours ago"
    assert cards[0].is_early_applicant is False
    assert cards[1].is_early_applicant is True
    assert cards[2].is_reposted is True

    detail_early = parse_job_detail(
        '<span class="posted-time-ago__text">3 hours ago</span>'
        '<span class="num-applicants__caption">Be among the first 25 applicants</span>'
    )
    assert detail_early.applicant_count == 25
    assert detail_early.is_early_applicant is True

    detail_over = parse_job_detail(
        '<span class="posted-time-ago__text">5 hours ago</span>'
        '<span class="num-applicants__caption">Over 200 applicants</span>'
    )
    assert detail_over.applicant_count == 201
    assert detail_over.is_early_applicant is False

    records = [
        JobRecord(
            jobid="4495000030",
            title="Explicit Repost",
            company="Co C",
            location="Remote",
            type="Full-time",
            job_link="https://www.linkedin.com/jobs/view/4495000030/",
            applicant_count=10,
            is_early_applicant=True,
            is_reposted=True,
        ),
        JobRecord(
            jobid="4455000000",
            title="Implicit Old Repost",
            company="Co D",
            location="Remote",
            type="Full-time",
            job_link="https://www.linkedin.com/jobs/view/4455000000/",
            applicant_count=15,
            is_early_applicant=True,
            is_reposted=False,
        ),
        JobRecord(
            jobid="4495000010",
            title="Fresh High Apps",
            company="Co A",
            location="Remote",
            type="Full-time",
            job_link="https://www.linkedin.com/jobs/view/4495000010/",
            applicant_count=201,
        ),
        JobRecord(
            jobid="4495000020",
            title="Fresh Early",
            company="Co B",
            location="Remote",
            type="Full-time",
            job_link="https://www.linkedin.com/jobs/view/4495000020/",
            applicant_count=25,
            is_early_applicant=True,
        ),
        JobRecord(
            jobid="4495000025",
            title="Fresh Mid Apps",
            company="Co E",
            location="Remote",
            type="Full-time",
            job_link="https://www.linkedin.com/jobs/view/4495000025/",
            applicant_count=45,
        ),
    ]
    ordered = prioritize_job_records(records, time_posted="24h")
    assert [r.jobid for r in ordered] == [
        "4495000020",  # Fresh + Early (<25 / early badge)
        "4495000025",  # Fresh + 45 applicants
        "4495000010",  # Fresh + Over 200 applicants
        "4495000030",  # Explicit Repost
        "4455000000",  # Implicit Old Repost (old 10-digit jobid)
    ]
    assert ordered[-1].is_reposted is True


def test_parse_job_detail_extracts_jd_under_about_the_job_heading_and_voyager_json() -> None:
    sdui_html = """
    <section class="card-section">
      <h2>About the job</h2>
      <div class="hashed-sdui-body">
        <p>Your opportunity</p>
        <p>At Schwab, you're empowered to make an impact on your career... <button>more</button></p>
      </div>
      <div>
        <h3>Benefits found in job post</h3>
        <p>401(k), Vision insurance, Medical insurance, Dental insurance</p>
      </div>
    </section>
    """
    detail = parse_job_detail(sdui_html)
    assert "Your opportunity" in detail.jd
    assert "At Schwab, you're empowered to make an impact" in detail.jd
    assert "Benefits found in job post" not in detail.jd

    voyager_ssr_html = """
    <html>
      <code id="bpr-guid-123" style="display:none">
        {"data":{"description":{"attributes":[],"text":"Analyze datasets and build dashboards."}}}
      </code>
    </html>
    """
    detail2 = parse_job_detail(voyager_ssr_html)
    assert detail2.jd == "Analyze datasets and build dashboards."


def test_title_matches_query_strictly_matches_role_tokens() -> None:
    assert title_matches_query("Data Analyst", "Analyst") is True
    assert title_matches_query("Senior Business Analyst (Remote)", "Analyst") is True
    assert title_matches_query("Analyst - Operations", "Analyst") is True
    assert title_matches_query("Commercial Reporting & Analytics", "Analyst") is False
    assert title_matches_query("Financial Analysis Specialist", "Analyst") is False
    assert title_matches_query("GTM Manager - Remote Work", "Analyst") is False
    assert title_matches_query("Data Scientist", "Analyst") is False

    assert title_matches_query("Senior Data Analyst", "Data Analyst") is True
    assert title_matches_query("Business Analyst", "Data Analyst") is False
    assert title_matches_query("Full-Stack Python Developer", "Full Stack Developer") is True
    assert title_matches_query("Senior C++ Developer", "C++ Developer") is True
