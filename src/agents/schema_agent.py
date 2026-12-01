import logging
from typing import Any

import psycopg2

from src.db import fetch_dicts, log_proposal
from src.llm_client import LLMClient

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """You are a senior data engineer designing a PostgreSQL Silver layer from a raw Bronze table.
Given sample rows and column metadata, return strict JSON with:
{
  "target_table": "silver.tickets",
  "columns": [{"name": "...", "type": "...", "nullable": true/false, "source_expr": "..."}],
  "ddl_sql": "CREATE TABLE IF NOT EXISTS ...",
  "drift_notes": "..."
}
Be concise, use standard PostgreSQL types (TIMESTAMPTZ, NUMERIC, INTEGER, BOOLEAN, TEXT, TEXT[]), and include lineage back to bronze_row_hash."""


def run_schema_agent(
    conn: psycopg2.extensions.connection,
    llm: LLMClient,
    run_id: str,
    auto_approve: bool = True,
) -> dict[str, Any]:
    samples = fetch_dicts(
        conn,
        """
        SELECT ticket_id, created_at, resolved_at, category, priority, status,
               building, description, submitted_by, assigned_to, resolution_notes, cost, sla_hours
        FROM bronze.raw_tickets
        LIMIT 8
        """,
    )
    bronze_cols = fetch_dicts(
        conn,
        """
        SELECT column_name, data_type
        FROM information_schema.columns
        WHERE table_schema = 'bronze' AND table_name = 'raw_tickets'
        ORDER BY ordinal_position
        """,
    )
    silver_cols = fetch_dicts(
        conn,
        """
        SELECT column_name, data_type
        FROM information_schema.columns
        WHERE table_schema = 'silver' AND table_name = 'tickets'
        ORDER BY ordinal_position
        """,
    )

    bronze_names = {c["column_name"] for c in bronze_cols} - {"id", "source_file", "source_row_num", "ingested_at", "row_hash"}
    silver_names = {c["column_name"] for c in silver_cols}
    expected_mapped = {
        "ticket_id", "created_at", "resolved_at", "raw_category", "priority",
        "status", "building", "description", "submitted_by", "assigned_to",
        "resolution_notes", "cost_usd", "sla_hours",
    }
    unmapped_bronze = sorted(
        bronze_names - silver_names - {"category", "cost"}
    )

    def fallback() -> dict[str, Any]:
        return {
            "target_table": "silver.tickets",
            "columns": [
                {"name": "ticket_id", "type": "TEXT PRIMARY KEY", "nullable": False, "source_expr": "TRIM(ticket_id)"},
                {"name": "created_at", "type": "TIMESTAMPTZ", "nullable": True, "source_expr": "multi_format_ts(created_at)"},
                {"name": "resolved_at", "type": "TIMESTAMPTZ", "nullable": True, "source_expr": "multi_format_ts(resolved_at)"},
                {"name": "canonical_category", "type": "TEXT", "nullable": False, "source_expr": "semantic_map(category)"},
                {"name": "priority", "type": "TEXT", "nullable": False, "source_expr": "normalize_priority(priority)"},
                {"name": "status", "type": "TEXT", "nullable": False, "source_expr": "normalize_status(status)"},
                {"name": "cost_usd", "type": "NUMERIC(12,2)", "nullable": True, "source_expr": "parse_non_negative_usd(cost)"},
                {"name": "sla_hours", "type": "INTEGER", "nullable": True, "source_expr": "parse_positive_int(sla_hours)"},
            ],
            "ddl_sql": "CREATE TABLE IF NOT EXISTS silver.tickets (...); -- matches sql/01_init_schemas.sql",
            "drift_notes": (
                f"No unexpected bronze drift detected (unmapped={unmapped_bronze}). "
                f"Existing silver.tickets has {len(silver_cols)} typed columns."
            ),
        }

    user_prompt = (
        f"Bronze columns: {bronze_names}\n"
        f"Current Silver columns: {[c['column_name'] for c in silver_cols]}\n"
        f"Unmapped bronze columns: {unmapped_bronze}\n"
        f"Sample bronze rows: {samples[:5]}"
    )
    resp = llm.complete_json(SYSTEM_PROMPT, user_prompt, fallback_fn=fallback)
    proposal = resp.parsed_json if isinstance(resp.parsed_json, dict) else fallback()
    proposal["unmapped_bronze_columns"] = unmapped_bronze
    proposal["drift_detected"] = bool(unmapped_bronze)

    status = "APPROVED" if auto_approve else "PENDING"
    log_proposal(
        conn,
        run_id=run_id,
        agent_name="SchemaInferenceAgent",
        proposal_type="SILVER_DDL_AND_DRIFT",
        summary=f"Proposed typed silver.tickets schema ({len(silver_cols)} cols); drift={bool(unmapped_bronze)}",
        payload=proposal,
        status=status,
        approved_by="auto_approve" if auto_approve else None,
        tokens_used=resp.tokens_used,
        estimated_cost_usd=resp.estimated_cost_usd,
    )
    logger.info(
        "SchemaAgent complete (provider=%s, tokens=%d, drift=%s)",
        resp.provider,
        resp.tokens_used,
        bool(unmapped_bronze),
    )
    return proposal
