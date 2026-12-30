#!/usr/bin/env python3
"""
CLI entry point for running second-brain queries from the command line.

Usage:
    python3 -m second_brain query "market" --limit 10
    python3 -m second_brain count
    python3 -m second_brain stats
    python3 -m second_brain search "403" --field content

Environment:
    SB_DB_HOST, SB_DB_PORT, SB_DB_NAME, SB_DB_USER, SB_TABLE
    (same as knowledge_hygiene.py defaults)

Requires: psycopg2  (pip install psycopg2-binary)
"""
import argparse
import json
import os
import sys

from second_brain import (
    TABLE,
    CONFIDENCE_ORDER,
    query,
    search,
    query_by_tag,
    count,
    get_recent,
    get_expiring_soon,
    get_by_confidence,
    insert_fact,
    upsert_fact,
)

import psycopg2
import psycopg2.json as pjson

DB = dict(
    host=os.environ.get("SB_DB_HOST", "/var/run/postgresql"),
    port=int(os.environ.get("SB_DB_PORT", "5432")),
    dbname=os.environ.get("SB_DB_NAME", "ecosystem_central"),
    user=os.environ.get("SB_DB_USER", os.environ.get("USER", "")),
)


def _conn():
    return psycopg2.connect(**DB)


def cmd_count(_args):
    """Print row counts grouped by category × confidence."""
    result = count()
    print(json.dumps(result, indent=2, default=str))


def cmd_query(args):
    """Query facts with optional filters."""
    rows = query(
        topic=args.topic if args.topic else None,
        category=args.category if args.category else None,
        confidence=args.confidence if args.confidence else None,
        tag=args.tag if args.tag else None,
        limit=args.limit,
    )
    print(json.dumps(rows, indent=2, default=str))


def cmd_search(args):
    """Search facts by partial topic or content match."""
    rows = search(
        pattern=args.pattern,
        category=args.category if args.category else None,
        min_confidence=args.min_confidence if args.min_confidence else None,
        match_field=args.field if args.field else "topic",
        limit=args.limit,
    )
    print(json.dumps(rows, indent=2, default=str))


def cmd_stats(_args):
    """Print summary statistics about the second brain."""
    c = _conn()
    cur = c.cursor()
    # Total non-expired
    cur.execute(f"SELECT count(*) FROM {TABLE} WHERE confidence NOT IN ('expired','deleted')")
    total = cur.fetchone()[0]
    # By confidence
    cur.execute(f"""
        SELECT confidence, count(*) FROM {TABLE}
        WHERE confidence NOT IN ('expired','deleted')
        GROUP BY 1 ORDER BY 2 DESC
    """)
    confs = dict(cur.fetchall())
    # By category
    cur.execute(f"""
        SELECT COALESCE(category, '(none)'), count(*) FROM {TABLE}
        WHERE confidence NOT IN ('expired','deleted')
        GROUP BY 1 ORDER BY 2 DESC
    """)
    cats = dict(cur.fetchall())
    # Expiring soon (next 7 days)
    cur.execute(f"""
        SELECT count(*) FROM {TABLE}
        WHERE expires_at IS NOT NULL
          AND expires_at <= now() + interval '7 days'
          AND confidence NOT IN ('expired','deleted')
    """)
    expiring = cur.fetchone()[0]
    # Expired count
    cur.execute(f"SELECT count(*) FROM {TABLE} WHERE confidence = 'expired'")
    expired = cur.fetchone()[0]

    cur.close()
    c.close()

    print(f"Total facts:           {total}")
    print(f"Expired:               {expired}")
    print(f"Expiring in 7 days:    {expiring}")
    print(f"\nBy confidence:")
    for level, n in sorted(confs.items(), key=lambda x: -x[1]):
        print(f"  {level:12s}: {n}")
    print(f"\nBy category:")
    for cat, n in sorted(cats.items(), key=lambda x: -x[1])[:10]:
        print(f"  {cat:30s}: {n}")
    if len(cats) > 10:
        print(f"  ... and {len(cats) - 10} more categories")


def cmd_recent(args):
    """Print most recent facts."""
    rows = get_recent(limit=args.limit)
    print(json.dumps(rows, indent=2, default=str))


def cmd_expiring(args):
    """Print facts expiring soon."""
    days = args.days
    rows = get_expiring_soon(days=days)
    print(f"Facts expiring in {days} days: {len(rows)}")
    print(json.dumps(rows, indent=2, default=str))


def cmd_insert(args):
    """Insert a new fact."""
    import psycopg2.json
    from datetime import datetime

    c = _conn()
    cur = c.cursor()
    cur.execute(
        f"""INSERT INTO {TABLE}
            (topic, content, category, confidence, expires_at, tags)
            VALUES (%s, %s, %s, %s, %s, %s)
            RETURNING id, topic, confidence, created_at""",
        (args.topic, args.content, args.category,
         args.confidence, args.expires if args.expires else None,
         psycopg2.json.Json(args.tags.split(",") if args.tags else [])),
    )
    row = cur.fetchone()
    c.commit()
    cur.close()
    c.close()
    print(f"Inserted: id={row['id']} topic={row['topic']} confidence={row['confidence']} created={row['created_at']}")


def cmd_upsert(args):
    """Upsert a fact (insert or update by topic)."""
    import psycopg2.json
    from datetime import datetime

    c = _conn()
    cur = c.cursor()
    cur.execute(
        f"""INSERT INTO {TABLE}
            (topic, content, category, confidence, expires_at, tags)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (topic) DO UPDATE
            SET content = EXCLUDED.content,
                category = EXCLUDED.category,
                confidence = EXCLUDED.confidence,
                expires_at = EXCLUDED.expires_at,
                tags = EXCLUDED.tags,
                updated_at = now()
            RETURNING id, topic, confidence""",
        (args.topic, args.content, args.category,
         args.confidence, args.expires if args.expires else None,
         psycopg2.json.Json(args.tags.split(",") if args.tags else [])),
    )
    row = cur.fetchone()
    c.commit()
    cur.close()
    c.close()
    print(f"Upserted: id={row['id']} topic={row['topic']} confidence={row['confidence']}")


def main():
    ap = argparse.ArgumentParser(
        description="Second-brain CLI — query, search, and manage agent knowledge",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""\
Examples:
  python3 -m second_brain query "market"
  python3 -m second_brain search "403" --field content
  python3 -m second_brain stats
  python3 -m second_brain count
  python3 -m second_brain recent --limit 5
  python3 -m second_brain expiring --days 7
  python3 -m second_brain insert "topic" "content" --category fact --confidence high
  python3 -m second_brain upsert "topic" "content" --category rule --confidence medium

Env vars (defaults shown):
  SB_DB_HOST=localhost
  SB_DB_PORT=5432
  SB_DB_NAME=ecosystem_central
  SB_DB_USER=current_user
  SB_TABLE=altair.second_brain
""",
    )
    sub = ap.add_subparsers(dest="command", required=True)

    # query
    p_query = sub.add_parser("query", help="Query facts with filters")
    p_query.add_argument("topic", nargs="?", help="Exact topic match")
    p_query.add_argument("--category", help="Filter by category")
    p_query.add_argument("--confidence", help="Filter by confidence level")
    p_query.add_argument("--tag", help="Filter by tag")
    p_query.add_argument("--limit", type=int, default=20)

    # search
    p_search = sub.add_parser("search", help="Partial-match search")
    p_search.add_argument("pattern", help="Substring to search for")
    p_search.add_argument("--field", choices=["topic", "content"], default="topic")
    p_search.add_argument("--category", help="Filter by category")
    p_search.add_argument("--min-confidence", dest="min_confidence",
                          choices=["high", "medium", "low"],
                          help="Minimum confidence level")
    p_search.add_argument("--limit", type=int, default=20)

    # count
    sub.add_parser("count", help="Row counts by category × confidence")

    # stats
    sub.add_parser("stats", help="Summary statistics")

    # recent
    p_recent = sub.add_parser("recent", help="Most recent facts")
    p_recent.add_argument("--limit", type=int, default=10)

    # expiring
    p_expiring = sub.add_parser("expiring", help="Facts expiring soon")
    p_expiring.add_argument("--days", type=int, default=7,
                            help="Show facts expiring within N days (default: 7)")

    # insert
    p_insert = sub.add_parser("insert", help="Insert a new fact")
    p_insert.add_argument("topic", help="Topic name")
    p_insert.add_argument("content", help="Fact content")
    p_insert.add_argument("--category", default="fact")
    p_insert.add_argument("--confidence", default="medium",
                          choices=["high", "medium", "low"])
    p_insert.add_argument("--expires", help="Expiration date (ISO format)")
    p_insert.add_argument("--tags", help="Comma-separated tags")

    # upsert
    p_upsert = sub.add_parser("upsert", help="Insert or update by topic")
    p_upsert.add_argument("topic", help="Topic name")
    p_upsert.add_argument("content", help="Fact content")
    p_upsert.add_argument("--category", default="fact")
    p_upsert.add_argument("--confidence", default="medium",
                          choices=["high", "medium", "low"])
    p_upsert.add_argument("--expires", help="Expiration date (ISO format)")
    p_upsert.add_argument("--tags", help="Comma-separated tags")

    args = ap.parse_args()

    commands = {
        "query": cmd_query,
        "search": cmd_search,
        "count": cmd_count,
        "stats": cmd_stats,
        "recent": cmd_recent,
        "expiring": cmd_expiring,
        "insert": cmd_insert,
        "upsert": cmd_upsert,
    }

    try:
        commands[args.command](args)
    except psycopg2.Error as e:
        print(f"database error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
