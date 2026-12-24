import csv
import sys
from pathlib import Path
from typing import Any

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import core.bridge_reliability as br
from core.build_goggle import domain_status_from_ranking, generate_base_rules
from core.bridge_reliability import (
    bridge,
    collapse_by_domain,
    coverage_gaps,
    load_domain_citations,
    load_reliability,
    merge_reliability,
    resolve_domains,
)


class Resp:
    def __init__(self, data: dict, status_code: int = 200) -> None:
        self._data = data
        self.status_code = status_code
        self.headers: dict = {}

    def raise_for_status(self) -> None:
        pass

    def json(self) -> dict:
        return self._data


def test_load_reliability(tmp_path: Path) -> None:
    csv_path = tmp_path / "p.csv"
    csv_path.write_text(
        "source_name,reliability_status,notes\n"
        "The New York Times,gr,n\n"
        "Daily Mail,d,n\n"
    )
    assert load_reliability(csv_path) == {
        "The New York Times": "gr",
        "Daily Mail": "d",
    }


def test_load_reliability_duplicate_names_collapse_to_most_cautious(
    tmp_path: Path,
) -> None:
    """Two WikiProject pages rating one source differently in one CSV.

    The most cautious rating must survive regardless of row order —
    last-row-wins would let fetch page order decide.
    """
    cautious_last = tmp_path / "a.csv"
    cautious_last.write_text(
        "source_name,reliability_status,notes\n"
        "YouTube,gr,rated by one project\n"
        "YouTube,gu,rated by another project\n"
    )
    cautious_first = tmp_path / "b.csv"
    cautious_first.write_text(
        "source_name,reliability_status,notes\n"
        "YouTube,gu,rated by another project\n"
        "YouTube,gr,rated by one project\n"
    )
    assert load_reliability(cautious_last) == {"YouTube": "gu"}
    assert load_reliability(cautious_first) == {"YouTube": "gu"}


def test_load_domain_citations_keys_by_full_domain(tmp_path: Path) -> None:
    csv_path = tmp_path / "c.csv"
    csv_path.write_text(
        "domain_url,suffix_url,total_citations,fa_citations,ga_citations,distinct_articles\n"
        "nytimes,com,495111,6520,40695,227818\n"
        "bbc,co.uk,466990,4784,24238,150983\n"
    )
    cites = load_domain_citations(csv_path)
    assert cites["nytimes.com"]["total"] == 495111
    assert cites["bbc.co.uk"]["fa"] == 4784


def test_bridge_attaches_citations_and_skips_unresolved() -> None:
    reliability = {"NYT": "gr", "BBC": "gr", "Unmapped": "gu"}
    name_domains = {"NYT": {"nytimes.com"}, "BBC": {"bbc.com", "bbc.co.uk"}}  # Unmapped absent
    citations = {
        "nytimes.com": {"total": 100, "fa": 10, "ga": 20, "articles": 50},
        "bbc.com": {"total": 106, "fa": 7, "ga": 35, "articles": 56},
        "bbc.co.uk": {"total": 467, "fa": 48, "ga": 242, "articles": 151},
    }
    rows = bridge(reliability, name_domains, citations)
    assert {r["source_name"] for r in rows} == {"NYT", "BBC"}  # Unmapped skipped
    bbc = next(r for r in rows if r["source_name"] == "BBC")
    assert bbc["total_citations"] == 573  # summed across both TLD variants
    assert bbc["fa_citations"] == 55
    assert bbc["domain"] == "bbc.co.uk"  # most-cited variant reported


def test_coverage_gaps_excludes_rated_domains() -> None:
    citations = {
        "google.com": {"total": 500, "fa": 5, "ga": 9, "articles": 200},
        "nytimes.com": {"total": 100, "fa": 10, "ga": 20, "articles": 50},
        "randomblog.com": {"total": 80, "fa": 0, "ga": 1, "articles": 40},
    }
    gaps = coverage_gaps(
        citations, rated_domains={"nytimes.com"}, limit=10, drop_non_editorial=False
    )
    domains = [g["domain"] for g in gaps]
    assert domains == ["google.com", "randomblog.com"]  # sorted by total, nytimes excluded
    assert gaps[0]["total_citations"] == 500


def test_coverage_gaps_drops_non_editorial_infrastructure() -> None:
    # Archives, databases, and government/edu sites are not rateable editorial
    # sources; they crowd out the genuinely unrated outlets worth surfacing.
    citations = {
        "nih.gov": {"total": 9000, "fa": 1, "ga": 1, "articles": 5000},
        "archive.org": {"total": 8000, "fa": 1, "ga": 1, "articles": 4000},
        "worldcat.org": {"total": 7000, "fa": 1, "ga": 1, "articles": 3000},
        "nla.gov.au": {"total": 6000, "fa": 1, "ga": 1, "articles": 2000},
        "harvard.edu": {"total": 5000, "fa": 1, "ga": 1, "articles": 1000},
        "indiatimes.com": {"total": 4000, "fa": 1, "ga": 1, "articles": 900},
    }
    gaps = coverage_gaps(citations, rated_domains=set(), limit=10)
    assert [g["domain"] for g in gaps] == ["indiatimes.com"]  # only editorial outlet survives


def test_qids_to_domains_keeps_dominant_root_drops_noise(monkeypatch: Any) -> None:
    # NYT: nytimes.com (dominant root) plus a stray loc.gov mirror that must drop.
    claims = [
        {"mainsnak": {"datavalue": {"value": "https://nytimes.com"}}},
        {"mainsnak": {"datavalue": {"value": "https://www.nytimes.com/"}}},
        {"mainsnak": {"datavalue": {"value": "https://hdl.loc.gov/x"}}},
    ]
    monkeypatch.setattr(
        requests,
        "get",
        lambda *a, **k: Resp({"entities": {"Q9684": {"claims": {"P856": claims}}}}),
    )
    assert br._qids_to_domains(["Q9684"]) == {"Q9684": {"nytimes.com"}}


def test_qids_to_domains_keeps_tld_variants(monkeypatch: Any) -> None:
    # BBC lists both .com and .co.uk (same root) — keep both.
    claims = [
        {"mainsnak": {"datavalue": {"value": "https://bbc.com"}}},
        {"mainsnak": {"datavalue": {"value": "https://bbc.co.uk"}}},
    ]
    monkeypatch.setattr(
        requests,
        "get",
        lambda *a, **k: Resp({"entities": {"Q9531": {"claims": {"P856": claims}}}}),
    )
    assert br._qids_to_domains(["Q9531"]) == {"Q9531": {"bbc.com", "bbc.co.uk"}}


def test_qids_to_domains_ignores_google_books_archive_links(monkeypatch: Any) -> None:
    # The Atlantic: its real site appears once, but two Google Books scan links
    # share the google root and would win a naive most-frequent vote.
    claims = [
        {"mainsnak": {"datavalue": {"value": "https://www.theatlantic.com/"}}},
        {"mainsnak": {"datavalue": {"value": "http://books.google.com/books?id=cN"}}},
        {"mainsnak": {"datavalue": {"value": "http://books.google.com/books?id=lY"}}},
    ]
    monkeypatch.setattr(
        requests,
        "get",
        lambda *a, **k: Resp({"entities": {"Q1542536": {"claims": {"P856": claims}}}}),
    )
    assert br._qids_to_domains(["Q1542536"]) == {"Q1542536": {"theatlantic.com"}}


def test_qids_to_domains_skips_deprecated_rank_claims(monkeypatch: Any) -> None:
    # National Geographic: the archive scan links are flagged deprecated on
    # Wikidata, leaving only the live site at normal rank.
    claims = [
        {"rank": "normal", "mainsnak": {"datavalue": {"value": "https://www.nationalgeographic.com/"}}},
        {"rank": "deprecated", "mainsnak": {"datavalue": {"value": "http://natgeo.galegroup.com/x"}}},
        {"rank": "deprecated", "mainsnak": {"datavalue": {"value": "http://example-mirror.com/y"}}},
    ]
    monkeypatch.setattr(
        requests,
        "get",
        lambda *a, **k: Resp({"entities": {"Q5973845": {"claims": {"P856": claims}}}}),
    )
    assert br._qids_to_domains(["Q5973845"]) == {"Q5973845": {"nationalgeographic.com"}}


def test_should_correct_rebranded_domain_when_known_wrong_resolution(monkeypatch: Any) -> None:
    # MSNBC: the entity now leads with the post-rebrand ms.now at normal rank and
    # demotes msnbc.com to deprecated, so the rank filter would surface ms.now —
    # a domain absent from search indexes. The correction map restores msnbc.com.
    claims = [
        {"rank": "normal", "mainsnak": {"datavalue": {"value": "https://MS.now"}}},
        {"rank": "deprecated", "mainsnak": {"datavalue": {"value": "https://www.msnbc.com/"}}},
    ]
    monkeypatch.setattr(
        requests,
        "get",
        lambda *a, **k: Resp({"entities": {"Q13973": {"claims": {"P856": claims}}}}),
    )
    assert br._qids_to_domains(["Q13973"]) == {"Q13973": {"msnbc.com"}}


def test_qids_to_domains_prefers_preferred_rank(monkeypatch: Any) -> None:
    # A single preferred-rank claim outweighs more numerous normal-rank links.
    claims = [
        {"rank": "preferred", "mainsnak": {"datavalue": {"value": "https://example.org/"}}},
        {"rank": "normal", "mainsnak": {"datavalue": {"value": "https://other.com/"}}},
        {"rank": "normal", "mainsnak": {"datavalue": {"value": "https://other.com/x"}}},
    ]
    monkeypatch.setattr(
        requests,
        "get",
        lambda *a, **k: Resp({"entities": {"Q1": {"claims": {"P856": claims}}}}),
    )
    assert br._qids_to_domains(["Q1"]) == {"Q1": {"example.org"}}


def test_qids_to_domains_preferred_rank_keeps_variant_tlds(monkeypatch: Any) -> None:
    # BBC marks bbc.com preferred and bbc.co.uk normal; a preferred root must
    # not prune the normal-rank TLD variant that shares it.
    claims = [
        {"rank": "preferred", "mainsnak": {"datavalue": {"value": "https://www.bbc.com/"}}},
        {"rank": "normal", "mainsnak": {"datavalue": {"value": "https://www.bbc.co.uk/"}}},
    ]
    monkeypatch.setattr(
        requests,
        "get",
        lambda *a, **k: Resp({"entities": {"Q9531": {"claims": {"P856": claims}}}}),
    )
    assert br._qids_to_domains(["Q9531"]) == {"Q9531": {"bbc.com", "bbc.co.uk"}}


def test_collapse_by_domain_dedupes_shared_domain() -> None:
    # Two RSP rows for the same outlet share a domain and the full domain count;
    # collapsing must yield one row, not double the citations.
    rows = [
        {"source_name": "Fox News (politics)", "status": "gu", "domain": "foxnews.com",
         "total_citations": 19853, "fa_citations": 181, "ga_citations": 912, "distinct_articles": 14267},
        {"source_name": "Fox News (talk shows)", "status": "gu", "domain": "foxnews.com",
         "total_citations": 19853, "fa_citations": 181, "ga_citations": 912, "distinct_articles": 14267},
    ]
    collapsed = collapse_by_domain(rows)
    assert len(collapsed) == 1
    assert collapsed[0]["total_citations"] == 19853  # not summed to 39706
    assert collapsed[0]["domain"] == "foxnews.com"
    assert "Fox News (politics)" in collapsed[0]["source_name"]
    assert "Fox News (talk shows)" in collapsed[0]["source_name"]


def test_most_cautious_precedence() -> None:
    assert br._most_cautious(["gr", "d", "nc"]) == "d"  # deprecated wins
    assert br._most_cautious(["gr", "gu"]) == "gu"
    assert br._most_cautious(["gr", "gr"]) == "gr"
    assert br._most_cautious(["nc", "m"]) == "nc"
    assert br._most_cautious(["?unknown?"]) == "?unknown?"  # unknown alone passes through
    assert br._most_cautious(["gr", "?unknown?"]) == "gr"  # known rating supersedes unknown


def test_qids_to_domains_drops_loc_gov_catalogue_link(monkeypatch: Any) -> None:
    # A 1-to-1 tie between the real site and a loc.gov catalogue link must resolve
    # to the real site, not depend on Counter insertion order.
    claims = [
        {"mainsnak": {"datavalue": {"value": "https://www.example.com/"}}},
        {"mainsnak": {"datavalue": {"value": "https://lccn.loc.gov/12345"}}},
    ]
    monkeypatch.setattr(
        requests,
        "get",
        lambda *a, **k: Resp({"entities": {"Q1": {"claims": {"P856": claims}}}}),
    )
    assert br._qids_to_domains(["Q1"]) == {"Q1": {"example.com"}}


def test_collapse_by_domain_resolves_to_most_cautious_status() -> None:
    # When splits of one domain carry different ratings, the most cautious wins
    # so a Goggle never boosts a domain that is unreliable for some topics.
    rows = [
        {"source_name": "Outlet (good topic)", "status": "gr", "domain": "x.com",
         "total_citations": 100, "fa_citations": 1, "ga_citations": 2, "distinct_articles": 50},
        {"source_name": "Outlet (bad topic)", "status": "d", "domain": "x.com",
         "total_citations": 100, "fa_citations": 1, "ga_citations": 2, "distinct_articles": 50},
    ]
    collapsed = collapse_by_domain(rows)
    assert len(collapsed) == 1
    assert collapsed[0]["status"] == "d"  # deprecated outranks generally-reliable


def test_get_json_honors_fractional_retry_after(monkeypatch: Any) -> None:
    calls = {"n": 0}
    slept: list = []

    def fake_get(url, params=None, headers=None, timeout=None):
        calls["n"] += 1
        if calls["n"] == 1:
            r = Resp({}, status_code=429)
            r.headers = {"Retry-After": "1.5"}  # fractional — int parse would miss it
            return r
        return Resp({"ok": True})

    monkeypatch.setattr(requests, "get", fake_get)
    monkeypatch.setattr(br.time, "sleep", lambda s: slept.append(s))
    assert br._get_json("http://x", {}) == {"ok": True}
    assert slept == [1.5]


def test_strip_qualifier() -> None:
    assert br._strip_qualifier("The New York Times (NYT)") == "The New York Times"
    assert br._strip_qualifier("BBC (British Broadcasting Corporation)") == "BBC"
    assert br._strip_qualifier("Reuters") == "Reuters"


def test_resolve_domains_retries_with_stripped_qualifier(monkeypatch: Any) -> None:
    # The qualified name does not resolve; the stripped base does.
    def fake_titles_to_qids(names: list[str]) -> dict[str, str]:
        return {n: "Q9684" for n in names if n == "The New York Times"}

    monkeypatch.setattr(br, "_titles_to_qids", fake_titles_to_qids)
    monkeypatch.setattr(br, "_qids_to_domains", lambda qids: {"Q9684": {"nytimes.com"}})
    result = br.resolve_domains(["The New York Times (NYT)"])
    assert result == {"The New York Times (NYT)": {"nytimes.com"}}


def test_merge_reliability_unions_disjoint_sources() -> None:
    perennial = {"NYT": "gr"}
    wikiproject = {"IGN": "gr"}
    assert merge_reliability(perennial, wikiproject) == {"NYT": "gr", "IGN": "gr"}


def test_merge_reliability_most_cautious_on_name_collision() -> None:
    # A source rated by both the perennial list and a WikiProject list must
    # resolve to the more cautious of the two ratings, not last-writer-wins.
    perennial = {"Forbes": "gr"}
    wikiproject = {"Forbes": "d"}
    assert merge_reliability(perennial, wikiproject) == {"Forbes": "d"}
    # Order-independent: perennial passed second still yields the cautious rating.
    assert merge_reliability({"Forbes": "d"}, {"Forbes": "gr"}) == {"Forbes": "d"}


def test_merge_reliability_most_cautious_across_two_wikiprojects() -> None:
    # Same source rated differently by two WikiProject lists (merged before this
    # helper runs) must still collapse to the most cautious status.
    perennial: dict[str, str] = {}
    wikiproject = {"IGN": "nc"}
    merged_once = merge_reliability(perennial, wikiproject)
    merged_twice = merge_reliability(merged_once, {"IGN": "d"})
    assert merged_twice == {"IGN": "d"}


def test_resolve_domains_end_to_end(monkeypatch: Any) -> None:
    def fake_get(url, params=None, headers=None, timeout=None):
        if url == br.WP_API:
            return Resp(
                {
                    "query": {
                        "pages": [
                            {"title": "The New York Times", "pageprops": {"wikibase_item": "Q9684"}}
                        ],
                        "normalized": [],
                        "redirects": [],
                    }
                }
            )
        return Resp(
            {
                "entities": {
                    "Q9684": {"claims": {"P856": [{"mainsnak": {"datavalue": {"value": "https://nytimes.com"}}}]}}
                }
            }
        )

    monkeypatch.setattr(requests, "get", fake_get)
    assert resolve_domains(["The New York Times"]) == {"The New York Times": {"nytimes.com"}}


def test_main_joins_wikiproject_only_domain(tmp_path: Any, monkeypatch: Any) -> None:
    # GIVEN wikiproject_sources.csv WHEN the bridge runs THEN its rated sources
    # are resolved to domains and joined into reliability_ranking.csv.
    perennial_path = tmp_path / "perennial.csv"
    perennial_path.write_text("source_name,reliability_status,notes,domains,paths\nNYT,gr,n\n")
    wikiproject_path = tmp_path / "wikiproject.csv"
    wikiproject_path.write_text(
        "source_name,reliability_status,notes,domains,paths\nIGN,gr,n,ign.com,\n"
    )
    citations_path = tmp_path / "citations.csv"
    citations_path.write_text(
        "domain_url,suffix_url,total_citations,fa_citations,ga_citations,distinct_articles\n"
        "nytimes,com,100,10,20,50\n"
        "ign,com,40,1,2,10\n"
    )
    outdir = tmp_path / "outputs"

    def fake_resolve_domains(names: list[str]) -> dict[str, set[str]]:
        return {"NYT": {"nytimes.com"}}

    monkeypatch.setattr(br, "resolve_domains", fake_resolve_domains)

    rc = br.main(
        [
            "--perennial",
            str(perennial_path),
            "--wikiproject",
            str(wikiproject_path),
            "--citations",
            str(citations_path),
            "--outdir",
            str(outdir),
        ]
    )
    assert rc == 0
    ranking = list(csv.DictReader((outdir / "reliability_ranking.csv").open()))
    domains = {row["domain"] for row in ranking}
    assert domains == {"nytimes.com", "ign.com"}


def test_main_domain_rated_by_both_lists_gets_most_cautious_status(
    tmp_path: Any, monkeypatch: Any
) -> None:
    # GIVEN a domain rated by both a WikiProject and the perennial list THEN the
    # merged row carries the most cautious status.
    perennial_path = tmp_path / "perennial.csv"
    perennial_path.write_text("source_name,reliability_status,notes,domains,paths\nForbes,gr,n\n")
    wikiproject_path = tmp_path / "wikiproject.csv"
    wikiproject_path.write_text("source_name,reliability_status,notes,domains,paths\nForbes,d,n\n")
    citations_path = tmp_path / "citations.csv"
    citations_path.write_text(
        "domain_url,suffix_url,total_citations,fa_citations,ga_citations,distinct_articles\n"
        "forbes,com,100,10,20,50\n"
    )
    outdir = tmp_path / "outputs"

    def fake_resolve_domains(names: list[str]) -> dict[str, set[str]]:
        return {"Forbes": {"forbes.com"}}

    monkeypatch.setattr(br, "resolve_domains", fake_resolve_domains)

    rc = br.main(
        [
            "--perennial",
            str(perennial_path),
            "--wikiproject",
            str(wikiproject_path),
            "--citations",
            str(citations_path),
            "--outdir",
            str(outdir),
        ]
    )
    assert rc == 0
    ranking = list(csv.DictReader((outdir / "reliability_ranking.csv").open()))
    assert len(ranking) == 1
    assert ranking[0]["status"] == "d"  # deprecated (most cautious) wins


def test_main_missing_wikiproject_file_degrades_to_perennial_only(
    tmp_path: Any, monkeypatch: Any, capsys: Any
) -> None:
    # A missing --wikiproject file (the default gitignored path) must not error;
    # the bridge runs perennial-only with a printed skip notice.
    perennial_path = tmp_path / "perennial.csv"
    perennial_path.write_text("source_name,reliability_status,notes,domains,paths\nNYT,gr,n\n")
    citations_path = tmp_path / "citations.csv"
    citations_path.write_text(
        "domain_url,suffix_url,total_citations,fa_citations,ga_citations,distinct_articles\n"
        "nytimes,com,100,10,20,50\n"
    )
    outdir = tmp_path / "outputs"
    missing_wikiproject = tmp_path / "does_not_exist.csv"

    def fake_resolve_domains(names: list[str]) -> dict[str, set[str]]:
        return {"NYT": {"nytimes.com"}}

    monkeypatch.setattr(br, "resolve_domains", fake_resolve_domains)

    rc = br.main(
        [
            "--perennial",
            str(perennial_path),
            "--wikiproject",
            str(missing_wikiproject),
            "--citations",
            str(citations_path),
            "--outdir",
            str(outdir),
        ]
    )
    assert rc == 0
    ranking = list(csv.DictReader((outdir / "reliability_ranking.csv").open()))
    assert len(ranking) == 1
    assert ranking[0]["domain"] == "nytimes.com"
    assert "skip" in capsys.readouterr().out.lower()


def test_main_wikiproject_source_with_no_resolvable_domain_is_skipped(
    tmp_path: Any, monkeypatch: Any
) -> None:
    # A WikiProject source whose page gives no domain must be dropped (same
    # behavior as an unresolved perennial source), not error out.
    perennial_path = tmp_path / "perennial.csv"
    perennial_path.write_text("source_name,reliability_status,notes,domains,paths\nNYT,gr,n\n")
    wikiproject_path = tmp_path / "wikiproject.csv"
    wikiproject_path.write_text("source_name,reliability_status,notes,domains,paths\nUnmapped,gr,n\n")
    citations_path = tmp_path / "citations.csv"
    citations_path.write_text(
        "domain_url,suffix_url,total_citations,fa_citations,ga_citations,distinct_articles\n"
        "nytimes,com,100,10,20,50\n"
    )
    outdir = tmp_path / "outputs"

    def fake_resolve_domains(names: list[str]) -> dict[str, set[str]]:
        assert "Unmapped" not in names  # ambiguous names are never guessed
        return {"NYT": {"nytimes.com"}}

    monkeypatch.setattr(br, "resolve_domains", fake_resolve_domains)

    rc = br.main(
        [
            "--perennial",
            str(perennial_path),
            "--wikiproject",
            str(wikiproject_path),
            "--citations",
            str(citations_path),
            "--outdir",
            str(outdir),
        ]
    )
    assert rc == 0
    ranking = list(csv.DictReader((outdir / "reliability_ranking.csv").open()))
    assert [row["domain"] for row in ranking] == ["nytimes.com"]


def test_wikiproject_only_domain_becomes_generated_base_rule(
    tmp_path: Any, monkeypatch: Any
) -> None:
    # GIVEN the change WHEN the goggle is rebuilt THEN WikiProject-only domains
    # appear as generated base rules (mirrors build_goggle's own consumption of
    # reliability_ranking.csv, which is domain-agnostic to the row's source).
    perennial_path = tmp_path / "perennial.csv"
    perennial_path.write_text("source_name,reliability_status,notes,domains,paths\nNYT,gr,n\n")
    wikiproject_path = tmp_path / "wikiproject.csv"
    wikiproject_path.write_text(
        "source_name,reliability_status,notes,domains,paths\nIGN,gr,n,ign.com,\n"
    )
    citations_path = tmp_path / "citations.csv"
    citations_path.write_text(
        "domain_url,suffix_url,total_citations,fa_citations,ga_citations,distinct_articles\n"
        "nytimes,com,100,10,20,50\n"
        "ign,com,40,1,2,10\n"
    )
    outdir = tmp_path / "outputs"

    def fake_resolve_domains(names: list[str]) -> dict[str, set[str]]:
        return {"NYT": {"nytimes.com"}}

    monkeypatch.setattr(br, "resolve_domains", fake_resolve_domains)

    rc = br.main(
        [
            "--perennial",
            str(perennial_path),
            "--wikiproject",
            str(wikiproject_path),
            "--citations",
            str(citations_path),
            "--outdir",
            str(outdir),
        ]
    )
    assert rc == 0

    domain_status = domain_status_from_ranking(outdir / "reliability_ranking.csv")
    base_rules = generate_base_rules(domain_status)
    rule_domains = {rule.domain for rule in base_rules.values()}
    assert "ign.com" in rule_domains  # WikiProject-only domain becomes a base rule
    assert "nytimes.com" in rule_domains  # perennial domain unaffected


# --- domain overrides and unresolved reporting ---------------------------------


def _write_bridge_inputs(tmp_path: Path, perennial: str, overrides: str | None = None) -> list[str]:
    """Write minimal bridge inputs and return the matching CLI arguments."""
    (tmp_path / "perennial.csv").write_text(
        "source_name,reliability_status,notes,domains,paths\n" + perennial, encoding="utf-8"
    )
    (tmp_path / "citations.csv").write_text(
        "domain_url,suffix_url,total_citations,fa_citations,ga_citations,distinct_articles\n"
        "last,fm,2042,4,27,1877\n"
    )
    if overrides is not None:
        (tmp_path / "overrides.csv").write_text(
            "source_name,domain,reason\n" + overrides, encoding="utf-8"
        )
    return [
        "--perennial", str(tmp_path / "perennial.csv"),
        "--wikiproject", str(tmp_path / "absent.csv"),
        "--citations", str(tmp_path / "citations.csv"),
        "--overrides", str(tmp_path / "overrides.csv"),
        "--outdir", str(tmp_path / "out"),
    ]


def test_should_strip_every_qualifier_when_name_has_several() -> None:
    assert br._strip_qualifier("Anadolu Agency (general topics) (AA)") == "Anadolu Agency"


def test_should_keep_every_name_when_titles_redirect_to_one_article(monkeypatch: Any) -> None:
    # Both names land on one page; keeping only the last would drop a rating.
    reply = {
        "query": {
            "redirects": [{"from": "The Huffington Post", "to": "HuffPost"}],
            "pages": [{"title": "HuffPost", "pageprops": {"wikibase_item": "Q1"}}],
        }
    }
    monkeypatch.setattr(requests, "get", lambda *a, **k: Resp(reply))
    assert br._titles_to_qids(["The Huffington Post", "HuffPost"]) == {
        "The Huffington Post": "Q1",
        "HuffPost": "Q1",
    }


def test_should_group_domains_and_keep_blanks_when_loading_overrides(tmp_path: Path) -> None:
    path = tmp_path / "o.csv"
    path.write_text(
        "source_name,domain,reason\n"
        "Sputnik,sputniknews.com,ambiguous title\n"
        "Sputnik,SputnikGlobe.com,rebrand\n"
        "Preprints,,not a single site\n"
    )
    assert br.load_overrides(path) == {
        "Sputnik": {"sputniknews.com", "sputnikglobe.com"},
        "Preprints": set(),
    }


def test_should_load_no_overrides_when_file_is_missing(tmp_path: Path) -> None:
    assert br.load_overrides(tmp_path / "absent.csv") == {}


def test_should_match_full_name_first_when_stripped_name_also_has_override() -> None:
    overrides = {
        "The Heritage Foundation (The Daily Signal)": {"dailysignal.com"},
        "The Heritage Foundation": {"heritage.org"},
    }
    assert br.apply_overrides(
        [
            "The Heritage Foundation (The Daily Signal)",
            "The Heritage Foundation (think tank)",
            "NYT",
        ],
        {"NYT": {"nytimes.com"}},
        overrides,
    ) == {
        "NYT": {"nytimes.com"},
        "The Heritage Foundation (The Daily Signal)": {"dailysignal.com"},
        "The Heritage Foundation (think tank)": {"heritage.org"},
    }


def test_should_use_override_when_wikidata_also_resolves() -> None:
    # A hand-resolved domain that later gains a Wikidata resolution stays put.
    assert br.apply_overrides(
        ["Last.fm"], {"Last.fm": {"wrong.example"}}, {"Last.fm": {"last.fm"}}
    ) == {"Last.fm": {"last.fm"}}


def test_should_keep_hand_resolved_domain_when_wikidata_fails(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setattr(br, "resolve_domains", lambda names: {})
    args = _write_bridge_inputs(tmp_path, "Last.fm,d,n\n", "Last.fm,last.fm,no P856\n")
    assert br.main(args) == 0
    rows = list(csv.DictReader((tmp_path / "out" / "reliability_ranking.csv").open()))
    assert [(r["domain"], r["status"], r["total_citations"]) for r in rows] == [
        ("last.fm", "d", "2042")
    ]


def test_should_not_query_wikidata_when_name_is_overridden(
    tmp_path: Path, monkeypatch: Any
) -> None:
    asked: list[str] = []
    monkeypatch.setattr(br, "resolve_domains", lambda names: asked.extend(names) or {})
    args = _write_bridge_inputs(tmp_path, "Last.fm,d,n\nNYT,gr,n\n", "Last.fm,last.fm,x\n")
    br.main(args)
    assert asked == ["NYT"]


def test_should_report_most_cautious_first_when_sources_are_unresolved(
    tmp_path: Path, monkeypatch: Any, capsys: Any
) -> None:
    monkeypatch.setattr(br, "resolve_domains", lambda names: {})
    args = _write_bridge_inputs(
        tmp_path, "Alpha,gr,n\nSputnik,d,n\nPreprints,gu,n\n", "Preprints,,not one site\n"
    )
    br.main(args)
    rows = list(csv.DictReader((tmp_path / "out" / "unresolved_sources.csv").open()))
    # Preprints is an explicit "no domain" decision, so it is not a silent loss.
    assert [(r["source_name"], r["status"]) for r in rows] == [("Sputnik", "d"), ("Alpha", "gr")]
    assert "2 unresolved (1 unreliable or deprecated)" in capsys.readouterr().out


def test_should_give_each_domain_its_own_row_when_upstream_lists_several() -> None:
    # Wikidata variants still collapse onto the most-cited one; explicitly
    # listed domains are deliberate, so each must reach the goggle.
    citations = {
        "sputniknews.com": {"total": 9, "fa": 1, "ga": 2, "articles": 5},
        "bbc.co.uk": {"total": 7, "fa": 1, "ga": 1, "articles": 4},
        "bbc.com": {"total": 3, "fa": 0, "ga": 0, "articles": 2},
    }
    rows = bridge(
        {"Sputnik": "d", "BBC": "gr"},
        {"Sputnik": {"sputniknews.com", "sputnikglobe.com"}, "BBC": {"bbc.com", "bbc.co.uk"}},
        citations,
        listed={"Sputnik"},
    )
    assert [(r["domain"], r["status"], r["total_citations"]) for r in rows] == [
        ("sputnikglobe.com", "d", 0),
        ("sputniknews.com", "d", 9),
        ("bbc.co.uk", "gr", 10),
    ]


def test_should_load_listed_domains_when_csv_has_the_columns(tmp_path: Path) -> None:
    path = tmp_path / "p.csv"
    path.write_text(
        "source_name,reliability_status,notes,domains,paths\n"
        "Sputnik,d,n,sputniknews.com sputnikglobe.com,\n"
        "Google Maps,nc,n,,google.com/maps\n"
        "Red Ventures,gu,n,,\n"
    )
    # A path-only source is a decision (no whole site to rate), not a gap; one
    # with neither column is left for Wikidata.
    assert br.load_listed_domains(path) == {
        "Sputnik": {"sputniknews.com", "sputnikglobe.com"},
        "Google Maps": set(),
    }


def test_should_load_no_domains_when_csv_lacks_the_columns(tmp_path: Path) -> None:
    path = tmp_path / "p.csv"
    path.write_text("source_name,reliability_status,notes\nNYT,gr,n\n")
    assert br.load_listed_domains(path) == {}


def test_should_prefer_override_then_listed_domain_when_sources_disagree(
    tmp_path: Path, monkeypatch: Any
) -> None:
    asked: list[str] = []

    def fake_resolve_domains(names: list[str]) -> dict[str, set[str]]:
        asked.extend(names)
        return {"Chorus": {"chorus.fm"}}

    monkeypatch.setattr(br, "resolve_domains", fake_resolve_domains)
    args = _write_bridge_inputs(tmp_path, "", "Hansard,hansard.parliament.uk,x\n")
    (tmp_path / "perennial.csv").write_text(
        "source_name,reliability_status,notes,domains,paths\n"
        "Hansard,nc,n,wrong.example,\nTime,gr,n,time.com,\nChorus,gr,n,,\n"
    )
    br.main(args)
    rows = csv.DictReader((tmp_path / "out" / "reliability_ranking.csv").open())
    assert {r["domain"] for r in rows} == {"hansard.parliament.uk", "time.com", "chorus.fm"}
    assert asked == ["Chorus"]


# --- domains listed by WikiProject pages ---------------------------------------


def _run_with_wikiproject(
    tmp_path: Path, monkeypatch: Any, perennial: str, wikiproject: str
) -> tuple[dict[str, str], list[str], list[str]]:
    """Run the bridge; return ``({domain: status}, looked-up names, unresolved names)``."""
    header = "source_name,reliability_status,notes,domains,paths\n"
    args = _write_bridge_inputs(tmp_path, "")
    (tmp_path / "perennial.csv").write_text(header + perennial, encoding="utf-8")
    (tmp_path / "wikiproject.csv").write_text(header + wikiproject, encoding="utf-8")
    args[args.index("--wikiproject") + 1] = str(tmp_path / "wikiproject.csv")
    looked_up: list[str] = []

    def fake_resolve_domains(names: list[str]) -> dict[str, set[str]]:
        looked_up.extend(names)
        return {}

    monkeypatch.setattr(br, "resolve_domains", fake_resolve_domains)
    assert br.main(args) == 0
    with (tmp_path / "out" / "reliability_ranking.csv").open(encoding="utf-8") as f:
        ranking = {row["domain"]: row["status"] for row in csv.DictReader(f)}
    with (tmp_path / "out" / "unresolved_sources.csv").open(encoding="utf-8") as f:
        unresolved = [row["source_name"] for row in csv.DictReader(f)]
    return ranking, looked_up, unresolved


def test_should_not_guess_from_the_name_when_wikiproject_lists_no_domain(
    tmp_path: Path, monkeypatch: Any
) -> None:
    ranking, looked_up, unresolved = _run_with_wikiproject(
        tmp_path,
        monkeypatch,
        "Zee News,gu,n,,\n",
        "Decibel,gr,n,decibelmagazine.com,\nClash,gu,n,,\nOrchestra,gr,n,,orchestra-magazine.com/x\n",
    )
    assert ranking == {"decibelmagazine.com": "gr"}  # a section path rates no whole site
    assert looked_up == ["Zee News"]
    assert unresolved == ["Clash", "Zee News"]


def test_should_prefer_perennial_domains_when_both_lists_name_a_source(
    tmp_path: Path, monkeypatch: Any
) -> None:
    ranking, _, _ = _run_with_wikiproject(
        tmp_path,
        monkeypatch,
        "TechCrunch,nc,n,techcrunch.com,\nIGN,gr,n,,\n",
        "TechCrunch,gr,n,tc.example.com,\nIGN,gr,n,ign.com,\n",
    )
    assert ranking == {"techcrunch.com": "nc", "ign.com": "gr"}


def test_should_report_a_coverage_gap_when_the_listed_site_has_no_rating(
    tmp_path: Path, monkeypatch: Any
) -> None:
    ranking, _, _ = _run_with_wikiproject(
        tmp_path, monkeypatch, "IGN,gr,n,ign.com,\n", "Last.fm,,n,last.fm,\n"
    )
    with (tmp_path / "out" / "coverage_gaps.csv").open(encoding="utf-8") as f:
        gaps = [row["domain"] for row in csv.DictReader(f)]
    assert ranking == {"ign.com": "gr"}
    assert gaps == ["last.fm"]


def test_should_not_rate_the_whole_site_when_only_a_section_is_rated(
    tmp_path: Path, monkeypatch: Any
) -> None:
    ranking, looked_up, unresolved = _run_with_wikiproject(
        tmp_path,
        monkeypatch,
        "",
        "Bloody Disgusting,gr,n,,bloody-disgusting.com/video-games\n"
        "Bloody Disgusting,,n,bloody-disgusting.com,\n",
    )
    assert ranking == {}
    assert looked_up == []
    assert unresolved == []


@pytest.mark.parametrize("outdated", ["perennial.csv", "wikiproject.csv"])
def test_should_stop_without_writing_when_a_source_list_has_no_domain_columns(
    tmp_path: Path, monkeypatch: Any, capsys: Any, outdated: str
) -> None:
    def fail(names: list[str]) -> dict[str, set[str]]:
        raise AssertionError("looked up domains from an outdated list")

    monkeypatch.setattr(br, "resolve_domains", fail)
    args = _write_bridge_inputs(tmp_path, "NYT,gr,n,nytimes.com,\n")
    args[args.index("--wikiproject") + 1] = str(tmp_path / "wikiproject.csv")
    (tmp_path / "wikiproject.csv").write_text(
        "source_name,reliability_status,notes,domains,paths\nIGN,gr,n,ign.com,\n"
    )
    (tmp_path / outdated).write_text("source_name,reliability_status,notes\nNYT,gr,n\n")

    assert br.main(args) == 1

    message = capsys.readouterr().err
    assert str(tmp_path / outdated) in message
    assert f"scripts.fetch_{'perennial' if outdated.startswith('p') else 'wikiproject'}_sources" in message
    assert not (tmp_path / "out").exists()
