import logging
from typing import Any

import psycopg2

from src.db import fetch_dicts, log_proposal
from src.llm_client import LLMClient

logger = logging.getLogger(__name__)

DOMAIN_DESCRIPTION = (
    "Corporate facilities & operations support ticketing across multiple buildings, "
    "in-house teams, and external vendors. Leadership tracks SLA compliance, "
    "maintenance spend per building, and vendor/team resolution performance."
)

SYSTEM_PROMPT = """You are a principal analytics engineer designing a Gold layer in PostgreSQL.
Given the silver.tickets schema and business domain description, propose 3 business-ready Gold models.
Return strict JSON:
{
  "models": [
    {
      "table_name": "gold.<name>",
      "grain": "...",
      "business_purpose": "...",
      "sql": "CREATE TABLE ... AS SELECT ..."
    }
  ],
  "trust_vs_override": "..."
}"""


def run_gold_agent(
    conn: psycopg2.extensions.connection,
    llm: LLMClient,
    run_id: str,
    auto_approve: bool = True,
) -> dict[str, Any]:
    silver_cols = fetch_dicts(
        conn,
        """
        SELECT column_name, data_type
        FROM information_schema.columns
        WHERE table_schema = 'silver' AND table_name = 'tickets'
        ORDER BY ordinal_position
        """,
    )

    def fallback() -> dict[str, Any]:
        return {
            "models": [
                {
                    "table_name": "gold.sla_compliance_by_category_priority",
                    "grain": "canonical_category x priority",
                    "business_purpose": "Tracks SLA compliance %, p95 resolution hours, and open backlog to spot systemic bottlenecks.",
                    "sql": "See sql/02_gold_models.sql (model 1)",
                },
                {
                    "table_name": "gold.building_maintenance_cost_summary",
                    "grain": "building x is_valid_building",
                    "business_purpose": "Identifies high-spend facilities, critical incident concentration, and top issue categories.",
                    "sql": "See sql/02_gold_models.sql (model 2)",
                },
                {
                    "table_name": "gold.vendor_and_team_performance",
                    "grain": "assigned_to",
                    "business_purpose": "Compares internal teams vs. external vendors on resolution rate, SLA adherence, and cost per ticket.",
                    "sql": "See sql/02_gold_models.sql (model 3)",
                },
            ],
            "trust_vs_override": (
                "Trust the agent for brainstorming KPIs and boilerplate SQL structure; "
                "override denominator definitions (e.g., excluding NULL sla_met from SLA %, "
                "filtering is_valid_building=true for executive spend reports)."
            ),
        }

    user_prompt = (
        f"Domain: {DOMAIN_DESCRIPTION}\n"
        f"Silver schema columns: {silver_cols}"
    )
    resp = llm.complete_json(SYSTEM_PROMPT, user_prompt, fallback_fn=fallback)
    proposal = resp.parsed_json if isinstance(resp.parsed_json, dict) else fallback()

    log_proposal(
        conn,
        run_id=run_id,
        agent_name="GoldLayerDesignAgent",
        proposal_type="GOLD_MODEL_DESIGN",
        summary=f"Proposed {len(proposal.get('models', []))} Gold analytical models",
        payload=proposal,
        status="APPROVED" if auto_approve else "PENDING",
        approved_by="auto_approve" if auto_approve else None,
        tokens_used=resp.tokens_used,
        estimated_cost_usd=resp.estimated_cost_usd,
    )
    logger.info(
        "GoldAgent complete (provider=%s, tokens=%d, models=%d)",
        resp.provider,
        resp.tokens_used,
        len(proposal.get("models", [])),
    )
    return proposal
