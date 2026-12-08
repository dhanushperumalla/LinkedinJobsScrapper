"""Query sharding utilities to bypass LinkedIn's ~1,000-result per-query limit."""

from __future__ import annotations

from dataclasses import dataclass, field

_US_ALIASES = {"united states", "us", "usa", "u.s.", "u.s.a.", "united states of america"}

_US_STATE_LOCATIONS = (
    "New York, United States",
    "California, United States",
    "Texas, United States",
    "Illinois, United States",
    "Florida, United States",
    "Massachusetts, United States",
    "Washington, United States",
    "Georgia, United States",
    "North Carolina, United States",
    "Virginia, United States",
    "Pennsylvania, United States",
    "Colorado, United States",
    "Arizona, United States",
    "New Jersey, United States",
    "Ohio, United States",
    "Michigan, United States",
    "Minnesota, United States",
    "Maryland, United States",
    "Tennessee, United States",
    "Missouri, United States",
    "Wisconsin, United States",
    "Indiana, United States",
    "Oregon, United States",
    "Utah, United States",
    "Connecticut, United States",
    "District of Columbia, United States",
    "Nevada, United States",
    "Kentucky, United States",
    "South Carolina, United States",
    "Alabama, United States",
    "Louisiana, United States",
    "Iowa, United States",
    "Kansas, United States",
    "Arkansas, United States",
    "Oklahoma, United States",
)

_US_METRO_LOCATIONS = (
    "New York, NY",
    "Chicago, IL",
    "San Francisco, CA",
    "Los Angeles, CA",
    "Dallas, TX",
    "Austin, TX",
    "Seattle, WA",
    "Boston, MA",
    "Atlanta, GA",
    "Charlotte, NC",
    "Washington, DC",
    "Houston, TX",
    "Denver, CO",
    "Phoenix, AZ",
    "Philadelphia, PA",
    "Minneapolis, MN",
    "San Diego, CA",
    "Miami, FL",
    "Columbus, OH",
    "Detroit, MI",
)

_ROLE_SPECIALTIES: dict[str, tuple[str, ...]] = {
    "analyst": (
        "data",
        "business",
        "financial",
        "operations",
        "systems",
        "marketing",
        "security",
        "risk",
        "product",
        "research",
        "compliance",
        "credit",
        "investment",
        "supply chain",
        "healthcare",
        "quantitative",
        "pricing",
        "intelligence",
        "reporting",
        "quality",
    ),
    "engineer": (
        "software",
        "data",
        "backend",
        "frontend",
        "full stack",
        "devops",
        "cloud",
        "security",
        "platform",
        "machine learning",
        "qa",
        "systems",
        "network",
    ),
    "developer": (
        "python",
        "java",
        "javascript",
        "full stack",
        "backend",
        "frontend",
        "web",
        "mobile",
        "salesforce",
        "sql",
    ),
    "manager": (
        "product",
        "project",
        "program",
        "engineering",
        "operations",
        "marketing",
        "account",
        "finance",
        "sales",
        "hr",
    ),
    "scientist": (
        "data",
        "research",
        "applied",
        "machine learning",
        "ai",
    ),
    "consultant": (
        "management",
        "strategy",
        "technology",
        "sap",
        "salesforce",
        "financial",
        "security",
    ),
    "architect": (
        "solutions",
        "cloud",
        "data",
        "enterprise",
        "software",
        "security",
    ),
}

_FILTER_SLICES: tuple[tuple[str, dict[str, str], str], ...] = (
    ("remote", {"f_WT": "2"}, "Remote"),
    ("hybrid", {"f_WT": "3"}, "Hybrid"),
    ("onsite", {"f_WT": "1"}, "On-site"),
    ("type_fulltime", {"f_JT": "F"}, "Full-time"),
    ("type_contract", {"f_JT": "C"}, "Contract"),
    ("exp_entry", {"f_E": "2"}, ""),
    ("exp_associate", {"f_E": "3"}, ""),
    ("exp_mid_senior", {"f_E": "4"}, ""),
    ("exp_director", {"f_E": "5"}, ""),
    ("past_24h", {"f_TPR": "r86400"}, ""),
    ("past_week", {"f_TPR": "r604800"}, ""),
    ("past_month", {"f_TPR": "r2592000"}, ""),
)


@dataclass(frozen=True, slots=True)
class SearchShard:
    """Single LinkedIn guest search query slice."""

    keywords: str
    location: str
    extra_params: dict[str, str] = field(default_factory=dict)
    label: str = "primary"
    inferred_type: str = ""


def is_us_broad_location(location: str) -> bool:
    """Return True if location represents the entire United States."""
    return " ".join(location.lower().split()) in _US_ALIASES


def generate_search_shards(
    job_title: str,
    location: str,
    *,
    time_posted: str = "24h",
    domain_keywords: list[str] | None = None,
) -> list[SearchShard]:
    """Generate ordered search shards to collect >1,000 unique jobs."""
    shards: list[SearchShard] = [
        SearchShard(keywords=job_title, location=location, extra_params={}, label="primary")
    ]

    if domain_keywords:
        seen_kw = {job_title.strip().lower()}
        for kw in domain_keywords:
            cleaned = " ".join(kw.split())
            if cleaned and cleaned.lower() not in seen_kw:
                seen_kw.add(cleaned.lower())
                shards.append(
                    SearchShard(
                        keywords=cleaned,
                        location=location,
                        extra_params={},
                        label=f"role:{cleaned}",
                    )
                )
    else:
        # Expand generic role titles into specific sub-titles (each still strictly matches the base role).
        normalized_title = " ".join(job_title.lower().split())
        for base_role, prefixes in _ROLE_SPECIALTIES.items():
            if normalized_title == base_role:
                for prefix in prefixes:
                    expanded = f"{prefix} {job_title}"
                    shards.append(
                        SearchShard(
                            keywords=expanded,
                            location=location,
                            extra_params={},
                            label=f"kw:{expanded}",
                        )
                    )
                break

    for suffix, f_params, inf_type in _FILTER_SLICES[:9]:
        shards.append(
            SearchShard(
                keywords=job_title,
                location=location,
                extra_params=dict(f_params),
                label=f"{location}:{suffix}",
                inferred_type=inf_type,
            )
        )

    if is_us_broad_location(location):
        for state_loc in _US_STATE_LOCATIONS:
            shards.append(
                SearchShard(
                    keywords=job_title,
                    location=state_loc,
                    extra_params={},
                    label=state_loc,
                )
            )
        for metro_loc in _US_METRO_LOCATIONS:
            shards.append(
                SearchShard(
                    keywords=job_title,
                    location=metro_loc,
                    extra_params={},
                    label=metro_loc,
                )
            )
        # Also slice top US states by workplace/type if needed for very high counts.
        for state_loc in _US_STATE_LOCATIONS[:10]:
            for suffix, f_params, inf_type in _FILTER_SLICES[:3]:
                shards.append(
                    SearchShard(
                        keywords=job_title,
                        location=state_loc,
                        extra_params=dict(f_params),
                        label=f"{state_loc}:{suffix}",
                        inferred_type=inf_type,
                    )
                )
    elif time_posted == "any":
        for suffix, f_params, inf_type in _FILTER_SLICES[9:]:
            shards.append(
                SearchShard(
                    keywords=job_title,
                    location=location,
                    extra_params=dict(f_params),
                    label=f"{location}:{suffix}",
                    inferred_type=inf_type,
                )
            )

    return shards
