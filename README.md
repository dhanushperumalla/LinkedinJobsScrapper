# LinkedIn Jobs Scraper

A CLI tool, Web Dashboard, and reusable Python library to scrape public LinkedIn job listings by **Job Title**, **Number of Jobs**, **Location**, **Posted Window** (`24h` default), and **EasyApply** filter, outputting CSV files matching the exact `Role,Company,Location,Link,JD` template (plus full JSON records):

- `Role`
- `Company`
- `Location` (includes `(Remote)` / `(Hybrid)` when present)
- `Link` (Prioritizes the **company portal link** whenever both Easy Apply and a company portal URL are present; falls back to the canonical LinkedIn job URL for Easy Apply-only jobs)
- `JD` (Extracted Job Description text)

## Setup

Using `uv` (recommended):

```powershell
uv venv
uv pip install -e ".[dev]"
.venv\Scripts\playwright install chromium
```

Or with standard `pip`:

```powershell
python -m venv .venv
.venv\Scripts\pip install -e ".[dev]"
.venv\Scripts\playwright install chromium
```

## Web Dashboard UI

Launch the interactive Web Dashboard (`LinkedIn Job Radar`):

```powershell
.venv\Scripts\linkedin-jobs-ui
```

Opens at `http://127.0.0.1:8000` with:
- Form inputs for **Job Title**, **No of Jobs Required**, **Location**, **Posted Window** (`Last 24 hrs` default via `f_TPR=r86400`, `Past Week`, `Past Month`, `Any Time`), and **EasyApply** toggle
- Live progress bar, stop-and-save control, and saved dataset loader (e.g., browse `analyst_us_5000.json`)
- Search/type/link filtering and one-click CSV/JSON downloads

## CLI Usage

Run with flags:

```powershell
linkedin-jobs --job-title "Python Developer" --count 25 --location "Bengaluru, India" --no-easy-apply --time-posted 24h --format both --output jobs
```

Or run `linkedin-jobs` without arguments for interactive prompts.

### CLI Options

| Flag | Description | Default |
|---|---|---|
| `--job-title`, `-j` | Job title or search keywords | Prompted |
| `--count`, `-n` | Number of jobs required | Prompted |
| `--location`, `-l` | Target job location | Prompted |
| `--easy-apply` / `--no-easy-apply` | `true` = Easy Apply jobs only; `false` = all jobs | `false` |
| `--time-posted`, `-t` | Time posted filter: `24h` (last 24 hours), `week`, `month`, or `any` | `24h` |
| `--format`, `-f` | Output format: `csv`, `json`, or `both` | `both` |
| `--output`, `-o` | Output file path or prefix (extensions added automatically) | `linkedin_jobs` |
| `--fallback` / `--no-fallback` | Enable Playwright browser fallback when guest HTTP is throttled | `true` |
| `--resolve-redirects` / `--no-resolve-redirects` | Follow LinkedIn `externalApply` redirects to resolve company portal URLs | `true` |
| `--li-at` | Optional LinkedIn `li_at` session cookie (or `LINKEDIN_LI_AT` env var) to unlock login-gated company portal apply URLs & workplace types | `None` |
| `--verbose`, `-v` | Show detailed progress and diagnostic logs | `false` |

> **Note on Company Portal Links**: LinkedIn's public guest pages sometimes gate the external "Apply" button behind a sign-in modal (`contextual-sign-in-modal`). The tool automatically checks `<code id="applyUrl">`, `externalApply` redirects, and ATS/career links embedded in the job description; if LinkedIn gates the button on guest pages, providing your `li_at` cookie via `--li-at` or `LINKEDIN_LI_AT` enables direct resolution via LinkedIn's `companyApplyUrl` field.

## Python Module Usage

```python
import asyncio
from linkedin_jobs_scraper import JobSearchParams, export_jobs, scrape_jobs

async def main() -> None:
    params = JobSearchParams(
        job_title="Software Engineer",
        num_jobs=15,
        location="United States",
        easy_apply=False,
    )
    jobs = await scrape_jobs(params)
    export_jobs(jobs, output_prefix="jobs", output_format="both")

asyncio.run(main())
```

## Testing

```powershell
.venv\Scripts\pytest -v
```
