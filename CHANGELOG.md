# Changelog

All notable user-facing changes to this project are documented here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).
Engineering-facing changes live in [DEVLOG.md](DEVLOG.md).

## [Unreleased]

### Added

- Ratings from eight WikiProject source guides now feed the goggles alongside the
  Perennial Sources list, more than doubling the rated domains. New to the list
  are Anime and manga, Board and table games, and National Basketball
  Association
- BoardGameGeek and RPGnet get no rule: Wikipedia avoids citing them because
  users write them, but they are useful search results
- The goggle header's documented page list now matches what the fetch layer
  actually consumes; `WikiProject_Video_games/Search_engine` was removed
  since its bare-URL inclusion/exclusion format does not fit the
  reliability-status model the rest of the pipeline expects
- `data/domain_overrides.csv` corrects or supplies a source's domains by hand,
  and `outputs/unresolved_sources.csv` lists any rated source left without one

### Changed

- Each source's domains now come from the Perennial Sources table itself
  instead of a Wikidata lookup, so every site a source publishes on gets a rule
  (all 31 Sputnik domains, for example, rather than none)
- Ratings of one section no longer apply to the whole site: `sciencedirect.com`
  topic pages, Google Maps, and Rolling Stone's politics coverage no longer set
  a rule for the entire domain
- `newsnationnow.com` is now boosted instead of discarded, matching its
  "generally reliable" rating, except for its UFO section, which stays discarded
- `forbes.com` is no longer discarded as a whole. Its articles from before August
  2010, lists, and profiles now appear, ranked lower. Newer articles stay
  discarded, including those by staff, because staff and contributors publish
  under the same `/sites` address. Also discarded are its council posts, advice
  sections, shopping guides, photo galleries, and Forbes Books pages
- The build now fails when the curated overlay boosts a domain rated unreliable
  or deprecated, unless `data/boost_exceptions.csv` records why
- Rebuilding the ranking now stops when a saved source list has no website
  columns, and names the command that fetches it again

### Fixed

- `sputniknews.com` (deprecated) and `heritage.org` (blacklisted) were boosted;
  both are now discarded
- `foxnews.com`, `allmovie.com`, and `catholic-hierarchy.org` are now discarded,
  matching their "generally unreliable" ratings, instead of boosted
- Seven sites that WikiProjects rate unreliable, including
  `gamefaqs.gamespot.com`, are now discarded instead of boosted
- ScienceDirect's topic pages and Rolling Stone's Culture Council articles, both
  rated "generally unreliable", are now discarded instead of boosted
- Rated sources whose domain lookup failed were dropped without notice
- Rules caused by wrong domain guesses are gone, including discards of all of
  `india.com` and `baidu.com`
- Path rules for sections of discarded sites (YouTube, Facebook, and five
  others) are removed, since a site-wide discard always overrides them
- The fetchers now wait and retry when Wikipedia rate-limits them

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

[0.1.0]: https://github.com/kynoptic/wikipedia-reliable-sources/releases/tag/v0.1.0
