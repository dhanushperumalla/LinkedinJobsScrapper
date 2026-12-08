"""Domain-based job filtering, scoring, overlap resolution, and settings persistence."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from linkedin_jobs_scraper.models import JobRecord
from linkedin_jobs_scraper.parsers import parse_posted_minutes

DEFAULT_SETTINGS_FILENAME = ".domain_settings.json"

RoleTier = Literal["Core", "Related"]

_SPECIAL_TOKEN_MAP: tuple[tuple[str, str], ...] = (
    ("s/4hana", "s4hana"),
    ("s/4 hana", "s4hana"),
    ("c++", "cpp"),
    ("c#", "csharp"),
    (".net", "dotnet"),
    ("node.js", "nodejs"),
    ("ci/cd", "cicd"),
    ("fp&a", "fpa"),
    ("ap/ar", "apar"),
)

_LEVEL_WORDS = frozenset(
    {
        "jr",
        "junior",
        "associate",
        "assoc",
        "mid",
        "midlevel",
        "senior",
        "sr",
        "lead",
        "staff",
        "i",
        "ii",
        "iii",
        "iv",
        "1",
        "2",
        "3",
        "4",
        "remote",
        "hybrid",
        "onsite",
    }
)

_DIRECTOR_PLUS_RE = re.compile(
    r"\b(?:director|vp|vice\s+president|head\s+of|chief|ciso|cto|cio|ceo|cfo|coo|senior\s+manager|sr\.?\s*manager)\b",
    re.IGNORECASE,
)
_PRINCIPAL_RE = re.compile(r"\bprincipal\b", re.IGNORECASE)
_MANAGER_RE = re.compile(r"\bmanager\b", re.IGNORECASE)
_INTERN_TRAINEE_RE = re.compile(r"\b(?:intern|internship|trainee|co-op|coop)\b", re.IGNORECASE)

_STAFFING_COMPANY_HINTS = (
    "staffing",
    "recruiting",
    "recruitment",
    "talent solutions",
    "talent acquisition",
    "placement",
    "headhunter",
    "randstad",
    "robert half",
    "insight global",
    "teksystems",
    "apex systems",
    "kforce",
    "modis",
    "adecco",
    "kelly services",
    "manpower",
    "aerotek",
    "motion recruitment",
    "revature",
    "jobot",
    "cybercoders",
    "actalent",
    "aston carter",
    "beacon hill",
    "judge group",
    "vaco",
    "solomon page",
    "experis",
    "collabera",
    "infotree",
    "pyramid consulting",
    "lancesoft",
    "mindlance",
    "us tech solutions",
    "akkodis",
)

_STAFFING_JD_HINTS = (
    "our client is looking",
    "on behalf of our client",
    "staffing agency",
    "recruitment agency",
    "direct client",
)

_SALARY_RE = re.compile(
    r"(?:\$\s?\d{2,3}(?:,\d{3})+|\$\s?\d{2,3}\s?k\b|\$\s?\d{2,3}(?:\.\d{1,2})?\s*(?:/|\s*per\s*)\s*(?:hr|hour|yr|year)|salary\s*range|base\s*salary|pay\s*range)",
    re.IGNORECASE,
)

_UNPAID_OR_BOOTCAMP_RE = re.compile(
    r"\b(?:unpaid|commission[- ]only|coding\s+bootcamp|bootcamp\s+recruiter)\b",
    re.IGNORECASE,
)

_US_STATE_NAMES = frozenset(
    {
        "alabama",
        "alaska",
        "arizona",
        "arkansas",
        "california",
        "colorado",
        "connecticut",
        "delaware",
        "florida",
        "georgia",
        "hawaii",
        "idaho",
        "illinois",
        "indiana",
        "iowa",
        "kansas",
        "kentucky",
        "louisiana",
        "maine",
        "maryland",
        "massachusetts",
        "michigan",
        "minnesota",
        "mississippi",
        "missouri",
        "montana",
        "nebraska",
        "nevada",
        "new hampshire",
        "new jersey",
        "new mexico",
        "new york",
        "north carolina",
        "north dakota",
        "ohio",
        "oklahoma",
        "oregon",
        "pennsylvania",
        "rhode island",
        "south carolina",
        "south dakota",
        "tennessee",
        "texas",
        "utah",
        "vermont",
        "virginia",
        "washington",
        "west virginia",
        "wisconsin",
        "wyoming",
        "district of columbia",
    }
)

_US_STATE_CODES = frozenset(
    {
        "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA",
        "HI", "ID", "IL", "IN", "IA", "KS", "KY", "LA", "ME", "MD",
        "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH", "NJ",
        "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA", "RI", "SC",
        "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY",
        "DC",
    }
)

_NON_US_COUNTRY_HINTS = (
    "india",
    "united kingdom",
    "uk",
    "england",
    "scotland",
    "canada",
    "germany",
    "france",
    "australia",
    "singapore",
    "ireland",
    "netherlands",
    "spain",
    "italy",
    "poland",
    "brazil",
    "mexico",
    "philippines",
    "japan",
    "china",
    "bengaluru",
    "bangalore",
    "hyderabad",
    "pune",
    "mumbai",
    "chennai",
    "toronto",
    "vancouver",
    "london",
    "dublin",
    "berlin",
    "sydney",
    "melbourne",
)

_SKILL_SYNONYMS: dict[str, tuple[str, ...]] = {
    "rest apis": ("rest apis", "rest api", "restful api", "restful apis"),
    "microservices": ("microservices", "microservice"),
    "dashboards": ("dashboards", "dashboard"),
    "user stories": ("user stories", "user story"),
    "use cases": ("use cases", "use case"),
    "firewalls": ("firewalls", "firewall"),
    "requirements gathering": ("requirements gathering", "gather requirements", "elicitation"),
    "stakeholder management": ("stakeholder management", "stakeholders", "stakeholder"),
    "data visualization": ("data visualization", "data visualizations", "visualization"),
    "vulnerability scanning": ("vulnerability scanning", "vulnerability management", "nessus", "qualys"),
    "penetration testing": ("penetration testing", "pen testing", "pentest", "pentesting"),
    "incident response": ("incident response", "ir"),
    "networking": ("networking", "network", "vpc", "dns", "tcp/ip"),
    "sap modules": ("fico", "mm", "sd", "pp", "wm", "ewm"),
}

_CASE_SENSITIVE_SHORT_SKILLS = frozenset({"MM", "SD", "PP"})

_DATA_ANALYTICS_EXCEPTION_TITLES = (
    "marketing analyst",
    "financial analyst",
    "pricing analyst",
    "supply chain analyst",
    "product analyst",
)

_DATA_CORE_TOOL_SKILLS = ("sql", "power bi", "tableau", "python")


class DomainProfile(BaseModel):
    """Configuration of quality roles, skills, and rejected roles for a job domain."""

    id: str = Field(..., min_length=1)
    name: str = Field(..., min_length=1)
    search_keywords: str = Field(..., min_length=1)
    group: str = ""
    core_roles: list[str] = Field(default_factory=list)
    related_roles: list[str] = Field(default_factory=list)
    confirming_skills: list[str] = Field(default_factory=list)
    non_related_roles: list[str] = Field(default_factory=list)
    is_builtin: bool = True

    @field_validator("id", "name", "search_keywords")
    @classmethod
    def _clean_text(cls, value: str) -> str:
        cleaned = " ".join(value.split())
        if not cleaned:
            raise ValueError("Value must not be blank.")
        return cleaned

    @field_validator("core_roles", "related_roles", "confirming_skills", "non_related_roles")
    @classmethod
    def _clean_list(cls, items: list[str]) -> list[str]:
        seen: set[str] = set()
        out: list[str] = []
        for item in items:
            cleaned = " ".join(str(item).split())
            if cleaned and cleaned.lower() not in seen:
                seen.add(cleaned.lower())
                out.append(cleaned)
        return out


class UniversalFilterRules(BaseModel):
    """Universal and exception rules from the Job Scraping Guide."""

    reject_director_plus: bool = True
    reject_principal: bool = False
    reject_manager: bool = False
    reject_intern_trainee: bool = True
    dedupe_by_company_title_location: bool = True
    enforce_24h_age: bool = True
    usa_only: bool = True
    require_confirming_skills: bool = True
    min_quality_score: int = Field(default=75, ge=0, le=150)
    include_testing_roles: bool = False
    include_cloud_pm: bool = False
    allow_cloud_security_in_cloud: bool = False


class ScraperSettings(BaseModel):
    """Persisted domain profiles and universal quality filtering rules."""

    rules: UniversalFilterRules = Field(default_factory=UniversalFilterRules)
    domains: list[DomainProfile] = Field(default_factory=list)

    def get_domain(self, domain_id: str) -> DomainProfile | None:
        key = domain_id.strip().lower()
        for dom in self.domains:
            if dom.id.lower() == key or dom.name.lower() == key:
                return dom
        return None


def default_domains() -> list[DomainProfile]:
    """Return the 6 built-in domains from the Job Scraping Guide."""
    return [
        DomainProfile(
            id="business_analyst",
            name="Business Analyst",
            search_keywords="Business Analyst",
            group="Analyst",
            core_roles=[
                "Business Analyst",
                "Business Systems Analyst",
                "Systems Analyst",
                "IT Business Analyst",
                "Functional Analyst",
            ],
            related_roles=[
                "Technical Business Analyst",
                "Process Analyst",
                "Business Process Analyst",
                "Requirements Analyst",
                "Product Analyst",
                "Business Operations Analyst",
                "ERP Business Analyst",
                "Salesforce Business Analyst",
                "Workday Business Analyst",
                "Payroll Systems Analyst",
                "HRIS Business Analyst",
                "Product Owner",
            ],
            confirming_skills=[
                "requirements gathering",
                "user stories",
                "BRD",
                "FRD",
                "UAT",
                "stakeholder management",
                "Agile",
                "Scrum",
                "JIRA",
                "process mapping",
                "use cases",
            ],
            non_related_roles=[
                "Financial Analyst",
                "FP&A Analyst",
                "Budget Analyst",
                "Cost Analyst",
                "Tax Analyst",
                "Credit Analyst",
                "Investment Analyst",
                "Equity Research Analyst",
                "Underwriting Analyst",
                "Loan Analyst",
                "Payroll Analyst",
                "Payroll Specialist",
                "Benefits Analyst",
                "Compensation Analyst",
                "HR Analyst",
                "Recruiting Analyst",
                "Sales Analyst",
                "Sales Operations Analyst",
                "Market Research Analyst",
                "SEO Analyst",
                "Social Media Analyst",
                "Brand Analyst",
                "Supply Chain Analyst",
                "Logistics Analyst",
                "Inventory Analyst",
                "Procurement Analyst",
                "Demand Planner",
                "Policy Analyst",
                "Legal Analyst",
                "Intelligence Analyst",
                "Crime Analyst",
                "Insurance Claims Analyst",
                "Claims Analyst",
                "Fraud Analyst",
                "Compliance Analyst",
                "AML Analyst",
                "Customer Support Analyst",
                "Help Desk Analyst",
                "Administrative Analyst",
                "Executive Assistant",
            ],
            is_builtin=True,
        ),
        DomainProfile(
            id="data_analyst",
            name="Data Analyst",
            search_keywords="Data Analyst",
            group="Analyst",
            core_roles=[
                "Data Analyst",
                "Analytics Analyst",
                "Business Data Analyst",
                "Reporting Analyst",
                "BI Analyst",
                "Business Intelligence Analyst",
            ],
            related_roles=[
                "Data Insights Analyst",
                "Data Visualization Analyst",
                "Analytics Engineer",
                "BI Developer",
                "Power BI Developer",
                "Tableau Developer",
                "Data Quality Analyst",
                "Healthcare Data Analyst",
                "Clinical Data Analyst",
                "Quantitative Analyst",
                "Marketing Analyst",
                "Product Analyst",
                "Financial Analyst",
                "Pricing Analyst",
                "Junior Data Scientist",
            ],
            confirming_skills=[
                "SQL",
                "Power BI",
                "Tableau",
                "Python",
                "Excel",
                "data visualization",
                "ETL",
                "dashboards",
                "statistics",
            ],
            non_related_roles=[
                "Data Entry Clerk",
                "Data Entry Operator",
                "Data Engineer",
                "Data Scientist",
                "ML Engineer",
                "Machine Learning Engineer",
                "Database Administrator",
                "DBA",
                "Data Architect",
                "Data Governance Analyst",
                "Financial Analyst",
                "Credit Analyst",
                "Investment Analyst",
                "Equity Research Analyst",
                "Risk Analyst",
                "Marketing Analyst",
                "Sales Analyst",
                "SEO Analyst",
                "Social Media Analyst",
                "Payroll Analyst",
                "Benefits Analyst",
                "Compensation Analyst",
                "HR Analyst",
                "Supply Chain Analyst",
                "Logistics Analyst",
                "Inventory Analyst",
                "Procurement Analyst",
                "Laboratory Analyst",
                "Chemist",
                "Clinical Research",
                "Intelligence Analyst",
                "Crime Analyst",
                "Policy Analyst",
                "Legal Analyst",
            ],
            is_builtin=True,
        ),
        DomainProfile(
            id="software_engineer",
            name="Software Engineer (Development)",
            search_keywords="Software Engineer",
            core_roles=[
                "Software Engineer",
                "Software Developer",
                "Application Developer",
                "Full Stack Engineer",
                "Full Stack Developer",
                "Backend Engineer",
                "Backend Developer",
                "Frontend Engineer",
                "Frontend Developer",
            ],
            related_roles=[
                "Java Developer",
                "Python Developer",
                ".NET Developer",
                "Node.js Developer",
                "C# Developer",
                "C++ Developer",
                "Mobile Developer",
                "iOS Developer",
                "Android Developer",
                "API Developer",
                "Web Developer",
                "Software Development Engineer",
                "SDE",
                "Platform Software Engineer",
                "Embedded Software Engineer",
            ],
            confirming_skills=[
                "Java",
                "Python",
                "C#",
                "JavaScript",
                "TypeScript",
                "React",
                "Angular",
                "Spring",
                "REST APIs",
                "microservices",
                "Git",
                "CI/CD",
                "SQL",
            ],
            non_related_roles=[
                "Software Sales Engineer",
                "Sales Engineer",
                "Solutions Consultant",
                "Software Test Engineer",
                "QA Engineer",
                "SDET",
                "Support Engineer",
                "Technical Support",
                "Help Desk",
                "IT Support",
                "Network Engineer",
                "Hardware Engineer",
                "Mechanical Engineer",
                "Electrical Engineer",
                "Civil Engineer",
                "Field Engineer",
                "Installation Technician",
                "Data Engineer",
                "Data Scientist",
                "ML Engineer",
                "Machine Learning Engineer",
                "DevOps Engineer",
                "SRE",
                "Site Reliability Engineer",
                "Cloud Engineer",
                "Security Engineer",
                "Engineering Manager",
                "Director of Engineering",
            ],
            is_builtin=True,
        ),
        DomainProfile(
            id="sap",
            name="SAP",
            search_keywords="SAP",
            core_roles=[
                "SAP Consultant",
                "SAP Developer",
                "SAP ABAP Developer",
                "SAP Functional Consultant",
                "SAP Analyst",
            ],
            related_roles=[
                "SAP FICO Consultant",
                "SAP MM Consultant",
                "SAP SD Consultant",
                "SAP PP Consultant",
                "SAP WM Consultant",
                "SAP EWM Consultant",
                "SAP PM Consultant",
                "SAP Basis Administrator",
                "SAP BTP Developer",
                "SAP BTP Analyst",
                "SAP HANA Developer",
                "SAP SuccessFactors Consultant",
                "SAP Ariba Consultant",
                "SAP BW Consultant",
                "SAP BI Consultant",
                "SAP Fiori Developer",
                "SAP UI5 Developer",
                "SAP Security Analyst",
                "SAP GRC Analyst",
                "SAP Business Analyst",
                "S/4HANA Consultant",
                "S/4HANA Architect",
                "SAP Architect",
            ],
            confirming_skills=[
                "S/4HANA",
                "ABAP",
                "Fiori",
                "HANA",
                "FICO",
                "MM",
                "SD",
                "PP",
                "SAP BTP",
                "IDocs",
                "BAPI",
                "implementation",
                "rollout",
                "configuration",
            ],
            non_related_roles=[
                "Accountant",
                "AP Clerk",
                "AR Clerk",
                "AP/AR Clerk",
                "Financial Analyst",
                "SAP End User",
                "SAP Data Entry",
                "SAP Support Clerk",
                "Account Executive",
                "Sales Representative",
                "SAP Practice Director",
                "SAP Program Director",
            ],
            is_builtin=True,
        ),
        DomainProfile(
            id="cloud_engineer",
            name="Cloud Engineer",
            search_keywords="Cloud Engineer",
            core_roles=[
                "Cloud Engineer",
                "Cloud Infrastructure Engineer",
                "AWS Engineer",
                "Azure Engineer",
                "GCP Engineer",
                "Cloud Architect",
                "Cloud Solutions Engineer",
            ],
            related_roles=[
                "DevOps Engineer",
                "Site Reliability Engineer",
                "SRE",
                "Platform Engineer",
                "Infrastructure Engineer",
                "Cloud Operations Engineer",
                "Cloud Migration Engineer",
                "Kubernetes Engineer",
                "Container Engineer",
                "Cloud Automation Engineer",
                "Infrastructure as Code Engineer",
            ],
            confirming_skills=[
                "AWS",
                "Azure",
                "GCP",
                "Terraform",
                "Kubernetes",
                "Docker",
                "CI/CD",
                "Linux",
                "Ansible",
                "CloudFormation",
                "networking",
                "IAM",
            ],
            non_related_roles=[
                "Cloud Sales Representative",
                "Cloud Account Executive",
                "Cloud Sales Engineer",
                "Sales Engineer",
                "Cloud Customer Success Manager",
                "Technical Account Manager",
                "Cloud Support Associate",
                "Help Desk",
                "Data Center Technician",
                "Hardware Technician",
                "Field Technician",
                "Network Technician",
                "Cabling",
                "Cloud Security Engineer",
                "Cloud Director",
                "VP of Cloud",
                "Head of Cloud Engineering",
                "Cloud Project Manager",
            ],
            is_builtin=True,
        ),
        DomainProfile(
            id="security",
            name="Security Roles",
            search_keywords="Security Analyst",
            core_roles=[
                "Security Engineer",
                "Security Analyst",
                "Cybersecurity Analyst",
                "Cybersecurity Engineer",
                "Information Security Analyst",
                "SOC Analyst",
            ],
            related_roles=[
                "GRC Analyst",
                "IT Risk and Compliance Analyst",
                "IAM Engineer",
                "Identity and Access Management Analyst",
                "Cloud Security Engineer",
                "Application Security Engineer",
                "AppSec Engineer",
                "Penetration Tester",
                "Ethical Hacker",
                "Vulnerability Analyst",
                "Vulnerability Management Engineer",
                "Threat Intelligence Analyst",
                "Incident Response Analyst",
                "Security Architect",
                "DevSecOps Engineer",
                "Detection Engineer",
            ],
            confirming_skills=[
                "SIEM",
                "Splunk",
                "Sentinel",
                "EDR",
                "firewalls",
                "IAM",
                "NIST",
                "ISO 27001",
                "vulnerability scanning",
                "penetration testing",
                "incident response",
                "SOC",
                "encryption",
            ],
            non_related_roles=[
                "Security Guard",
                "Security Officer",
                "Armed Security",
                "Unarmed Security",
                "Loss Prevention",
                "Asset Protection",
                "Physical Security Specialist",
                "Facility Security Officer",
                "Security Clearance Adjudicator",
                "Background Investigator",
                "Securities Analyst",
                "Securities Trader",
                "Fraud Analyst",
                "AML Analyst",
                "Compliance Analyst",
                "Intelligence Analyst",
                "Security Sales Representative",
                "Security Sales Engineer",
                "Alarm Installer",
                "CCTV Technician",
                "Chief Information Security Officer",
                "CISO",
                "Director of Security",
                "Head of Security",
                "Security Awareness Trainer",
            ],
            is_builtin=True,
        ),
    ]


def default_scraper_settings() -> ScraperSettings:
    """Return fresh default settings aligned with the Job Scraping Guide."""
    return ScraperSettings(rules=UniversalFilterRules(), domains=default_domains())


def resolve_settings_path(path: Path | None = None) -> Path:
    return path if path is not None else (Path.cwd() / DEFAULT_SETTINGS_FILENAME)


def load_settings(path: Path | None = None) -> ScraperSettings:
    """Load persisted domain settings or initialize from guide defaults."""
    target = resolve_settings_path(path)
    if target.exists():
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
            loaded = ScraperSettings.model_validate(raw)
            if loaded.domains:
                # Ensure built-in Analyst group labels are populated on older saved configs.
                for dom in loaded.domains:
                    if not dom.group and dom.id in {"business_analyst", "data_analyst"}:
                        dom.group = "Analyst"
                return loaded
        except Exception:
            pass
    return default_scraper_settings()


def save_settings(settings: ScraperSettings, path: Path | None = None) -> Path:
    """Persist domain settings to disk."""
    target = resolve_settings_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(settings.model_dump_json(indent=2), encoding="utf-8")
    return target


def reset_settings(path: Path | None = None) -> ScraperSettings:
    """Reset persisted settings back to the Job Scraping Guide defaults."""
    defaults = default_scraper_settings()
    save_settings(defaults, path=path)
    return defaults


def slugify_domain_id(name: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "_", name.strip().lower()).strip("_")
    return cleaned[:48] or "custom_domain"


def _normalize_for_match(text: str) -> str:
    lower = text.lower()
    for src, dst in _SPECIAL_TOKEN_MAP:
        lower = lower.replace(src, f" {dst} ")
    cleaned = re.sub(r"[^a-z0-9\s]+", " ", lower)
    return " ".join(cleaned.split())


def _tokenize_phrase(text: str) -> list[str]:
    norm = _normalize_for_match(text)
    return norm.split() if norm else []


def _contains_token_sequence(haystack_tokens: list[str], needle_tokens: list[str]) -> bool:
    if not needle_tokens or len(needle_tokens) > len(haystack_tokens):
        return False
    n = len(needle_tokens)
    for i in range(len(haystack_tokens) - n + 1):
        if haystack_tokens[i : i + n] == needle_tokens:
            return True
    return False


def _role_matches_title(title: str, role: str) -> bool:
    """Return True when title matches a role phrase (exact sequence or ordered tokens)."""
    title_tokens = _tokenize_phrase(title)
    role_tokens = _tokenize_phrase(role)
    if not title_tokens or not role_tokens:
        return False
    if _contains_token_sequence(title_tokens, role_tokens):
        return True
    if len(role_tokens) >= 2:
        # Allow level/workplace words or a single modifier between ordered role tokens
        # e.g. "SAP Senior ABAP Developer" matching "SAP ABAP Developer".
        idx = 0
        positions: list[int] = []
        for tok in role_tokens:
            found = -1
            for j in range(idx, len(title_tokens)):
                if title_tokens[j] == tok:
                    found = j
                    break
            if found == -1:
                return False
            positions.append(found)
            idx = found + 1
        # Ensure matched tokens sit close together (at most 2 intervening tokens total).
        span = positions[-1] - positions[0] + 1
        if span - len(role_tokens) <= 2:
            return True
    return False


def _blacklist_matches_title(title: str, blocked_role: str) -> bool:
    """Return True when title explicitly matches a blacklisted role phrase."""
    title_tokens = _tokenize_phrase(title)
    blocked_tokens = _tokenize_phrase(blocked_role)
    if not title_tokens or not blocked_tokens:
        return False
    if _contains_token_sequence(title_tokens, blocked_tokens):
        return True
    # Also catch compound titles like "Financial & Budget Analyst" matching "Financial Analyst"
    # when the modifying token appears immediately before or joined by a conjunction with the role head.
    if len(blocked_tokens) == 2 and all(t in title_tokens for t in blocked_tokens):
        first_idx = title_tokens.index(blocked_tokens[0])
        second_idx = title_tokens.index(blocked_tokens[1])
        if 0 <= second_idx - first_idx <= 3:
            # Guard against "Data Analyst - Financial Services" where "data analyst" precedes "financial".
            if second_idx > first_idx:
                return True
    return False


def _skill_pattern(skill: str) -> re.Pattern[str]:
    stripped = skill.strip()
    if stripped in _CASE_SENSITIVE_SHORT_SKILLS:
        return re.compile(rf"(?<![A-Za-z0-9]){re.escape(stripped)}(?![A-Za-z0-9])")

    variants = _SKILL_SYNONYMS.get(stripped.lower(), (stripped,))
    alts: list[str] = []
    for var in variants:
        escaped = re.escape(var)
        escaped = escaped.replace(r"\ ", r"\s+")
        alts.append(rf"(?<![A-Za-z0-9]){escaped}(?![A-Za-z0-9])")
    return re.compile("|".join(alts), re.IGNORECASE)


def find_matching_skills(text: str, skills: list[str]) -> list[str]:
    """Return confirming skills present in text, preserving config order."""
    if not text or not text.strip():
        return []
    matched: list[str] = []
    for skill in skills:
        if _skill_pattern(skill).search(text):
            matched.append(skill)
    return matched


def is_usa_location(location: str) -> bool:
    """Return True if location is in the USA or generic Remote without a non-US country."""
    if not location or not location.strip():
        return True
    loc = location.strip()
    lower = loc.lower()
    if any(alias in lower for alias in ("united states", "usa", "u.s.a", "u.s.")):
        return True

    # Reject explicit non-US locations unless a US state/alias was already matched.
    tokens = set(re.findall(r"[a-z]+", lower))
    for hint in _NON_US_COUNTRY_HINTS:
        if " " in hint:
            if hint in lower:
                return False
        elif hint in tokens:
            return False

    if any(state in lower for state in _US_STATE_NAMES):
        return True
    if re.search(r",\s*([A-Z]{2})\b", loc):
        for code in re.findall(r",\s*([A-Z]{2})\b", loc):
            if code in _US_STATE_CODES:
                return True
    if "remote" in lower:
        return True
    return True


def is_staffing_agency(company: str, jd: str = "") -> bool:
    """Return True if company or JD strongly indicates a staffing/recruiting agency."""
    comp_lower = (company or "").lower()
    if any(hint in comp_lower for hint in _STAFFING_COMPANY_HINTS):
        return True
    jd_lower = (jd or "").lower()
    return any(hint in jd_lower for hint in _STAFFING_JD_HINTS)


def has_salary_info(jd: str) -> bool:
    return bool(jd and _SALARY_RE.search(jd))


def normalize_dedupe_key(company: str, title: str, location: str) -> tuple[str, str, str]:
    """Build normalized (company, title, location) tuple for duplicate detection."""
    comp_tokens = _tokenize_phrase(company)
    comp_clean = [t for t in comp_tokens if t not in {"inc", "llc", "corp", "corporation", "ltd", "co"}]
    norm_company = " ".join(comp_clean or comp_tokens)

    title_clean = re.sub(r"\((?:remote|hybrid|on-?site)\)", "", title, flags=re.IGNORECASE)
    norm_title = " ".join(_tokenize_phrase(title_clean))

    loc_clean = re.sub(r"\((?:remote|hybrid|on-?site)\)", "", location, flags=re.IGNORECASE)
    loc_clean = re.sub(r",?\s*united states\b", "", loc_clean, flags=re.IGNORECASE)
    norm_location = " ".join(_tokenize_phrase(loc_clean)) or "remote"
    return (norm_company, norm_title, norm_location)


def resolve_overlap_domain(
    title: str,
    jd: str,
    *,
    allow_cloud_security_in_cloud: bool = False,
) -> str | None:
    """Return authoritative domain_id when title is a known cross-domain overlap role."""
    norm_title = " ".join(_tokenize_phrase(title))
    jd_lower = (jd or "").lower()

    def _count_hits(keywords: tuple[str, ...]) -> int:
        return sum(1 for kw in keywords if _skill_pattern(kw).search(jd_lower))

    if _role_matches_title(title, "Cloud Security Engineer"):
        return None if allow_cloud_security_in_cloud else "security"

    if _role_matches_title(title, "DevSecOps Engineer") or "devsecops" in norm_title:
        return "security"

    if _role_matches_title(title, "DevOps Engineer"):
        if "devsecops" in jd_lower:
            return "security"
        return "cloud_engineer"

    if _role_matches_title(title, "Platform Engineer") and not _role_matches_title(
        title, "Platform Software Engineer"
    ):
        app_hits = _count_hits(
            ("java", "python", "c#", "javascript", "typescript", "react", "angular", "spring", "rest apis", "microservices")
        )
        cloud_hits = _count_hits(("aws", "azure", "gcp", "terraform", "kubernetes", "docker", "ansible", "cloudformation", "iam"))
        if app_hits >= 3 and app_hits > cloud_hits:
            return "software_engineer"
        return "cloud_engineer"

    if _role_matches_title(title, "Business Intelligence Analyst") or _role_matches_title(title, "BI Analyst"):
        data_hits = _count_hits(("sql", "power bi", "tableau", "dashboards"))
        ba_hits = _count_hits(("requirements", "uat", "stakeholders"))
        if ba_hits > data_hits:
            return "business_analyst"
        if data_hits > 0:
            return "data_analyst"
        return None

    if _role_matches_title(title, "Business Data Analyst"):
        data_hits = _count_hits(("sql", "python", "reporting"))
        ba_hits = _count_hits(("requirements", "process mapping"))
        if ba_hits > data_hits:
            return "business_analyst"
        if data_hits > 0:
            return "data_analyst"
        return None

    if _role_matches_title(title, "Product Analyst"):
        data_hits = _count_hits(("sql", "a/b testing", "ab testing", "metrics"))
        ba_hits = _count_hits(("user stories", "roadmap", "requirements"))
        if data_hits > ba_hits:
            return "data_analyst"
        if ba_hits > data_hits:
            return "business_analyst"
        return None

    if _role_matches_title(title, "Business Operations Analyst") or _role_matches_title(title, "Operations Analyst"):
        data_hits = _count_hits(("sql", "dashboards"))
        ba_hits = _count_hits(("process improvement", "requirements"))
        if data_hits > ba_hits:
            return "data_analyst"
        if ba_hits > data_hits:
            return "business_analyst"
        return None

    return None


@dataclass(slots=True)
class EvaluationResult:
    accepted: bool
    reason: str = ""
    domain_name: str = ""
    role_tier: RoleTier | None = None
    score: int = 0
    matched_skills: list[str] | None = None


class DomainEvaluator:
    """Applies Universal Rules, Domain Roles, Exceptions, Overlap Handling, and Quality Scoring."""

    def __init__(
        self,
        profile: DomainProfile | None,
        rules: UniversalFilterRules,
        *,
        custom_title: str | None = None,
    ) -> None:
        self.profile = profile
        self.rules = rules
        self.custom_title = custom_title

    @property
    def is_unconfigured_custom(self) -> bool:
        return self.profile is None

    def _check_universal_title(self, title: str) -> str | None:
        if self.rules.reject_director_plus and _DIRECTOR_PLUS_RE.search(title):
            return "Director-level or above"
        if self.rules.reject_principal and _PRINCIPAL_RE.search(title):
            return "Principal level excluded"
        if self.rules.reject_manager and _MANAGER_RE.search(title):
            return "Manager level excluded"
        if self.rules.reject_intern_trainee and _INTERN_TRAINEE_RE.search(title):
            return "Intern/Trainee excluded"
        if _UNPAID_OR_BOOTCAMP_RE.search(title):
            return "Unpaid/bootcamp posting"
        return None

    def _is_exception_candidate_title(self, title: str) -> bool:
        if not self.profile:
            return False
        dom_id = self.profile.id.lower()
        if dom_id == "data_analyst":
            if any(_role_matches_title(title, ex) for ex in _DATA_ANALYTICS_EXCEPTION_TITLES):
                return True
            if _role_matches_title(title, "Data Scientist") and any(
                w in _tokenize_phrase(title) for w in ("junior", "jr", "associate", "entry")
            ):
                return True
        if dom_id == "business_analyst":
            if _role_matches_title(title, "Business Intelligence Analyst") or _role_matches_title(
                title, "BI Analyst"
            ):
                return True
            if _role_matches_title(title, "Business Data Analyst") or _role_matches_title(
                title, "Operations Analyst"
            ):
                return True
            if _role_matches_title(title, "Payroll Systems Analyst") or _role_matches_title(
                title, "HRIS Business Analyst"
            ):
                return True
            if "payroll" in title.lower() and any(
                kw in title.lower() for kw in ("systems", "hris", "technical")
            ):
                return True
        if dom_id == "software_engineer" and self.rules.include_testing_roles:
            if any(_role_matches_title(title, t) for t in ("Software Test Engineer", "QA Engineer", "SDET")):
                return True
        if dom_id == "cloud_engineer":
            if self.rules.include_cloud_pm and _role_matches_title(title, "Cloud Project Manager"):
                return True
            if self.rules.allow_cloud_security_in_cloud and _role_matches_title(
                title, "Cloud Security Engineer"
            ):
                return True
        return False

    def _match_title_tier(self, title: str) -> RoleTier | None:
        if not self.profile:
            return "Core"
        dom_id = self.profile.id.lower()

        # Special guard: "Junior Data Scientist" in Data Analyst requires junior/entry/associate marker.
        for core_role in self.profile.core_roles:
            if _role_matches_title(title, core_role):
                return "Core"

        for rel_role in self.profile.related_roles:
            if rel_role.lower() == "junior data scientist" and dom_id == "data_analyst":
                if _role_matches_title(title, "Data Scientist") and any(
                    w in _tokenize_phrase(title) for w in ("junior", "jr", "associate", "entry")
                ):
                    return "Related"
                continue
            if _role_matches_title(title, rel_role):
                return "Related"

        if dom_id == "software_engineer" and self.rules.include_testing_roles:
            if any(_role_matches_title(title, t) for t in ("Software Test Engineer", "QA Engineer", "SDET")):
                return "Related"
        if dom_id == "cloud_engineer":
            if self.rules.include_cloud_pm and _role_matches_title(title, "Cloud Project Manager"):
                return "Related"
            if self.rules.allow_cloud_security_in_cloud and _role_matches_title(
                title, "Cloud Security Engineer"
            ):
                return "Related"
        return None

    def _matched_specific_role_tokens(self, title: str) -> list[list[str]]:
        if not self.profile:
            return []
        matched: list[list[str]] = []
        for role in (*self.profile.core_roles, *self.profile.related_roles):
            if _role_matches_title(title, role):
                matched.append(_tokenize_phrase(role))
        return matched

    def _check_blacklist(self, title: str, jd: str = "") -> str | None:
        if not self.profile:
            return None
        dom_id = self.profile.id.lower()

        if self._is_exception_candidate_title(title):
            return None

        # SAP domain specific checks from Section 5
        if dom_id == "sap":
            if not re.search(r"\b(?:sap|s/4\s*hana|s4hana|abap|successfactors|ariba|fiori)\b", title, re.IGNORECASE):
                return "Title does not explicitly reference SAP"
            if any(
                kw in title.lower()
                for kw in ("warehouse", "forklift", "buyer", "material handler")
            ):
                return "SAP end-user warehouse/procurement role"
            if jd:
                jd_l = jd.lower()
                if "sap" not in jd_l and any(erp in jd_l for erp in ("oracle", "netsuite", "dynamics")):
                    return "Generic non-SAP ERP role"

        # Security domain: reject "Security" if only non-cyber unless matched core/related cyber
        if dom_id == "security" and _role_matches_title(title, "Intelligence Analyst"):
            if "threat" not in title.lower() and "cyber" not in title.lower():
                return "Non-cyber Intelligence Analyst"

        # Data Analyst: Junior Data Scientist is allowed, senior/plain Data Scientist is blacklisted
        if dom_id == "data_analyst" and _role_matches_title(title, "Data Scientist"):
            if not any(w in _tokenize_phrase(title) for w in ("junior", "jr", "associate", "entry")):
                return "Non-junior Data Scientist belongs to separate domain"

        matched_role_tokens = self._matched_specific_role_tokens(title)

        for blocked in self.profile.non_related_roles:
            # Skip testing roles from blacklist if user opted in
            if (
                dom_id == "software_engineer"
                and self.rules.include_testing_roles
                and blocked.lower() in {"software test engineer", "qa engineer", "sdet"}
            ):
                continue
            if (
                dom_id == "cloud_engineer"
                and self.rules.include_cloud_pm
                and blocked.lower() == "cloud project manager"
            ):
                continue
            if (
                dom_id == "cloud_engineer"
                and self.rules.allow_cloud_security_in_cloud
                and blocked.lower() == "cloud security engineer"
            ):
                continue
            if _blacklist_matches_title(title, blocked):
                blocked_tokens = _tokenize_phrase(blocked)
                # Do not let a shorter generic blacklist item (e.g. "Intelligence Analyst")
                # override a longer explicit Core/Related role (e.g. "Business Intelligence Analyst",
                # "Threat Intelligence Analyst") that contains it.
                overridden_by_specific_role = any(
                    len(rt) > len(blocked_tokens) and _contains_token_sequence(rt, blocked_tokens)
                    for rt in matched_role_tokens
                )
                if overridden_by_specific_role:
                    continue
                return f"Blacklisted role ({blocked})"
        return None

    def pre_check_card(
        self,
        *,
        title: str,
        location: str,
        posted_time: str = "",
        time_posted: str = "24h",
    ) -> tuple[bool, str]:
        """Fast pre-filter on a search card before spending a detail HTTP request."""
        uni_reason = self._check_universal_title(title)
        if uni_reason:
            return False, uni_reason

        if self.rules.usa_only and not is_usa_location(location):
            return False, f"Outside USA ({location})"

        if self.rules.enforce_24h_age and time_posted == "24h" and posted_time:
            mins = parse_posted_minutes(posted_time)
            if mins is not None and mins > 24 * 60:
                return False, f"Older than 24h ({posted_time})"

        if self.profile and (self.profile.core_roles or self.profile.related_roles):
            blocked = self._check_blacklist(title)
            if blocked:
                return False, blocked
            tier = self._match_title_tier(title)
            if tier is None and not self._is_exception_candidate_title(title):
                return False, "Title not in domain core or related roles"

        return True, ""

    def evaluate_record(
        self,
        record: JobRecord,
        *,
        time_posted: str = "24h",
    ) -> EvaluationResult:
        """Full evaluation and quality scoring after job detail / JD has been fetched."""
        uni_reason = self._check_universal_title(record.title)
        if uni_reason:
            return EvaluationResult(accepted=False, reason=uni_reason)

        if record.jd and _UNPAID_OR_BOOTCAMP_RE.search(record.jd):
            return EvaluationResult(accepted=False, reason="Unpaid or bootcamp posting in JD")

        if self.rules.usa_only and not is_usa_location(record.location):
            return EvaluationResult(accepted=False, reason=f"Outside USA ({record.location})")

        if self.rules.enforce_24h_age and time_posted == "24h" and record.posted_time:
            mins = parse_posted_minutes(record.posted_time)
            if mins is not None and mins > 24 * 60:
                return EvaluationResult(accepted=False, reason=f"Older than 24h ({record.posted_time})")

        if not self.profile:
            return EvaluationResult(
                accepted=True,
                domain_name=self.custom_title or "Custom",
                role_tier="Core",
                score=100,
                matched_skills=[],
            )

        dom_id = self.profile.id.lower()
        blocked = self._check_blacklist(record.title, record.jd)
        if blocked:
            return EvaluationResult(accepted=False, reason=blocked)

        # Overlap handling (Section 8)
        overlap_owner: str | None = None
        if self.profile.is_builtin:
            overlap_owner = resolve_overlap_domain(
                record.title,
                record.jd,
                allow_cloud_security_in_cloud=self.rules.allow_cloud_security_in_cloud,
            )
            if overlap_owner and overlap_owner != dom_id:
                return EvaluationResult(
                    accepted=False,
                    reason=f"Overlap role assigned to {overlap_owner}",
                )

        # Determine matched skills from JD
        matched_skills = find_matching_skills(record.jd, self.profile.confirming_skills)

        # Exception rules (Section 10)
        tier = self._match_title_tier(record.title)
        if tier is None and overlap_owner == dom_id:
            tier = "Related"
        if dom_id == "data_analyst" and any(
            _role_matches_title(record.title, ex) for ex in _DATA_ANALYTICS_EXCEPTION_TITLES
        ):
            core_tool_hits = sum(
                1 for tool in _DATA_CORE_TOOL_SKILLS if _skill_pattern(tool).search(record.jd or "")
            )
            if len(matched_skills) < 3 or core_tool_hits == 0:
                return EvaluationResult(
                    accepted=False,
                    reason="Exception role lacks 3+ data skills",
                )
            tier = "Related"

        if dom_id == "business_analyst" and (
            _role_matches_title(record.title, "Payroll Systems Analyst")
            or _role_matches_title(record.title, "HRIS Business Analyst")
            or (
                "payroll" in record.title.lower()
                and any(kw in record.title.lower() for kw in ("systems", "hris", "technical"))
            )
        ):
            ba_hits = find_matching_skills(
                record.jd,
                ["requirements", "requirements gathering", "UAT", "user stories"],
            )
            if not ba_hits:
                return EvaluationResult(
                    accepted=False,
                    reason="Payroll/HRIS role lacks BA skills (requirements, UAT, user stories)",
                )
            tier = "Related"

        if tier is None:
            if not (self.profile.core_roles or self.profile.related_roles):
                tier = "Core"
            else:
                return EvaluationResult(accepted=False, reason="Title does not match domain roles")

        if self.rules.require_confirming_skills and self.profile.confirming_skills and not matched_skills:
            return EvaluationResult(
                accepted=False,
                reason="False match: no confirming domain skills in JD",
            )

        # Section 9: Quality Scoring
        score = 100 if tier == "Core" else 70
        score += min(len(matched_skills), 5) * 5
        if not is_staffing_agency(record.company, record.jd):
            score += 10
        if has_salary_info(record.jd):
            score += 5
        if record.is_early_applicant or (
            record.applicant_count is not None and record.applicant_count < 25
        ):
            score += 5

        if score < self.rules.min_quality_score:
            return EvaluationResult(
                accepted=False,
                reason=f"Quality score {score} below threshold {self.rules.min_quality_score}",
                domain_name=self.profile.name,
                role_tier=tier,
                score=score,
                matched_skills=matched_skills,
            )

        return EvaluationResult(
            accepted=True,
            domain_name=self.profile.name,
            role_tier=tier,
            score=score,
            matched_skills=matched_skills,
        )


class CompositeDomainEvaluator:
    """Evaluates jobs against a group of domains (e.g. Analyst -> Business Analyst + Data Analyst)."""

    def __init__(
        self,
        evaluators: list[DomainEvaluator],
        rules: UniversalFilterRules,
        *,
        group_name: str = "Analyst",
    ) -> None:
        self.evaluators = evaluators
        self.rules = rules
        self.group_name = group_name
        self.profile = None

    @property
    def is_unconfigured_custom(self) -> bool:
        return False

    def pre_check_card(
        self,
        *,
        title: str,
        location: str,
        posted_time: str = "",
        time_posted: str = "24h",
    ) -> tuple[bool, str]:
        last_reason = "Title not in domain roles"
        for ev in self.evaluators:
            ok, reason = ev.pre_check_card(
                title=title,
                location=location,
                posted_time=posted_time,
                time_posted=time_posted,
            )
            if ok:
                return True, ""
            if reason:
                last_reason = reason
        return False, last_reason

    def evaluate_record(
        self,
        record: JobRecord,
        *,
        time_posted: str = "24h",
    ) -> EvaluationResult:
        accepted_results: list[EvaluationResult] = []
        last_rejected: EvaluationResult | None = None
        for ev in self.evaluators:
            res = ev.evaluate_record(record, time_posted=time_posted)
            if res.accepted:
                accepted_results.append(res)
            else:
                last_rejected = res

        if accepted_results:
            accepted_results.sort(
                key=lambda r: (1 if r.role_tier == "Core" else 0, r.score),
                reverse=True,
            )
            return accepted_results[0]
        return last_rejected or EvaluationResult(
            accepted=False, reason=f"Does not match {self.group_name} roles"
        )


def _domain_shard_keywords(profile: DomainProfile) -> list[str]:
    excluded_from_shards = set()
    if profile.id.lower() == "data_analyst":
        excluded_from_shards = set(_DATA_ANALYTICS_EXCEPTION_TITLES)
    keywords = [profile.search_keywords, *profile.core_roles]
    for role in profile.related_roles:
        if role.lower() not in excluded_from_shards:
            keywords.append(role)
    return keywords


def build_domain_context(
    *,
    domain_id: str | None,
    custom_domain: str | None = None,
    use_domain_filter: bool = True,
    settings: ScraperSettings | None = None,
) -> tuple[DomainEvaluator | CompositeDomainEvaluator | None, list[str] | None]:
    """Resolve DomainEvaluator (or CompositeDomainEvaluator for a group) and shard keywords."""
    if not domain_id:
        return None, None

    cfg = settings or load_settings()
    key = domain_id.strip().lower()

    if key != "custom":
        group_profiles = [d for d in cfg.domains if d.group and d.group.strip().lower() == key]
        if group_profiles:
            domain_keywords: list[str] = []
            seen_kw: set[str] = set()
            # Interleave Core roles first across sub-domains so shards cover both evenly.
            for tier_lists in (
                [[d.search_keywords, *d.core_roles] for d in group_profiles],
                [_domain_shard_keywords(d) for d in group_profiles],
            ):
                for kw_list in tier_lists:
                    for kw in kw_list:
                        cleaned = " ".join(kw.split())
                        if cleaned and cleaned.lower() not in seen_kw:
                            seen_kw.add(cleaned.lower())
                            domain_keywords.append(cleaned)
            if not use_domain_filter:
                return None, domain_keywords
            evaluators = [DomainEvaluator(d, cfg.rules) for d in group_profiles]
            return CompositeDomainEvaluator(evaluators, cfg.rules, group_name=group_profiles[0].group), domain_keywords

    profile = cfg.get_domain(domain_id) if key != "custom" else None
    domain_keywords_single: list[str] | None = None
    if profile is not None:
        domain_keywords_single = _domain_shard_keywords(profile)

    if not use_domain_filter:
        return None, domain_keywords_single

    evaluator = DomainEvaluator(
        profile,
        cfg.rules,
        custom_title=custom_domain,
    )
    return evaluator, domain_keywords_single

