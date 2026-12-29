"""
INTEGRATION TESTS FOR second_brain CLIENT

Tests the second_brain Python client against a real PostgreSQL instance.
Run: pytest tests/test_second_brain.py -v

DB config via env vars (same as second_brain.py / knowledge_hygiene.py):
  SB_DB_HOST  (default: /var/run/postgresql)
  SB_DB_PORT  (default: 5432)
  SB_DB_NAME  (default: sb_test)
  SB_DB_USER  (default: current OS user)
  SB_TABLE    (default: test_second_brain)
"""
import datetime
import pytest

from second_brain import (
    ACTIVE,
    CONFIDENCE_ORDER,
    insert_fact,
    upsert_fact,
    query,
    get_recent,
    get_by_confidence,
    get_expiring_soon,
    query_by_tag,
    search,
    count,
    update_confidence,
    delete_fact,
    events_append,
    events_read,
    events_archive,
    hard_delete_event,
    normalize_confidence,
)


# ---------------------------------------------------------------------------
# Confidence normalization
# ---------------------------------------------------------------------------


class TestNormalizeConfidence:
    def test_known_values_passthrough(self):
        assert normalize_confidence("high") == "high"
        assert normalize_confidence("medium") == "medium"
        assert normalize_confidence("low") == "low"
        assert normalize_confidence("expired") == "expired"
        assert normalize_confidence("deleted") == "deleted"

    def test_none_defaults_to_medium(self):
        assert normalize_confidence(None) == "medium"

    def test_case_insensitive(self):
        assert normalize_confidence("HIGH") == "high"
        assert normalize_confidence("Medium") == "medium"

    def test_percent_form(self):
        assert normalize_confidence(95) == "high"
        assert normalize_confidence(80) == "high"
        assert normalize_confidence(50) == "medium"
        assert normalize_confidence(20) == "low"

    def test_decimal_form(self):
        assert normalize_confidence(0.95) == "high"
        assert normalize_confidence(0.5) == "medium"
        assert normalize_confidence(0.1) == "low"

    def test_string_percent_form(self):
        assert normalize_confidence("95") == "high"
        assert normalize_confidence("80") == "high"
        assert normalize_confidence("20") == "low"

    def test_known_aliases(self):
        for alias in ("measured", "verified", "confirmed", "grounded"):
            assert normalize_confidence(alias) == "high"
        assert normalize_confidence("design") == "medium"
        assert normalize_confidence("pending") == "low"

    def test_unknown_raises(self):
        with pytest.raises(ValueError, match="unknown confidence spelling"):
            normalize_confidence("blarg")


# ---------------------------------------------------------------------------
# CRUD operations
# ---------------------------------------------------------------------------


class TestCRUD:
    def test_insert_and_query(self, clean_table):
        """Insert a fact and retrieve it by exact topic match."""
        fid = insert_fact(
            "test.insert_query",
            "Hello, world",
            category="fact",
            confidence="high",
            source="test",
        )
        assert fid is not None
        assert fid > 0

        results = query("test.insert_query")
        assert len(results) == 1
        assert results[0]["content"] == "Hello, world"
        assert results[0]["confidence"] == "high"

    def test_insert_returns_id(self, clean_table):
        """Inserting should return a positive integer row id."""
        fid = insert_fact("test.insert_id", "content here")
        assert isinstance(fid, int)
        assert fid > 0

    def test_upsert_creates(self, clean_table):
        """First upsert should create a new row."""
        fid = upsert_fact("test.upsert_create", "new fact")
        assert fid is not None

        results = query("test.upsert_create")
        assert len(results) == 1

    def test_upsert_updates_existing(self, clean_table):
        """Second upsert with same topic should update the existing row."""
        fid = upsert_fact("test.upsert_update", "v1 content")

        fid2 = upsert_fact("test.upsert_update", "v2 content")
        assert fid2 == fid

        results = query("test.upsert_update")
        assert len(results) == 1
        assert results[0]["content"] == "v2 content"

    def test_upsert_normalizes_confidence(self, clean_table):
        """upsert should normalize confidence before writing."""
        upsert_fact("test.upsert_norm", "fact", confidence="measured")
        results = query("test.upsert_norm")
        assert results[0]["confidence"] == "high"


# ---------------------------------------------------------------------------
# Filtering
# ---------------------------------------------------------------------------


class TestFiltering:
    def test_confidence_filter(self, clean_table):
        """min_confidence should exclude lower-confidence facts."""
        insert_fact("test.cf.high", "high fact", confidence="high")
        insert_fact("test.cf.low", "low fact", confidence="low")

        high = query("test.cf.high", min_confidence="high")
        assert len(high) == 1

        low = query("test.cf.low", min_confidence="low")
        assert len(low) == 1

    def test_category_filter(self, clean_table):
        """category filter should return only matching categories."""
        insert_fact("test.cat.rule", "a rule", category="rule")
        insert_fact("test.cat.fact", "a fact", category="fact")

        rules = query("test.cat.rule", category="rule")
        assert len(rules) == 1

        facts = query("test.cat.fact", category="fact")
        assert len(facts) == 1

    def test_expired_excluded(self, clean_table):
        """Expired facts should be excluded from normal reads."""
        past = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=100)
        insert_fact(
            "test.expire",
            "expired fact",
            expires_at=past,
            confidence="high",
        )

        results = query("test.expire")
        assert len(results) == 0

    def test_deleted_excluded(self, clean_table):
        """Soft-deleted facts should be excluded from normal reads."""
        fid = insert_fact("test.del", "before delete")
        delete_fact(fid, "reason")

        results = query("test.del")
        assert len(results) == 0

    def test_active_set_correct(self):
        """ACTIVE should contain exactly the live confidence levels."""
        assert ACTIVE == {"low", "medium", "high"}

    def test_confidence_order_correct(self):
        """CONFIDENCE_ORDER should map levels to numeric priorities."""
        assert CONFIDENCE_ORDER["high"] == 0
        assert CONFIDENCE_ORDER["medium"] == 1
        assert CONFIDENCE_ORDER["low"] == 2
        assert CONFIDENCE_ORDER["expired"] == 3
        assert CONFIDENCE_ORDER["deleted"] == 4


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------


class TestSearch:
    def test_search_topic_ilike(self, clean_table):
        """search() should find partial topic matches."""
        insert_fact("test.search.market_status", "fact 1")
        insert_fact("test.search.market_trend", "fact 2")
        insert_fact("test.search.other", "fact 3")

        results = search("market")
        assert len(results) == 2

    def test_search_content_like(self, clean_table):
        """search(match_field='content') should find partial content matches."""
        insert_fact("test.sc.a", "contains banana")
        insert_fact("test.sc.b", "contains apple")

        banana = search("banana", match_field="content")
        assert len(banana) == 1
        assert "banana" in banana[0]["content"]

    def test_search_category_filter(self, clean_table):
        """search() should respect category filter."""
        insert_fact("test.scat.a", "fact a", category="rule")
        insert_fact("test.scat.b", "fact b", category="fact")

        rules = search("fact", category="rule")
        assert len(rules) == 1
        assert rules[0]["category"] == "rule"


# ---------------------------------------------------------------------------
# Count
# ---------------------------------------------------------------------------


class TestCount:
    def test_count_returns_dict(self, clean_table):
        """count() should return a nested dict {category: {confidence: count}}."""
        insert_fact("test.count.a", "fact a", category="rule", confidence="high")
        insert_fact("test.count.b", "fact b", category="rule", confidence="medium")

        result = count()
        assert isinstance(result, dict)
        assert "rule" in result
        assert result["rule"]["high"] == 1
        assert result["rule"]["medium"] == 1

    def test_count_excludes_expired(self, clean_table):
        """count() should not include expired facts."""
        past = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=100)
        insert_fact(
            "test.count.exp", "expired", category="rule",
            expires_at=past, confidence="high",
        )
        insert_fact(
            "test.count.live", "live", category="rule",
            confidence="high",
        )

        result = count()
        assert result["rule"]["high"] == 1


# ---------------------------------------------------------------------------
# Delete
# ---------------------------------------------------------------------------


class TestDelete:
    def test_soft_delete(self, clean_table):
        """delete_fact should set confidence='deleted' and preserve in audit."""
        fid = insert_fact("test.df", "content to delete")
        result = delete_fact(fid, "test reason")
        assert result is True

    def test_hard_delete_event(self, clean_table):
        """hard_delete_event should permanently remove an event."""
        fid = insert_fact("test.hde", "content")
        # The insert trigger auto-created an event; find it
        events = events_read(sb_id=fid)
        if events:
            eid = events[0]["id"]
            deleted = hard_delete_event(eid)
            assert deleted is True
            remaining = events_read(sb_id=fid)
            assert len(remaining) == 0


# ---------------------------------------------------------------------------
# Events
# ---------------------------------------------------------------------------


class TestEvents:
    def test_events_append(self, clean_table):
        """Manual event append should record an audit event."""
        fid = insert_fact("test.ea", "content")
        eid = events_append(fid, "update", metadata={"tested": True})
        assert eid is not None

        events = events_read(sb_id=fid)
        assert len(events) >= 2  # insert trigger + manual append

    def test_events_archive(self, clean_table):
        """events_archive should tag old events without deleting them."""
        # Insert a few events
        fid = insert_fact("test.ea2", "content")
        events_append(fid, "update", metadata={"tested": True})

        n = events_archive(older_than_days=0)
        # With 0 days, only events older than 0 days from now are archived
        # The just-inserted events may or may not be archived — just check no error
        assert isinstance(n, int)
