import csv
import sys
from pathlib import Path
from typing import Any

import pytest
import requests
from scripts.common import HEADERS

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.fetch_perennial_sources import SourceEntry
from scripts.fetch_wikiproject_sources import (
    fetch_page,
    parse_page,
    parse_site_url,
    save_to_csv,
)


def test_fetch_page(monkeypatch: Any) -> None:
    """Ensure page is requested with the correct headers."""

    def fake_get(url: str, params: Any | None = None, timeout: int = 30, headers: dict | None = None) -> Any:
        assert headers == HEADERS

        class Response:
            status_code = 200

            def raise_for_status(self) -> None:
                pass

            def json(self) -> dict:
                return {"query": {"pages": {"1": {"revisions": [{"*": "text"}]}}}}

        return Response()

    monkeypatch.setattr(requests, "get", fake_get)

    result = fetch_page("Dummy")
    assert result == "text"


def test_parse_page_extracts_entries() -> None:
    wikitext = (
        "==Reliable sources==\n"
        "===Generally reliable===\n"
        "{| class=\"wikitable\"\n"
        "|-\n! Name !! Notes\n"
        "|-\n| [[Foo News]] || Some ''notes''\n"
        "|}\n"
    )

    entries = parse_page(wikitext)
    assert len(entries) == 1
    entry = entries[0]
    assert entry.source_name == "Foo News"
    assert entry.reliability_status == "gr"
    assert entry.notes == "Some notes"


def test_parse_page_handles_row_headers() -> None:
    """Rows starting with ``th`` cells should not be skipped."""

    wikitext = (
        "==Unreliable sources==\n"
        "{| class=\"wikitable\"\n"
        "|-\n! Name !! Notes\n"
        "|-\n! [[Bad Source]] || Some ''notes''\n"
        "|}\n"
    )

    entries = parse_page(wikitext)
    assert len(entries) == 1
    entry = entries[0]
    assert entry.source_name == "Bad Source"
    assert entry.reliability_status == "gu"


def test_parse_page_extracts_bullet_entries() -> None:
    wikitext = (
        "==Reliable sources==\n"
        "===Generally reliable===\n"
        "* [[Foo Site]] \u2013 Example notes\n"
    )

    entries = parse_page(wikitext)
    assert len(entries) == 1
    entry = entries[0]
    assert entry.source_name == "Foo Site"
    assert entry.reliability_status == "gr"
    assert entry.notes == "Example notes"


def test_parse_page_handles_numbered_lists() -> None:
    wikitext = (
        "==Unreliable sources==\n"
        "# [[Bad Site]] - info\n"
    )

    entries = parse_page(wikitext)
    assert len(entries) == 1
    entry = entries[0]
    assert entry.source_name == "Bad Site"
    assert entry.reliability_status == "gu"


def test_parse_page_extracts_table_entries_with_discussion_last_cell() -> None:
    """Anime and manga's reliable-sources table keeps a discussion-link last cell as notes."""

    wikitext = (
        "==Reliable==\n"
        "===General===\n"
        "{| class=\"wikitable sortable\"\n"
        "|-\n! Source !! Owner !! Description !! Evidence !! Usable content !! Discussion(s)\n"
        "|-\n| [https://example.com/ Example Site] || Jane Doe || A review site."
        " || Cited elsewhere. || style=\"text-align: center;\"| Reviews"
        " || Project: [[Talk:Example#Example Site|1]]\n"
        "|}\n"
    )

    entries = parse_page(wikitext)
    assert len(entries) == 1
    entry = entries[0]
    assert entry.source_name == "Example Site"
    assert entry.reliability_status == "gr"
    assert "Project" in entry.notes


def test_parse_page_extracts_unreliable_bullet_entries_without_dash() -> None:
    """Anime and manga's Unreliable bullets often have no dash separator."""

    wikitext = (
        "==Unreliable==\n"
        "* Animetric (<code>www.animetric.com</code>) [https://www.animetric.com]"
        " Self-published website by a person who is not a vetted industry expert\n"
    )

    entries = parse_page(wikitext)
    assert len(entries) == 1
    entry = entries[0]
    assert "Animetric" in entry.source_name
    assert entry.reliability_status == "gu"


def test_parse_page_undetermined_heading_resets_inherited_status() -> None:
    """Board and table games' 'Undetermined' section must not inherit prior status."""

    wikitext = (
        "==Unreliable==\n"
        "* [[BoardGameGeek]] - User-based content.\n"
        "==Undetermined==\n"
        "* Di6dent\n"
        "* GameFan\n"
    )

    entries = parse_page(wikitext)
    assert len(entries) == 3
    assert entries[0].source_name == "BoardGameGeek"
    assert entries[0].reliability_status == "gu"
    assert entries[1].source_name == "Di6dent"
    assert entries[1].reliability_status is None
    assert entries[2].source_name == "GameFan"
    assert entries[2].reliability_status is None


def test_parse_page_situational_table_leaves_status_unmapped() -> None:
    """Board and table games' Situational table has no gr/gu/nc/d/m mapping.

    Reproduces the real page order — a 'Reliable Sources' section precedes
    'Situational' — so the Situational entries must not inherit ``gr``.
    """

    wikitext = (
        "==Reliable Sources==\n"
        "* [[Ars Technica]] - Staff reviews.\n"
        "==Situational ==\n"
        "{| class=\"wikitable sortable\"\n"
        "|-\n! Name !! Notes\n"
        "|-\n| [[Comic Book Resources]] || Marginally reliable to unreliable.\n"
        "|}\n"
    )

    entries = parse_page(wikitext)
    assert len(entries) == 2
    assert entries[0].source_name == "Ars Technica"
    assert entries[0].reliability_status == "gr"
    assert entries[1].source_name == "Comic Book Resources"
    assert entries[1].reliability_status is None


def test_parse_page_trailing_sections_do_not_inherit_status() -> None:
    """'See also'/'Notes' sections must not inherit the prior section's status."""

    wikitext = (
        "==Unreliable==\n"
        "* [[Fandom]] - User-generated.\n"
        "==See also==\n"
        "* [[List of professional wrestling websites]]\n"
    )

    entries = parse_page(wikitext)
    assert len(entries) == 2
    assert entries[0].reliability_status == "gu"
    assert entries[1].reliability_status is None


def test_parse_page_subsection_headings_keep_inherited_status() -> None:
    """Subsections (=== ===) subdivide a status section and keep its status."""

    wikitext = (
        "==Generally reliable==\n"
        "===Print magazines===\n"
        "* [[Edge (magazine)]] - Staff reviews.\n"
    )

    entries = parse_page(wikitext)
    assert len(entries) == 1
    assert entries[0].reliability_status == "gr"


def test_parse_page_handles_columns_list_wrapped_bullets() -> None:
    """Bullet lists wrapped in a {{columns-list}} template still parse per line."""

    wikitext = (
        "==Unreliable or questionable sources==\n"
        "{{columns-list|colwidth=22em|\n"
        "* ''101dogbreeds.com'' [https://101dogbreeds.com]\n"
        "* ''allthingsdogs.com'' [https://allthingsdogs.com]\n"
        "}}\n"
    )

    entries = parse_page(wikitext)
    assert len(entries) == 2
    assert entries[0].reliability_status == "gu"
    assert "101dogbreeds.com" in entries[0].source_name
    assert entries[1].reliability_status == "gu"
    assert "allthingsdogs.com" in entries[1].source_name


def test_parse_page_nba_wikilinked_status_headings() -> None:
    """WikiProject NBA uses piped wikilinks in its status headings."""

    wikitext = (
        "==[[WP:GREL|Generally reliable]]==\n"
        "===Websites===\n"
        "*https://www.espn.com ([[Wikipedia:Reliable sources/Noticeboard/Archive 318#ESPN|1]])\n"
        "==[[WP:MREL|No consensus, unclear, or additional considerations apply]]==\n"
        "*[[ClutchPoints]] ([[Wikipedia:Reliable sources/Noticeboard/Archive 436#ClutchPoints|1]])\n"
        "==[[WP:GUNREL|Generally unreliable]]==\n"
        "*[[Bleacher Report]] ([[Wikipedia:Reliable sources/Noticeboard/Archive 91#Bleacher Report|1]])\n"
    )

    entries = parse_page(wikitext)
    assert len(entries) == 3
    assert entries[0].reliability_status == "gr"
    assert "espn.com" in entries[0].source_name
    assert entries[1].reliability_status == "nc"
    assert "ClutchPoints" in entries[1].source_name
    assert entries[2].reliability_status == "gu"
    assert "Bleacher Report" in entries[2].source_name


def test_parse_page_class_based_status() -> None:
    """Rows with reliability class attributes should set the status."""

    wikitext = (
        "{| class=\"wikitable\"\n"
        "|- class=\"ko-unrel\"\n"
        "| [[Foo Source]] || Some notes\n"
        "|}\n"
    )

    entries = parse_page(wikitext)
    assert len(entries) == 1
    entry = entries[0]
    assert entry.source_name == "Foo Source"
    assert entry.reliability_status == "gu"
    assert entry.notes == "Some notes"



# --- names and domains, using excerpts from the live pages -----------------------


def _bullet(line: str, heading: str = "Unreliable") -> list[SourceEntry]:
    """Parse one bullet line under a rated heading."""
    return parse_page(f"=={heading}==\n{line}\n")


def _summary(entries: list[SourceEntry]) -> list[tuple[str, list[str], list[str]]]:
    return [(e.source_name, e.domains, e.paths) for e in entries]


@pytest.mark.parametrize(
    ("line", "name"),
    [
        ("*    AppAdvice [[WT:VG/S/A20#App Advice|1]]", "AppAdvice"),
        (
            "*    Nintendo Everything [[WT:VG/S/A10#Nintendo Everything|1]],"
            " [[WT:WikiProject Video games/Archive 104#NE|2]], {{rsnl|228|Nintendo Everything|3}}",
            "Nintendo Everything",
        ),
        (
            "*EssentiallySports ([[Wikipedia talk:WikiProject Video games/Sources/Archive 29#E|1]],"
            " [[Wikipedia:Reliable sources/Noticeboard/Archive 471#EssentiallySports|2]])",
            "EssentiallySports",
        ),
        (
            "*    Gry PC (Poland) [[WT:VG/S/A6#Proposal: pl.wiki VG RS Transclusion|1]],"
            " {{Cross-wiki language oldid|wikipedia|pl|36673252|Wikiprojekt:Gry komputerowe/Źródła|2}}",
            "Gry PC (Poland)",
        ),
        (
            "*    Wikipedia [[WP:CIRCULAR|1]], [[WP:Reliable sources/Noticeboard/Archive 107"
            "#References to non-English wikipedias|2]]",
            "Wikipedia",
        ),
        ("*    System 16 [[WT:VG/S/A5#System 16|1]]", "System 16"),
        ("*    17173 [[WT:VG/S/A34#17173|1]]", "17173"),
        ("*    Armchair Empire, The [[WT:VG/S/A1#Some more sites|2]]", "The Armchair Empire"),
        ("*    Nintendo-Master [[WT:VG/S/A9#Nintendo-Master|1]]", "Nintendo-Master"),
        (
            "*    Valkiria - Arena Gier (Poland) [[WT:VG/S/A6#Proposal|1]]",
            "Valkiria - Arena Gier (Poland)",
        ),
        (
            "* {{shortcut|WP:MYANIMELIST}} [[MyAnimeList]] (MAL; <code>www.myanimelist.net</code>)"
            "{{anchor|My Anime List}} [https://www.myanimelist.net/] - User submitted.",
            "MyAnimeList (MAL)",
        ),
        ("*[[WP:IMDB|IMDb]]<ref name=\"RSP\"/>", "IMDb"),
        (
            "*[[Sports Illustrated]] before June 2019, except FanNation (now On SI) pages,"
            " which are [[WP:UGC|user-generated]] ([[WP:RSPSI]])",
            "Sports Illustrated before June 2019",
        ),
    ],
)
def test_should_clean_name_when_bullet_carries_discussion_links(line: str, name: str) -> None:
    assert [e.source_name for e in _bullet(line)] == [name]


@pytest.mark.parametrize(
    "line",
    [
        "*Per [[WP:USERG|Wikipedia's guideline on user-generated sources]], websites with"
        " user-generated content are generally unacceptable as sources. This may include sites"
        " such as [[Fandom (website)|Fandom]] and 45cat.com.",
        "*Online retailers such as [[iTunes]] and [[Amazon (company)|Amazon]] should also be"
        " [[WP:AFFILIATE|avoided]].",
        "*AllMusic's summary should be avoided. {{Crossref|(See [[WP:ALLMUSIC]])}}",
        "*Newspapers, periodicals, journals, and other online and print media publications"
        " often include coverage of music and its performers, and recordings.",
        "* {{cite book|title=Contemporary Musicians|publisher=[[Gale Group]]}}",
        "*{{cite book",
        "*[[User:BOZ/Ares Magazine|''Ares'' collection]] (via User:BOZ)",
        "* [[Wikipedia:WikiProject Albums/Article body]]",
        "** From mid-2023 to present, ''Comic Book Resources'' is considered unreliable.",
    ],
)
def test_should_drop_bullet_when_it_is_not_a_source(line: str) -> None:
    assert _bullet(line) == []


@pytest.mark.parametrize(
    "heading", ["Finding reliable sources", "Locating reliable sources"]
)
def test_should_not_rate_bullet_when_under_a_how_to_heading(heading: str) -> None:
    wikitext = f"=={heading}==\n* '''The Internet.''' Often looked at first.\n* Foo Site\n"
    assert all(e.reliability_status is None for e in parse_page(wikitext))


def test_should_rate_as_marginal_when_heading_says_limited() -> None:
    """Wrestling's 'Limited reliable sources' are 'use with caution', not reliable."""
    entries = _bullet("* 411mania", heading="Limited reliable sources")
    assert [e.reliability_status for e in entries] == ["m"]


def test_should_skip_section_when_it_lists_people_or_books() -> None:
    wikitext = (
        "==Reliable==\n"
        "=====Individuals=====\n"
        "* {{auto link|Mike Toole}}, columnist for Anime News Network\n"
        "===Printed Sources===\n"
        "*[https://archive.org/details/x Total Basketball]\n"
        "===Japanese===\n"
        "* [https://mantan-web.jp/ Mantan Web] - News and sales numbers\n"
    )
    assert _summary(parse_page(wikitext)) == [("Mantan Web", ["mantan-web.jp"], [])]


def test_should_ignore_source_when_inside_an_html_comment() -> None:
    wikitext = "==Unreliable==\n* Foo\n<!-- * Bar\n* Baz -->\n* Qux\n"
    assert [e.source_name for e in parse_page(wikitext)] == ["Foo", "Qux"]


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("*https://www.denverpost.com", ("denverpost.com", ["denverpost.com"], [])),
        (
            "*https://theathletic.com {{subscription required}} ([[Wikipedia:Reliable"
            " sources/Noticeboard/Archive 432#The Athletic|1]])",
            ("theathletic.com", ["theathletic.com"], []),
        ),
        (
            "*https://celticswire.usatoday.com/category/news/",
            ("celticswire.usatoday.com", [], ["celticswire.usatoday.com/category/news"]),
        ),
        ("*[https://www.pwmania.com/ PWMania]", ("PWMania", ["pwmania.com"], [])),
        (
            "*[http://forbes.com Forbes.com]<ref>Listed at [[Wikipedia:Potentially unreliable"
            " sources]]. [https://en.wikipedia.org/wiki/X See here].</ref>",
            ("Forbes.com", ["forbes.com"], []),
        ),
        (
            "*[https://www.republicworld.com/sports-news/wwe-news Republic TV / Republic World]"
            "<ref name=\"RSP\"/>",
            ("Republic TV / Republic World", [], ["republicworld.com/sports-news/wwe-news"]),
        ),
        (
            "* Jedisjeux (<code>https://www.jedisjeux.net/</code>) [https://www.jedisjeux.net/] -"
            " No information on editorial policies.",
            ("Jedisjeux", ["jedisjeux.net"], []),
        ),
        (
            "* Board Game Quest (<code>https://www.boardgamequest.com//</code>)"
            " [https://https://www.boardgamequest.com//] - Self-published source.",
            ("Board Game Quest", ["boardgamequest.com"], []),
        ),
        (
            "* Anime Maru: (<code>www.animemaru.com</code>) [https://www.animemaru.com/] -"
            " Self-proclaimed fake news website:  [https://www.example.com/about/]",
            ("Anime Maru", ["animemaru.com"], []),
        ),
        (
            "* [[Fandom (website)|Fandom]] (<code>www.fandom.com</code>) [https://www.fandom.com/];"
            " formerly Wikia (<code>www.wikia.com</code>) [https://www.wikia.com/] - User edited.",
            ("Fandom", ["fandom.com", "wikia.com"], []),
        ),
        (
            "* [[Oricon]] ([https://www.oricon.co.jp/ website]) - Japanese news site.",
            ("Oricon", ["oricon.co.jp"], []),
        ),
        ("*    AntKids.com [[WT:VG/S/A14#AntKids.com|1]]", ("AntKids.com", ["antkids.com"], [])),
        (
            "*    GLITCHED.online / GLITCHED.africa [[WT:VG/S/A24#GLITCHED.online|1]]",
            ("GLITCHED.online / GLITCHED.africa", ["glitched.online", "glitched.africa"], []),
        ),
        (
            "*    [[Angry Video Game Nerd]] (AVGN, cinemassacre.com) [[WT:VG/S/A5#A|1]]",
            ("Angry Video Game Nerd (AVGN)", ["cinemassacre.com"], []),
        ),
        (
            "* [[Wikipedia]] (<code>www.wikipedia.org</code>) [https://www.wikipedia.org/] - Mirrors.",
            ("Wikipedia", [], []),
        ),
        ("*    Decibel [[WT:VG/S/A2#Decibel|1]]", ("Decibel", [], [])),
        (
            "* [https://www.paulgravett.com/ Paul Gravett: Comics, Graphic Novels, Manga] -"
            " [[Paul Gravett]]'s website.",
            ("Paul Gravett: Comics, Graphic Novels, Manga", ["paulgravett.com"], []),
        ),
        (
            "* [https://ranking.oricon.co.jp/ Rankings] Oricon-run list for album rankings.",
            ("Rankings", ["ranking.oricon.co.jp"], []),
        ),
        # Only contributor articles are rated, so forbes.com as a whole is not.
        ("*[[Forbes.com]] contributors ([[WP:FORBESCON]])", ("Forbes.com contributors", [], [])),
    ],
)
def test_should_extract_domains_when_bullet_links_a_site(
    line: str, expected: tuple[str, list[str], list[str]]
) -> None:
    assert _summary(_bullet(line)) == [expected]


def test_should_split_rows_when_name_cell_has_unbalanced_markup() -> None:
    """The live iXBT row never closes its italics, which swallowed the next rows."""
    wikitext = (
        "==[[WP:GREL|Reliable sources]]==\n"
        "{| class=\"wikitable\"\n"
        "|-\n  ! scope=\"col\" | Name\n  ! scope=\"col\" | Media\n  ! scope=\"col\" | Dates\n"
        "|- id=\"iXBT Games\"\n"
        "| ''[[:ru:iXBT Games|iXBT Games]]\n"
        "  | [https://ixbt.games/ online]\n"
        "  | 2007–\n"
        "|- id=\"Jeuxvideo\"\n"
        "  | ''[[Jeuxvideo.com]]''\n"
        "  | [https://www.jeuxvideo.com online]\n"
        "  | 1997–\n"
        "|}\n"
    )
    assert _summary(parse_page(wikitext)) == [
        ("iXBT Games", ["ixbt.games"], []),
        ("Jeuxvideo.com", ["jeuxvideo.com"], []),
    ]


def test_should_skip_continuation_row_when_name_cell_spans_rows() -> None:
    wikitext = (
        "==Reliable sources==\n"
        "{| class=\"wikitable\"\n"
        "|-\n! Name\n! Media\n! Dates\n"
        "|- id=\"Polygon\"\n"
        "  |rowspan=\"2\"| ''[[Polygon (website)|Polygon]]''\n"
        "  |rowspan=\"2\"| [https://polygon.com/ online]\n"
        "  | 2012–April 2025\n"
        "|-\n"
        "  | May 2025–\n"
        "|}\n"
    )
    assert _summary(parse_page(wikitext)) == [("Polygon", ["polygon.com"], [])]


def test_should_read_name_cell_and_uses_column_when_page_is_korea() -> None:
    wikitext = (
        "==Sources==\n"
        "{| class=\"wikitable\"\n"
        "! scope=\"col\" rowspan=\"2\" | Source\n! scope=\"col\" colspan=\"2\" | Discussions\n"
        "! scope=\"col\" rowspan=\"2\" | Use\n"
        "|-\n! scope=\"col\" | List\n! scope=\"col\" | Summary\n"
        "|- class=\"ko-unrel\"\n"
        "| [[Blogger (service)|Blogger]]{{WP:KORSSHORTCUT|WP:X}}\n* {{URL|blogger.com}}\n"
        "| [[Wikipedia:Reliable sources/Perennial sources|RSP]]\n"
        "| {{Main|WP:BLOGGER}}\n"
        "| {{WP:RSPUSES|blogger.com|blogspot.com}}\n"
        "|- class=\"ko-b\"\n"
        "| AsianWiki\n* <nowiki>asianwiki.com</nowiki>\n|\n| Appears to be user generated.\n| —\n"
        "|}\n"
    )
    entries = parse_page(wikitext)
    assert _summary(entries) == [
        ("Blogger", ["blogger.com", "blogspot.com"], []),
        ("AsianWiki", ["asianwiki.com"], []),
    ]
    assert [e.reliability_status for e in entries] == ["gu", "d"]


def test_should_read_every_site_when_cell_uses_a_list_template() -> None:
    wikitext = (
        '{| class="wikitable"\n! Source\n! Use\n|- class="ko-unrel"\n'
        "| [[Naver]] user-generated content platforms\n"
        "{{Ordered list|Naver Blog{{WP:KORSSHORTCUT|WP:NAVERBLOG}}"
        "{{bulleted list|{{URL|blog.naver.com}}}}|Naver Cafe{{bulleted list|{{URL|cafe.naver.com}}}}}}\n"
        "| {{WP:RSPUSES|blog.naver.com}}\n|}\n"
    )
    assert _summary(parse_page(wikitext)) == [
        ("Naver user-generated content platforms", ["blog.naver.com", "cafe.naver.com"], [])
    ]


def test_should_leave_domain_empty_when_site_was_usurped() -> None:
    wikitext = (
        "==Reliable==\n"
        '{| class="wikitable"\n! Publication\n! Website\n'
        "|-\n| ''[[7ball]]''\n| {{url|7ball.com}} ([https://web.archive.org/web/20010405000838/"
        "http://www.7ball.com:80/ 2000 is the last archived version] before the domain was usurped)\n|}\n"
    )
    assert _summary(parse_page(wikitext)) == [("7ball", [], [])]


def test_should_ignore_other_columns_when_table_has_a_website_column() -> None:
    """Back-issue archives, discussion links and citations are not the source's site."""
    wikitext = (
        "==Reliable sources==\n"
        "{| class=\"wikitable\"\n"
        "! scope=\"col\"| Publication\n! scope=\"col\"| Country\n"
        "! scope=\"col\"| Website/Archives\n! scope=\"col\"| Discussions/Limitations\n"
        "|-\n"
        "!scope=\"row\"| ''[[Decibel (magazine)|Decibel]]''\n"
        "| US\n"
        "| {{url|decibelmagazine.com|Website}}, [https://books.google.com/books?id=x Archives]\n"
        "| Cited by [https://www.nytimes.com/2020/01/01/x.html The Times]\n"
        "|}\n"
    )
    assert _summary(parse_page(wikitext)) == [("Decibel", ["decibelmagazine.com"], [])]


def test_should_keep_link_when_the_source_name_looks_like_an_archive_label() -> None:
    wikitext = (
        "==Reliable==\n* [https://www.progarchives.com/ Prog Archives] - Reviews\n"
        '{| class="wikitable"\n! Source\n! Owner\n'
        "|-\n| [https://www.readaboutcomics.com/ Read About Comics]\n| Greg McElhatton\n|}\n"
    )
    assert _summary(parse_page(wikitext)) == [
        ("Prog Archives", ["progarchives.com"], []),
        ("Read About Comics", ["readaboutcomics.com"], []),
    ]


def test_should_use_linksearch_only_when_row_has_no_site_link() -> None:
    wikitext = (
        "==Reliable sources==\n"
        "{| class=\"wikitable\"\n"
        "! Name\n! Media\n! Quick links\n"
        "|-\n| [[Foo (magazine)|Foo]]\n| print\n"
        "| {{find video game sources short|Foo|linksearch=www.foomag.com}}\n"
        "|-\n| ''[[Ars Technica]]''\n| [https://arstechnica.com/gaming/ online]\n"
        "| {{find video game sources short|Ars Technica|linksearch=arstechnica.com}}\n"
        "|-\n| ''[[Aftermath (website)|Aftermath]]''\n| online\n"
        "| {{find video game sources short|Aftermath|linksearch=Aftermath }}\n"
        "|}\n"
    )
    assert _summary(parse_page(wikitext)) == [
        ("Foo", ["foomag.com"], []),
        ("Ars Technica", [], ["arstechnica.com/gaming"]),
        ("Aftermath", [], []),
    ]


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://www.example.com", ("example.com", "")),
        ("//www.example.com/index.html", ("example.com", "")),
        ("https:///www.anime-planet.com", ("anime-planet.com", "")),
        ("http://world.kbs.co.kr?lang=e", ("world.kbs.co.kr", "")),
        ("https://automaton-media.com/en/", ("automaton-media.com", "")),
        ("https://prowrestling.net/site/", ("prowrestling.net", "")),
        ("https://www.redbull.com/us-en/", ("redbull.com", "")),
        ("https://history.go.kr/en/main/main.do", ("history.go.kr", "")),
        ("http://www.agpc.org/index.php/publications", ("agpc.org", "index.php/publications")),
        ("http://www.rocknfolk.com/site/accueil.php", ("rocknfolk.com", "")),
        ("www.orchestra-magazine.com/index-eng.html", ("orchestra-magazine.com", "")),
        ("https://atarihq.com/mainsite/", ("atarihq.com", "")),
        ("https://example.com/home-video", ("example.com", "home-video")),
        ("https://secondhandsongs.com/page/FAQ", ("secondhandsongs.com", "page/FAQ")),
        ("https://en.as.com/meristation/", ("en.as.com", "meristation")),
        (
            "https://web.archive.org/web/20201123160504/https://www.alternativeaddiction.com/",
            ("alternativeaddiction.com", ""),
        ),
        ("https://archive.ph/2015.08.01-201831/http://absolutepunk.net/", ("absolutepunk.net", "")),
        ("https://archive.org/details/foo", None),
        ("https://en.wikipedia.org/wiki/Foo", None),
        ("https://books.google.com/books?id=1", None),
        ("Aftermath", None),
        ("Game.EXE", None),
    ],
)
def test_should_split_host_and_path_when_parsing_a_site_url(
    url: str, expected: tuple[str, str] | None
) -> None:
    assert parse_site_url(url) == expected


def test_should_write_domains_and_paths_when_saving_csv(tmp_path: Path) -> None:
    out = tmp_path / "wikiproject.csv"
    save_to_csv([SourceEntry("Foo", "gr", "n", ["foo.com", "foo.org"], ["bar.com/x"])], str(out))
    with out.open(newline="", encoding="utf-8") as fh:
        row = next(csv.DictReader(fh))
    assert row["domains"] == "foo.com foo.org"
    assert row["paths"] == "bar.com/x"
