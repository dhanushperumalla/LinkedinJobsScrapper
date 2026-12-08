"""HTML parsing and URL resolution helpers for LinkedIn job pages."""

from __future__ import annotations

import html as html_lib
import json
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from bs4 import BeautifulSoup, Comment, NavigableString, Tag

_JOB_ID_RE = re.compile(r"(?:jobPosting:|/jobs/view/(?:[^/?#]*-)?|currentJobId=)(\d+)")
_WORKPLACE_RE = re.compile(r"\b(Remote|Hybrid|On-site|Onsite)\b", re.IGNORECASE)
_TITLE_SEP_RE = re.compile(r"[-–—/,;|()\[\]{}:@]+")
_TOKEN_EDGE_PUNCT_RE = re.compile(r"^[\"'`.,!?*]+|[\"'`.,!?*]+$")
_TITLE_GLUE_WORDS = frozenset({"of", "and", "in", "for", "the", "to", "at", "with", "&"})
_WHITESPACE_RE = re.compile(r"\s+")
_HSPACE_RE = re.compile(r"[ \t\r\f\v]+")
_MULTI_NEWLINE_RE = re.compile(r"\n{3,}")
_BR_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
_BLOCK_CLOSE_RE = re.compile(r"</(?:p|li|div|h[1-6]|tr|section|article)>", re.IGNORECASE)
_SHOW_MORE_MARKUP_RE = re.compile(
    r'<div[^>]*class="[^"]*show-more-less-html__markup[^"]*"[^>]*>([\s\S]*?)</div>',
    re.IGNORECASE,
)
_JSON_LD_DESC_RE = re.compile(r'"description"\s*:\s*"((?:[^"\\]|\\.)*)"')
_VOYAGER_DESC_TEXT_RE = re.compile(
    r'"description"\s*:\s*\{[\s\S]{0,400}?"text"\s*:\s*"((?:[^"\\]|\\.)*)"'
)
_TRAILING_MORE_RE = re.compile(r"(?:\.\.\.|…)?\s*(?:show|see)?\s*(?:more|less)\s*$", re.IGNORECASE)
_STOP_HEADING_PREFIXES = (
    "benefits found in job post",
    "about the company",
    "set alert for similar jobs",
    "similar jobs",
    "people also viewed",
)
_URL_RE = re.compile(r"https?://[^\s\"'<>\\]+")

_LINKEDIN_HOST_SUFFIX = "linkedin.com"
_LINKEDIN_AUTH_PATHS = ("/login", "/signup", "/uas/", "/authwall", "/checkpoint")
_ATS_HOST_HINTS = (
    "greenhouse.io",
    "lever.co",
    "ashbyhq.com",
    "myworkdayjobs.com",
    "workday.com",
    "smartrecruiters.com",
    "icims.com",
    "workable.com",
    "bamboohr.com",
    "jobvite.com",
    "taleo.net",
    "successfactors.",
    "rippling.com",
    "breezy.hr",
    "recruitee.com",
    "jazzhr.com",
)


@dataclass(slots=True)
class ParsedSearchCard:
    """Intermediate representation of a job card from search results."""

    jobid: str
    title: str
    company: str
    location: str
    linkedin_url: str
    is_easy_apply: bool = False
    posted_time_text: str = ""
    is_early_applicant: bool = False
    is_reposted: bool = False


@dataclass(slots=True)
class ParsedJobDetail:
    """Extracted metadata, JD text, and apply-link candidates from a job detail page."""

    employment_type: str = ""
    workplace_type: str = ""
    company_portal_url: str | None = None
    external_redirect_url: str | None = None
    jd: str = ""
    posted_time_text: str = ""
    applicants_text: str = ""
    applicant_count: int | None = None
    is_early_applicant: bool = False
    is_reposted: bool = False
    is_easy_apply: bool = False

    @property
    def combined_type(self) -> str:
        """Combine employment and workplace types into a single clean label."""
        parts: list[str] = []
        for item in (self.employment_type, self.workplace_type):
            cleaned = _normalize_text(item)
            if cleaned and cleaned.lower() not in {p.lower() for p in parts}:
                parts.append(cleaned)
        return " | ".join(parts) if parts else "N/A"


def _make_soup(raw_html: str) -> BeautifulSoup:
    try:
        return BeautifulSoup(raw_html, "lxml")
    except Exception:
        return BeautifulSoup(raw_html, "html.parser")


def _normalize_text(value: str | None) -> str:
    if not value:
        return ""
    return _WHITESPACE_RE.sub(" ", value).strip()


def _tokenize_title(text: str) -> list[str]:
    normalized = _TITLE_SEP_RE.sub(" ", text.lower())
    tokens: list[str] = []
    for raw in normalized.split():
        cleaned = _TOKEN_EDGE_PUNCT_RE.sub("", raw)
        if cleaned:
            tokens.append(cleaned)
    return tokens


def title_matches_query(card_title: str, query: str) -> bool:
    """Return True when card_title contains all meaningful tokens from query."""
    query_tokens = _tokenize_title(query)
    if not query_tokens:
        return True
    meaningful = [tok for tok in query_tokens if tok not in _TITLE_GLUE_WORDS] or query_tokens
    title_tokens = set(_tokenize_title(card_title))
    return all(tok in title_tokens for tok in meaningful)


def extract_job_id(text: str | None) -> str | None:
    """Extract numeric LinkedIn job ID from an entity URN or job URL."""
    if not text:
        return None
    match = _JOB_ID_RE.search(text)
    return match.group(1) if match else None


def canonical_linkedin_job_url(jobid: str) -> str:
    """Return the canonical LinkedIn job view URL for a job ID."""
    return f"https://www.linkedin.com/jobs/view/{jobid}/"


def is_linkedin_url(url: str) -> bool:
    """Return True if the URL points to a linkedin.com domain."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    return host == _LINKEDIN_HOST_SUFFIX or host.endswith(f".{_LINKEDIN_HOST_SUFFIX}")


def is_external_company_url(url: str | None) -> bool:
    """Return True if the URL is a valid HTTP(S) URL outside linkedin.com."""
    if not url:
        return False
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return False
    return not is_linkedin_url(url)


def unwrap_apply_url(raw_url: str | None) -> tuple[str | None, str | None]:
    """Classify a candidate apply href into (company_portal_url, external_redirect_url).

    Returns:
        A tuple ``(company_portal_url, external_redirect_url)``.
        If the URL directly points to or embeds a non-LinkedIn URL (e.g. via
        ``?url=...``), it is returned as ``company_portal_url``.
        If it is a LinkedIn ``externalApply`` URL without an embedded target, it
        is returned as ``external_redirect_url`` so the HTTP client can follow
        its redirect.
    """
    if not raw_url:
        return None, None

    candidate = html_lib.unescape(raw_url).strip().strip('"').strip("'")
    if not candidate or candidate.startswith(("#", "javascript:", "mailto:")):
        return None, None

    if candidate.startswith("//"):
        candidate = f"https:{candidate}"
    elif candidate.startswith("/"):
        candidate = f"https://www.linkedin.com{candidate}"

    parsed = urlparse(candidate)
    if parsed.scheme not in {"http", "https"}:
        return None, None

    if is_linkedin_url(candidate):
        # Ignore login/authwall links that LinkedIn puts on guest apply buttons when no external apply exists.
        path_lower = parsed.path.lower()
        if any(auth_path in path_lower for auth_path in _LINKEDIN_AUTH_PATHS):
            # Sometimes authwall/login wraps an externalApply redirect in session_redirect/trk.
            query = parse_qs(parsed.query)
            for key in ("url", "session_redirect"):
                for val in query.get(key, []):
                    nested_company, nested_redirect = unwrap_apply_url(unquote(val))
                    if nested_company or nested_redirect:
                        return nested_company, nested_redirect
            return None, None

        query = parse_qs(parsed.query)
        for key in ("url", "redirectUrl", "target"):
            if key in query and query[key]:
                inner = unquote(query[key][0])
                if is_external_company_url(inner):
                    return inner, None

        if "externalapply" in path_lower or "/redir/" in path_lower:
            return None, candidate
        return None, None

    return candidate, None


def _normalize_workplace(raw: str | None) -> str:
    if not raw:
        return ""
    match = _WORKPLACE_RE.search(raw)
    if not match:
        return ""
    token = match.group(1).lower()
    if token == "remote":
        return "Remote"
    if token == "hybrid":
        return "Hybrid"
    return "On-site"


def parse_search_cards(raw_html: str) -> list[ParsedSearchCard]:
    """Parse LinkedIn guest search HTML into a list of search card entries."""
    soup = _make_soup(raw_html)
    cards: list[ParsedSearchCard] = []
    seen_ids: set[str] = set()

    elements = soup.select("div.base-card, li div.job-search-card, li")
    for el in elements:
        link_el = el.select_one("a.base-card__full-link, a[href*='/jobs/view/']")
        urn = el.get("data-entity-urn") or ""
        if not urn:
            urn_holder = el.select_one("[data-entity-urn]")
            if urn_holder:
                urn = urn_holder.get("data-entity-urn") or ""

        href = str(link_el.get("href", "")) if link_el else ""
        jobid = extract_job_id(str(urn)) or extract_job_id(href)
        if not jobid or jobid in seen_ids:
            continue

        title_el = el.select_one(
            ".base-search-card__title, h3.base-search-card__title, h3, .job-card-list__title"
        )
        company_el = el.select_one(
            ".base-search-card__subtitle a, .base-search-card__subtitle, h4, .job-card-container__primary-description"
        )
        location_el = el.select_one(
            ".job-search-card__location, .job-card-container__metadata-item"
        )

        title = _normalize_text(title_el.get_text(" ", strip=True) if title_el else "")
        company = _normalize_text(company_el.get_text(" ", strip=True) if company_el else "")
        location = _normalize_text(location_el.get_text(" ", strip=True) if location_el else "")

        if not title:
            continue

        card_text = _normalize_text(el.get_text(" ", strip=True))
        card_lower = card_text.lower()
        has_easy_apply_attr = any(
            "easy apply" in _normalize_text(str(tag.get("aria-label") or "")).lower()
            for tag in el.select("[aria-label]")
        )
        is_easy_apply = bool(
            el.select_one(
                ".job-search-card__easy-apply-label, "
                "[data-is-easy-apply='true'], "
                "[data-tracking-control-name*='onsite'], "
                "[data-tracking-control-name*='easy_apply'], "
                "[data-tracking-control-name*='easy-apply']"
            )
            or has_easy_apply_attr
            or "easy apply" in card_lower
        )
        time_el = el.select_one(
            "time.job-search-card__listdate--new, time.job-search-card__listdate, time"
        )
        posted_time_text = _normalize_text(time_el.get_text(" ", strip=True) if time_el else "")
        benefit_el = el.select_one(".job-posting-benefits__text, .result-benefits__text")
        benefit_text = _normalize_text(benefit_el.get_text(" ", strip=True) if benefit_el else "").lower()
        is_early_applicant = (
            "be an early applicant" in benefit_text
            or "be among the first" in benefit_text
            or "be an early applicant" in card_lower
            or "be among the first" in card_lower
        )
        is_reposted = "repost" in posted_time_text.lower() or "reposted" in card_lower

        seen_ids.add(jobid)
        cards.append(
            ParsedSearchCard(
                jobid=jobid,
                title=title,
                company=company or "N/A",
                location=location or "N/A",
                linkedin_url=canonical_linkedin_job_url(jobid),
                is_easy_apply=is_easy_apply,
                posted_time_text=posted_time_text,
                is_early_applicant=is_early_applicant,
                is_reposted=is_reposted,
            )
        )

    return cards


def _extract_apply_url_from_code_tags(soup: BeautifulSoup) -> list[str]:
    """Extract candidate URLs embedded inside LinkedIn <code id='applyUrl'> tags."""
    urls: list[str] = []
    for code in soup.select("code#applyUrl, code[id*='applyUrl'], code[id*='apply']"):
        for comment in code.find_all(string=lambda text: isinstance(text, Comment)):
            raw = str(comment).strip().strip('"').strip("'")
            if raw.startswith(("http://", "https://", "/")):
                urls.append(raw)
        raw_text = code.get_text(strip=True).strip('"').strip("'")
        if raw_text.startswith(("http://", "https://", "/")):
            urls.append(raw_text)
        for match in _URL_RE.findall(str(code)):
            urls.append(match)
    return urls


_BLOCK_TAGS = frozenset({"p", "li", "div", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "section", "article"})


def _clean_text_lines(text: str) -> str:
    out: list[str] = []
    prev_blank = False
    for raw_line in text.splitlines():
        line = _HSPACE_RE.sub(" ", raw_line).strip()
        if not line:
            if out and not prev_blank:
                out.append("")
            prev_blank = True
        else:
            out.append(line)
            prev_blank = False
    return "\n".join(out).strip()


def _clean_soup_element(el: Tag) -> str:
    """Extract clean text with paragraph/list line breaks directly from a BS4 Tag without re-parsing."""
    parts: list[str] = []

    def _walk(node: Any) -> None:
        if isinstance(node, Comment):
            return
        if isinstance(node, NavigableString):
            parts.append(str(node))
            return
        if isinstance(node, Tag):
            name = (node.name or "").lower()
            if name in {"script", "style", "noscript"}:
                return
            if name == "br":
                parts.append("\n")
                return
            for child in node.children:
                _walk(child)
            if name in _BLOCK_TAGS:
                parts.append("\n")
            else:
                parts.append(" ")

    for child in el.children:
        _walk(child)
    return _clean_text_lines(html_lib.unescape("".join(parts)))


def clean_jd_html(raw: str) -> str:
    """Clean job description HTML while preserving paragraph and list line breaks."""
    if not raw or not raw.strip():
        return ""
    text = html_lib.unescape(raw)
    if "<" in text and ">" in text:
        text = _BR_RE.sub("\n", text)
        text = _BLOCK_CLOSE_RE.sub("\n", text)
        text = _make_soup(text).get_text(" ", strip=False)
        text = html_lib.unescape(text)
    return _clean_text_lines(text)


def _decode_json_string(raw_escaped: str) -> str:
    try:
        return str(json.loads(f'"{raw_escaped}"'))
    except json.JSONDecodeError:
        return (
            raw_escaped.replace("\\n", "\n")
            .replace("\\r", "")
            .replace("\\t", " ")
            .replace('\\"', '"')
            .replace("\\/", "/")
        )


def _extract_json_ld_fields(
    soup: BeautifulSoup,
    raw_html: str = "",
    *,
    need_emp: bool = True,
    need_desc: bool = True,
    raw_html_lower: str = "",
) -> tuple[str, str]:
    """Fallback extraction of (employmentType, description) from JSON-LD JobPosting schema."""
    emp_result = ""
    desc_result = ""
    if not need_emp and not need_desc:
        return emp_result, desc_result
    lower_html = raw_html_lower or (raw_html.lower() if raw_html else "")
    if not lower_html or "ld+json" in lower_html:
        for script in soup.select("script[type='application/ld+json']"):
            raw = script.string or script.get_text()
            if not raw:
                continue
            try:
                payload: Any = json.loads(raw, strict=False)
            except json.JSONDecodeError:
                continue
            items = payload if isinstance(payload, list) else [payload]
            for item in items:
                if not isinstance(item, dict):
                    continue
                if need_emp and not emp_result:
                    emp_type = item.get("employmentType")
                    if isinstance(emp_type, str) and emp_type.strip():
                        emp_result = _normalize_text(emp_type.replace("_", "-").title())
                    elif isinstance(emp_type, list) and emp_type:
                        cleaned = [_normalize_text(str(x).replace("_", "-").title()) for x in emp_type if x]
                        if cleaned:
                            emp_result = ", ".join(cleaned)
                if need_desc and not desc_result:
                    desc = item.get("description")
                    if isinstance(desc, str) and desc.strip():
                        desc_result = clean_jd_html(desc)

    if need_desc and not desc_result and raw_html:
        patterns = []
        if '"description"' in lower_html:
            patterns.append(_JSON_LD_DESC_RE)
        if '"text"' in lower_html and '"description"' in lower_html:
            patterns.append(_VOYAGER_DESC_TEXT_RE)
        for pattern in patterns:
            for match in pattern.finditer(raw_html):
                candidate = clean_jd_html(_decode_json_string(match.group(1)))
                if len(candidate) > len(desc_result):
                    desc_result = candidate
                    if len(desc_result) >= 80:
                        break
            if len(desc_result) >= 80:
                break

    return emp_result, desc_result


def _is_stop_section(text: str) -> bool:
    lower = _normalize_text(text).lower()
    return any(lower.startswith(prefix) for prefix in _STOP_HEADING_PREFIXES)


def _strip_more_suffix(text: str) -> str:
    return _TRAILING_MORE_RE.sub("", text).strip()


def _extract_about_the_job_text(soup: BeautifulSoup) -> str:
    """Extract job description placed under an 'About the job' heading (SDUI/logged-in layouts)."""
    candidates = []
    for tag in soup.find_all(["h1", "h2", "h3", "h4", "h5", "p", "span", "strong", "div"]):
        txt = _normalize_text(tag.get_text(" ", strip=True)).lower()
        if txt == "about the job" or (txt.startswith("about the job") and len(txt) <= 24):
            # Prefer the innermost element whose text is just "About the job".
            has_matching_child = any(
                _normalize_text(child.get_text(" ", strip=True)).lower().startswith("about the job")
                for child in tag.find_all(["h1", "h2", "h3", "h4", "h5", "p", "span", "strong", "div"])
            )
            if not has_matching_child:
                candidates.append(tag)

    for heading in candidates:
        # 1. Check following siblings at the heading level or up to 2 wrapper levels.
        anchor = heading
        for _ in range(3):
            chunks: list[str] = []
            for sib in anchor.find_next_siblings():
                sib_text = _normalize_text(sib.get_text(" ", strip=True))
                if not sib_text:
                    continue
                if _is_stop_section(sib_text):
                    break
                if sib.name in {"button"} or sib_text.lower() in {"show more", "show less", "... more", "… more", "more"}:
                    continue
                cleaned = _strip_more_suffix(_clean_soup_element(sib) if isinstance(sib, Tag) else sib_text)
                if cleaned:
                    chunks.append(cleaned)
            combined = "\n\n".join(chunks).strip()
            if len(combined) >= 40:
                return combined
            if anchor.parent is None or anchor.parent.name in {"body", "html", "[document]"}:
                break
            anchor = anchor.parent

        # 2. Check container parent text directly if siblings didn't capture it.
        container = heading.parent
        if container and container.name not in {"body", "html", "[document]"}:
            raw_clean = _clean_soup_element(container)
            lower_clean = raw_clean.lower()
            pos = lower_clean.find("about the job")
            if pos != -1:
                after = raw_clean[pos + len("about the job") :].strip()
                for stop_prefix in _STOP_HEADING_PREFIXES:
                    stop_idx = after.lower().find(stop_prefix)
                    if stop_idx != -1:
                        after = after[:stop_idx].strip()
                after = _strip_more_suffix(after)
                if len(after) >= 40:
                    return after
    return ""


_JD_SELECTOR_HINTS: tuple[tuple[str, str], ...] = (
    (".show-more-less-html__markup", "show-more-less-html__markup"),
    (".description__text .show-more-less-html__markup", "description__text"),
    (".description__text", "description__text"),
    (".jobs-description__content", "jobs-description__content"),
    (".jobs-description-content__text", "jobs-description-content__text"),
    (".jobs-box__html-content", "jobs-box__html-content"),
    (".decorated-job-posting__details", "decorated-job-posting__details"),
    ("#job-details", "job-details"),
    ("[data-testid*='job-details']", "job-details"),
)


def _extract_jd_text(
    soup: BeautifulSoup,
    raw_html: str = "",
    raw_html_lower: str = "",
) -> str:
    """Extract clean job description text from LinkedIn job detail HTML."""
    lower_html = raw_html_lower or (raw_html.lower() if raw_html else "")
    for selector, hint in _JD_SELECTOR_HINTS:
        if lower_html and hint not in lower_html:
            continue
        el = soup.select_one(selector)
        if el:
            text = _strip_more_suffix(_clean_soup_element(el))
            if text:
                return text

    if not lower_html or "about the job" in lower_html:
        about_text = _extract_about_the_job_text(soup)
        if about_text:
            return about_text

    if raw_html and "show-more-less-html__markup" in lower_html:
        match = _SHOW_MORE_MARKUP_RE.search(raw_html)
        if match:
            text = _strip_more_suffix(clean_jd_html(match.group(1)))
            if text:
                return text
    return ""


_APPLICANT_NUM_RE = re.compile(r"(\d+)")
_POSTED_AGE_RE = re.compile(
    r"(\d+)\s*(minute|min|hour|hr|day|week|wk|month|mo)s?\b", re.IGNORECASE
)


def parse_applicant_info(raw_text: str, *, card_early: bool = False) -> tuple[int | None, bool, str]:
    """Parse applicant count, early-applicant flag, and clean label from LinkedIn text."""
    text = _normalize_text(raw_text)
    lower = text.lower()
    if not text:
        if card_early:
            return 25, True, "Be an early applicant"
        return None, False, ""

    is_early = card_early or "early applicant" in lower or "first " in lower or "under " in lower
    match = _APPLICANT_NUM_RE.search(text.replace(",", ""))
    if not match:
        return (25 if is_early else None), is_early, text

    num = int(match.group(1))
    if "over " in lower or "+" in text or "more than" in lower:
        return num + 1, False, text
    if num < 25:
        is_early = True
    return num, is_early, text


def parse_posted_minutes(raw_text: str) -> int | None:
    """Convert relative posted-time text (e.g. '7 hours ago') into approximate minutes."""
    text = _normalize_text(raw_text).lower()
    if not text:
        return None
    if "just now" in text or "moment" in text:
        return 0
    match = _POSTED_AGE_RE.search(text)
    if not match:
        return None
    val = int(match.group(1))
    unit = match.group(2).lower()
    if unit.startswith("min"):
        return val
    if unit.startswith(("hour", "hr")):
        return val * 60
    if unit.startswith("day"):
        return val * 1440
    if unit.startswith(("week", "wk")):
        return val * 10080
    if unit.startswith(("month", "mo")):
        return val * 43200
    return None


def prioritize_job_records(records: list[Any], *, time_posted: str = "24h") -> list[Any]:
    """Sort JobRecord items so fresh (non-reposted) and lower-applicant jobs appear first."""
    if not records:
        return records

    numeric_ids = [int(r.jobid) for r in records if getattr(r, "jobid", "").isdigit()]
    max_id = max(numeric_ids) if numeric_ids else 0
    use_age_heuristic = time_posted == "24h" and max_id >= 1_000_000_000

    enriched: list[tuple[int, Any]] = []
    for idx, rec in enumerate(records):
        updated = rec
        if (
            use_age_heuristic
            and not rec.is_reposted
            and rec.jobid.isdigit()
            and (max_id - int(rec.jobid)) > 3_500_000
        ):
            updated = rec.model_copy(update={"is_reposted": True})
        enriched.append((idx, updated))

    def _sort_key(item: tuple[int, Any]) -> tuple[int, int, int, int, int, int]:
        orig_idx, rec = item
        repost_rank = 1 if rec.is_reposted else 0

        count = rec.applicant_count
        if rec.is_early_applicant or (count is not None and count < 25):
            app_tier = 0
        elif count is not None and count <= 100:
            app_tier = 1
        elif count is None:
            app_tier = 2
        else:
            app_tier = 3

        count_key = count if count is not None else 999_999
        early_tie = 0 if rec.is_early_applicant else 1
        mins = parse_posted_minutes(rec.posted_time)
        age_key = mins if mins is not None else 999_999
        id_tie = (
            -int(rec.jobid)
            if (max_id >= 1_000_000_000 and rec.jobid.isdigit())
            else orig_idx
        )
        return (repost_rank, app_tier, count_key, early_tie, age_key, id_tie)

    enriched.sort(key=_sort_key)
    return [rec for _, rec in enriched]


_VOYAGER_EASY_APPLY_RE = re.compile(
    r'"(?:com\.linkedin\.voyager\.jobs\.)?(?:SimpleOnsiteApply|ComplexOnsiteApply)"'
    r'|"(?:isEasyApply|easyApply|easyApplyEnabled)"\s*:\s*true',
    re.IGNORECASE,
)


_EASY_APPLY_HINTS = ("easy apply", "easyapply", "easy-apply", "easy_apply", "onsite")


def _detect_easy_apply_in_detail(soup: BeautifulSoup, raw_html_lower: str = "") -> bool:
    """Return True if the job detail HTML contains an Easy Apply button, link, or metadata."""
    if raw_html_lower and not any(hint in raw_html_lower for hint in _EASY_APPLY_HINTS):
        return False

    if not raw_html_lower or any(
        tok in raw_html_lower
        for tok in (
            "apply-button",
            "top-card-layout__cta",
            "jobs-s-apply",
            "data-tracking-control-name",
            "data-is-easy-apply",
        )
    ):
        apply_els = soup.select(
            "a.apply-button, button.apply-button, "
            "a.jobs-apply-button, button.jobs-apply-button, "
            "a.top-card-layout__cta, button.top-card-layout__cta, "
            ".top-card-layout__cta-container a, .top-card-layout__cta-container button, "
            ".jobs-s-apply a, .jobs-s-apply button, "
            "[data-tracking-control-name*='apply'], "
            "[data-tracking-control-name*='onsite'], "
            "[data-tracking-control-name*='easy_apply'], "
            "[data-tracking-control-name*='easy-apply'], "
            "[class*='apply-button'], "
            "[data-is-easy-apply]"
        )
        for el in apply_els:
            text = _normalize_text(el.get_text(" ", strip=True)).lower()
            aria = _normalize_text(str(el.get("aria-label") or "")).lower()
            ctrl = str(el.get("data-tracking-control-name") or "").lower()
            href = str(el.get("href") or "").lower()
            classes = " ".join(el.get("class") or []).lower()
            is_ea_attr = str(el.get("data-is-easy-apply") or "").lower() == "true"
            if (
                "easy apply" in text
                or "easy apply" in aria
                or any(tok in ctrl for tok in ("onsite", "easy_apply", "easy-apply", "easyapply"))
                or any(tok in href for tok in ("easyapply", "easy-apply", "onsiteapply", "applymode=onsite"))
                or "easy-apply" in classes
                or is_ea_attr
            ):
                return True

    if not raw_html_lower or "easy apply" in raw_html_lower:
        for btn in soup.select("button, [role='button']"):
            text = _normalize_text(btn.get_text(" ", strip=True)).lower()
            aria = _normalize_text(str(btn.get("aria-label") or "")).lower()
            if (len(text) <= 40 and "easy apply" in text) or "easy apply" in aria:
                return True

    if not raw_html_lower or any(
        tok in raw_html_lower for tok in ("easyapply", "easy-apply", "onsiteapply", "applymode=onsite")
    ):
        for anchor in soup.select("a[href]"):
            href = str(anchor.get("href") or "").lower()
            if any(tok in href for tok in ("easyapply", "easy-apply", "onsiteapply", "applymode=onsite")):
                return True

    if not raw_html_lower or any(
        tok in raw_html_lower for tok in ("onsiteapply", "iseasyapply", "easyapply")
    ):
        for tag in soup.select("code, script"):
            raw_text = tag.string or tag.get_text() or ""
            if raw_text and _VOYAGER_EASY_APPLY_RE.search(raw_text):
                return True

    return False


def parse_job_detail(
    raw_html: str,
    fallback_location: str = "",
    *,
    need_easy_apply: bool = True,
    need_apply_links: bool = True,
) -> ParsedJobDetail:
    """Parse LinkedIn guest job detail HTML for type metadata and company apply URLs."""
    raw_html_lower = raw_html.lower()
    soup = _make_soup(raw_html)
    detail = ParsedJobDetail()
    if need_easy_apply:
        detail.is_easy_apply = _detect_easy_apply_in_detail(soup, raw_html_lower)

    # 1. Extract criteria items (Employment type, Workplace type, etc.)
    if "job-criteria-item" in raw_html_lower:
        for item in soup.select("li.description__job-criteria-item"):
            header_el = item.select_one("h3.description__job-criteria-subheader, h3")
            value_el = item.select_one("span.description__job-criteria-text, span")
            header = _normalize_text(header_el.get_text(" ", strip=True) if header_el else "").lower()
            value = _normalize_text(value_el.get_text(" ", strip=True) if value_el else "")
            if not value:
                continue
            if "employment" in header:
                detail.employment_type = value
            elif "workplace" in header:
                detail.workplace_type = _normalize_workplace(value) or value

    detail.jd = _extract_jd_text(soup, raw_html, raw_html_lower=raw_html_lower)
    if not detail.employment_type or not detail.jd:
        json_ld_emp, json_ld_jd = _extract_json_ld_fields(
            soup,
            raw_html,
            need_emp=not detail.employment_type,
            need_desc=not detail.jd,
            raw_html_lower=raw_html_lower,
        )
        if not detail.employment_type:
            detail.employment_type = json_ld_emp
        if not detail.jd:
            detail.jd = json_ld_jd

    # 1b. Extract posted time, reposted indicator, and applicant count
    if "posted-time-ago" in raw_html_lower:
        posted_el = soup.select_one(
            ".posted-time-ago__text, span.topcard__flavor--metadata.posted-time-ago__text"
        )
        if posted_el:
            detail.posted_time_text = _normalize_text(posted_el.get_text(" ", strip=True))
        if "repost" in detail.posted_time_text.lower():
            detail.is_reposted = True

    app_raw = ""
    if "num-applicants__caption" in raw_html_lower:
        app_el = soup.select_one(
            ".num-applicants__caption, figcaption.num-applicants__caption, span.num-applicants__caption"
        )
        app_raw = _normalize_text(app_el.get_text(" ", strip=True) if app_el else "")
    if not app_raw and "topcard__flavor--metadata" in raw_html_lower:
        for meta_el in soup.select(".topcard__flavor--metadata"):
            candidate_txt = _normalize_text(meta_el.get_text(" ", strip=True))
            if "applicant" in candidate_txt.lower():
                app_raw = candidate_txt
                break
            if not detail.posted_time_text and (
                "ago" in candidate_txt.lower() or "repost" in candidate_txt.lower()
            ):
                detail.posted_time_text = candidate_txt
                if "repost" in candidate_txt.lower():
                    detail.is_reposted = True
    if app_raw:
        cnt, early, label = parse_applicant_info(app_raw)
        detail.applicant_count = cnt
        detail.is_early_applicant = early
        detail.applicants_text = label

    # 2. Infer workplace type from topcard/title/location/badges if not explicitly in criteria list
    if not detail.workplace_type:
        meta_texts: list[str] = []
        if any(
            hint in raw_html_lower
            for hint in (
                "topcard__flavor--bullet",
                "sub-nav-cta__meta-text",
                "workplace-type",
                "primary-description-container",
                "top-card-layout__title",
            )
        ):
            for el in soup.select(
                ".topcard__flavor--bullet, "
                ".sub-nav-cta__meta-text, "
                ".jobs-unified-top-card__workplace-type, "
                ".job-details-jobs-unified-top-card__primary-description-container, "
                "h1.top-card-layout__title, "
                "h2.top-card-layout__title"
            ):
                meta_texts.append(_normalize_text(el.get_text(" ", strip=True)))
        if fallback_location:
            meta_texts.append(fallback_location)
        for text in meta_texts:
            wp = _normalize_workplace(text)
            if wp:
                detail.workplace_type = wp
                break

    # 3. Extract apply URLs, prioritizing direct/unwrapped company portal URLs over externalApply redirects
    if need_apply_links:
        candidates: list[str] = []
        if "<code" in raw_html_lower and "apply" in raw_html_lower:
            candidates.extend(_extract_apply_url_from_code_tags(soup))

        if "apply" in raw_html_lower or "top-card-layout__cta" in raw_html_lower:
            for anchor in soup.select(
                "a.apply-button[href], "
                "a[data-tracking-control-name*='apply'][href], "
                "a[href*='externalApply'], "
                "a.top-card-layout__cta[href]"
            ):
                href = anchor.get("href")
                if href:
                    candidates.append(str(href))

        # Fallback: inspect explicit ATS / career application links inside the job description HTML.
        if "href" in raw_html_lower and (
            "show-more-less-html__markup" in raw_html_lower or "description__text" in raw_html_lower
        ):
            for anchor in soup.select(".show-more-less-html__markup a[href], .description__text a[href]"):
                href = str(anchor.get("href") or "")
                company_url, _ = unwrap_apply_url(href)
                if company_url and _looks_like_job_portal_url(company_url):
                    candidates.append(company_url)

        for candidate in candidates:
            company_url, redirect_url = unwrap_apply_url(candidate)
            if company_url:
                detail.company_portal_url = company_url
                break
            if redirect_url and not detail.external_redirect_url:
                detail.external_redirect_url = redirect_url

    return detail


def _looks_like_job_portal_url(url: str) -> bool:
    """Return True when a description link appears to be an ATS or career apply URL."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    path = parsed.path.lower()
    if any(ats in host for ats in _ATS_HOST_HINTS):
        return True
    if host.startswith(("jobs.", "careers.", "apply.")):
        return True
    return any(seg in path for seg in ("/careers", "/jobs/", "/apply", "/job/"))


_EMP_TYPE_RE = re.compile(
    r"\b(Full[- ]time|Part[- ]time|Contract|Internship|Temporary|Volunteer)\b",
    re.IGNORECASE,
)


def infer_type_from_card(title: str, location: str) -> str:
    """Infer employment/workplace type from card title & location when detail fetch is throttled."""
    parts: list[str] = []
    emp_match = _EMP_TYPE_RE.search(title)
    if emp_match:
        parts.append(emp_match.group(1).replace("_", "-").capitalize())
    wp = _normalize_workplace(f"{title} {location}")
    if wp and wp.lower() not in {p.lower() for p in parts}:
        parts.append(wp)
    return " | ".join(parts) if parts else "N/A"
