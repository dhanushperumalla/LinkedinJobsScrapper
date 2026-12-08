"""Exporters for writing scraped LinkedIn job records to CSV and JSON."""

from __future__ import annotations

import csv
import json
from pathlib import Path

from linkedin_jobs_scraper.models import JobRecord, OutputFormat

CSV_FIELDNAMES = ("Role", "Company", "Location", "Link", "JD")
DOMAIN_CSV_FIELDNAMES = (
    "Role",
    "Company",
    "Location",
    "Link",
    "JD",
    "Domain",
    "Match Tier",
    "Quality Score",
    "Matched Skills",
)


def _strip_known_extension(output_path: str | Path) -> Path:
    path = Path(output_path)
    if path.suffix.lower() in {".csv", ".json"}:
        return path.with_suffix("")
    return path


def export_csv(records: list[JobRecord], path: str | Path) -> Path:
    """Write job records to a CSV file matching the Role,Company,Location,Link,JD template."""
    out_path = Path(path)
    if out_path.suffix.lower() != ".csv":
        out_path = out_path.with_suffix(".csv")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    has_domain_tags = any(r.role_tier or r.domain for r in records)
    fieldnames = list(DOMAIN_CSV_FIELDNAMES if has_domain_tags else CSV_FIELDNAMES)

    with out_path.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for record in records:
            writer.writerow(
                record.to_domain_template_row() if has_domain_tags else record.to_template_row()
            )

    return out_path


def export_json(records: list[JobRecord], path: str | Path) -> Path:
    """Write job records to a formatted JSON file."""
    out_path = Path(path)
    if out_path.suffix.lower() != ".json":
        out_path = out_path.with_suffix(".json")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    payload = [record.model_dump() for record in records]
    out_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return out_path


class CheckpointStore:
    """Append-only JSONL checkpoint store for incremental saving and resuming."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def load(self) -> dict[str, JobRecord]:
        """Load previously saved records keyed by jobid."""
        if not self.path.exists():
            return {}
        records: dict[str, JobRecord] = {}
        for line in self.path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            try:
                rec = JobRecord.model_validate_json(stripped)
                records[rec.jobid] = rec
            except Exception:
                # Ignore any partial/corrupted trailing line from an interrupted run.
                continue
        return records

    def append_many(self, records: list[JobRecord]) -> None:
        """Append records to the checkpoint file and flush immediately."""
        if not records:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as fh:
            for rec in records:
                fh.write(rec.model_dump_json() + "\n")
            fh.flush()

    def save_all(self, records: list[JobRecord]) -> None:
        """Atomically rewrite the checkpoint file with the given records."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.path.with_suffix(self.path.suffix + ".tmp")
        with tmp_path.open("w", encoding="utf-8") as fh:
            for rec in records:
                fh.write(rec.model_dump_json() + "\n")
            fh.flush()
        tmp_path.replace(self.path)


def export_jobs(
    records: list[JobRecord],
    *,
    output_prefix: str | Path = "linkedin_jobs",
    output_format: OutputFormat = "both",
) -> list[Path]:
    """Export job records in the requested format(s) and return written paths."""
    base = _strip_known_extension(output_prefix)
    written: list[Path] = []

    if output_format in {"csv", "both"}:
        written.append(export_csv(records, base.with_suffix(".csv")))
    if output_format in {"json", "both"}:
        written.append(export_json(records, base.with_suffix(".json")))

    return written
