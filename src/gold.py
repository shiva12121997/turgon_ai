import logging

import psycopg2

from src.config import SQL_DIR
from src.db import fetch_dicts, log_lineage

logger = logging.getLogger(__name__)

GOLD_TABLES = [
    "gold.sla_compliance_by_category_priority",
    "gold.building_maintenance_cost_summary",
    "gold.vendor_and_team_performance",
]


def build_gold_layer(conn: psycopg2.extensions.connection, run_id: str) -> dict[str, int]:
    sql_path = SQL_DIR / "02_gold_models.sql"
    with conn.cursor() as cur:
        cur.execute(sql_path.read_text(encoding="utf-8"))

    silver_count = fetch_dicts(conn, "SELECT COUNT(*) AS cnt FROM silver.tickets")[0]["cnt"]
    counts: dict[str, int] = {}
    for table in GOLD_TABLES:
        cnt = fetch_dicts(conn, f"SELECT COUNT(*) AS cnt FROM {table}")[0]["cnt"]
        counts[table] = cnt
        log_lineage(
            conn,
            run_id=run_id,
            source_layer="silver",
            target_layer="gold",
            source_object="silver.tickets",
            target_object=table,
            rows_read=silver_count,
            rows_written=cnt,
            rows_rejected=0,
            executed_by="gold.build_gold_layer",
            notes="Idempotent Gold table rebuild",
        )

    logger.info("Gold stage complete: %s", counts)
    return counts
