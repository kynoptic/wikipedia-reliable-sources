# Configuration guide

Several scripts use small configuration files. Edit these to customize behavior.

## `data/alias_map.json`

Maps short hostnames to their canonical domains for URL normalization. Each key is the alias and the value is the canonical form.

Example:

```json
{
  "nyti.ms": "nytimes.com"
}
```

## `data/domain_overrides.csv`

Maps a rated source to its domains when the upstream "Uses" column is missing or wrong. An override replaces every other domain for that source, so list all the domains it should have, one per row.

| Column | Description |
|--------|-------------|
| `source_name` | Name from the rating list. Trailing qualifiers such as `(AA)` can be left off; a full name takes priority over a shortened one. |
| `domain` | Domain to rate. Leave it blank for a source that should get no rule: it has no site of its own, or its old domain now belongs to someone else. |
| `reason` | Why the override exists. |

## `data/boost_exceptions.csv`

Lists domains that `goggle_overlay.txt` may boost although the data rates them unreliable or deprecated. The build fails on any other such boost. Columns are `domain` and `reason`, and the reason is required. A reason starting with `PENDING REVIEW` marks a boost that nobody has justified yet.

## `revision_ids.json`

Created by `scripts/update_checker.py` to store the last seen revision ID for each perennial sources subpage.
