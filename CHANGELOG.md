# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [1.1.0] — 2026-12-31

### Added

- **CLI entry point**: `__main__.py` makes the package runnable via `python -m second_brain`
- **Integration test suite**: `tests/test_second_brain.py` with 20+ tests covering CRUD, filtering, search, count, delete, and audit events (run with `pytest tests/`)
- **`normalize_confidence()` function**: Converts numeric scores (0–100, 0.0–1.0), strings ("95%", "verified", "design"), and aliases into canonical levels ("high", "medium", "low", "expired", "deleted")
- **`ACTIVE` and `CONFIDENCE_ORDER` constants**: Exported from the package for agent code that needs to enumerate valid confidence levels or sort by priority
- **`knowledge_hygiene.py --delete TOPIC`**: Soft-delete a fact by topic name (sets `confidence='deleted'`)
- **`.env.example`**: Template for `SB_*` environment variables

### Changed

- **Soft-delete enforcement**: Changed all read paths from `confidence != 'expired'` to `confidence NOT IN ('expired','deleted')` across 7 functions (query, get_recent, query_by_tag, get_expiring_soon, search both branches, count, get_by_confidence)
- **`min_confidence` filtering**: Fixed query() and search() to actually apply the `min_confidence` parameter via a confidence IN () clause derived from `CONFIDENCE_ORDER` thresholds
- **`count()` implementation**: Replaced broken recursive stub with a real `GROUP BY category, confidence` query returning a nested dict
- **Auto-audit triggers**: Added `fn_second_brain_audit()` that fires on INSERT/UPDATE/DELETE, selectively logging only meaningful changes to `second_brain_events`
- **Error handling**: Wrapped all CLI helper functions with `try/except psycopg2.Error` for clean stderr messages instead of raw tracebacks

### Fixed

- `__main__.py` CLI help text and subcommand routing
- Port type casting in DB dict (psycopg2 requires int, not string)
- Dollar-quote SQL string splitting in test fixtures
- Duplicate `CONFIDENCE_ORDER` export conflict in `__init__.py`
- Missing exports: `delete_fact`, `hard_delete_event`, `ACTIVE`, `CONFIDENCE_ORDER`, `normalize_confidence`
- `__pycache__/` and `*.py[cod]` added to `.gitignore`

### Removed

- Dead imports from `second_brain.py`: `timedelta`, `RealDictCursor`

## [1.0.0] — 2026-10-13

### Added

- **Core Python client** (`second_brain.py`): `insert_fact()`, `upsert_fact()`, `query()`, `get_recent()`, `get_by_confidence()`, `update_confidence()`, `count()`
- **`knowledge_hygiene.py`**: CLI tool for soft-expire, dedupe, and report on knowledge stores
- **PostgreSQL schema** (`schema.sql`): `second_brain` table with `confidence`, `expires_at`, `verification`, `tags` (GIN index)
- **`pyproject.toml`**: Pip-installable package with `psycopg2-binary` dependency

## [0.1.0] — 2026-09-27

### Added

- Initial PostgreSQL schema design for agent knowledge stores
- Conceptual foundation: confidence-scored facts with soft expiry and verification tracking

[Unreleased]: https://github.com/successbrian/second-brain-for-agents/compare/v1.1.0...HEAD
[1.1.0]: https://github.com/successbrian/second-brain-for-agents/compare/v1.0.0...v1.1.0
[1.0.0]: https://github.com/successbrian/second-brain-for-agents/compare/v0.1.0...v1.0.0
[0.1.0]: https://github.com/successbrian/second-brain-for-agents/tree/v0.1.0
