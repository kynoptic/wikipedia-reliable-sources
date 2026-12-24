"""Utilities for working with Wikipedia's Perennial sources page.

This implements phases 1–5 of ``docs/roadmap.md``:

* Fetch raw wikitext for each Perennial sources subpage via the MediaWiki API.
* Parse the wikitables into structured :class:`SourceEntry` records.
* Clean and validate the resulting data.
* Provide a small CLI to output the list as JSON and CSV files.
"""

from __future__ import annotations

import csv
import json
import re
from dataclasses import asdict, dataclass, field
from typing import List, Optional

import mwparserfromhell
from scripts.common import get_json

MEDIAWIKI_API = "https://en.wikipedia.org/w/api.php"
BASE_TITLE = "Wikipedia:Reliable_sources/Perennial_sources"

# Map long-form reliability statuses to the short codes used in WP:RSPSTATUS
STATUS_MAP = {
    "generally reliable": "gr",
    "reliable": "gr",
    "generally unreliable": "gu",
    "unreliable": "gu",
    "no consensus": "nc",
    "deprecated": "d",
    "blacklisted": "d",
    "marginally reliable": "m",
}

_SORT_RE = re.compile(r'data-sort-value="[^"]*"\s*\|\s*')


@dataclass
class SourceEntry:
    source_name: str
    reliability_status: Optional[str] = None
    notes: Optional[str] = None
    #: Whole sites the entry covers, from the table's "Uses" column.
    domains: List[str] = field(default_factory=list)
    #: ``host/path`` values from the same column: ratings of one section only.
    paths: List[str] = field(default_factory=list)


def clean_source_name(name: str) -> str:
    """Remove table sorting metadata, leaked cell separators, and trim whitespace."""
    name = _SORT_RE.sub("", name)
    return name.lstrip("|").strip()


def clean_entries(entries: List[SourceEntry]) -> List[SourceEntry]:
    """Normalize field values and remove duplicates."""
    cleaned: List[SourceEntry] = []
    seen = set()
    for e in entries:
        e.source_name = clean_source_name(e.source_name)
        if e.reliability_status:
            key = e.reliability_status.lower()
            e.reliability_status = STATUS_MAP.get(key, key)
        key = e.source_name.lower()
        if key in seen:
            continue
        seen.add(key)
        cleaned.append(e)
    return cleaned


def validate_entries(entries: List[SourceEntry]) -> None:
    """Check a few well-known sources to catch parsing issues."""
    checks = {
        "ABC News (USA)": "gr",
        "Daily Mail (MailOnline)": "d",
    }
    for name, status in checks.items():
        match = next((e for e in entries if e.source_name == name), None)
        if not match or match.reliability_status != status:
            raise ValueError(f"Validation failed for {name}")


def fetch_subpage(title: str) -> str:
    """Fetch raw wikitext for a given subpage."""
    params = {
        "action": "query",
        "format": "json",
        "prop": "revisions",
        "rvprop": "content",
        "titles": title,
    }
    data = get_json(MEDIAWIKI_API, params)
    pages = data.get("query", {}).get("pages", {})
    page = next(iter(pages.values()))
    return page.get("revisions", [])[0]["*"] if "revisions" in page else ""


def extract_rows(wikitext: str) -> List[str]:
    """Return raw wikitext rows from a perennial sources subpage."""
    if "<onlyinclude>" in wikitext:
        wikitext = wikitext.split("<onlyinclude>", 1)[1].split(
            "</onlyinclude>", 1
        )[0]
    rows = wikitext.split("\n|- ")
    return rows[1:]


def _split_cells(row: str) -> List[str]:
    """Split a row string into individual cell strings."""
    lines = row.split("\n")
    cells: List[str] = []
    current = ""
    for line in lines[1:]:  # skip the row attributes
        if line.startswith("|"):
            if current:
                cells.append(current)
            current = line[1:].strip()
        else:
            current += " " + line.strip()
    if current:
        cells.append(current)
    return cells


_HOST_RE = re.compile(r"^[a-z0-9-]+(\.[a-z0-9-]+)+$")


def parse_uses(cell: str) -> tuple[List[str], List[str]]:
    """Return ``(domains, paths)`` named by a row's ``{{WP:RSPUSES|...}}`` template.

    Values with a path rate one section of a site (``google.com/maps``), so they
    are kept apart from whole-site domains. Values that are not hostnames, such
    as Hansard's ``cmhansrd`` search terms, are dropped.
    """
    domains: List[str] = []
    paths: List[str] = []
    for template in mwparserfromhell.parse(cell).filter_templates():
        if str(template.name).strip().upper().removeprefix("WP:") != "RSPUSES":
            continue
        for param in template.params:
            value = str(param.value).strip().rstrip("/*").lower().removeprefix("www.")
            host, _, path = value.partition("/")
            if not _HOST_RE.match(host):
                continue
            target = paths if path else domains
            if value not in target:
                target.append(value)
    return domains, paths


def parse_row(row: str) -> SourceEntry:
    """Parse a single wikitext table row into :class:`SourceEntry`."""
    cells = _split_cells(row)
    if len(cells) < 5:
        raise ValueError("unexpected row structure")

    source_name = mwparserfromhell.parse(cells[0]).strip_code().strip()
    status_templates = mwparserfromhell.parse(cells[1]).filter_templates()
    reliability_status = None
    if status_templates:
        param = status_templates[0].params[0].value
        reliability_status = param.strip_code().strip()

    notes = mwparserfromhell.parse(cells[4]).strip_code().strip()

    domains, paths = parse_uses(cells[5]) if len(cells) > 5 else ([], [])

    return SourceEntry(
        source_name=source_name,
        reliability_status=reliability_status,
        notes=notes,
        domains=domains,
        paths=paths,
    )


def fetch_all() -> List[SourceEntry]:
    """Fetch and parse all perennial source subpages."""
    entries: List[SourceEntry] = []
    for i in range(1, 9):
        subpage_title = f"{BASE_TITLE}/{i}"
        wikitext = fetch_subpage(subpage_title)
        for raw in extract_rows(wikitext):
            try:
                entries.append(parse_row(raw))
            except Exception:
                continue
    return entries


def save_to_json(entries: List[SourceEntry], path: str) -> None:
    """Save extracted entries to a JSON file."""
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(
            [asdict(e) for e in entries], fh, ensure_ascii=False, indent=2
        )


def save_to_csv(entries: List[SourceEntry], path: str) -> None:
    """Write extracted entries to a CSV file."""
    with open(path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(
            fh,
            fieldnames=["source_name", "reliability_status", "notes", "domains", "paths"],
        )
        writer.writeheader()
        for e in entries:
            row = asdict(e)
            row["domains"] = " ".join(e.domains)
            row["paths"] = " ".join(e.paths)
            writer.writerow(row)


def main() -> None:
    """Fetch the perennial sources tables and write them to JSON and CSV."""
    entries = fetch_all()
    entries = clean_entries(entries)
    validate_entries(entries)
    print(f"Fetched {len(entries)} sources")
    save_to_json(entries, "perennial_sources.json")
    save_to_csv(entries, "perennial_sources.csv")


if __name__ == "__main__":
    main()
