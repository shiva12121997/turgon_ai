import csv
import hashlib
import json
import logging
from pathlib import Path
from typing import Any

import psycopg2
from psycopg2.extras import execute_values

from src.db import log_lineage

logger = logging.getLogger(__name__)

RAW_COLUMNS = [
    "ticket_id",
    "created_at",
    "resolved_at",
    "category",
    "priority",
    "status",
    "building",
    "description",
    "submitted_by",
    "assigned_to",
    "resolution_notes",
    "cost",
    "sla_hours",
]

AUTO_TAGS: dict[str, tuple[str, str, str]] = {
    "ticket_id": ("NONE", "INTERNAL", "IDENTIFIER"),
    "created_at": ("NONE", "INTERNAL", "TIMESTAMP"),
    "resolved_at": ("NONE", "INTERNAL", "TIMESTAMP"),
    "category": ("NONE", "INTERNAL", "CLASSIFICATION"),
    "priority": ("NONE", "INTERNAL", "OPERATIONS"),
    "status": ("NONE", "INTERNAL", "OPERATIONS"),
    "building": ("NONE", "INTERNAL", "FACILITY"),
    "description": ("POTENTIAL_PII", "INTERNAL", "FREE_TEXT"),
    "submitted_by": ("PII_NAME", "CONFIDENTIAL", "IDENTITY"),
    "assigned_to": ("NONE", "INTERNAL", "VENDOR_OR_TEAM"),
    "resolution_notes": ("POTENTIAL_PII", "INTERNAL", "FREE_TEXT"),
    "cost": ("NONE", "RESTRICTED", "FINANCIAL"),
    "sla_hours": ("NONE", "INTERNAL", "SLA_METRIC"),
}


def compute_row_hash(row: dict[str, Any]) -> str:
    canonical = json.dumps({col: row.get(col, "") for col in RAW_COLUMNS}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def auto_tag_bronze_columns(conn: psycopg2.extensions.connection) -> None:
    rows = [
        ("bronze.raw_tickets", col, "TEXT", pii, sens, dom, "bronze_auto_tagger")
        for col, (pii, sens, dom) in AUTO_TAGS.items()
    ]
    with conn.cursor() as cur:
        execute_values(
            cur,
            """
            INSERT INTO meta.column_metadata (
                table_name, column_name, data_type, pii_tag, sensitivity, domain_tag, tagged_by
            ) VALUES %s
            ON CONFLICT (table_name, column_name) DO UPDATE SET
                pii_tag = EXCLUDED.pii_tag,
                sensitivity = EXCLUDED.sensitivity,
                domain_tag = EXCLUDED.domain_tag,
                updated_at = NOW()
            """,
            rows,
        )


def ingest_bronze(
    conn: psycopg2.extensions.connection,
    csv_path: Path,
    run_id: str,
) -> dict[str, int]:
    if not csv_path.exists():
        raise FileNotFoundError(f"Raw dataset not found at {csv_path}")

    records = []
    with open(csv_path, "r", encoding="utf-8", errors="replace", newline="") as f:
        reader = csv.DictReader(f)
        for idx, row in enumerate(reader, start=1):
            row_hash = compute_row_hash(row)
            records.append(
                tuple(row.get(col) for col in RAW_COLUMNS)
                + (csv_path.name, idx, row_hash)
            )

    rows_read = len(records)
    with conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM bronze.raw_tickets")
        before_count = cur.fetchone()[0]

        execute_values(
            cur,
            f"""
            INSERT INTO bronze.raw_tickets (
                {", ".join(RAW_COLUMNS)}, source_file, source_row_num, row_hash
            ) VALUES %s
            ON CONFLICT (row_hash) DO NOTHING
            """,
            records,
            page_size=1000,
        )

        cur.execute("SELECT COUNT(*) FROM bronze.raw_tickets")
        after_count = cur.fetchone()[0]

    rows_inserted = after_count - before_count
    auto_tag_bronze_columns(conn)

    log_lineage(
        conn,
        run_id=run_id,
        source_layer="raw_file",
        target_layer="bronze",
        source_object=str(csv_path.name),
        target_object="bronze.raw_tickets",
        rows_read=rows_read,
        rows_written=rows_inserted,
        rows_rejected=0,
        executed_by="bronze.ingest_bronze",
        notes=f"Idempotent load: {rows_inserted} new rows, {rows_read - rows_inserted} already present.",
    )
    logger.info(
        "Bronze stage complete: read=%d, inserted=%d, total_bronze=%d",
        rows_read,
        rows_inserted,
        after_count,
    )
    return {
        "rows_read": rows_read,
        "rows_inserted": rows_inserted,
        "total_bronze": after_count,
    }
