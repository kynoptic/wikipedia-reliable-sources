# Development log

Engineering-facing changes — internal tooling, tests, refactors, and developer
docs — that do not affect end users. User-facing changes live in
[CHANGELOG.md](CHANGELOG.md).

## [Unreleased]

## [2026.12.24]

Find each source's domains from Wikipedia itself, and stop bad data from reaching the goggles.

- **Source domains now come from Wikipedia's tables before Wikidata.** Looking a name up on Wikidata could match the wrong article or a parent company's site. It remains the last resort, for Perennial Sources names only.
- **Added `data/domain_overrides.csv` for hand-curated domain corrections.** An override beats every other source of domains. A blank domain records that a source has no site to rate.
- **The bridge now reports rated sources it finds no domain for.** They used to drop out without notice. `outputs/unresolved_sources.csv` lists 311, all from WikiProject pages.
- **The bridge keeps the most cautious rating when lists disagree.** A plain merge of Perennial Sources and WikiProject ratings would let file order decide which one survives.
- **Rewrote the WikiProject parser to split tables line by line.** Unbalanced markup on those pages made a full parser swallow every row that followed. When in doubt it leaves the domain empty, because a wrong one reranks a site.
- **The build now fails when the overlay boosts an unreliable domain.** The overlay wins on conflict, so a hand-added boost could outlive a source's deprecation. `data/boost_exceptions.csv` records deliberate exceptions with reasons.
- **The build now prints path rules that a site-wide discard cancels.** Brave ranks discard above boost, so those rules have no effect. The ones for seven sites, including YouTube and Facebook, are gone.
- **Added a safe-add pass that proposes boosts from citation counts.** It only writes reports for human review, because heavy citation in Featured and Good articles suggests reliability without proving it.
- **The source-list fetchers and update checker now retry when rate-limited.** They share the bridge's request helper, which already waited; before, they failed on the first refusal.
- **Pre-commit hooks now check commit messages, Markdown, and secrets.** The secret scan fails on a clone with no patterns registered, because an empty pattern set would pass everything.
- **CI now blocks pull requests with unchecked checklist items.** The `skip-checklist` label bypasses it.
- **Repinned the shared Markdown lint rules to v4.1.4.** The previously pinned commit no longer exists, so installs failed.
- **Pinned Node 24 with mise.** A Homebrew upgrade can no longer change the version this repo is tested against.
- **Synced the issue and pull request templates, and added an ADR template.**
- **Moved the how-to steps from the README to the build pipeline guide.** The README is now a landing page, and the guide also covers submitting goggles to Brave.
- **Added a night-shift configuration for unattended issue work.** Only issues labeled `ready` qualify, three per run at most.
- **Versions are now release dates instead of SemVer.** Nobody installs this repo by version range, so a compatibility number told readers nothing.

## [0.1.0] - 2026-06-26

### Added

- Python package under `core/` for the data pipeline: citation processing,
  reliability bridge, goggle builder, source cleaning, URL normalization, and
  article/wikitext fetching
- Standalone command-line utilities under `scripts/` wrapping the fetch and
  update-check workflows
- Project organized into semantic directories (`core/`, `scripts/`, `data/`,
  `outputs/`, `tests/`, `docs/`)
- CI workflow running the pytest suite and markdown lint on every push
- Pytest coverage across the citation pipeline, reliability bridge, goggle build,
  URL normalization, source cleaning, and update checker
- markdownlint-styleguide linting wired up via a git-tag dependency
- Documentation: README with goggle usage and reliability parameters, per-script
  guides, and programmatic API usage notes

[2026.12.24]: https://github.com/kynoptic/wikipedia-reliable-sources/releases/tag/v2026.12.24
[0.1.0]: https://github.com/kynoptic/wikipedia-reliable-sources/releases/tag/v0.1.0
