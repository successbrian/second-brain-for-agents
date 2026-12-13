#!/usr/bin/env python3
"""
PURPOSE: A reusable PostgreSQL client for the second-brain knowledge store.
WHY: Agents need a simple API to insert, query, and retrieve facts from the
    second-brain table. This module encapsulates all SQL in one place.
CALLED BY: Any agent that needs to consult or update the second brain.
NOTES:
    - DB config via env vars (same as knowledge_hygiene.py).
    - All functions return plain Python types for easy consumption.
    - Safe to import from any agent code.

Requires: psycopg2  (pip install psycopg2-binary)

Usage:
    from second_brain import insert_fact, query, get_recent
    insert_fact("market_status", "rule", "HN shows 403 on Reddit", confidence="high")
    for row in query("market_status", category="rule"):
        print(row["content"])
"""
import os
import sys
from datetime import datetime, timedelta, timezone
from typing import Optional

import psycopg2
import psycopg2.extras
from psycopg2.extras import Json, RealDictCursor


DB = dict(
    host=os.environ.get("SB_DB_HOST", "/var/run/postgresql"),
    port=int(os.environ.get("SB_DB_PORT", "5432")),
    dbname=os.environ.get("SB_DB_NAME", "postgres"),
    user=os.environ.get("SB_DB_USER", os.environ.get("USER", "")),
)
TABLE = os.environ.get("SB_TABLE", "altair.second_brain")

# Live-schema alignment (altair.second_brain, measured 2026-12-06):
# verification is NOT NULL and expires_at is NOT NULL with no column default,
# unlike the repo-agnostic schema.sql design where both may be NULL.
# The ecosystem's maintained writer (tools/second_brain.py) uses '' for
# verification and a 90-day default expiry; this client mirrors that so it
# works under its own defaults. Callers wanting a permanent fact pass an
# explicit far-future expires_at (doctrine filings use 10-year horizons).
DEFAULT_EXPIRY_DAYS = 90


def _live_defaults(verification, expires_at, category=None):
    """Fill the two fields the live table requires but the API makes optional.
    Wisdom-class categories default to a 10-year horizon, not 90 days."""
    if verification is None:
        verification = ""
    if expires_at is None:
        days = WISDOM_EXPIRY_DAYS if _is_wisdom(category) else DEFAULT_EXPIRY_DAYS
        expires_at = datetime.now(timezone.utc) + timedelta(days=days)
    return verification, expires_at


# Confidence ordering for sorting results.
CONFIDENCE_ORDER = {"high": 0, "medium": 1, "low": 2, "expired": 3, "deleted": 4}

# Confidence levels that pass normal reads (everything except expired and deleted).
ACTIVE = {'low', 'medium', 'high'}

# B68 hazard pair (2026-12-13, sbi-confidence-expiry-hazard-pair): confidence
# was uncontrolled free text (26 spellings live) so query()/search() silently
# hid ~550 rows, and no reader enforced expires_at so 2,350 past-expiry rows
# still served as active. The two fixes land together: normalize confidence
# on every write, and enforce expiry on every read -- EXCEPT the wisdom class
# (rulings/lessons/doctrine, Brian 2026-12-06: wisdom is retained permanently
# and never aged out), which is exempt from expiry and gets a 10-year default
# horizon on write instead of the 90-day operational default.
WISDOM_CATEGORY_PATTERN = r"(decision|ruling|doctrine|wisdom|lesson|rule)"
WISDOM_EXPIRY_DAYS = 3650
# SQL fragment: row is currently servable (unexpired, or wisdom class).
SERVABLE = ("(expires_at IS NULL OR expires_at > now() "
            f"OR category ~* '{WISDOM_CATEGORY_PATTERN}')")
_CONFIDENCE_ALIASES = {
    "measured": "high", "verified": "high", "confirmed": "high",
    "grounded": "high", "design": "medium", "pending": "low",
}


def normalize_confidence(value):
    """Map any historical confidence spelling onto the controlled set
    {high, medium, low, expired, deleted}. Unknown values raise, so a new
    spelling can never be written silently again."""
    if value is None:
        return "medium"
    v = str(value).strip().lower()
    if v in CONFIDENCE_ORDER:
        return v
    if v in _CONFIDENCE_ALIASES:
        return _CONFIDENCE_ALIASES[v]
    num = v.rstrip("%")
    try:
        n = float(num)
    except ValueError:
        raise ValueError(f"unknown confidence spelling: {value!r}") from None
    if n > 1:  # percent form: 80, 90, 95
        n = n / 100.0
    if n >= 0.8:
        return "high"
    if n >= 0.5:
        return "medium"
    return "low"


def _is_wisdom(category):
    import re
    return bool(category and re.search(WISDOM_CATEGORY_PATTERN, category, re.I))


def _conn():
    """Open a connection whose cursors yield dict rows.

    The client reads rows dict-style throughout (row["id"], dict(r)),
    so every cursor must be a RealDictCursor.
    """
    return psycopg2.connect(cursor_factory=RealDictCursor, **DB)  # type: ignore[call-arg]


def _upsert_updated():
    """Return the SET clause for updating the updated_at timestamp."""
    return "updated_at = now()"


def insert_fact(
    topic: str,
    content: str,
    category: str = "fact",
    confidence: str = "medium",
    source: Optional[str] = None,
    verification: Optional[str] = None,
    expires_at: Optional[datetime] = None,
    tags: Optional[list[str]] = None,
) -> int:
    """
    Insert a new fact into the second brain.

    Args:
        topic: Subject of the fact (e.g. "market_status", "pricing_rule").
        content: The fact itself.
        category: "fact", "rule", "research", etc. (default: "fact").
        confidence: "low", "medium", "high" (default: "medium").
        source: Where the fact came from.
        verification: How it was verified.
        expires_at: When this fact expires (NULL = never).
        tags: Freeform tags for indexing.

    Returns:
        The new row's id.
    """
    verification, expires_at = _live_defaults(verification, expires_at, category)
    confidence = normalize_confidence(confidence)
    try:
        c = _conn()
        cur = c.cursor()
        cur.execute(
            f"""
            INSERT INTO {TABLE}
                (topic, category, content, confidence, source,
                 verification, expires_at, tags)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (topic, category, content, confidence, source, verification,
             expires_at, tags),
        )
        row_id = cur.fetchone()["id"]
        c.commit()
        cur.close()
        c.close()
        return row_id
    except psycopg2.Error as e:
        print(f"error (insert_fact): {e}", file=sys.stderr)
        raise


def upsert_fact(
    topic: str,
    content: str,
    category: str = "fact",
    confidence: str = "medium",
    source: Optional[str] = None,
    verification: Optional[str] = None,
    expires_at: Optional[datetime] = None,
    tags: Optional[list[str]] = None,
) -> int:
    """
    Insert or update a fact by topic. If a row with the same topic exists,
    update its content, confidence, verification, expires_at, and tags in place
    (created_at is preserved). Returns the row's id (new or existing).

    Implemented as update-then-insert in a single transaction: the live
    altair.second_brain carries duplicate topics (244 duplicated topics over
    2,096 rows, measured 2026-12-06) and only a non-unique index on topic,
    so ON CONFLICT (topic) cannot work. When duplicates exist, the freshest
    row (greatest updated_at, then id) is the one updated; the other rows
    are left untouched.

    Args:
        topic: Subject of the fact (used for the upsert key).
        content: The fact itself.
        category: "fact", "rule", "research", etc. (default: "fact").
        confidence: "low", "medium", "high" (default: "medium").
        source: Where the fact came from.
        verification: How it was verified.
        expires_at: When this fact expires (NULL = never).
        tags: Freeform tags for indexing.

    Returns:
        The row's id (new or existing).
    """
    verification, expires_at = _live_defaults(verification, expires_at, category)
    confidence = normalize_confidence(confidence)
    try:
        c = _conn()
        cur = c.cursor()
        cur.execute(
            f"""
            UPDATE {TABLE}
            SET content = %s, category = %s, confidence = %s, source = %s,
                verification = %s, expires_at = %s, tags = %s,
                {_upsert_updated()}
            WHERE id = (
                SELECT id FROM {TABLE} WHERE topic = %s
                ORDER BY updated_at DESC, id DESC LIMIT 1
            )
            RETURNING id
            """,
            (content, category, confidence, source, verification,
             expires_at, tags, topic),
        )
        row = cur.fetchone()
        if row is None:
            cur.execute(
                f"""
                INSERT INTO {TABLE}
                    (topic, category, content, confidence, source,
                     verification, expires_at, tags)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (topic, category, content, confidence, source, verification,
                 expires_at, tags),
            )
            row = cur.fetchone()
        row_id = row["id"]
        c.commit()
        cur.close()
        c.close()
        return row_id
    except psycopg2.Error as e:
        print(f"error (upsert_fact): {e}", file=sys.stderr)
        raise


def query(
    topic: str,
    category: Optional[str] = None,
    min_confidence: str = "low",
    limit: int = 50,
) -> list[dict]:
    """
    Query facts by topic.

    Args:
        topic: The topic to search for (exact match on topic column).
        category: Optional category filter.
        min_confidence: Minimum confidence level to return.
            Order: high > medium > low > expired.
        limit: Max rows to return.

    Returns:
        List of dicts representing matching rows.
    """
    try:
        c = _conn()
        cur = c.cursor()
        sql = f"SELECT * FROM {TABLE} WHERE topic = %s AND confidence NOT IN ('expired','deleted') AND {SERVABLE}"
        params: list = [topic]
        if category:
            sql += " AND category = %s"
            params.append(category)
        # Enforce min_confidence: only return rows at or above the threshold
        # CONFIDENCE_ORDER: high=0 > medium=1 > low=2 (expired=3 always excluded)
        min_order = CONFIDENCE_ORDER.get(min_confidence, 2)
        acceptable = [level for level, order in CONFIDENCE_ORDER.items()
                      if order <= min_order and level not in ("expired", "deleted")]
        if acceptable:
            sql += f" AND confidence IN ({', '.join(repr(l) for l in acceptable)})"
        sql += f" ORDER BY CASE confidence"
        for level, order in CONFIDENCE_ORDER.items():
            sql += f" WHEN '{level}' THEN {order}"
        sql += " END, created_at DESC"
        sql += " LIMIT %s"
        params.append(limit)
        cur.execute(sql, params)
        rows = [dict(r) for r in cur.fetchall()]
        cur.close()
        c.close()
        return rows
    except psycopg2.Error as e:
        print(f"error (query): {e}", file=sys.stderr)
        return []


def get_recent(hours: int = 24, limit: int = 50) -> list[dict]:
    """
    Get the most recent non-expired facts.

    Args:
        hours: Look back this many hours (default: 24).
        limit: Max rows to return.

    Returns:
        List of dicts representing recent facts.
    """
    try:
        c = _conn()
        cur = c.cursor()
        cur.execute(
            f"""
            SELECT * FROM {TABLE}
            WHERE updated_at > now() - interval '{hours} hours'
              AND confidence NOT IN ('expired','deleted') AND {SERVABLE}
            ORDER BY created_at DESC
            LIMIT %s
            """,
            (limit,),
        )
        rows = [dict(r) for r in cur.fetchall()]
        cur.close()
        c.close()
        return rows
    except psycopg2.Error as e:
        print(f"error (get_recent): {e}", file=sys.stderr)
        return []


def query_by_tag(tag: str, limit: int = 50) -> list[dict]:
    """
    Get non-expired facts that have a specific tag.

    Uses PostgreSQL GIN index on tags[] for fast array containment queries.

    Args:
        tag: Tag string to match (e.g. "pricing" finds rows where tags @> ARRAY['pricing']).
        limit: Max rows to return.

    Returns:
        List of dicts matching the tag, ordered newest-first.
    """
    try:
        c = _conn()
        cur = c.cursor()
        cur.execute(
            f"""
            SELECT * FROM {TABLE}
            WHERE tags @> ARRAY[%s]::text[]
              AND confidence NOT IN ('expired','deleted') AND {SERVABLE}
            ORDER BY created_at DESC
            LIMIT %s
            """,
            (tag, limit),
        )
        rows = [dict(r) for r in cur.fetchall()]
        cur.close()
        c.close()
        return rows
    except psycopg2.Error as e:
        print(f"error (query_by_tag): {e}", file=sys.stderr)
        return []


def get_expiring_soon(hours: int = 48, limit: int = 100) -> list[dict]:
    """
    Get non-expired facts whose expires_at falls within the next N hours.

    Useful for proactive re-verification before facts expire.

    Args:
        hours: Window to look ahead (default: 48).
        limit: Max rows to return.

    Returns:
        List of dicts expiring soon, ordered by expires_at ascending.
    """
    try:
        c = _conn()
        cur = c.cursor()
        cur.execute(
            f"""
            SELECT * FROM {TABLE}
            WHERE expires_at IS NOT NULL
              AND expires_at BETWEEN now() AND now() + interval '{hours} hours'
              AND confidence NOT IN ('expired','deleted')
            ORDER BY expires_at ASC
            LIMIT %s
            """,
            (limit,),
        )
        rows = [dict(r) for r in cur.fetchall()]
        cur.close()
        c.close()
        return rows
    except psycopg2.Error as e:
        print(f"error (get_expiring_soon): {e}", file=sys.stderr)
        return []


def get_by_confidence(
    confidence: str,
    category: Optional[str] = None,
    limit: int = 100,
) -> list[dict]:
    """
    Get all facts at a given confidence level.

    Args:
        confidence: "high", "medium", or "low".
        category: Optional category filter.
        limit: Max rows to return.

    Returns:
        List of dicts matching the confidence level.
    """
    try:
        c = _conn()
        cur = c.cursor()
        sql = f"SELECT * FROM {TABLE} WHERE confidence = %s AND confidence NOT IN ('expired','deleted') AND {SERVABLE}"
        params: list = [confidence]
        if category:
            sql += " AND category = %s"
            params.append(category)
        sql += " ORDER BY created_at DESC LIMIT %s"
        params.append(limit)
        cur.execute(sql, params)
        rows = [dict(r) for r in cur.fetchall()]
        cur.close()
        c.close()
        return rows
    except psycopg2.Error as e:
        print(f"error (get_by_confidence): {e}", file=sys.stderr)
        return []


def update_confidence(
    sb_id: int,
    new_confidence: str,
    verification: Optional[str] = None,
) -> bool:
    """
    Update a fact's confidence and optionally its verification field.

    Args:
        sb_id: The second_brain row id.
        new_confidence: New confidence level.
        verification: Optional verification text to update.

    Returns:
        True if a row was updated, False if not found.
    """
    new_confidence = normalize_confidence(new_confidence)
    try:
        c = _conn()
        cur = c.cursor()
        if verification:
            cur.execute(
                f"""
                UPDATE {TABLE}
                SET confidence = %s, verification = %s,
                    {_upsert_updated()}
                WHERE id = %s
                """,
                (new_confidence, verification, sb_id),
            )
        else:
            cur.execute(
                f"""
                UPDATE {TABLE}
                SET confidence = %s, {_upsert_updated()}
                WHERE id = %s
                """,
                (new_confidence, sb_id),
            )
        changed = cur.rowcount > 0
        c.commit()
        cur.close()
        c.close()
        return changed
    except psycopg2.Error as e:
        print(f"error (update_confidence): {e}", file=sys.stderr)
        return False


def search(
    pattern: str,
    category: Optional[str] = None,
    min_confidence: str = "low",
    match_field: str = "topic",
    limit: int = 50,
) -> list[dict]:
    """
    Search facts by partial topic or content match.

    Args:
        pattern: Substring to search for (ILIKE for topic, LIKE for content).
        category: Optional category filter.
        min_confidence: Minimum confidence level (order: high > medium > low > expired).
        match_field: "topic" (default, ILIKE partial match) or "content" (LIKE partial).
        limit: Max rows to return.

    Examples:
        search("market")  -> finds "market_status", "market_trend", etc.
        search("403", match_field="content")  -> finds facts containing "403"
    """
    try:
        c = _conn()
        cur = c.cursor()
        if match_field == "content":
            sql = f"SELECT * FROM {TABLE} WHERE content LIKE %s AND confidence NOT IN ('expired','deleted') AND {SERVABLE}"
            params: list = [f"%{pattern}%"]
        else:
            sql = f"SELECT * FROM {TABLE} WHERE topic ILIKE %s AND confidence NOT IN ('expired','deleted') AND {SERVABLE}"
            params: list = [f"%{pattern}%"]
        if category:
            sql += " AND category = %s"
            params.append(category)
        # Enforce min_confidence
        min_order = CONFIDENCE_ORDER.get(min_confidence, 2)
        acceptable = [level for level, order in CONFIDENCE_ORDER.items()
                      if order <= min_order and level not in ("expired", "deleted")]
        if acceptable:
            sql += f" AND confidence IN ({', '.join(repr(l) for l in acceptable)})"
        sql += f" ORDER BY CASE confidence"
        for level, order in CONFIDENCE_ORDER.items():
            sql += f" WHEN '{level}' THEN {order}"
        sql += " END, created_at DESC LIMIT %s"
        params.append(limit)
        cur.execute(sql, params)
        rows = [dict(r) for r in cur.fetchall()]
        cur.close()
        c.close()
        return rows
    except psycopg2.Error as e:
        print(f"error (search): {e}", file=sys.stderr)
        return []


def count() -> dict:
    """
    Return row counts grouped by category × confidence (non-expired).

    Returns:
        Dict keyed by category, each value a dict keyed by confidence level
        with the row count.  Example: {"rule": {"high": 5, "medium": 3}, "fact": {"low": 2}}.
    """
    try:
        c = _conn()
        cur = c.cursor()
        cur.execute(
            f"""
            SELECT category, confidence, count(*)::int
            FROM {TABLE}
            WHERE confidence NOT IN ('expired','deleted') AND {SERVABLE}
            GROUP BY 1, 2
            ORDER BY 1, 2
            """
        )
        result: dict = {}
        for r in cur.fetchall():
            result.setdefault(r["category"], {})[r["confidence"]] = r["count"]
        cur.close()
        c.close()
        return result
    except psycopg2.Error as e:
        print(f"error (count): {e}", file=sys.stderr)
        return {}


# ---------------------------------------------------------------------------
# Event audit log — second_brain_events client
# ---------------------------------------------------------------------------

EVENTS_TABLE = os.environ.get("SB_EVENTS_TABLE", "altair.second_brain_events")


def events_append(
    sb_id: int,
    event_type: str,
    old_confidence: Optional[str] = None,
    new_confidence: Optional[str] = None,
    metadata: Optional[dict] = None,
) -> int:
    """
    Append an audit event to the second_brain_events table.

    Args:
        sb_id: The second_brain row id this event references.
        event_type: "insert", "update", "expire", or "delete".
        old_confidence: Previous confidence level (for update/expire events).
        new_confidence: New confidence level (for update/expire events).
        metadata: Arbitrary JSONB payload for additional context.

    Returns:
        The new event row id.

    Examples:
        events_append(42, "expire", old_confidence="high", new_confidence="expired")
        events_append(42, "insert", metadata={"source": "scout"})
    """
    try:
        c = _conn()
        cur = c.cursor()
        cur.execute(
            f"""
            INSERT INTO {EVENTS_TABLE}
                (sb_id, event_type, old_confidence, new_confidence, metadata)
            VALUES (%s, %s, %s, %s, %s)
            RETURNING id
            """,
            (sb_id, event_type, old_confidence, new_confidence,
             Json(metadata) if metadata is not None else None),
        )
        event_id = cur.fetchone()["id"]
        c.commit()
        cur.close()
        c.close()
        return event_id
    except psycopg2.Error as e:
        print(f"error (events_append): {e}", file=sys.stderr)
        return -1


def events_read(
    sb_id: Optional[int] = None,
    event_type: Optional[str] = None,
    limit: int = 50,
) -> list[dict]:
    """
    Read audit events, optionally filtered by sb_id and/or event_type.

    Args:
        sb_id: Filter to events for this second_brain row.
        event_type: Filter to this event type only.
        limit: Max rows to return.

    Returns:
        List of event dicts ordered newest-first.
    """
    try:
        c = _conn()
        cur = c.cursor()
        sql = f"SELECT * FROM {EVENTS_TABLE} WHERE 1=1"
        params: list = []
        if sb_id is not None:
            sql += " AND sb_id = %s"
            params.append(sb_id)
        if event_type is not None:
            sql += " AND event_type = %s"
            params.append(event_type)
        sql += " ORDER BY created_at DESC LIMIT %s"
        params.append(limit)
        cur.execute(sql, params)
        rows = [dict(r) for r in cur.fetchall()]
        cur.close()
        c.close()
        return rows
    except psycopg2.Error as e:
        print(f"error (events_read): {e}", file=sys.stderr)
        return []


def events_archive(older_than_days: int = 365) -> int:
    """
    Soft-archive events older than the given number of days.

    Moves the confidence of old events to 'archived' so they stay queryable
    but don't clutter the active audit log. The data is never deleted.

    Args:
        older_than_days: Archive events older than this many days.

    Returns:
        Number of events archived.
    """
    try:
        c = _conn()
        cur = c.cursor()
        cur.execute(
            f"""
            UPDATE {EVENTS_TABLE}
            SET metadata = COALESCE(metadata, '{{}}'::jsonb) ||
                           jsonb_build_object('archived_at', now()::text)
            WHERE created_at < now() - interval '{older_than_days} days'
            AND metadata->'archived_at' IS NULL
            """,
        )
        n = cur.rowcount
        c.commit()
        cur.close()
        c.close()
        print(f"archived: {n} events older than {older_than_days} days")
        return n
    except psycopg2.Error as e:
        print(f"error (events_archive): {e}", file=sys.stderr)
        return -1


# ---------------------------------------------------------------------------
# Delete operations — soft (expiring) and hard (permanent removal)
# ---------------------------------------------------------------------------

def delete_fact(sb_id: int, reason: Optional[str] = None) -> bool:
    """
    Soft-delete a fact by setting confidence='deleted' and appending
    the reason to the content with a [DELETED] prefix.

    This preserves provenance: the fact remains queryable with
    confidence='deleted' but is excluded from normal reads.

    Args:
        sb_id: The second_brain row id to delete.
        reason: Why this fact is being deleted (stored in content).

    Returns:
        True if a row was deleted, False if not found.
    """
    try:
        c = _conn()
        cur = c.cursor()
        prefix = "[DELETED]"
        if reason:
            prefix = f"[DELETED] {reason}"
        cur.execute(
            f"""
            UPDATE {TABLE}
            SET confidence = 'deleted',
                content = CONCAT(content, E'\\n\\n{prefix}'),
                {_upsert_updated()}
            WHERE id = %s
            """,
            (sb_id,),
        )
        changed = cur.rowcount > 0
        if changed:
            events_append(sb_id, "delete", metadata={"reason": reason})
        c.commit()
        cur.close()
        c.close()
        return changed
    except psycopg2.Error as e:
        print(f"error (delete_fact): {e}", file=sys.stderr)
        return False


def hard_delete_event(event_id: int) -> bool:
    """
    Hard-delete an audit event from the second_brain_events table.

    WARNING: This permanently removes the event record. Use only for
    compliance or data-retention cleanup where the event itself
    contains no value.

    Args:
        event_id: The second_brain_events row id to delete.

    Returns:
        True if a row was deleted, False if not found.
    """
    try:
        c = _conn()
        cur = c.cursor()
        cur.execute(
            f"DELETE FROM {EVENTS_TABLE} WHERE id = %s",
            (event_id,),
        )
        deleted = cur.rowcount > 0
        c.commit()
        cur.close()
        c.close()
        return deleted
    except psycopg2.Error as e:
        print(f"error (hard_delete_event): {e}", file=sys.stderr)
        return False
