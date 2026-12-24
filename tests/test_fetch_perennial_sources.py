import csv
import sys
from pathlib import Path
from typing import Any

import requests
from scripts.common import HEADERS

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.fetch_perennial_sources import (
    fetch_subpage,
    extract_rows,
    parse_row,
    save_to_csv,
)


def test_parse_row(monkeypatch: Any) -> None:
    """Parse a minimal table row and verify fields are extracted."""

    wikitext = (
        '\n|- class="s-gr" id="Example"\n'
        "| [[Example News]]\n"
        "| {{WP:RSPSTATUS|gr}}\n"
        "| Discussion\n"
        "| {{WP:RSPLAST|2023}}\n"
        "| Some ''notes'' here.\n"
    )

    def fake_get(
        url: str,
        params: Any | None = None,
        timeout: int = 30,
        headers: dict | None = None,
    ) -> Any:
        assert headers == HEADERS

        class Response:
            status_code = 200

            def raise_for_status(self) -> None:
                pass

            def json(self) -> dict:
                return {
                    "query": {"pages": {"1": {"revisions": [{"*": wikitext}]}}}
                }

        return Response()

    monkeypatch.setattr(requests, "get", fake_get)

    fetched = fetch_subpage("Dummy")
    row = extract_rows(fetched)[0]
    entry = parse_row(row)

    assert entry.source_name == "Example News"
    assert entry.reliability_status == "gr"
    assert entry.notes == "Some notes here."


_ROW = """class="s-d" id="Sputnik"
| [[Sputnik (news agency)|Sputnik]]
| {{WP:RSPSTATUS|d}}
| discussions
| {{WP:RSPLAST|2022}}
| Summary
| {{WP:RSPUSES|www.sputniknews.com|TV.com|sputniknews.com|google.com/maps|cmhansrd|aa.com.tr/en/}}"""


def test_should_read_domains_when_row_has_a_uses_column() -> None:
    # Whole-site entries only: a path names one section, and rating the whole
    # domain by it would overreach. Values that are not hostnames are dropped.
    entry = parse_row(_ROW)
    assert entry.domains == ["sputniknews.com", "tv.com"]
    assert entry.paths == ["google.com/maps", "aa.com.tr/en"]


def test_should_have_no_domains_when_row_lacks_a_uses_column() -> None:
    entry = parse_row(_ROW.rsplit("\n", 1)[0])
    assert entry.domains == []
    assert entry.paths == []


def test_should_join_domains_with_spaces_when_saving_csv(tmp_path: Path) -> None:
    out = tmp_path / "p.csv"
    save_to_csv([parse_row(_ROW)], str(out))
    row = next(csv.DictReader(out.open(encoding="utf-8")))
    assert row["domains"] == "sputniknews.com tv.com"
    assert row["paths"] == "google.com/maps aa.com.tr/en"
