"""Data models for LinkedIn job search parameters and scraped job records."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator


OutputFormat = Literal["csv", "json", "both"]
TimePosted = Literal["24h", "week", "month", "any"]
SortBy = Literal["recent", "relevant"]

TIME_POSTED_TO_TPR: dict[str, str] = {
    "24h": "r86400",
    "week": "r604800",
    "month": "r2592000",
}

SORT_BY_TO_PARAM: dict[str, str] = {
    "recent": "DD",
    "relevant": "R",
}


class JobSearchParams(BaseModel):
    """Input parameters controlling a LinkedIn job scraping run."""

    job_title: str = Field(..., min_length=1, description="Job title or keywords to search.")
    num_jobs: int = Field(..., ge=1, le=25000, description="Number of jobs required.")
    location: str = Field(..., min_length=1, description="Target geographic location or Remote.")
    easy_apply: bool = Field(
        default=False,
        description="When True, restricts results to Easy Apply jobs; when False, avoids Easy Apply when exclude_easy_apply is True.",
    )
    exclude_easy_apply: bool = Field(
        default=True,
        description="When True and easy_apply is False, strictly skip Easy Apply jobs on search cards and job detail pages.",
    )
    time_posted: TimePosted = Field(
        default="24h",
        description="Filter jobs by time posted: '24h' (last 24 hours), 'week', 'month', or 'any'.",
    )
    sort_by: SortBy = Field(
        default="recent",
        description="LinkedIn search sort order: 'recent' (sortBy=DD, newest first) or 'relevant' (sortBy=R).",
    )
    prioritize_fresh: bool = Field(
        default=True,
        description="Sort final results with non-reposted jobs and fewer applicants first.",
    )
    exclude_reposted: bool = Field(
        default=False,
        description="Skip jobs detected as reposted so results focus on newly created listings.",
    )
    exact_title_match: bool = Field(
        default=True,
        description="When True, only keep jobs whose title matches the queried job_title tokens.",
    )
    use_playwright_fallback: bool = Field(
        default=True,
        description="Whether to fall back to Playwright Chromium if guest HTTP requests are blocked or insufficient.",
    )
    resolve_redirects: bool = Field(
        default=True,
        description="Whether to follow LinkedIn externalApply redirects to obtain the direct company portal URL.",
    )
    use_sharding: bool = Field(
        default=True,
        description="Automatically shard queries across sub-locations/filters when a single query hits LinkedIn's ~1,000 cap.",
    )
    max_concurrency: int = Field(
        default=10,
        ge=1,
        le=20,
        description="Maximum concurrent detail requests against LinkedIn endpoints.",
    )
    li_at: str | None = Field(
        default=None,
        description="Optional LinkedIn 'li_at' session cookie to resolve login-gated company portal apply URLs and workplace types.",
    )
    checkpoint_path: str | None = Field(
        default=None,
        description="Optional JSONL checkpoint file path for incremental progress saving and resume.",
    )
    resume: bool = Field(
        default=True,
        description="When True and checkpoint_path exists, resume from already-saved job records.",
    )
    domain_id: str | None = Field(
        default=None,
        description="Selected job domain profile ID (e.g. 'business_analyst', 'data_analyst', 'custom').",
    )
    custom_domain: str | None = Field(
        default=None,
        description="Manually entered custom domain or role title when domain_id is 'custom'.",
    )
    use_domain_filter: bool = Field(
        default=True,
        description="Apply domain quality filtering, blacklist rejection, and scoring when a domain is active.",
    )

    @field_validator("job_title", "location")
    @classmethod
    def _strip_non_empty(cls, value: str) -> str:
        cleaned = " ".join(value.split())
        if not cleaned:
            raise ValueError("Value must not be blank.")
        return cleaned


class JobRecord(BaseModel):
    """Normalized output record representing a single scraped LinkedIn job."""

    jobid: str
    title: str
    company: str
    location: str
    type: str
    job_link: str
    jd: str = ""
    posted_time: str = ""
    applicants: str = ""
    applicant_count: int | None = None
    is_early_applicant: bool = False
    is_reposted: bool = False
    domain: str = ""
    role_tier: str = ""
    quality_score: int | None = None
    matched_skills: list[str] = Field(default_factory=list)

    def to_template_row(self) -> dict[str, str]:
        """Format record to match the Role,Company,Location,Link,JD CSV schema."""
        return {
            "Role": self.title,
            "Company": self.company,
            "Location": self.location,
            "Link": self.job_link,
            "JD": self.jd,
        }

    def to_domain_template_row(self) -> dict[str, str]:
        """Format record with domain quality tags (Core/Related, score, matched skills)."""
        row = self.to_template_row()
        row["Domain"] = self.domain
        row["Match Tier"] = self.role_tier
        row["Quality Score"] = str(self.quality_score) if self.quality_score is not None else ""
        row["Matched Skills"] = ", ".join(self.matched_skills)
        return row
