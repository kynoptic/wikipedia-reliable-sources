# Build pipeline

How to regenerate the `.goggle` files from upstream Wikipedia reliability data. The flow has five stages: fetch the rated source lists, normalize citation domains from Featured/Good articles, join the ratings to citation domains, build the goggles, then submit them to Brave.

Install dependencies first, from the repository root:

```bash
pip install -r requirements.txt
```

## Fetch the reliability source lists

Download and parse the [Perennial sources](https://en.wikipedia.org/wiki/Wikipedia:Reliable_sources/Perennial_sources) table. The script cleans and validates the data, then writes `perennial_sources.json` and `perennial_sources.csv`:

```bash
python -m scripts.fetch_perennial_sources
```

It prints the number of parsed entries (for example, `Fetched 485 sources`). Each record has these fields:

| Field | Description |
|-------|-------------|
| `source_name` | Name of the publication or website. |
| `reliability_status` | Two-letter code from the `WP:RSPSTATUS` legend (`gr` = generally reliable, `gu` = generally unreliable, `nc` = no consensus, `d` = deprecated, `m` = marginal). |
| `notes` | Summary of discussions about the source. |
| `domains` | Whole sites the entry covers, from the table's "Uses" column (space-separated in the CSV). |
| `paths` | `host/path` values from the same column, such as `google.com/maps`. These rate one section of a site, so no whole-domain rule is built from them. |

Download the per-WikiProject reliability tables (video games, film, albums, and others), writing `wikiproject_sources.json` and `wikiproject_sources.csv` at the repository root. Both files have the fields described above:

```bash
python -m scripts.fetch_wikiproject_sources
```

These pages are hand-written tables and bullet lists, so three things differ from the Perennial Sources output:

- `domains` and `paths` come from the link to the source's own site, a hostname written next to its name, or (on the Korea page) the "Use" column. A link to a front page, including one language's front page such as `/en/`, counts as the whole site; any other link goes in `paths`. Links to archives, catalogues, and Wikipedia are ignored, except that a Wayback Machine snapshot is read as the address it captured. Many entries link no site and have neither.
- Entries that rate people, single books, or general advice are left out, because there is no website to rate. A rating that covers only some of a site's articles ("Forbes contributors") is kept without a domain.
- `reliability_status` is empty when the page gives no rating. "Limited reliable sources" on the professional wrestling page becomes `m`.

To refresh only when upstream changed, run the update checker. It compares the current revision IDs of the perennial-sources subpages against `revision_ids.json` and re-fetches the tables only if a page has changed since the last run:

```bash
python -m scripts.update_checker
```

## Normalize citation domains

This stage mines the domains cited by Featured and Good articles so heavily-cited but unrated sources surface for review.

1. **Fetch article lists** — writes `good_articles.json` and `featured_articles.json` under `data/raw/`:

   ```bash
   python -m core.fetch_articles
   ```

2. **Download wikitext** for each article into `data/raw/wikitext/`:

   ```bash
   python -m core.fetch_wikitext
   ```

3. **Extract citation URLs** to `data/processed/refs_extracted.json`:

   ```bash
   python -m core.extract_refs
   ```

4. **Normalize and rank** — applies domain aliases from `data/alias_map.json`, writes canonical counts to `data/processed/sources_canonical.csv`, and outputs the top sources to `outputs/top_sources.csv`:

   ```bash
   python -m core.clean_sources
   ```

To normalize additional domains, add mappings to `data/alias_map.json`; see the [configuration guide](configuration.md) for the file format.

## Join reliability ratings to citation domains

`core.bridge_reliability` finds each rated source's domains, then joins the ratings against the per-domain citation table to produce `outputs/reliability_ranking.csv`, `outputs/red_flags.csv`, and `outputs/coverage_gaps.csv`:

```bash
python -m core.bridge_reliability
```

A source's domains come from the first of these that has an answer:

1. `data/domain_overrides.csv`, the hand-curated corrections ([format](configuration.md#datadomain_overridescsv)).
2. The `domains` column fetched from the Perennial Sources table.
3. The `domains` column fetched from the WikiProject pages.
4. Wikidata's official-website property, looked up by source name. This is a guess: a name can match the wrong article, or an article can list a parent company's site. Only Perennial Sources names are looked up, because WikiProject names such as "Clash" or "Google" are too ambiguous.

A source listed with only `paths` gets no domain, since its rating covers one section, and is not reported as unresolved.

Domains from the first three each get their own ranking row. Variants found through Wikidata collapse onto the most-cited one. Citation counts are per registrable domain, so a subdomain row such as `news.yahoo.com` shows zero.

Sources with no domain from any of these are written to `outputs/unresolved_sources.csv`, worst rating first, and counted in the run's output. Their ratings do not reach the goggles until they are mapped in the override file.

The bridge stops, writing nothing, when either source file has no `domains` and `paths` columns. Run the matching fetch script again to replace the file.

By default it reads `perennial_sources.csv` and, if present, `wikiproject_sources.csv` — the `--wikiproject` input is optional and the bridge falls back to perennial-only (with a printed skip notice) when the file is absent, which is always the case in CI since both source files are gitignored. The committed ranking includes the WikiProject ratings, so fetch that file before regenerating it: a perennial-only run drops about half of the rated domains. When a source is rated by both the Perennial Sources list and a WikiProject list, or by more than one WikiProject list, the merged rating is the most cautious of the two before domain resolution runs; domains that end up shared across inputs after resolution are collapsed the same way. A domain untouched by any WikiProject source is unaffected — its row is unchanged from a perennial-only run.

## Build the goggles

The three `.goggle` files are build artifacts of the reliability data, not hand-edited files. `core.build_goggle` merges two layers:

- a **base** layer derived from the data — one `site=` rule per rated domain, with the reliability status mapped to a Goggle action (`gr`→`$boost=2`, `nc`→`$downrank=2`, `gu`/`d`→`$discard`, `m`→no rule); and
- a curated **overlay** ([`goggle_overlay.txt`](../goggle_overlay.txt)) holding rules the data cannot yet derive: per-topic path-qualified rules (`/*science^…`) and domains added by hand or mined from Featured/Good-article citations.

```bash
python -m core.build_goggle
```

This reads `outputs/reliability_ranking.csv` (produced by `core.bridge_reliability`) and `goggle_overlay.txt`, then writes the three goggle variants and `outputs/goggle_gap_candidates.csv` (heavily-cited but unrated domains, for manual review — never auto-added). On a conflict, the curated overlay value wins, with one check: the build stops, writing nothing, when the overlay boosts a whole domain that the data rates unreliable or deprecated. Remove the boost, or record why it stays in `data/boost_exceptions.csv` ([format](configuration.md#databoost_exceptionscsv)). The build also prints any path rule that a site-wide discard on the same domain cancels: Brave ranks discard over boost over downrank, so a path rule cannot rescue part of a discarded site. Edit `goggle_overlay.txt` by hand to maintain rules the generator can't produce.

### Domain exclusions

Some ranking entries describe a narrow product or portal (for example, "Google Maps (Google Street View)" rated `nc`) that resolves to a generic registrable domain shared by the whole platform. Emitting a `site=google.com` rule from such an entry would downrank every Google property, not just Street View. These domains are listed in `PRODUCT_PORTAL_DOMAINS` in `core/build_goggle.py` and excluded from base rule generation. Human curation via `goggle_overlay.txt` remains fully expressible for those domains.

### Safe-add pass (FA/GA-weighted proposals)

Heavily-cited domains with no reliability rating surface in the gap report above, but the build also runs a conservative *safe-add* pass over the same citation table. It proposes `$boost=2` additions for domains whose Featured/Good-article citation weight is strong enough to treat as a reliability signal in its own right — without silently mutating the goggle. A domain qualifies only when **all** of the following hold:

- it carries no reliability rating at all (so anything rated unreliable/deprecated anywhere is excluded, since a rated domain always appears in the ranking);
- it clears the FA-weighted threshold — `fa_citations >= --safe-add-fa-threshold` (default **450**) — or the secondary GA route: `fa_citations >= --safe-add-fa-floor` (default **100**) **and** `ga_citations >= --safe-add-ga-threshold` (default **3500**). GA is a weaker signal than FA, so it never qualifies a domain on its own — it only adds evidence once the FA floor is met;
- it passes the same editorial/infrastructure filter as the gap report (drops government/education/military and archive/catalogue domains);
- none of its subdomains is rated, because citations are counted per registrable domain (`yahoo.com`'s count includes the rated `news.yahoo.com`);
- it is not in `PRODUCT_PORTAL_DOMAINS`;
- it is not already covered by any rule in `goggle_overlay.txt`.

**Threshold rationale:** the defaults were chosen empirically from the local citation table's FA-count distribution among unrated editorial domains. At `fa_threshold=450`, 23 domains qualify — all recognizable editorial or reference outlets (e.g. `bbc.com`, `telegraph.co.uk`, `variety.com`, `newspapers.com`). The secondary GA route (`fa_floor=100`, `ga_threshold=3500`) adds 5 more domains with strong GA weight but FA below the primary threshold (e.g. `animenewsnetwork.com`, `baseball-reference.com`), for a combined proposal set of 28 domains — comfortably under a ~30-domain, high-precision target. Loosening either threshold grows the set quickly (e.g. `fa_threshold=100` alone yields ~200 domains), trading precision for recall; the defaults favor precision.

The pass writes two auditable outputs, both requiring human review before they affect a committed goggle:

- `outputs/safe_add_candidates.csv` — columns `domain, fa_citations, ga_citations, total_citations, proposed_action`;
- `outputs/safe_add_overlay_seed.txt` — ready-to-paste `$boost=2,site=…` lines with a header comment marking them as a proposal, not applied.

Like the gap report, the pass is keyed on `data/processed/citations_2023_by_domain.csv`; when that table is absent (it is gitignored, so CI never has it) the pass is skipped with a printed notice, and neither output file is written. The two committed output files are therefore a point-in-time snapshot of a manual local run — CI never regenerates them, so they stay as-committed until someone reruns the build against a current citation table. Accepting a proposal is a manual step: paste the reviewed line(s) from `safe_add_overlay_seed.txt` into `goggle_overlay.txt`'s manual section and rebuild — this is also what causes the overlay's manual section to shrink over time as promotions replace hand-curated entries with data-driven ones.

### Bootstrapping the overlay

The overlay is seeded once from the existing hand-maintained goggle, capturing every rule the base does not reproduce:

```bash
python -m core.build_goggle --seed-overlay
```

Run this against the pristine hand file, before the first generated build overwrites it; the command refuses to seed from an already-generated goggle. Seeding also writes `outputs/goggle_diff.md` — what the base generates versus the hand-maintained goggle: additions, conflicts (where the data disagrees with a curated rule), and the overlay-preserved remainder. The diff reflects that one-time comparison, so a normal build does not regenerate it.

## Submit the rebuilt goggles

Pushing to `main` doesn't change anyone's search results. Brave Search uses its own cached copy of each goggle and fetches a new one only when the URL is [submitted again](https://github.com/brave/goggles-quickstart/blob/main/getting-started.md#updating-a-goggle).

After the rebuilt files are on `main`, enter each of these URLs on [Brave's goggle submission page](https://search.brave.com/goggles/create):

```text
https://raw.githubusercontent.com/kynoptic/wikipedia-reliable-sources/main/wikipedia-reliable-sources.goggle
https://raw.githubusercontent.com/kynoptic/wikipedia-reliable-sources/main/wikipedia-reliable-sources-only.goggle
https://raw.githubusercontent.com/kynoptic/wikipedia-reliable-sources/main/wikipedia-reliable-sources-demote.goggle
```

GitHub can serve the previous version of a raw file for a few minutes after a push, so open the URL and check that it has your change before submitting it.

Then confirm that each goggle is live: search with it for `site:` plus a domain whose rule changed, such as one that is newly discarded. The [README](../README.md) links to a search page for each goggle. Check all three, because the Search API returns unfiltered results, with no error, for a goggle URL that was never submitted.
