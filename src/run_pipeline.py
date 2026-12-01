import argparse
import logging
import sys
import uuid

from src.agents.gold_agent import run_gold_agent
from src.agents.quality_agent import run_quality_agent
from src.agents.schema_agent import run_schema_agent
from src.agents.semantic_agent import build_category_lookup
from src.bronze import ingest_bronze
from src.config import DATA_PATH
from src.db import fetch_dicts, finish_run, get_connection, init_schemas, start_run
from src.gold import build_gold_layer
from src.llm_client import LLMClient
from src.silver import transform_to_silver

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("pipeline")


def run_dq_assertions(conn, rules: list[dict]) -> list[dict]:
    results = []
    for rule in rules:
        sql = rule.get("validation_sql")
        if not sql:
            continue
        try:
            res = fetch_dicts(conn, sql)
            violations = list(res[0].values())[0] if res else 0
            results.append({"rule_id": rule.get("rule_id"), "violations": int(violations), "passed": int(violations) == 0})
        except Exception as exc:
            results.append({"rule_id": rule.get("rule_id"), "error": str(exc), "passed": False})
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="Turgon AI Medallion Pipeline")
    parser.add_argument("--auto-approve", action="store_true", help="Auto-approve agent proposals (skip HITL prompt)")
    args = parser.parse_args()

    run_id = f"run-{uuid.uuid4().hex[:12]}"
    llm = LLMClient()
    logger.info("Starting pipeline %s (LLM provider=%s)", run_id, llm.cfg.provider)

    with get_connection() as conn:
        init_schemas(conn)
        start_run(conn, run_id)

        try:
            bronze_stats = ingest_bronze(conn, DATA_PATH, run_id)

            schema_proposal = run_schema_agent(conn, llm, run_id, auto_approve=args.auto_approve)
            quality_proposal = run_quality_agent(conn, llm, run_id, auto_approve=args.auto_approve)
            category_lookup = build_category_lookup(conn, llm, run_id)
            gold_proposal = run_gold_agent(conn, llm, run_id, auto_approve=args.auto_approve)

            if not args.auto_approve:
                logger.info("HITL Gate: %d DQ rules and %d Gold models proposed.",
                            len(quality_proposal.get("rules", [])),
                            len(gold_proposal.get("models", [])))
                answer = input("Approve agent proposals and proceed to Silver/Gold execution? [y/N]: ").strip().lower()
                if answer not in {"y", "yes"}:
                    finish_run(conn, run_id, "ABORTED_AT_HITL", {"bronze": bronze_stats})
                    logger.warning("Pipeline aborted at HITL approval gate.")
                    return 1

            silver_stats = transform_to_silver(conn, category_lookup, run_id)
            dq_results = run_dq_assertions(conn, quality_proposal.get("rules", []))
            gold_stats = build_gold_layer(conn, run_id)

            summary = {
                "bronze": bronze_stats,
                "silver": silver_stats,
                "gold": gold_stats,
                "dq_assertions": dq_results,
                "schema_drift_detected": schema_proposal.get("drift_detected", False),
                "llm_tokens_used": llm.total_tokens,
                "llm_estimated_cost_usd": round(llm.total_cost_usd, 6),
            }
            finish_run(conn, run_id, "SUCCEEDED", summary)
            logger.info("Pipeline %s SUCCEEDED. Summary: %s", run_id, summary)
            return 0
        except Exception as exc:
            logger.exception("Pipeline %s FAILED: %s", run_id, exc)
            finish_run(conn, run_id, "FAILED", {"error": str(exc)})
            return 1


if __name__ == "__main__":
    sys.exit(main())
