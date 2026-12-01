from datetime import datetime, timezone
from src.silver import (
    clean_text,
    normalize_building,
    normalize_priority,
    normalize_status,
    parse_cost,
    parse_sla_hours,
    parse_timestamp,
)
from src.agents.semantic_agent import _deterministic_category_map, extract_text_enrichment


def test_clean_text_and_mojibake():
    assert clean_text("  hello  ") == "hello"
    assert clean_text("N/A") is None
    assert clean_text("???") is None
    assert clean_text("Critical â€” affects production") == "Critical — affects production"


def test_parse_timestamp_formats():
    for raw in [
        "2024-10-24 14:32:10",
        "2024-07-25T18:27:44",
        "12-Feb-2025 03:21",
        "2025-07-01",
        "02/14/2025 08:16 AM",
        "04/09/2025",
    ]:
        dt, flag = parse_timestamp(raw)
        assert dt is not None and flag is None
        assert dt.tzinfo == timezone.utc


def test_parse_cost():
    assert parse_cost("$3065.86") == (3065.86, None)
    assert parse_cost("-150.00") == (None, "negative_cost_nullified")
    assert parse_cost("TBD") == (None, None)
    assert parse_cost("abc") == (None, "unparseable_cost")


def test_parse_sla_hours():
    assert parse_sla_hours("24") == (24, None)
    assert parse_sla_hours("0") == (None, "non_positive_sla_nullified")
    assert parse_sla_hours("-4") == (None, "non_positive_sla_nullified")
    assert parse_sla_hours("N/A") == (None, None)


def test_normalizers():
    assert normalize_priority("crit") == "Critical"
    assert normalize_priority("urgent!!!") == "Critical"
    assert normalize_priority("hi") == "High"
    assert normalize_priority("Normal") == "Medium"
    assert normalize_priority("") == "Unknown"

    assert normalize_status("Resolved") == "Resolved"
    assert normalize_status("???") == "Unknown"

    assert normalize_building("HQ Floor 2") == ("HQ Floor 2", True)
    assert normalize_building("test building") == ("test building", False)
    assert normalize_building("unknown") == (None, False)


def test_semantic_helpers():
    assert _deterministic_category_map("Exterminator") == "Pest Control"
    assert _deterministic_category_map("power issue") == "Electrical"
    assert _deterministic_category_map("A/C") == "HVAC"
    assert _deterministic_category_map("Vertical Transport") == "Elevators & Transport"

    urg, rc, dup = extract_text_enrichment("smoke detector beeping", "Duplicate of ticket #3098")
    assert urg == "Critical"
    assert rc == "Duplicate/False Alarm"
    assert dup is True
