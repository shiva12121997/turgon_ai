import logging
from typing import Any

import psycopg2

from src.db import fetch_dicts, log_proposal
from src.llm_client import LLMClient

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """You are a senior data quality engineer. Given a statistical profile of bronze.raw_tickets, return strict JSON:
{
  "rules": [
    {
      "rule_id": "DQ-01",
      "column": "...",
      "rule": "Natural language description of cleaning/validation rule",
      "why_it_matters": "Business and analytical impact if left uncleaned",
      "validation_sql": "SELECT COUNT(*) AS violations FROM silver.tickets WHERE ..."
    }
  ]
}
Provide 5-7 high-impact rules covering nulls, duplicates, timestamps, negative/dirty financials, and sentinel strings."""


def profile_bronze(conn: psycopg2.extensions.connection) -> dict[str, Any]:
    stats = fetch_dicts(
        conn,
        """
        SELECT
            COUNT(*) AS total_rows,
            COUNT(DISTINCT ticket_id) AS distinct_ticket_ids,
            COUNT(*) FILTER (WHERE NULLIF(TRIM(ticket_id), '') IS NULL) AS missing_ticket_id,
            COUNT(*) FILTER (WHERE NULLIF(TRIM(created_at), '') IS NULL) AS missing_created_at,
            COUNT(*) FILTER (WHERE NULLIF(TRIM(resolved_at), '') IS NULL) AS missing_resolved_at,
            COUNT(*) FILTER (WHERE NULLIF(TRIM(priority), '') IS NULL) AS missing_priority,
            COUNT(*) FILTER (WHERE NULLIF(TRIM(cost), '') IS NULL) AS missing_cost,
            COUNT(*) FILTER (WHERE cost ~ '^-' ) AS negative_cost_strings,
            COUNT(*) FILTER (WHERE cost ~ '^\\$' ) AS currency_prefixed_cost,
            COUNT(*) FILTER (WHERE UPPER(TRIM(COALESCE(cost, ''))) IN ('N/A', 'TBD', 'ERROR', 'NULL')) AS sentinel_cost,
            COUNT(*) FILTER (WHERE UPPER(TRIM(COALESCE(status, ''))) IN ('', 'NULL', 'UNKNOWN', '???')) AS invalid_status,
            COUNT(*) FILTER (WHERE UPPER(TRIM(COALESCE(building, ''))) IN ('', 'UNKNOWN', '???', 'TEST BUILDING')) AS invalid_building,
            COUNT(DISTINCT category) AS distinct_categories,
            COUNT(DISTINCT priority) AS distinct_priorities
        FROM bronze.raw_tickets
        """,
    )[0]
    return stats


def run_quality_agent(
    conn: psycopg2.extensions.connection,
    llm: LLMClient,
    run_id: str,
    auto_approve: bool = True,
) -> dict[str, Any]:
    profile = profile_bronze(conn)

    def fallback() -> dict[str, Any]:
        return {
            "rules": [
                {
                    "rule_id": "DQ-01",
                    "column": "ticket_id",
                    "rule": "Deduplicate by ticket_id keeping the most complete/latest record; quarantine rows with missing ticket_id.",
                    "why_it_matters": "Prevents double-counting tickets in SLA and cost aggregations.",
                    "validation_sql": "SELECT COUNT(*) - COUNT(DISTINCT ticket_id) AS violations FROM silver.tickets;",
                },
                {
                    "rule_id": "DQ-02",
                    "column": "cost",
                    "rule": "Strip '$' and commas; nullify sentinel strings (N/A, TBD, error) and negative costs with a quality_flag.",
                    "why_it_matters": "Negative or string costs break SUM/AVG financial rollups and understate facility spend.",
                    "validation_sql": "SELECT COUNT(*) AS violations FROM silver.tickets WHERE cost_usd < 0;",
                },
                {
                    "rule_id": "DQ-03",
                    "column": "created_at / resolved_at",
                    "rule": "Parse heterogeneous date formats to UTC TIMESTAMPTZ; if resolved_at < created_at, nullify resolved_at and flag.",
                    "why_it_matters": "Impossible negative resolution durations corrupt mean/p95 SLA metrics.",
                    "validation_sql": "SELECT COUNT(*) AS violations FROM silver.tickets WHERE resolved_at < created_at;",
                },
                {
                    "rule_id": "DQ-04",
                    "column": "sla_hours",
                    "rule": "Parse positive integers only; values <= 0 or non-numeric become NULL and are flagged.",
                    "why_it_matters": "Zero or negative SLA targets cause division-by-zero or false SLA breaches.",
                    "validation_sql": "SELECT COUNT(*) AS violations FROM silver.tickets WHERE sla_hours <= 0;",
                },
                {
                    "rule_id": "DQ-05",
                    "column": "priority / status / building",
                    "rule": "Map 22 priority variants to 5 canonical levels; map sentinel status/building ('???', 'unknown', 'NULL', 'test building') to 'Unknown' / is_valid_building=false.",
                    "why_it_matters": "Consolidates fragmented group-bys and excludes test records from executive reporting.",
                    "validation_sql": "SELECT COUNT(*) AS violations FROM silver.tickets WHERE priority NOT IN ('Critical', 'High', 'Medium', 'Low', 'Unknown');",
                },
            ]
        }

    user_prompt = f"Bronze dataset profile:\n{profile}"
    resp = llm.complete_json(SYSTEM_PROMPT, user_prompt, fallback_fn=fallback)
    proposal = resp.parsed_json if isinstance(resp.parsed_json, dict) else fallback()
    proposal["bronze_profile"] = profile

    log_proposal(
        conn,
        run_id=run_id,
        agent_name="DataQualityAgent",
        proposal_type="DATA_QUALITY_RULES",
        summary=f"Profiled {profile['total_rows']} bronze rows; proposed {len(proposal.get('rules', []))} DQ rules",
        payload=proposal,
        status="APPROVED" if auto_approve else "PENDING",
        approved_by="auto_approve" if auto_approve else None,
        tokens_used=resp.tokens_used,
        estimated_cost_usd=resp.estimated_cost_usd,
    )
    logger.info(
        "QualityAgent complete (provider=%s, tokens=%d, rules=%d)",
        resp.provider,
        resp.tokens_used,
        len(proposal.get("rules", [])),
    )
    return proposal
