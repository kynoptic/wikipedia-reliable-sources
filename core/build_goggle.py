"""Generate the Brave Search Goggle files from Wikipedia reliability data.

The goggles are a build artifact of the rating pipeline, not a hand-maintained
file. Generation has two layers:

* a *base* layer derived from the data — one ``site=`` rule per rated domain,
  with the reliability status mapped to a Goggle action; and
* a curated *overlay* (``goggle_overlay.txt``) holding rules the data cannot yet
  derive: per-topic path-qualified rules (``/*science^...``) and domains added
  by hand or mined from Featured/Good-article citations.

The build merges base and overlay (overlay wins on conflict) and renders all
three goggle variants. A diff report records what the generator is missing
relative to the committed goggle; coverage gaps (heavily-cited but unrated
domains) are reported for human review, never auto-added.
"""

from __future__ import annotations

import argparse
import csv
import re
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from core.bridge_reliability import (
    UNRELIABLE,
    _is_editorial_candidate,
    _most_cautious,
    coverage_gaps,
    load_domain_citations,
)


@dataclass(frozen=True)
class Rule:
    """A single Goggle instruction.

    ``prefix`` is the path-pattern segment preceding ``$`` (e.g. ``/*science^``),
    empty for a plain site rule. ``domain`` is the ``site=`` value, empty for the
    bare catch-all ``$discard``. ``value`` is the boost/downrank magnitude, ``None``
    for ``$discard``.
    """

    action: str
    value: int | None
    domain: str
    prefix: str = ""


# Reliability status (RSP legend) -> (Goggle action, value). Marginally reliable
# (``m``) and unknown codes map to no rule, matching the hand-maintained goggles.
STATUS_ACTION: dict[str, tuple[str, int | None]] = {
    "gr": ("boost", 2),
    "nc": ("downrank", 2),
    "gu": ("discard", None),
    "d": ("discard", None),
}

# Product and portal domains that must not generate a base site= rule.
# These entries in the ranking CSV describe a specific product or portal (e.g.
# "Google Maps (Google Street View)" rated nc) that resolves to a generic
# registrable domain shared by the entire platform. Emitting a base rule for
# the registrable domain would downrank (or otherwise rate) the whole platform
# rather than the narrow product the rating describes. These domains are
# excluded from base rule generation; human curation via goggle_overlay.txt
# remains fully expressible.
PRODUCT_PORTAL_DOMAINS: frozenset[str] = frozenset(
    {
        "google.com",
    }
)

# Google rules the "-only" variant comments out. With the rules removed, the
# whitelist catch-all $discard drops these domains entirely — including
# google.com, which the base no longer rates (excluded via
# PRODUCT_PORTAL_DOMAINS); the whitelist catch-all then drops it, matching the
# hand-maintained goggle's decision.
SUPPRESS_IN_ONLY = frozenset(
    {
        "google.com",
        "news.google.com",
        "scholar.google.com",
        "news.google.co.nz",
        "maps.google.com",
    }
)

# Actions a variant may emit. A variant whose ``actions`` omits an action drops
# every rule carrying it at render time, so the same merged corpus renders each
# variant.
ALL_ACTIONS = frozenset({"boost", "downrank", "discard"})

VARIANTS: dict[str, dict] = {
    "default": {
        "filename": "wikipedia-reliable-sources.goggle",
        "name": "Wikipedia reliable sources",
        "description": (
            "Aligns with Wikipedia community consensus to elevate reliable "
            "sources, reduce the ranking of contentious sources, and eliminate "
            "unreliable sources."
        ),
        "catch_all": False,
        "suppress": frozenset(),
        "actions": ALL_ACTIONS,
    },
    "demote": {
        "filename": "wikipedia-reliable-sources-demote.goggle",
        "name": "Wikipedia reliable sources (demote only)",
        "description": (
            "Aligns with Wikipedia community consensus to reduce the ranking of "
            "contentious sources and eliminate unreliable sources, without "
            "elevating any source."
        ),
        "catch_all": False,
        "suppress": frozenset(),
        "actions": frozenset({"downrank", "discard"}),
    },
    "only": {
        "filename": "wikipedia-reliable-sources-only.goggle",
        "name": "Wikipedia reliable sources only",
        "description": (
            "Aligns with Wikipedia community consensus to elevate reliable "
            "sources and reduce the ranking of contentious sources."
        ),
        "catch_all": True,
        "suppress": SUPPRESS_IN_ONLY,
        "actions": ALL_ACTIONS,
    },
}

GENERATED_SECTION = "! Source: Generated from Wikipedia reliability data"

_RULE_RE = re.compile(
    r"^(?P<prefix>\S*\^)?"
    r"\$(?P<action>boost|downrank|discard)"
    r"(?:=(?P<value>\d+))?"
    r"(?:,site=(?P<domain>[^,\s]+))?$"
)

# A dotted hostname of alphanumeric/hyphen labels. Rejects values that would
# break Goggle `site=` syntax (spaces, `$`, `=`, `,`, `/`) or carry no TLD. This
# is a syntax guard, not a real-TLD check: a syntactically valid but wrong
# resolution (e.g. ``ms.now`` for MSNBC) passes and must be fixed upstream.
_VALID_DOMAIN_RE = re.compile(
    r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$"
)


def _is_valid_domain(domain: str) -> bool:
    return bool(_VALID_DOMAIN_RE.match(domain))


# --- rule grammar ------------------------------------------------------------


def rule_key(rule: Rule) -> tuple[str, str]:
    """Identity for merge/diff: a domain may carry one plain rule plus distinct
    path-qualified rules, so both ``prefix`` and ``domain`` matter."""
    return (rule.prefix, rule.domain)


def render_rule(rule: Rule) -> str:
    head = f"${rule.action}"
    if rule.value is not None:
        head += f"={rule.value}"
    site = f",site={rule.domain}" if rule.domain else ""
    return f"{rule.prefix}{head}{site}"


def parse_rule_line(line: str) -> Rule | None:
    """Parse one Goggle line into a :class:`Rule`, or ``None`` for comments,
    blanks, and anything that is not a rule."""
    text = line.strip()
    if not text or text.startswith("!") or text.startswith("#"):
        return None
    match = _RULE_RE.match(text)
    if not match:
        return None
    value = match.group("value")
    return Rule(
        action=match.group("action"),
        value=int(value) if value is not None else None,
        domain=match.group("domain") or "",
        prefix=match.group("prefix") or "",
    )


def parse_goggle_rules(text: str) -> list[tuple[str, Rule]]:
    """Parse a goggle/overlay file into ``(section_comment, rule)`` pairs.

    The bare catch-all ``$discard`` is a per-variant structural rule, not a source
    rule, so it is excluded from the corpus.
    """
    section = ""
    pairs: list[tuple[str, Rule]] = []
    for line in text.splitlines():
        if line.startswith("! Source"):
            section = line
            continue
        rule = parse_rule_line(line)
        # Require a domain: this drops the bare catch-all ``$discard`` (a
        # variant-structural rule, re-added at render time) and rejects a
        # domain-less ``$boost``/``$downrank`` that would otherwise apply globally.
        if rule and rule.domain:
            pairs.append((section, rule))
    return pairs


# --- base generation ---------------------------------------------------------


def generate_base_rules(domain_status: dict[str, str]) -> dict[tuple[str, str], Rule]:
    """Map each ``{domain: status}`` entry to a plain ``site=`` rule.

    Domains rated ``m`` (marginal) or with an unrecognized status get no rule.
    Domains in :data:`PRODUCT_PORTAL_DOMAINS` are excluded: their ranking
    entry describes a narrow product or portal, not the registrable domain as a
    whole, so a broad ``site=`` rule would misrepresent the entire platform.
    """
    rules: dict[tuple[str, str], Rule] = {}
    for domain, status in domain_status.items():
        if domain in PRODUCT_PORTAL_DOMAINS:
            continue
        mapped = STATUS_ACTION.get(status)
        if mapped is None:
            continue
        action, value = mapped
        rule = Rule(action=action, value=value, domain=domain)
        rules[rule_key(rule)] = rule
    return rules


def domain_status_from_resolution(
    name_status: dict[str, str], name_domains: dict[str, set[str]]
) -> dict[str, str]:
    """Collapse resolved name->domain mappings to one most-cautious status per
    domain, so a domain unreliable for any source-split is never boosted."""
    by_domain: dict[str, list[str]] = defaultdict(list)
    for name, status in name_status.items():
        for domain in name_domains.get(name, set()):
            by_domain[domain.lower()].append(status)
    return {domain: _most_cautious(statuses) for domain, statuses in by_domain.items()}


def domain_status_from_ranking(path: Path) -> dict[str, str]:
    """Read ``{domain: status}`` from a committed ``reliability_ranking.csv``.

    The ranking is already collapsed per domain by the bridge; duplicate domains
    (should not occur) resolve to the most cautious status.
    """
    out: dict[str, str] = {}
    skipped: list[str] = []
    with path.open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            domain = (row.get("domain") or "").strip().lower()
            status = (row.get("status") or "").strip()
            if not domain or not status:
                continue
            if not _is_valid_domain(domain):
                skipped.append(domain)
                continue
            out[domain] = _most_cautious([status, out[domain]]) if domain in out else status
    if skipped:
        print(
            f"build_goggle: skipped {len(skipped)} malformed domain(s): "
            f"{', '.join(sorted(set(skipped)))}",
            file=sys.stderr,
        )
    return out


# --- merge -------------------------------------------------------------------


def merge_rules(
    base: dict[tuple[str, str], Rule], overlay: list[Rule]
) -> dict[tuple[str, str], Rule]:
    """Merge base and overlay rules; overlay wins on an identical key."""
    merged = dict(base)
    for rule in overlay:
        merged[rule_key(rule)] = rule
    return merged


def load_overlay(text: str) -> list[tuple[str, Rule]]:
    """Parse the curated overlay file into ``(section, rule)`` pairs.

    Overlay domains are not run through ``_is_valid_domain``: the overlay is
    pre-audited, source-controlled curation, and it carries hand rules the data
    cannot derive (e.g. the single-label ``site=letour``). Validating here would
    drop such rules and break the superset guarantee. Domain validation is for the
    untrusted CSV data layer only.
    """
    return parse_goggle_rules(text)


# --- guard -------------------------------------------------------------------


def load_boost_exceptions(path: Path) -> dict[str, str]:
    """Return ``{domain: reason}`` for boosts kept despite an unreliable rating.

    A missing file yields no exceptions. A row without a reason raises
    ``ValueError``: the file exists to record why each boost is deliberate.
    """
    out: dict[str, str] = {}
    if not path.exists():
        return out
    with path.open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            domain = (row.get("domain") or "").strip().lower()
            reason = (row.get("reason") or "").strip()
            if not domain:
                continue
            if not reason:
                raise ValueError(f"{path}: {domain} has no reason")
            out[domain] = reason
    return out


def _contradicted_boosts(domain_status: dict[str, str], overlay: list[Rule]) -> set[str]:
    """Domains the overlay boosts outright though the data rates them unreliable."""
    return {
        rule.domain
        for rule in overlay
        if rule.action == "boost"
        and not rule.prefix
        and domain_status.get(rule.domain.lower()) in UNRELIABLE
    }


def find_unreviewed_boosts(
    domain_status: dict[str, str], overlay: list[Rule], exceptions: dict[str, str]
) -> list[str]:
    """Return overlay-boosted domains rated unreliable and not listed as exceptions.

    The overlay wins on conflict, so without this check a hand-added boost
    outlives the source being deprecated. Path-qualified boosts are exempt: they
    single out one section of a domain on purpose.
    """
    contradicted = _contradicted_boosts(domain_status, overlay)
    return sorted(d for d in contradicted if d.lower() not in exceptions)


def find_dead_path_rules(rules: dict[tuple[str, str], Rule]) -> list[Rule]:
    """Return path rules that a site-wide ``$discard`` on the same domain cancels.

    Brave resolves conflicts as discard > boost > downrank, so nothing can rescue
    one section of a discarded site. A path downrank under a site-wide boost is
    not reported: it still works in the demote variant, which drops boosts.
    """
    return sorted(
        (
            rule
            for (prefix, domain), rule in rules.items()
            if prefix
            and rule.action != "discard"
            and ("", domain) in rules
            and rules[("", domain)].action == "discard"
        ),
        key=lambda r: (r.domain, r.prefix),
    )


# --- diff --------------------------------------------------------------------


@dataclass
class Diff:
    generated_only: list[Rule] = field(default_factory=list)
    current_only_plain: list[Rule] = field(default_factory=list)
    current_only_path: list[Rule] = field(default_factory=list)
    conflicts: list[tuple[Rule, Rule]] = field(default_factory=list)


def diff_rules(base: dict[tuple[str, str], Rule], current: list[Rule]) -> Diff:
    """Classify the delta between the generated base and the committed goggle.

    Buckets: ``generated_only`` (base produces, goggle lacks), ``current_only_*``
    (goggle has, base cannot derive — split by path-qualified vs plain), and
    ``conflicts`` (same key, different action — ``(base_rule, current_rule)``).
    """
    current_by_key = {rule_key(rule): rule for rule in current}
    diff = Diff(generated_only=[base[key] for key in base if key not in current_by_key])
    for key, current_rule in current_by_key.items():
        base_rule = base.get(key)
        if base_rule is None:
            target = diff.current_only_path if current_rule.prefix else diff.current_only_plain
            target.append(current_rule)
        elif base_rule.action != current_rule.action or base_rule.value != current_rule.value:
            diff.conflicts.append((base_rule, current_rule))
    diff.generated_only.sort(key=lambda r: r.domain)
    diff.current_only_plain.sort(key=lambda r: r.domain)
    diff.current_only_path.sort(key=lambda r: (r.domain, r.prefix))
    diff.conflicts.sort(key=lambda pair: pair[1].domain)
    return diff


def render_diff_md(diff: Diff, base_count: int) -> str:
    current_only = len(diff.current_only_plain) + len(diff.current_only_path)
    lines = [
        "# Goggle generator diff",
        "",
        "What the data-driven base produces versus the committed goggle.",
        "",
        f"- Base rules generated: **{base_count}**",
        f"- Generated-only (new from data): **{len(diff.generated_only)}**",
        f"- Current-only, path-qualified (overlay `# path-qualified`): **{len(diff.current_only_path)}**",
        f"- Current-only, plain (overlay `# manual`): **{len(diff.current_only_plain)}**",
        f"- Conflicts (curated value kept; review): **{len(diff.conflicts)}**",
        f"- Total preserved in overlay: **{current_only + len(diff.conflicts)}**",
        "",
        "## Generated-only (additions the automation contributes)",
        "",
    ]
    lines += [f"- `{render_rule(r)}`" for r in diff.generated_only] or ["None."]
    lines += ["", "## Conflicts (base disagrees with the committed goggle)", ""]
    if diff.conflicts:
        lines.append("| domain | base | committed |")
        lines.append("|---|---|---|")
        lines += [
            f"| {cur.domain} | `{render_rule(base)}` | `{render_rule(cur)}` |"
            for base, cur in diff.conflicts
        ]
    else:
        lines.append("None.")
    lines += [
        "",
        "## Current-only — preserved in the overlay",
        "",
        f"Path-qualified ({len(diff.current_only_path)}) and plain ({len(diff.current_only_plain)}) "
        "rules the base cannot derive. These live in `goggle_overlay.txt`; the path-qualified set "
        "is the target for future generation.",
    ]
    return "\n".join(lines) + "\n"


# --- overlay seed ------------------------------------------------------------


def seed_overlay(current: list[Rule], base: dict[tuple[str, str], Rule]) -> str:
    """Produce overlay text from every current rule the base does not reproduce.

    A current rule is kept when the base lacks its key (current-only) or maps the
    key to a different action (conflict — the curated value wins). This guarantees
    ``merge(base, overlay)`` is a superset of the current corpus.
    """
    path_rules: list[Rule] = []
    manual_rules: list[Rule] = []
    conflict_rules: list[Rule] = []
    seen: set[tuple[str, str]] = set()
    for rule in current:
        key = rule_key(rule)
        if key in seen:  # the hand-maintained goggle carries duplicate lines
            continue
        seen.add(key)
        base_rule = base.get(key)
        if base_rule is not None and base_rule.action == rule.action and base_rule.value == rule.value:
            continue
        if base_rule is not None:
            conflict_rules.append(rule)
        elif rule.prefix:
            path_rules.append(rule)
        else:
            manual_rules.append(rule)

    lines = [
        "! Curated overlay — rules not yet derivable from the rating data.",
        "! Regenerate the base; hand-edit rules here. Goal: shrink this file over time.",
        "",
        "! Source: path-qualified (per-topic nuance; target for future generation)",
    ]
    lines += [render_rule(r) for r in sorted(path_rules, key=lambda r: (r.domain, r.prefix))]
    lines += ["", "! Source: manual (FA/GA-mined or hand-added; not in rated tables)"]
    lines += [render_rule(r) for r in sorted(manual_rules, key=lambda r: r.domain)]
    lines += ["", "! Source: conflicts (base disagrees; curated value kept — review)"]
    lines += [render_rule(r) for r in sorted(conflict_rules, key=lambda r: r.domain)]
    return "\n".join(lines) + "\n"


# --- render ------------------------------------------------------------------


def _header_lines(variant: str) -> list[str]:
    cfg = VARIANTS[variant]
    actions = cfg.get("actions", ALL_ACTIONS)
    legend = [
        ('! $boost=2    - "Generally reliable" and "Reliable"', "boost"),
        ('! $downrank=2 - "No consensus"', "downrank"),
        ('! $discard    - "Unreliable", "Blacklisted", "Deprecated"', "discard"),
    ]
    return [
        f"! name: {cfg['name']}",
        f"! description: {cfg['description']}",
        "! public: false",
        "! author: Wikipedia community",
        "",
        "! Uses reliability ratings from:",
        "!       Wikipedia:Reliable_sources/Perennial_sources",
        "!       WikiProject_Video_games/Sources",
        "!       Wikipedia:WikiProject_Film/Resources",
        "!       Wikipedia:WikiProject_Albums/Sources",
        "!       Wikipedia:WikiProject_Christian_music/Sources",
        "!       Wikipedia:WikiProject_Professional_wrestling/Sources",
        "!       Wikipedia:WikiProject_Korea/Reliable_sources",
        "!       Wikipedia:WikiProject_Anime_and_manga/Online_reliable_sources",
        "!       Wikipedia:WikiProject_Board_and_table_games/Sources",
        "!       Wikipedia:WikiProject_National_Basketball_Association/References",
        "!       Sources often used in featured articles (FA) and good articles (GA)",
        "",
    ] + [line for line, action in legend if action in actions]


def render_goggle(ordered_rules: list[tuple[str, Rule]], variant: str) -> str:
    """Render the goggle text for a variant from section-tagged rules."""
    cfg = VARIANTS[variant]
    lines = _header_lines(variant)
    lines.append("")
    if cfg["catch_all"]:
        lines += ["! Exclude any results that do not match", "$discard", ""]
    suppress = cfg["suppress"]
    actions = cfg.get("actions", ALL_ACTIONS)
    section = None
    for rule_section, rule in ordered_rules:
        if rule.action not in actions:
            continue
        if rule_section and rule_section != section:
            lines.append(rule_section)
            section = rule_section
        rendered = render_rule(rule)
        lines.append(f"! {rendered}" if rule.domain in suppress else rendered)
    return "\n".join(lines) + "\n"


def build_ordered_rules(
    base: dict[tuple[str, str], Rule], overlay_pairs: list[tuple[str, Rule]]
) -> list[tuple[str, Rule]]:
    """Order rules for rendering: generated base first (overlay-overridden keys
    removed), then the overlay sections in file order."""
    overlay_keys = {rule_key(rule) for _, rule in overlay_pairs}
    generated = sorted(
        (rule for key, rule in base.items() if key not in overlay_keys),
        key=lambda r: r.domain,
    )
    ordered = [(GENERATED_SECTION, rule) for rule in generated]
    ordered.extend(overlay_pairs)
    return ordered


# --- safe-add pass (FA/GA-weighted proposals) --------------------------------


@dataclass(frozen=True)
class SafeAddCandidate:
    """A domain proposed for a ``$boost`` rule on FA/GA citation evidence.

    This is a *proposal*, not an applied rule: it is written to a report and an
    overlay-seed file for human review, and never mutates ``goggle_overlay.txt``
    or a rendered ``.goggle`` file.
    """

    domain: str
    fa_citations: int
    ga_citations: int
    total_citations: int
    proposed_action: str


# Conservative defaults, chosen empirically from the local FA/GA-count
# distribution among unrated editorial domains (see docs/pipeline.md for the
# full rationale and the counts observed at each threshold):
#
# * ``DEFAULT_SAFE_ADD_FA_THRESHOLD`` (450): the primary qualifying route.
#   Domains with at least this many distinct FA citations are proposed
#   regardless of GA count. At 450 the candidate set is 23 domains, all
#   recognizable editorial/reference outlets (e.g. bbc.com, telegraph.co.uk,
#   variety.com) — comfortably high precision.
# * ``DEFAULT_SAFE_ADD_FA_FLOOR`` (100) and ``DEFAULT_SAFE_ADD_GA_THRESHOLD``
#   (3500): the secondary GA route. GA is a weaker signal than FA, so it only
#   qualifies a domain in combination with a nonzero FA floor — a domain must
#   clear *both* fa >= floor and ga >= ga_threshold. This adds 5 more domains
#   (e.g. animenewsnetwork.com, baseball-reference.com) for a combined set of
#   28 domains, still well under the ~30-domain target.
DEFAULT_SAFE_ADD_FA_THRESHOLD = 450
DEFAULT_SAFE_ADD_FA_FLOOR = 100
DEFAULT_SAFE_ADD_GA_THRESHOLD = 3500

# The action applied to every safe-add proposal: the same boost value the base
# generator uses for "generally reliable" (see STATUS_ACTION).
_SAFE_ADD_ACTION = "boost=2"


def _qualifies_for_safe_add(
    fa: int, ga: int, fa_threshold: int, fa_floor: int, ga_threshold: int
) -> bool:
    """True if FA alone clears the primary threshold, or FA+GA clear the
    secondary route (FA >= floor AND GA >= ga_threshold). GA never qualifies a
    domain on its own — the floor is nonzero by design."""
    if fa >= fa_threshold:
        return True
    return fa_floor > 0 and fa >= fa_floor and ga >= ga_threshold


def safe_add_candidates(
    citations: dict[str, dict],
    rated_domains: set[str],
    overlay_domains: set[str],
    fa_threshold: int = DEFAULT_SAFE_ADD_FA_THRESHOLD,
    fa_floor: int = DEFAULT_SAFE_ADD_FA_FLOOR,
    ga_threshold: int = DEFAULT_SAFE_ADD_GA_THRESHOLD,
) -> list[SafeAddCandidate]:
    """Propose safe ``$boost`` additions from FA/GA citation evidence.

    A domain qualifies only when ALL hold:

    * it carries no rating at all (not in ``rated_domains`` — this also excludes
      anything rated unreliable/deprecated anywhere, since such domains appear
      in the ranking), and neither does any of its subdomains: citations are
      counted per registrable domain, so ``yahoo.com``'s evidence may really be
      for the rated ``news.yahoo.com``;
    * it clears the FA-weighted threshold: ``fa_citations >= fa_threshold``, or
      the secondary GA route (``fa_citations >= fa_floor`` AND
      ``ga_citations >= ga_threshold``);
    * it passes the same editorial/infrastructure filter the coverage-gap
      report applies (drops government/education/military and archive domains);
    * it is not in :data:`PRODUCT_PORTAL_DOMAINS`;
    * it is not already covered by any rule in ``goggle_overlay.txt``
      (``overlay_domains``).

    Results are sorted by descending FA citations, then domain, so the
    strongest evidence leads the report.
    """
    rated_parents = {
        ".".join(labels[i:])
        for labels in (domain.split(".") for domain in rated_domains)
        for i in range(1, len(labels))
    }
    proposals: list[SafeAddCandidate] = []
    for domain, counts in citations.items():
        if domain in rated_domains or domain in rated_parents:
            continue
        if domain in overlay_domains:
            continue
        if domain in PRODUCT_PORTAL_DOMAINS:
            continue
        if not _is_editorial_candidate(domain):
            continue
        fa = counts["fa"]
        ga = counts["ga"]
        if not _qualifies_for_safe_add(fa, ga, fa_threshold, fa_floor, ga_threshold):
            continue
        proposals.append(
            SafeAddCandidate(
                domain=domain,
                fa_citations=fa,
                ga_citations=ga,
                total_citations=counts["total"],
                proposed_action=_SAFE_ADD_ACTION,
            )
        )
    proposals.sort(key=lambda c: (-c.fa_citations, c.domain))
    return proposals


def _write_safe_add_report(candidates: list[SafeAddCandidate], out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fields = ["domain", "fa_citations", "ga_citations", "total_citations", "proposed_action"]
    with out_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for c in candidates:
            writer.writerow(
                {
                    "domain": c.domain,
                    "fa_citations": c.fa_citations,
                    "ga_citations": c.ga_citations,
                    "total_citations": c.total_citations,
                    "proposed_action": c.proposed_action,
                }
            )


def render_safe_add_overlay_seed(candidates: list[SafeAddCandidate]) -> str:
    """Render ready-to-paste ``$boost`` overlay lines for reviewed candidates.

    This is a proposal artifact only: pasting the lines into
    ``goggle_overlay.txt``'s manual section is a deliberate, reviewed operator
    action. The file is never read by the build itself.
    """
    lines = [
        "! PROPOSAL — not applied. Review before pasting into goggle_overlay.txt.",
        "! Generated by the FA/GA safe-add pass (core/build_goggle.py). Each line",
        "! is a candidate $boost rule for a domain with strong FA/GA citation",
        "! evidence and no existing reliability rating. Verify each domain before",
        "! adding it to the overlay's manual section.",
        "",
    ]
    for c in candidates:
        lines.append(f"${c.proposed_action},site={c.domain}")
    return "\n".join(lines) + "\n"


def _overlay_domains(overlay_pairs: list[tuple[str, Rule]]) -> set[str]:
    return {rule.domain for _, rule in overlay_pairs if rule.domain}


# --- CLI ---------------------------------------------------------------------


def _write_gap_report(citations_path: Path, rated_domains: set[str], out_path: Path, limit: int) -> int:
    citations = load_domain_citations(citations_path)
    gaps = coverage_gaps(citations, rated_domains, limit)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fields = ["domain", "total_citations", "fa_citations", "ga_citations", "distinct_articles"]
    with out_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(gaps)
    return len(gaps)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ranking", type=Path, default=Path("outputs/reliability_ranking.csv"))
    parser.add_argument("--overlay", type=Path, default=Path("goggle_overlay.txt"))
    parser.add_argument(
        "--boost-exceptions",
        type=Path,
        default=Path("data/boost_exceptions.csv"),
        help="Domains the overlay may boost despite an unreliable rating, with reasons.",
    )
    parser.add_argument("--outdir", type=Path, default=Path("."))
    parser.add_argument(
        "--current",
        type=Path,
        default=Path("wikipedia-reliable-sources.goggle"),
        help="Goggle compared against the base for the diff report.",
    )
    parser.add_argument("--diff-out", type=Path, default=Path("outputs/goggle_diff.md"))
    parser.add_argument(
        "--citations",
        type=Path,
        default=Path("data/processed/citations_2023_by_domain.csv"),
        help="Per-domain citation table for the coverage-gap report.",
    )
    parser.add_argument("--gaps-out", type=Path, default=Path("outputs/goggle_gap_candidates.csv"))
    parser.add_argument("--top", type=int, default=50)
    parser.add_argument(
        "--safe-add-fa-threshold",
        type=int,
        default=DEFAULT_SAFE_ADD_FA_THRESHOLD,
        help="Minimum FA citations to propose a safe $boost addition on its own.",
    )
    parser.add_argument(
        "--safe-add-fa-floor",
        type=int,
        default=DEFAULT_SAFE_ADD_FA_FLOOR,
        help="Minimum FA citations required for the secondary GA route to qualify.",
    )
    parser.add_argument(
        "--safe-add-ga-threshold",
        type=int,
        default=DEFAULT_SAFE_ADD_GA_THRESHOLD,
        help="Minimum GA citations for the secondary route (combined with the FA floor).",
    )
    parser.add_argument(
        "--safe-add-candidates-out",
        type=Path,
        default=Path("outputs/safe_add_candidates.csv"),
    )
    parser.add_argument(
        "--safe-add-overlay-seed-out",
        type=Path,
        default=Path("outputs/safe_add_overlay_seed.txt"),
    )
    parser.add_argument(
        "--seed-overlay",
        action="store_true",
        help="Rewrite the overlay from the current goggle, then exit.",
    )
    args = parser.parse_args(argv)

    domain_status = domain_status_from_ranking(args.ranking)
    base = generate_base_rules(domain_status)

    # Seeding compares the base against the pristine hand-maintained goggle and
    # writes both the overlay and the diff report. After the first generated build
    # overwrites the goggle, that comparison no longer exists, so the diff is a
    # seed-time artifact — the normal build below does not regenerate it.
    if args.seed_overlay:
        current_text = args.current.read_text(encoding="utf-8")
        if GENERATED_SECTION in current_text:
            parser.error(
                f"{args.current} is already a generated goggle. Seeding is a one-time "
                "bootstrap that must read the pristine hand-maintained file; restore it "
                f"first (e.g. `git checkout HEAD -- {args.current}`)."
            )
        current = [rule for _, rule in parse_goggle_rules(current_text)]
        diff = diff_rules(base, current)
        args.diff_out.parent.mkdir(parents=True, exist_ok=True)
        args.diff_out.write_text(render_diff_md(diff, len(base)), encoding="utf-8")
        args.overlay.write_text(seed_overlay(current, base), encoding="utf-8")
        print(
            f"Seeded {args.overlay} and {args.diff_out} "
            f"(generated_only={len(diff.generated_only)}, path={len(diff.current_only_path)}, "
            f"manual={len(diff.current_only_plain)}, conflicts={len(diff.conflicts)})"
        )
        return 0

    overlay_pairs = (
        load_overlay(args.overlay.read_text(encoding="utf-8")) if args.overlay.exists() else []
    )
    overlay_rules = [rule for _, rule in overlay_pairs]
    exceptions = load_boost_exceptions(args.boost_exceptions)
    unreviewed = find_unreviewed_boosts(domain_status, overlay_rules, exceptions)
    if unreviewed:
        print(
            f"build_goggle: {args.overlay} boosts {len(unreviewed)} domain(s) rated unreliable "
            f"or deprecated: {', '.join(unreviewed)}\n"
            f"Remove each boost, or record why it stays in {args.boost_exceptions}. "
            "No goggle was written.",
            file=sys.stderr,
        )
        return 1
    contradicted = {d.lower() for d in _contradicted_boosts(domain_status, overlay_rules)}
    stale = sorted(set(exceptions) - contradicted)
    if stale:
        print(f"build_goggle: exceptions no longer needed: {', '.join(stale)}", file=sys.stderr)

    dead = find_dead_path_rules(merge_rules(base, overlay_rules))
    if dead:
        print(
            "build_goggle: path rules cancelled by a site-wide discard: "
            + ", ".join(render_rule(r) for r in dead),
            file=sys.stderr,
        )

    ordered = build_ordered_rules(base, overlay_pairs)
    for variant, cfg in VARIANTS.items():
        (args.outdir / cfg["filename"]).write_text(render_goggle(ordered, variant), encoding="utf-8")

    if args.citations.exists():
        gap_count = _write_gap_report(args.citations, set(domain_status), args.gaps_out, args.top)
        citations = load_domain_citations(args.citations)
        safe_add = safe_add_candidates(
            citations,
            rated_domains=set(domain_status),
            overlay_domains=_overlay_domains(overlay_pairs),
            fa_threshold=args.safe_add_fa_threshold,
            fa_floor=args.safe_add_fa_floor,
            ga_threshold=args.safe_add_ga_threshold,
        )
        _write_safe_add_report(safe_add, args.safe_add_candidates_out)
        args.safe_add_overlay_seed_out.parent.mkdir(parents=True, exist_ok=True)
        args.safe_add_overlay_seed_out.write_text(
            render_safe_add_overlay_seed(safe_add), encoding="utf-8"
        )
        safe_add_count = len(safe_add)
    else:
        print("build_goggle: citation table absent; skipping gap report and safe-add pass")
        gap_count = 0
        safe_add_count = 0

    print(f"base={len(base)} overlay={len(overlay_pairs)} gaps={gap_count} safe_add={safe_add_count}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
