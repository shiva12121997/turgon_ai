from datetime import datetime, timezone
import logging
import re
from typing import Any

import psycopg2
from psycopg2.extras import Json, execute_values

from src.agents.semantic_agent import extract_text_enrichment
from src.db import fetch_dicts, log_lineage

logger = logging.getLogger(__name__)

SENTINEL_STRINGS = {"", "null", "none", "n/a", "na", "tbd", "error", "unknown", "???"}

TIMESTAMP_FORMATS = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%dT%H:%M:%S",
    "%d-%b-%Y %H:%M",
    "%Y-%m-%d",
    "%m/%d/%Y %I:%M %p",
    "%m/%d/%Y %H:%M",
    "%m/%d/%Y",
    "%d/%m/%Y",
)

PRIORITY_MAP = {
    "crit": "Critical",
    "critical": "Critical",
    "urgent!!!": "Critical",
    "urgent": "Critical",
    "asap": "Critical",
    "hi": "High",
    "high": "High",
    "med": "Medium",
    "medium": "Medium",
    "normal": "Medium",
    "lo": "Low",
    "low": "Low",
}

STATUS_MAP = {
    "open": "Open",
    "in progress": "In Progress",
    "pending vendor": "Pending Vendor",
    "escalated": "Escalated",
    "resolved": "Resolved",
    "closed": "Closed",
}


def clean_text(val: str | None) -> str | None:
    if val is None:
        return None
    s = val.strip()
    if s.lower() in SENTINEL_STRINGS:
        return None
    # Repair common UTF-8 decoded as Windows-1252/Latin-1 mojibake (e.g. "â€”" -> "—")
    if "â€" in s or "Ã" in s:
        try:
            s = s.encode("cp1252").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            pass
    return s


def parse_timestamp(val: str | None) -> tuple[datetime | None, str | None]:
    cleaned = clean_text(val)
    if cleaned is None:
        return None, None
    for fmt in TIMESTAMP_FORMATS:
        try:
            dt = datetime.strptime(cleaned, fmt)
            return dt.replace(tzinfo=timezone.utc), None
        except ValueError:
            continue
    return None, "unparseable_timestamp"


def parse_cost(val: str | None) -> tuple[float | None, str | None]:
    cleaned = clean_text(val)
    if cleaned is None:
        return None, None
    normalized = re.sub(r"[$,\s]", "", cleaned)
    try:
        amount = round(float(normalized), 2)
    except ValueError:
        return None, "unparseable_cost"
    if amount < 0:
        return None, "negative_cost_nullified"
    return amount, None


def parse_sla_hours(val: str | None) -> tuple[int | None, str | None]:
    cleaned = clean_text(val)
    if cleaned is None:
        return None, None
    try:
        hours = int(float(cleaned))
    except ValueError:
        return None, "unparseable_sla"
    if hours <= 0:
        return None, "non_positive_sla_nullified"
    return hours, None


def normalize_priority(val: str | None) -> str:
    cleaned = clean_text(val)
    if cleaned is None:
        return "Unknown"
    return PRIORITY_MAP.get(cleaned.lower(), "Unknown")


def normalize_status(val: str | None) -> str:
    cleaned = clean_text(val)
    if cleaned is None:
        return "Unknown"
    return STATUS_MAP.get(cleaned.lower(), "Unknown")


def normalize_building(val: str | None) -> tuple[str | None, bool]:
    cleaned = clean_text(val)
    if cleaned is None:
        return None, False
    if cleaned.lower() == "test building":
        return cleaned, False
    return cleaned, True


def _completeness_score(row: dict[str, Any]) -> tuple[int, int]:
    non_empty = sum(
        1
        for k, v in row.items()
        if k not in {"id", "source_file", "source_row_num", "ingested_at", "row_hash"}
        and clean_text(v) is not None
    )
    has_resolved = 1 if clean_text(row.get("resolved_at")) is not None else 0
    return (has_resolved, non_empty)


def transform_to_silver(
    conn: psycopg2.extensions.connection,
    category_lookup: dict[str, str],
    run_id: str,
) -> dict[str, int]:
    bronze_rows = fetch_dicts(
        conn,
        """
        SELECT ticket_id, created_at, resolved_at, category, priority, status,
               building, description, submitted_by, assigned_to, resolution_notes,
               cost, sla_hours, row_hash, ingested_at
        FROM bronze.raw_tickets
        ORDER BY source_row_num ASC
        """,
    )
    rows_read = len(bronze_rows)

    quarantine_records: list[tuple[Any, ...]] = []
    best_by_ticket: dict[str, dict[str, Any]] = {}

    for row in bronze_rows:
        tid = clean_text(row.get("ticket_id"))
        if tid is None:
            quarantine_records.append(
                (row["row_hash"], None, "missing_ticket_id", Json({k: str(v) for k, v in row.items()}))
            )
            continue

        existing = best_by_ticket.get(tid)
        if existing is None:
            best_by_ticket[tid] = row
        else:
            if _completeness_score(row) > _completeness_score(existing):
                quarantine_records.append(
                    (existing["row_hash"], tid, "duplicate_ticket_id_superseded", Json({k: str(v) for k, v in existing.items()}))
                )
                best_by_ticket[tid] = row
            else:
                quarantine_records.append(
                    (row["row_hash"], tid, "duplicate_ticket_id_superseded", Json({k: str(v) for k, v in row.items()}))
                )

    silver_records: list[tuple[Any, ...]] = []
    flagged_count = 0

    for tid, row in best_by_ticket.items():
        flags: list[str] = []
        created_at, c_flag = parse_timestamp(row.get("created_at"))
        if c_flag:
            flags.append(f"created_{c_flag}")

        resolved_at, r_flag = parse_timestamp(row.get("resolved_at"))
        if r_flag:
            flags.append(f"resolved_{r_flag}")

        resolution_hours: float | None = None
        if created_at and resolved_at:
            if resolved_at < created_at:
                flags.append("resolved_before_created")
                resolved_at = None
            else:
                resolution_hours = round((resolved_at - created_at).total_seconds() / 3600.0, 2)

        raw_cat = (row.get("category") or "").strip()
        canonical_cat = category_lookup.get(raw_cat, "Other")

        priority = normalize_priority(row.get("priority"))
        status = normalize_status(row.get("status"))
        building, is_valid_building = normalize_building(row.get("building"))
        if not is_valid_building:
            flags.append("invalid_or_test_building")

        description = clean_text(row.get("description"))
        submitted_by = clean_text(row.get("submitted_by"))
        assigned_to = clean_text(row.get("assigned_to"))
        resolution_notes = clean_text(row.get("resolution_notes"))

        cost_usd, cost_flag = parse_cost(row.get("cost"))
        if cost_flag:
            flags.append(cost_flag)

        sla_hours, sla_flag = parse_sla_hours(row.get("sla_hours"))
        if sla_flag:
            flags.append(sla_flag)

        sla_met: bool | None = None
        if resolution_hours is not None and sla_hours is not None:
            sla_met = resolution_hours <= sla_hours

        urgency, root_cause, is_dup_note = extract_text_enrichment(description, resolution_notes)

        if flags:
            flagged_count += 1

        silver_records.append(
            (
                tid,
                created_at,
                resolved_at,
                resolution_hours,
                raw_cat or None,
                canonical_cat,
                priority,
                status,
                building,
                is_valid_building,
                description,
                submitted_by,
                assigned_to,
                resolution_notes,
                cost_usd,
                sla_hours,
                sla_met,
                urgency,
                root_cause,
                is_dup_note,
                flags,
                row["row_hash"],
            )
        )

    with conn.cursor() as cur:
        cur.execute("TRUNCATE TABLE silver.tickets;")
        execute_values(
            cur,
            """
            INSERT INTO silver.tickets (
                ticket_id, created_at, resolved_at, resolution_hours,
                raw_category, canonical_category, priority, status,
                building, is_valid_building, description, submitted_by,
                assigned_to, resolution_notes, cost_usd, sla_hours, sla_met,
                urgency_signal, root_cause_tag, is_duplicate_note,
                quality_flags, bronze_row_hash
            ) VALUES %s
            """,
            silver_records,
            page_size=1000,
        )

        if quarantine_records:
            execute_values(
                cur,
                """
                INSERT INTO silver.tickets_quarantine (
                    bronze_row_hash, ticket_id, quarantine_reason, raw_payload
                ) VALUES %s
                ON CONFLICT (bronze_row_hash, quarantine_reason) DO NOTHING
                """,
                quarantine_records,
                page_size=500,
            )

    log_lineage(
        conn,
        run_id=run_id,
        source_layer="bronze",
        target_layer="silver",
        source_object="bronze.raw_tickets",
        target_object="silver.tickets",
        rows_read=rows_read,
        rows_written=len(silver_records),
        rows_rejected=len(quarantine_records),
        executed_by="silver.transform_to_silver",
        notes=f"Rows with non-fatal quality flags: {flagged_count}",
    )
    logger.info(
        "Silver stage complete: read=%d, written=%d, quarantined=%d, flagged=%d",
        rows_read,
        len(silver_records),
        len(quarantine_records),
        flagged_count,
    )
    return {
        "rows_read": rows_read,
        "rows_written": len(silver_records),
        "rows_quarantined": len(quarantine_records),
        "rows_with_quality_flags": flagged_count,
    }
