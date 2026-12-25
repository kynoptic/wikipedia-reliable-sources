# Changelog

All notable user-facing changes to this project are documented here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and each version is its release date (`YYYY.M.D`), starting after 0.1.0.
Engineering-facing changes live in [DEVLOG.md](DEVLOG.md).

## [Unreleased]

## [2026.12.24]

Rate far more sites, add a filter that only demotes, and correct wrong ratings.

### Added

- **Added a third filter that only demotes and hides.** It ranks contentious sources lower and hides unreliable ones. Everything else keeps its normal Brave ranking.
- **Ratings from eight WikiProject source guides now shape results.** Anime, board games, and the NBA are new; a ninth guide, Film, gives no ratings. The rated list grew from 369 sites to 1,633.

### Changed

- **Rules now cover every site Wikipedia lists for a source.** All 31 Sputnik sites are hidden, for example. Before, no Sputnik site was.
- **Forbes articles from before August 2010 now appear, ranked lower.** So do its lists and profiles. Newer articles stay hidden, staff ones included, because staff and contributors share one address.
- **Four more sites moved to match their current ratings.** NewsNation is now boosted, not hidden, except its UFO section. Business Insider and Dexerto are now ranked lower, and The Needle Drop is hidden.
- **Building the filters now fails when a hand-added boost contradicts the ratings.** To keep such a boost, record the reason in `data/boost_exceptions.csv`.

### Fixed

- **Five sites Wikipedia rates unreliable or deprecated are now hidden, not boosted.** They are Sputnik, the Heritage Foundation, Fox News, AllMovie, and Catholic-Hierarchy.
- **Seven sites that WikiProjects rate unreliable are now hidden, not boosted.** GameFAQs and Music-News are two of them.
- **Two unreliable sections of boosted sites are now hidden.** They are ScienceDirect's topic pages and Rolling Stone's Culture Council. The rest of both sites stays boosted.
- **Sites no longer carry ratings meant for something else.** India.com, Baidu, and Yahoo had whole-site rules from wrong name matches or ratings of one section. Yahoo News stays boosted.

### Migration

- **Fetch both source lists again before rebuilding the reliability ranking.** That step stops when a saved list predates this release. If you only search with the filters, you don't need to do anything.

## [0.1.0] - 2026-06-26

First tagged release.

### Added

- Two Brave Search goggle files that rerank results by Wikipedia community
  reliability:
  - `wikipedia-reliable-sources-only.goggle` — boosts reliable sources and shows
    nothing else
  - `wikipedia-reliable-sources.goggle` — boosts reliable sources and discards
    unreliable ones while keeping other results
- Tiered ranking rules: generally reliable sources are boosted, "no consensus"
  sources downranked, and unreliable, deprecated, or blacklisted sources discarded
- Reliability data compiled from Wikipedia's Perennial Sources list, six
  WikiProject source guides (Video games, Film, Albums, Christian music,
  Professional wrestling, Korea), and sources frequently cited in Featured and
  Good Articles
- Fetchers that download and parse each upstream source list:
  - `fetch_perennial_sources.py` — writes structured `perennial_sources.json` and
    `.csv` with reliability-status codes and discussion notes
  - `fetch_wikiproject_sources.py` — WikiProject source recommendations
  - `fetch_citation_data.py` — citation data extracted from articles
- Source-reliability bridge that maps each rated source to its domains, validates
  the generated rules, and deduplicates output into `reliability_ranking.csv`
- Update checker that detects when Wikipedia's upstream ratings change and
  regenerates the affected outputs

[2026.12.24]: https://github.com/kynoptic/wikipedia-reliable-sources/releases/tag/v2026.12.24
[0.1.0]: https://github.com/kynoptic/wikipedia-reliable-sources/releases/tag/v0.1.0
