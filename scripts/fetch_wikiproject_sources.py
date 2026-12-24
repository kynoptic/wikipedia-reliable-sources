"""Fetch reliability tables from various WikiProject pages.

Each page is a hand-written mix of tables and bullet lists, so an entry's name
and website have to be picked out of discussion links, footnotes and prose. When
in doubt the parser drops the text or leaves the domain empty: a missing domain
is reported downstream, while a wrong one would silently rerank a site. A link to
one section of a site is kept as a path, which is neither rated nor reported.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from typing import Iterable, List, Optional
from urllib.parse import urlsplit

import mwparserfromhell
import tldextract

from scripts.common import get_json
from scripts.fetch_perennial_sources import (
    SourceEntry,
    STATUS_MAP,
    parse_uses,
    save_to_csv,
)

MEDIAWIKI_API = "https://en.wikipedia.org/w/api.php"
PAGES = [
    "Wikipedia:WikiProject_Video_games/Sources",
    "Wikipedia:WikiProject_Film/Resources",
    "Wikipedia:WikiProject_Albums/Sources",
    "Wikipedia:WikiProject_Christian_music/Sources",
    "Wikipedia:WikiProject_Professional_wrestling/Sources",
    "Wikipedia:WikiProject_Korea/Reliable_sources",
    "Wikipedia:WikiProject_Anime_and_manga/Online_reliable_sources",
    "Wikipedia:WikiProject_Board_and_table_games/Sources",
    "Wikipedia:WikiProject_National_Basketball_Association/References",
]


def fetch_page(title: str) -> str:
    """Fetch raw wikitext for a WikiProject page."""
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


#: Headings that explicitly mean "not yet rated" rather than reusing the
#: reliability status inherited from a prior heading (e.g. WikiProject Board
#: and table games/Sources' "Undetermined" section, which otherwise would
#: stay tagged with whatever status preceded it).
#: "Finding/Locating reliable sources" are how-to sections, not ratings.
_RESET_HEADING_PHRASES = ("undetermined", "finding reliable", "locating reliable")

#: Sections whose entries are people or single books. Their ratings are real but
#: attach to an author or a work, so there is no website to rate.
_SKIPPED_HEADING_RE = re.compile(r"^(individuals|books|(additional )?printed sources\b.*)$", re.I)


def _status_from_heading(text: str) -> Optional[str]:
    """Return the reliability code if the heading text matches a status.

    Returns ``""`` (empty string, distinct from ``None``) for headings that
    explicitly reset the inherited status to unrated, and ``None`` when the
    heading carries no status information at all (the caller then inherits
    the previous status only for subsection headings, and resets on
    unrecognized top-level sections).
    """
    text = text.lower()
    for phrase in _RESET_HEADING_PHRASES:
        if phrase in text:
            return ""
    # Professional wrestling's "Limited reliable sources" are "use with caution".
    if "limited reliable" in text:
        return STATUS_MAP["marginally reliable"]
    # Check longer phrases first to avoid matching "reliable" inside
    # "unreliable" headings.
    order = [
        "generally unreliable",
        "unreliable",
        "generally reliable",
        "reliable",
        "no consensus",
        "deprecated",
        "blacklisted",
        "marginally reliable",
    ]
    for key in order:
        if key in text:
            return STATUS_MAP.get(key)
    return None


_EXTRACT = tldextract.TLDExtract(suffix_list_urls=())

#: Hosts that carry archives, catalogues or discussions about a source. A link to
#: one never identifies the source's own site. Matched with their subdomains.
_FOREIGN_HOSTS = (
    "wikipedia.org",
    "wikimedia.org",
    "wikidata.org",
    "archive.org",
    "archive.ph",
    "archive.is",
    "archive.today",
    "webcitation.org",
    "worldcat.org",
    "hathitrust.org",
    "jstor.org",
    "proquest.com",
    "loc.gov",
    "issuu.com",
    "magzter.com",
    "worldradiohistory.com",
)
_FOREIGN_PREFIXES = ("books.google.", "cse.google.", "news.google.")

#: An archive snapshot URL with the original address embedded in it.
_SNAPSHOT_RE = re.compile(
    r"^(?:https?:)?//(?:web\.archive\.org/web|archive\.(?:ph|is|today))/[\w.*-]+/(?=\S+\.)(.+)$",
    re.I,
)
_SCHEME_RE = re.compile(r"^(?:https?:)?/*(?:https?:/*)?", re.I)

#: Paths that are a site's front page rather than one of its sections, including
#: the front page of one language edition.
_HOMEPAGE_PATH_RE = re.compile(
    r"^(?:(?:(?:index|default|main|mainsite|home|accueil|site|html)(?:-eng?)?(?:[._]\w+)*"
    r"|(?:en|ja|jp|ko|kr|de|fr|es|it|pl|pt)(?:[-_][a-z]{2})?|[a-z]{2}-en|english|eng)(?:/|$))*$",
    re.I,
)

_HOST_IN_TEXT_RE = re.compile(r"(?<![\w@./-])(?:[a-z0-9-]+\.)+[a-z]{2,}(?![\w@/-])", re.I)

#: Link labels for something other than the source's current site.
_NOT_SITE_LABEL_RE = re.compile(
    r"archiv|back issue|discussion|jstor|worldcat|google books|\bindex\b|\bsearch\b|\bpdf\b"
    r"|\bissues?\b|\babout\b|\bhere\b|^\W*\d+\W*$",
    re.I,
)
#: Link labels that describe the link and so are not a source's name.
_GENERIC_LABEL_RE = re.compile(
    r"^\W*(?:(?:official |current )?website|site|online|link|url)\W*$", re.I
)
#: Table columns holding a link to the source itself.
_SITE_COLUMN_RE = re.compile(r"^(?:website|media|online access|url)\b", re.I)

_DISCUSSION_NS_RE = re.compile(
    r"^:?(?:WP|WT|Wikipedia|Wikipedia[ _]talk|User|User[ _]talk|Talk|Template|Template[ _]talk"
    r"|Special|Help|Category|File|Image)\s*:",
    re.I,
)
_PROJECT_PAGE_RE = re.compile(
    r"^['\s]*\[\[:?(?:Wikipedia|Wikipedia[ _]talk|User|User[ _]talk|Special|Help|Category):", re.I
)
_CITATION_LABEL_RE = re.compile(r"^\W*\d*\W*$")
_PROSE_RE = re.compile(
    r"\b(?:should|are|was|were|may|might|can|cannot|please|note that|such as|generally)\b", re.I
)
_MAX_NAME_WORDS = 10

#: Templates that render as one of their positional parameters.
_TEXT_TEMPLATES = {
    "ill": 0,
    "interlanguage link": 0,
    "auto link": 0,
    "nihongo": 0,
    "nowrap": 0,
    "small": 0,
    "lang": -1,
    "transliteration": -1,
}

#: Templates that stack their parameters as separate lines of a cell.
_LIST_TEMPLATES = {"ordered list", "bulleted list", "unbulleted list", "ubl", "plainlist"}

#: Names that rate only some of what a site publishes, as its other pages carry a
#: different rating. No domain or path can express that.
_PARTIAL_RATING_RE = re.compile(r"\bcontributors\b|\bmachine translated\b", re.I)

#: Editorial remarks in a ``(...)`` after a name.
_REMARK_RE = re.compile(r"(?:added|archived|last (?:updated|snapshot)|project discussion)\b", re.I)

#: Marks where a citation or bare link stood; text after it is not the name.
_CUT = "\0"


def parse_site_url(url: str) -> Optional[tuple[str, str]]:
    """Return ``(host, path)`` for a link to a source's own site, else ``None``.

    ``path`` is empty for a front page. Archive snapshots are unwrapped to the
    address they captured; other archive, catalogue and Wikipedia links, and
    text that is not a hostname with a real public suffix, give ``None``.
    """
    url = url.strip()
    snapshot = _SNAPSHOT_RE.match(url)
    if snapshot:
        url = snapshot.group(1)
    try:
        parts = urlsplit("//" + _SCHEME_RE.sub("", url, count=1))
        host = (parts.hostname or "").removeprefix("www.").rstrip(".")
    except ValueError:
        return None
    extracted = _EXTRACT(host)
    if not (extracted.domain and extracted.suffix) or re.search(r"[^a-z0-9.-]", host):
        return None
    if host.startswith(_FOREIGN_PREFIXES):
        return None
    if any(host == h or host.endswith("." + h) for h in _FOREIGN_HOSTS):
        return None
    path = parts.path.strip("/*")
    return host, "" if _HOMEPAGE_PATH_RE.match(path) else path


@dataclass
class _Rendered:
    """Plain text of some wikitext plus the ``(url, label)`` links inside it."""

    text: str = ""
    links: list[tuple[str, str]] = field(default_factory=list)


def _plain(text: object) -> str:
    """Return wikitext as plain text without markup."""
    return mwparserfromhell.parse(text).strip_code().strip()


def _render(wikitext: object) -> _Rendered:
    """Render the visible name text of ``wikitext`` and collect its site links.

    Footnotes and shortcuts disappear. Numbered discussion links, and site links
    whose label is not a name, leave a ``_CUT`` mark.
    """
    out = _Rendered()
    for node in mwparserfromhell.parse(wikitext).nodes:
        kind = type(node).__name__
        if kind == "Text":
            out.text += str(node)
        elif kind == "HTMLEntity":
            out.text += node.normalize()
        elif kind == "Wikilink":
            label = _plain(node.text) if node.text is not None else None
            if not _DISCUSSION_NS_RE.match(str(node.title).strip()):
                out.text += label or str(node.title).strip().lstrip(":")
            elif label and not _CITATION_LABEL_RE.match(label):
                out.text += label
            else:
                out.text += _CUT
        elif kind == "ExternalLink":
            label = _plain(node.title) if node.title is not None else ""
            out.links.append((str(node.url), label))
            is_name = label and not _GENERIC_LABEL_RE.match(label)
            out.text += label if is_name and not _CITATION_LABEL_RE.match(label) else _CUT
        elif kind == "Template":
            name = str(node.name).strip().lower()
            values = [str(p.value).strip() for p in node.params if str(p.name).strip().isdigit()]
            if name == "url" and values:
                out.links.append((values[0], _plain(values[1]) if len(values) > 1 else ""))
                out.text += _CUT
            elif name in _TEXT_TEMPLATES and values:
                out.text += _render(values[_TEXT_TEMPLATES[name]]).text
            elif name in _LIST_TEMPLATES:
                for inner in map(_render, values):
                    out.text += "\n" + inner.text
                    out.links += inner.links
            elif name == "--)":  # a ")" spaced for italics
                out.text += ")"
        elif kind == "Tag":
            tag = str(node.tag).strip().lower()
            if tag == "br":
                out.text += "\n"
            elif tag in ("code", "nowiki"):
                content = _plain(node.contents)
                if parse_site_url(content):
                    out.links.append((content, ""))
                    out.text += _CUT
                else:
                    out.text += content
            elif tag not in ("ref", "hr"):
                inner = _render(node.contents)
                # "li" is a "*" line inside a table cell.
                out.text += ("\n" if tag in ("li", "p", "div") else "") + inner.text
                out.links += inner.links
    return out


_PARENS_RE = re.compile(r"\([^()]*\)")


def _outside_parens(text: str) -> str:
    """Return ``text`` with parenthesised parts blanked out, keeping positions."""
    previous = None
    while previous != text:
        previous = text
        text = _PARENS_RE.sub(lambda m: " " * len(m.group()), text)
    return text


def _tidy_qualifier(match: re.Match[str]) -> str:
    """Drop hostnames and removed citations from one ``(...)`` qualifier."""
    kept = [
        item
        for part in re.split(r"[,;]", match.group(1).replace(_CUT, ""))
        if (item := part.strip())
        and not _HOST_IN_TEXT_RE.fullmatch(item)
        and not _REMARK_RE.match(item)
    ]
    return f"({', '.join(kept)})" if kept else ""


def _clean_name(text: str) -> str:
    """Reduce rendered text to the source's name."""
    text = re.sub(r"'{2,}", "", text)
    cut = re.search(f"[;{_CUT}]", _outside_parens(text))
    if cut and text[: cut.start()].strip():
        text = text[: cut.start()]
    text = re.sub(r"\(([^()]*)\)", _tidy_qualifier, text).replace(_CUT, "")
    return re.sub(r"\s+", " ", text).strip(" ,;:|/–—-")


def _site_links(
    links: Iterable[tuple[str, str]],
) -> tuple[List[str], List[str]]:
    """Return ``(domains, paths)`` for the links that lead to a source's own site.

    Snapshots count only when there is no live link. A path is dropped when its
    whole host is already listed.
    """
    live: list[tuple[str, str]] = []
    archived: list[tuple[str, str]] = []
    for url, label in links:
        site = parse_site_url(url)
        if site is None:
            continue
        if _SNAPSHOT_RE.match(url.strip()):
            archived.append(site)
        elif not _NOT_SITE_LABEL_RE.search(label):
            live.append(site)
    sites = list(dict.fromkeys(live or archived))
    domains = [host for host, path in sites if not path]
    paths = [f"{host}/{path}" for host, path in sites if path and host not in domains]
    return domains, paths


def _hosts_in_name(name: str) -> List[str]:
    """Return hostnames written out in a name, such as ``AntKids.com``."""
    sites = [parse_site_url(match) for match in _HOST_IN_TEXT_RE.findall(name)]
    return list(dict.fromkeys(site[0] for site in sites if site))


_NESTED_RES = (
    re.compile(r"<!--.*?-->", re.S),
    re.compile(r"<nowiki>.*?</nowiki>", re.S | re.I),
    re.compile(r"<ref\b[^>]*?/>|<ref\b[^>]*>.*?</ref>", re.S | re.I),
    re.compile(r"\{\{[^{}]*\}\}"),
    re.compile(r"\[\[[^\[\]]*\]\]"),
    re.compile(r"\[(?:https?:)?//[^\[\]\n]*\]", re.I),
)


def _mask(text: str, *extra: re.Pattern[str]) -> str:
    """Blank out templates, links, footnotes and comments, keeping positions.

    What is left are the characters that separate table cells or a name from its
    notes. Each blanked part ends in ``\\2`` so the text after it can be found.
    """
    previous = None
    while previous != text:
        previous = text
        for pattern in (*_NESTED_RES, *extra):
            text = pattern.sub(lambda m: "\1" * (len(m.group()) - 1) + "\2", text)
    return text


def _split_notes(text: str) -> tuple[str, str]:
    """Split a bullet into ``(name, notes)`` at the dash that separates them.

    A dash inside a name (``Nintendo-Master``, ``Valkiria - Arena Gier``) is not a
    separator: it needs a link or bracket before it, or a phrase after it.
    """
    masked = _mask(text, _PARENS_RE)
    for match in re.finditer(r"(?<=[\2'])\s*(?:--|[-–—])\s*|\s+(?:--|[-–—])\s+|—", masked):
        before = masked[: match.start()].rstrip()
        after = re.sub(r"[\1\2]+", " ", masked[match.end() :])
        if before and (before[-1] in "\2'" or len(after.split()) > 3):
            return text[: match.start()], text[match.end() :]
    return text, ""


def _parse_bullet(line: str, status: Optional[str]) -> Optional[SourceEntry]:
    """Return the source named by a bullet line, or ``None`` if it names none."""
    text = line.lstrip("*#").strip()
    if re.match(r"\{\{\s*cite\b", text, re.I) or _PROJECT_PAGE_RE.match(text):
        return None
    head, notes = _split_notes(text)
    rendered = _render(head)
    name = _clean_name(rendered.text)
    links = rendered.links
    names_link = bool(links) and re.match(r"['\s]*\[(?!\[)", text) is not None
    if names_link:
        links = [(links[0][0], ""), *links[1:]]  # its label is the source's name
    domains, paths = _site_links(links)

    inverted = re.match(r"^([^,()]+), The\b(.*)$", name)
    if inverted:
        name = f"The {inverted.group(1)}{inverted.group(2)}"
    elif re.match(r"['\s]*\[\[", text):
        # An entry that opens with its own link may trail off into a remark after
        # a comma. Without one, commas mark a sentence about sources in general.
        remark = _mask(head, _PARENS_RE).find(",")
        if remark > 0:
            name = _clean_name(_render(head[:remark]).text)
    elif names_link:
        # Text after a labelled external link describes it.
        name = _clean_name(rendered.links[0][1])
    bare = _outside_parens(name)
    if _PROSE_RE.search(bare) or len(bare.split()) > _MAX_NAME_WORDS:
        return None

    if not name:
        # A bare URL is its own name.
        if not (domains or paths):
            return None
        name = (domains or paths)[0].partition("/")[0]
    if not (domains or paths):
        domains = _hosts_in_name(_plain(head))
    if _PARTIAL_RATING_RE.search(name):
        domains, paths = [], []
    return SourceEntry(
        source_name=name,
        reliability_status=status,
        notes=_plain(notes),
        domains=domains,
        paths=paths,
    )


@dataclass
class _Row:
    """One table row: its ``class`` attribute text and its raw cells."""

    attributes: str
    cells: List[str] = field(default_factory=list)
    is_header: bool = True
    #: True when the first column is filled by a cell spanning down from above.
    continues_name: bool = False


_CELL_ATTRIBUTES_RE = re.compile(r"^\s*(?:[\w-]+\s*=\s*(?:\"[^\"]*\"|[^\s|]+)\s*)+\|(?!\|)")
_CELL_START_RE = re.compile(r"^[ \t]*([|!])|(\|\||!!)", re.M)


def _split_table(table_text: str) -> List[_Row]:
    """Split a wikitext table into rows and cells.

    Works line by line because the pages contain rows with unbalanced markup,
    which make a full parser swallow every row that follows.
    """
    rows: List[_Row] = []
    masked = _mask(table_text)
    starts = [m for m in re.finditer(r"^[ \t]*\|-+", masked, re.M)]
    # Content before the first "|-" is an implicit row (after "{|" and "|+").
    first_line_end = masked.find("\n") + 1
    spans = [(first_line_end, first_line_end)] + [(m.start(), m.end()) for m in starts]
    spanned = 0
    for index, (_, begin) in enumerate(spans):
        end = spans[index + 1][0] if index + 1 < len(spans) else len(masked)
        chunk, chunk_mask = table_text[begin:end], masked[begin:end]
        attributes = "" if index == 0 else chunk.partition("\n")[0]
        row = _Row(attributes)
        bounds: List[tuple[int, int, bool]] = []
        header_line = False
        for match in _CELL_START_RE.finditer(chunk_mask):
            if match.group(1):
                header_line = match.group(1) == "!"
                if chunk_mask[match.end() : match.end() + 1] in ("+", "}"):
                    bounds.append((match.start(), -1, True))
                    continue
            elif match.group(2) == "!!" and not header_line:
                continue
            bounds.append((match.start(), match.end(), header_line and match.group() != "||"))
        for i, (_, cell_start, header) in enumerate(bounds):
            if cell_start < 0:
                continue
            stop = bounds[i + 1][0] if i + 1 < len(bounds) else len(chunk)
            cell = chunk[cell_start:stop]
            prefix = _CELL_ATTRIBUTES_RE.match(cell)
            if not row.cells:
                row.continues_name = spanned > 0
                rowspan = re.search(r"rowspan\s*=\s*\"?(\d+)", prefix.group() if prefix else "")
                spanned = spanned - 1 if spanned else int(rowspan.group(1)) - 1 if rowspan else 0
            row.cells.append(cell[prefix.end() :] if prefix else cell)
            row.is_header = row.is_header and header
        if row.cells:
            rows.append(row)
    return rows


_ROW_CLASS_STATUS = (("ko-rel", "gr"), ("ko-unrel", "gu"), ("ko-nocon", "nc"), ("ko-b", "d"))


def _row_domains(row: _Row, site_columns: Iterable[int]) -> tuple[List[str], List[str]]:
    """Return ``(domains, paths)`` for a table row's source.

    Reads the name cell and the website column, plus a ``{{WP:RSPUSES}}`` list.
    Only when those give nothing does it use the ``linksearch`` value that the
    video games page keeps for finding citations, then a hostname in the name.
    """
    # In the name cell a label is the source's name, not a description of the link.
    links = [(url, "") for url, _ in _render(row.cells[0]).links]
    for i in site_columns:
        if i < len(row.cells):
            links += _render(row.cells[i]).links
    if any("usurped" in cell for cell in row.cells):
        return [], []  # the address now belongs to someone else
    domains, paths = _site_links(links)
    used_domains, used_paths = parse_uses("".join(row.cells))
    domains = list(dict.fromkeys(domains + [d for d in used_domains if parse_site_url(d)]))
    paths = [p for p in dict.fromkeys(paths + used_paths) if p.partition("/")[0] not in domains]
    if domains or paths:
        return domains, paths
    searches = re.findall(r"\|\s*linksearch\s*=\s*([^|{}\s]+)", "".join(row.cells))
    domains, paths = _site_links((value, "") for value in searches)
    if not (domains or paths):
        domains = _hosts_in_name(_render(row.cells[0]).text)
    return domains, paths


def _parse_table(table_text: str, status: Optional[str]) -> List[SourceEntry]:
    """Return entries extracted from a wikitext table."""

    result: List[SourceEntry] = []
    site_columns: List[int] = []
    for row in _split_table(table_text):
        if row.is_header and len(row.cells) > 1:
            site_columns = site_columns or [
                i for i, cell in enumerate(row.cells) if i and _SITE_COLUMN_RE.match(_plain(cell))
            ]
            continue
        if row.continues_name:
            continue
        rendered = _render(row.cells[0].strip())
        name = _clean_name(rendered.text.strip().partition("\n")[0].partition(" - (")[0])
        if not name:
            continue
        domains, paths = _row_domains(row, site_columns)
        if _PARTIAL_RATING_RE.search(name):
            domains, paths = [], []
        row_status = status
        if row_status is None:
            row_status = next((s for c, s in _ROW_CLASS_STATUS if c in row.attributes), None)
        result.append(
            SourceEntry(
                source_name=name,
                reliability_status=row_status,
                notes=_plain(row.cells[-1]) if len(row.cells) > 1 else "",
                domains=domains,
                paths=paths,
            )
        )
    return result


def parse_page(wikitext: str) -> List[SourceEntry]:
    """Parse reliability tables and bullet/numbered lists from wikitext."""

    entries: List[SourceEntry] = []
    current_status: Optional[str] = None
    skipped_level = 0  # heading level of the skipped section we are inside, if any

    lines = iter(re.sub(r"<!--.*?-->", "", wikitext, flags=re.S).splitlines())
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("="):
            heading = _plain(stripped)
            level = len(stripped) - len(stripped.lstrip("="))
            if not skipped_level or level <= skipped_level:
                skipped_level = level if _SKIPPED_HEADING_RE.match(heading) else 0
            status = _status_from_heading(heading)
            if status is not None:
                current_status = status or None
            elif level <= 2:
                # An unrecognized top-level section ("Situational",
                # "See also", "Notes") starts new content that the prior
                # section's status does not describe — reset rather than
                # inherit, so its entries land unmapped instead of
                # mislabeled. Deeper subsections keep inheriting: they
                # subdivide the status section that contains them.
                current_status = None
            continue

        if stripped.startswith("{|"):
            table_lines = [line]
            for next_line in lines:
                if re.match(r"\s*\|\}(?!\})", next_line):
                    break
                table_lines.append(next_line)
            if not skipped_level:
                entries.extend(_parse_table("\n".join(table_lines), current_status))
            continue

        # Nested bullets comment on the source above them.
        if not skipped_level and re.match(r"[*#](?![*#:;])", stripped):
            entry = _parse_bullet(stripped, current_status)
            if entry:
                entries.append(entry)

    return entries


def fetch_all() -> List[SourceEntry]:
    """Download and parse all configured WikiProject pages."""
    entries: List[SourceEntry] = []
    for title in PAGES:
        text = fetch_page(title)
        entries.extend(parse_page(text))
    return entries


def save_to_json(entries: List[SourceEntry], path: str) -> None:
    """Write entries to a JSON file."""
    with open(path, "w", encoding="utf-8") as fh:
        json.dump([asdict(e) for e in entries], fh, ensure_ascii=False, indent=2)


def main() -> None:
    """Fetch WikiProject tables and output JSON and CSV files."""
    entries = fetch_all()
    print(f"Fetched {len(entries)} sources")
    save_to_json(entries, "wikiproject_sources.json")
    save_to_csv(entries, "wikiproject_sources.csv")


if __name__ == "__main__":
    main()
