"""Join perennial-source reliability ratings to citation-frequency data.

Ratings are keyed by source name; the citation tables by domain. Each source's
domains come from the first of these that has an answer: the hand-curated
override file, the Perennial Sources table's own "Uses" column, the website a
WikiProject page links, then (for Perennial Sources names only) Wikidata's
official-website property (P856). The result is joined against a per-domain
citation table to surface:

* the reliability-rated sources most cited by Featured/Good articles,
* heavily-cited domains with no reliability rating (coverage gaps),
* deprecated/unreliable domains still heavily cited (red flags).
"""

from __future__ import annotations

import csv
import re
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Collection
from urllib.parse import urlsplit

import tldextract

from scripts.common import get_json as _get_json

WP_API = "https://en.wikipedia.org/w/api.php"
WD_API = "https://www.wikidata.org/w/api.php"
_EXTRACT = tldextract.TLDExtract(suffix_list_urls=())
_BATCH = 50
_PAGE_DELAY = 0.3  # politeness pause between batched API requests


STATUS_LABELS = {
    "gr": "generally reliable",
    "gu": "generally unreliable",
    "nc": "no consensus",
    "d": "deprecated/blacklisted",
    "m": "marginally reliable",
}
UNRELIABLE = {"gu", "d"}

# Most cautious first. When several rated source-splits resolve to one domain
# (RSP lists outlets per era/section), the domain inherits the most cautious
# rating. A split listed only by path does not count towards the domain, so an
# unreliable section of a boosted site needs a path rule in goggle_overlay.txt.
# Unknown statuses sort after all known ratings and are superseded by any known
# rating (an unknown paired only with ``gr`` resolves to ``gr``).
_STATUS_PRECEDENCE = ["d", "gu", "nc", "m", "gr"]


def _most_cautious(statuses: list[str]) -> str:
    """Return the most cautious status; requires a non-empty list."""
    return min(
        statuses,
        key=lambda s: _STATUS_PRECEDENCE.index(s) if s in _STATUS_PRECEDENCE else len(_STATUS_PRECEDENCE),
    )


def load_reliability(path: Path) -> dict[str, str]:
    """Return ``{source_name: status}`` from a perennial-sources CSV.

    Duplicate ``source_name`` rows collapse to the most cautious status.
    ``wikiproject_sources.csv`` concatenates every fetched WikiProject page
    without deduplication, so one source can carry a different rating per
    page; last-row-wins would let file order decide which rating survives.
    """
    out: dict[str, str] = {}
    with path.open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            name = (row.get("source_name") or "").strip()
            status = (row.get("reliability_status") or "").strip()
            if name and status:
                out[name] = _most_cautious([out[name], status]) if name in out else status
    return out


def load_listed_domains(path: Path) -> dict[str, set[str]]:
    """Return ``{source_name: {domain, ...}}`` as listed upstream in the CSV.

    A source whose only listed values are paths maps to an empty set: its rating
    covers one section, so there is no whole site to rate. A source with neither
    is omitted, leaving it to the caller's next way of finding a domain. Rows
    without a status are skipped: WikiProject pages also list unrated sites, and
    counting those would hide coverage gaps or widen a section's rating.
    """
    out: dict[str, set[str]] = {}
    with path.open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            name = (row.get("source_name") or "").strip()
            status = (row.get("reliability_status") or "").strip()
            domains = (row.get("domains") or "").split()
            if name and status and (domains or (row.get("paths") or "").strip()):
                out.setdefault(name, set()).update(domains)
    return out


def lacks_domain_columns(path: Path) -> bool:
    """Return whether a source CSV predates the ``domains`` and ``paths`` columns."""
    with path.open(newline="", encoding="utf-8") as f:
        header = csv.DictReader(f).fieldnames or []
    return not {"domains", "paths"} <= set(header)


def merge_reliability(
    base: dict[str, str], addition: dict[str, str]
) -> dict[str, str]:
    """Union two ``{source_name: status}`` maps, most-cautious on name collision.

    A plain dict union would let whichever side is applied last silently clobber
    the other's rating; a source rated by both the perennial list and a
    WikiProject list must keep the more cautious of the two statuses instead.
    Collisions *within* one file are already collapsed by ``load_reliability``.
    """
    merged = dict(base)
    for name, status in addition.items():
        if name in merged:
            merged[name] = _most_cautious([merged[name], status])
        else:
            merged[name] = status
    return merged


def load_domain_citations(path: Path) -> dict[str, dict]:
    """Return ``{domain: {total, fa, ga, articles}}`` from a per-domain CSV."""
    out: dict[str, dict] = {}
    with path.open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            suffix = row["suffix_url"]
            domain = f"{row['domain_url']}.{suffix}" if suffix else row["domain_url"]
            out[domain] = {
                "total": int(row["total_citations"]),
                "fa": int(row["fa_citations"]),
                "ga": int(row["ga_citations"]),
                "articles": int(row["distinct_articles"]),
            }
    return out


def _chunks(seq: list, n: int):
    for i in range(0, len(seq), n):
        yield seq[i : i + n]


def _titles_to_qids(names: list[str]) -> dict[str, str]:
    """Map source names (article titles) to Wikidata QIDs, resolving redirects."""
    mapping: dict[str, str] = {}
    for batch in _chunks(names, _BATCH):
        data = _get_json(
            WP_API,
            {
                "action": "query",
                "prop": "pageprops",
                "ppprop": "wikibase_item",
                "titles": "|".join(batch),
                "redirects": "1",
                "formatversion": "2",
                "format": "json",
            },
        )
        time.sleep(_PAGE_DELAY)
        query = data.get("query", {})
        norm = {n["from"]: n["to"] for n in query.get("normalized", [])}
        redir = {r["from"]: r["to"] for r in query.get("redirects", [])}
        # Several names can land on one page (a source and its redirect), so keep
        # every requesting name: a one-to-one map would drop all but the last.
        final_to_requests: dict[str, list[str]] = defaultdict(list)
        for name in batch:
            title = norm.get(name, name)
            title = redir.get(title, title)
            final_to_requests[title].append(name)
        for page in query.get("pages", []):
            qid = page.get("pageprops", {}).get("wikibase_item")
            if qid:
                for request in final_to_requests.get(page["title"], []):
                    mapping[request] = qid
    return mapping


# Archive, catalogue, and digitisation hosts that Wikidata lists under P856
# (official website) for older publications. They are not the source's own site,
# yet a publication may carry several such links — enough to win a naive
# most-frequent-root vote and hijack the resolved domain (e.g. two
# ``books.google.com`` scans outvoting ``theatlantic.com``). Matched by host
# suffix, so subdomains like ``catalog.hathitrust.org`` are covered.
_AGGREGATOR_HOSTS = frozenset(
    {
        "hathitrust.org",
        "galegroup.com",
        "gale.com",
        "archive.org",
        "worldcat.org",
        "jstor.org",
        "proquest.com",
        "loc.gov",  # Library of Congress catalogue links (lccn.loc.gov, etc.)
    }
)


def _is_aggregator_link(url: str) -> bool:
    """True for archive/catalogue links that are not a source's own website."""
    host = (urlsplit(url).hostname or "").lower()
    if host.startswith("books.google."):
        return True
    return any(host == h or host.endswith("." + h) for h in _AGGREGATOR_HOSTS)


# Known-wrong P856 resolutions, mapped to the domain a search engine actually
# indexes. Wikidata's official-website claim can lead with a freshly-rebranded
# domain while demoting the established one to ``deprecated`` rank: MSNBC's
# entity now lists ``ms.now`` at normal rank and ``msnbc.com`` as deprecated, so
# the rank filter in ``_qids_to_domains`` keeps only ``ms.now`` — a live hostname
# absent from Brave Search's index. Corrected here so the Goggle targets the
# domain that still carries the source's content. Keyed by registrable domain.
_DOMAIN_CORRECTIONS = {
    "ms.now": "msnbc.com",
}


def _qids_to_domains(qids: list[str]) -> dict[str, set[str]]:
    """Map QIDs to their official-website domains via the P856 claims.

    A source may list multiple domains: legitimate variants share a registrable
    root (``bbc.com`` + ``bbc.co.uk``), while mirrors/unrelated links (a NYT
    ``loc.gov`` archive link) do not. Selection, in order:

    1. Drop ``deprecated``-rank claims and archive/catalogue aggregator links.
    2. If any ``preferred``-rank claims remain, vote for the dominant root using
       only those; otherwise vote across all surviving claims.
    3. Keep every full domain sharing the dominant root, so a preferred
       ``bbc.com`` does not prune a normal-rank ``bbc.co.uk``.
    """
    out: dict[str, set[str]] = {}
    for batch in _chunks(qids, _BATCH):
        data = _get_json(
            WD_API,
            {
                "action": "wbgetentities",
                "ids": "|".join(batch),
                "props": "claims",
                "format": "json",
            },
        )
        time.sleep(_PAGE_DELAY)
        for qid, entity in data.get("entities", {}).items():
            candidates: list[tuple[str, str, str]] = []  # (rank, root, full_domain)
            for claim in entity.get("claims", {}).get("P856", []):
                try:
                    url = claim["mainsnak"]["datavalue"]["value"]
                except (KeyError, TypeError):
                    continue
                rank = claim.get("rank", "normal")
                if rank == "deprecated" or _is_aggregator_link(url):
                    continue
                extracted = _EXTRACT(url)
                if extracted.domain and extracted.suffix:
                    candidates.append(
                        (rank, extracted.domain, f"{extracted.domain}.{extracted.suffix}")
                    )
            if not candidates:
                continue
            # Preferred-rank claims decide which root wins, but the chosen root
            # keeps all its TLD variants regardless of their individual rank, so
            # a preferred ``bbc.com`` does not prune a normal-rank ``bbc.co.uk``.
            preferred_roots = [root for rank, root, _ in candidates if rank == "preferred"]
            vote_pool = preferred_roots or [root for _, root, _ in candidates]
            dominant_root = Counter(vote_pool).most_common(1)[0][0]
            out[qid] = {
                _DOMAIN_CORRECTIONS.get(full.lower(), full)
                for _, root, full in candidates
                if root == dominant_root
            }
    return out


_QUALIFIER_RE = re.compile(r"(?:\s*\([^()]*\))+\s*$")


def _strip_qualifier(name: str) -> str:
    """Drop every trailing parenthetical, e.g. ``"BBC (…)" -> "BBC"``.

    RSP stacks them (``Anadolu Agency (general topics) (AA)``), and a name with
    one left over is still not an article title.
    """
    return _QUALIFIER_RE.sub("", name)


def load_overrides(path: Path) -> dict[str, set[str]]:
    """Return ``{source_name: {domain, ...}}`` from the hand-curated override CSV.

    A source spanning several domains has one row per domain. A blank domain
    records that the source has no site of its own to rate, giving an empty set,
    so it is not reported as unresolved. A missing file yields no overrides.
    """
    out: dict[str, set[str]] = {}
    if not path.exists():
        return out
    with path.open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            name = (row.get("source_name") or "").strip()
            domain = (row.get("domain") or "").strip().lower()
            if name:
                out.setdefault(name, set()).update({domain} if domain else set())
    return out


def _match_override(name: str, overrides: dict[str, set[str]]) -> set[str] | None:
    """Return the override for ``name``, or ``None`` when there is none.

    The full name wins over the qualifier-stripped one. Matching the stripped
    name lets an override survive RSP rewording a qualifier, while the full name
    stays available for a section with its own site (``The Heritage Foundation
    (The Daily Signal)``).
    """
    if name in overrides:
        return overrides[name]
    return overrides.get(_strip_qualifier(name))


def apply_overrides(
    names: list[str],
    name_domains: dict[str, set[str]],
    overrides: dict[str, set[str]],
) -> dict[str, set[str]]:
    """Return ``name_domains`` with overrides applied; an override always wins."""
    out = dict(name_domains)
    for name in names:
        domains = _match_override(name, overrides)
        if domains is not None:
            out[name] = set(domains)
    return out


def unresolved_sources(
    reliability: dict[str, str], name_domains: dict[str, set[str]]
) -> list[dict]:
    """List rated sources with no domain decision, most cautious status first.

    These ratings never reach the goggle. A name mapped to an empty set was
    deliberately marked as having no domain, so it is left out.
    """
    order = {status: i for i, status in enumerate(_STATUS_PRECEDENCE)}
    return sorted(
        (
            {"source_name": name, "status": status}
            for name, status in reliability.items()
            if name not in name_domains
        ),
        key=lambda r: (order.get(r["status"], len(order)), r["source_name"]),
    )


def resolve_domains(names: list[str]) -> dict[str, set[str]]:
    """Map source names to their official-website registrable domain(s) via Wikidata.

    Perennial-source names often carry a parenthetical qualifier (``The New York
    Times (NYT)``) that is not an article title, so unresolved names are retried
    with the trailing ``(…)`` stripped.
    """
    name_qid = _titles_to_qids(names)
    bases = {
        name: _strip_qualifier(name)
        for name in names
        if name not in name_qid and _strip_qualifier(name) != name
    }
    if bases:
        retried = _titles_to_qids(sorted(set(bases.values())))
        for name, base in bases.items():
            if base in retried:
                name_qid[name] = retried[base]
    qid_domain = _qids_to_domains(sorted(set(name_qid.values())))
    return {
        name: qid_domain[qid]
        for name, qid in name_qid.items()
        if qid in qid_domain
    }


_EMPTY = {"total": 0, "fa": 0, "ga": 0, "articles": 0}


def bridge(
    reliability: dict[str, str],
    name_domains: dict[str, set[str]],
    citations: dict[str, dict],
    listed: Collection[str] = (),
) -> list[dict]:
    """Attach citation counts to each rated source with resolved domain(s).

    A source's counts are summed across its domain variants (e.g. ``bbc.com`` +
    ``bbc.co.uk``); the reported domain is the most-cited variant.
    ``distinct_articles`` is summed too, so an article citing more than one
    variant is counted once per variant (a slight over-count for such sources).

    Sources in ``listed`` (domains given by an override or by the upstream table,
    not guessed from Wikidata) get one row per domain instead: each was named on
    purpose, so none may be folded away.
    """
    rows = []
    for name, status in reliability.items():
        domains = name_domains.get(name)
        if not domains:
            continue
        groups = [{d} for d in sorted(domains)] if name in listed else [domains]
        for group in groups:
            per = {d: citations.get(d, _EMPTY) for d in group}
            rows.append(
                {
                    "source_name": name,
                    "status": status,
                    "domain": max(group, key=lambda d: per[d]["total"]),
                    "total_citations": sum(c["total"] for c in per.values()),
                    "fa_citations": sum(c["fa"] for c in per.values()),
                    "ga_citations": sum(c["ga"] for c in per.values()),
                    "distinct_articles": sum(c["articles"] for c in per.values()),
                }
            )
    return rows


def collapse_by_domain(rows: list[dict]) -> list[dict]:
    """Merge rated rows that resolve to the same primary domain into one row.

    RSP lists many outlets as several time- or section-scoped entries that share
    a single domain (``Fox News (politics)`` and ``Fox News (talk shows)`` both
    map to ``foxnews.com``). Each entry inherited the full per-domain citation
    count, so summing would double-count; instead the merged row takes the
    representative (max) counts, joins the source names, and adopts the most
    cautious status across the splits.
    """
    groups: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        groups[row["domain"]].append(row)
    merged = []
    for domain, members in groups.items():
        names = sorted({m["source_name"] for m in members})
        merged.append(
            {
                "source_name": "; ".join(names),
                "status": _most_cautious([m["status"] for m in members]),
                "domain": domain,
                "total_citations": max(m["total_citations"] for m in members),
                "fa_citations": max(m["fa_citations"] for m in members),
                "ga_citations": max(m["ga_citations"] for m in members),
                "distinct_articles": max(m["distinct_articles"] for m in members),
            }
        )
    return merged


# Suffixes for non-editorial sources (government, education, military). These
# are reliable by nature and never appear on the Perennial Sources list, so they
# are noise in a coverage-gap report meant to surface unrated editorial outlets.
_NON_EDITORIAL_SUFFIXES = ("gov", "edu", "mil")
# Archives, library catalogues, and identifier resolvers — cited heavily but not
# rateable editorial sources. Keyed by registrable domain to match the citation
# table (which collapses ``books.google.com`` into ``google.com``), so only
# registrable domains belong here.
_NON_EDITORIAL_DOMAINS = frozenset(
    {
        "archive.org",
        "worldcat.org",
        "hathitrust.org",
        "jstor.org",
        "doi.org",
    }
)


def _is_editorial_candidate(domain: str) -> bool:
    """True unless the domain is government/education/military or an archive."""
    labels = set(_EXTRACT(domain).suffix.split("."))  # "gov.au" -> {"gov", "au"}
    if labels & set(_NON_EDITORIAL_SUFFIXES):
        return False
    return domain not in _NON_EDITORIAL_DOMAINS


def coverage_gaps(
    citations: dict[str, dict],
    rated_domains: set[str],
    limit: int = 50,
    drop_non_editorial: bool = True,
) -> list[dict]:
    """Return the most-cited domains that have no reliability rating.

    With ``drop_non_editorial`` (the default), government/education/military and
    archive/identifier domains are excluded so the report surfaces genuinely
    unrated editorial outlets rather than infrastructure that will never be rated.
    Returns fewer than ``limit`` rows when too few editorial candidates remain.
    """
    ranked = sorted(
        citations.items(), key=lambda kv: kv[1]["total"], reverse=True
    )
    gaps = []
    for domain, cites in ranked:
        if domain in rated_domains:
            continue
        if drop_non_editorial and not _is_editorial_candidate(domain):
            continue
        gaps.append(
            {
                "domain": domain,
                "total_citations": cites["total"],
                "fa_citations": cites["fa"],
                "ga_citations": cites["ga"],
                "distinct_articles": cites["articles"],
            }
        )
        if len(gaps) >= limit:
            break
    return gaps


def _write_csv(rows: list[dict], path: Path, fieldnames: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--perennial", type=Path, default=Path("perennial_sources.csv"))
    parser.add_argument(
        "--wikiproject",
        type=Path,
        default=Path("wikiproject_sources.csv"),
        help=(
            "WikiProject-sourced reliability ratings, merged with --perennial "
            "(most-cautious on name collision). Optional: skipped with a notice "
            "if the file is absent, e.g. before running scripts/fetch_wikiproject_sources.py."
        ),
    )
    parser.add_argument(
        "--citations",
        type=Path,
        default=Path("data/processed/citations_2023_by_domain.csv"),
    )
    parser.add_argument(
        "--overrides",
        type=Path,
        default=Path("data/domain_overrides.csv"),
        help="Hand-curated source-to-domain mappings; these win over every other source.",
    )
    parser.add_argument("--outdir", type=Path, default=Path("outputs"))
    parser.add_argument("--top", type=int, default=50)
    args = parser.parse_args(argv)

    # Without these columns every source would fall back to a Wikidata guess or
    # drop out, quietly replacing good rows in the committed ranking.
    outdated = [
        (path, module)
        for path, module in (
            (args.perennial, "scripts.fetch_perennial_sources"),
            (args.wikiproject, "scripts.fetch_wikiproject_sources"),
        )
        if path.exists() and lacks_domain_columns(path)
    ]
    if outdated:
        for path, module in outdated:
            print(
                f"bridge_reliability: {path} has no domains and paths columns; "
                f"fetch it again with: python -m {module}",
                file=sys.stderr,
            )
        print("Nothing was written.", file=sys.stderr)
        return 1

    reliability = load_reliability(args.perennial)
    # Only these names may be looked up on Wikidata. WikiProject pages use short
    # names ("Clash", "Google") that match unrelated articles or a parent site.
    lookup_names = set(reliability)
    upstream = load_listed_domains(args.perennial)
    if args.wikiproject.exists():
        reliability = merge_reliability(reliability, load_reliability(args.wikiproject))
        upstream = {**load_listed_domains(args.wikiproject), **upstream}
    else:
        print(f"Skipping WikiProject ratings: {args.wikiproject} not found")
    names = list(reliability)
    overrides = load_overrides(args.overrides)
    listed = apply_overrides(names, upstream, overrides)
    guessed = resolve_domains([n for n in names if n in lookup_names and n not in listed])
    name_domains = {**guessed, **listed}
    unresolved = unresolved_sources(reliability, name_domains)
    citations = load_domain_citations(args.citations)
    matched = collapse_by_domain(
        bridge(reliability, name_domains, citations, listed)
    )

    ranked = sorted(matched, key=lambda r: r["total_citations"], reverse=True)
    red_flags = sorted(
        (r for r in matched if r["status"] in UNRELIABLE and r["total_citations"]),
        key=lambda r: r["total_citations"],
        reverse=True,
    )
    rated_domains: set[str] = set().union(*name_domains.values()) if name_domains else set()
    gaps = coverage_gaps(citations, rated_domains, args.top)

    rated_fields = [
        "source_name",
        "status",
        "domain",
        "total_citations",
        "fa_citations",
        "ga_citations",
        "distinct_articles",
    ]
    gap_fields = ["domain", "total_citations", "fa_citations", "ga_citations", "distinct_articles"]
    _write_csv(ranked, args.outdir / "reliability_ranking.csv", rated_fields)
    _write_csv(red_flags, args.outdir / "red_flags.csv", rated_fields)
    _write_csv(gaps, args.outdir / "coverage_gaps.csv", gap_fields)
    _write_csv(unresolved, args.outdir / "unresolved_sources.csv", ["source_name", "status"])

    resolved = sum(1 for domains in name_domains.values() if domains)
    print(
        f"Resolved {resolved}/{len(reliability)} sources to domains; "
        f"{len(matched)} rated+matched, {len(red_flags)} red flags, {len(gaps)} gaps"
    )
    if unresolved:
        lost = sum(1 for r in unresolved if r["status"] in UNRELIABLE)
        print(
            f"{len(unresolved)} unresolved ({lost} unreliable or deprecated): "
            f"see {args.outdir / 'unresolved_sources.csv'}; map them in {args.overrides}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
