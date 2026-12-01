from contextlib import contextmanager
import json
import logging
from typing import Any, Iterator

import psycopg2
from psycopg2.extras import Json, RealDictCursor

from src.config import DBConfig, SQL_DIR

logger = logging.getLogger(__name__)


@contextmanager
def get_connection(cfg: DBConfig | None = None) -> Iterator[psycopg2.extensions.connection]:
    cfg = cfg or DBConfig()
    conn = psycopg2.connect(
        host=cfg.host,
        port=cfg.port,
        dbname=cfg.dbname,
        user=cfg.user,
        password=cfg.password,
    )
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_schemas(conn: psycopg2.extensions.connection) -> None:
    sql_path = SQL_DIR / "01_init_schemas.sql"
    with conn.cursor() as cur:
        cur.execute(sql_path.read_text(encoding="utf-8"))
    logger.info("Initialized database schemas (meta, bronze, silver, gold)")


def start_run(conn: psycopg2.extensions.connection, run_id: str) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO meta.pipeline_runs (run_id, status)
            VALUES (%s, 'RUNNING')
            ON CONFLICT (run_id) DO UPDATE SET status = 'RUNNING', started_at = NOW()
            """,
            (run_id,),
        )


def finish_run(
    conn: psycopg2.extensions.connection,
    run_id: str,
    status: str,
    stage_summary: dict[str, Any],
) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE meta.pipeline_runs
            SET finished_at = NOW(), status = %s, stage_summary = %s
            WHERE run_id = %s
            """,
            (status, Json(stage_summary), run_id),
        )


def log_lineage(
    conn: psycopg2.extensions.connection,
    *,
    run_id: str,
    source_layer: str,
    target_layer: str,
    source_object: str,
    target_object: str,
    rows_read: int,
    rows_written: int,
    rows_rejected: int,
    executed_by: str,
    notes: str = "",
) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO meta.lineage_events (
                run_id, source_layer, target_layer, source_object, target_object,
                rows_read, rows_written, rows_rejected, executed_by, notes
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                run_id,
                source_layer,
                target_layer,
                source_object,
                target_object,
                rows_read,
                rows_written,
                rows_rejected,
                executed_by,
                notes,
            ),
        )


def log_proposal(
    conn: psycopg2.extensions.connection,
    *,
    run_id: str,
    agent_name: str,
    proposal_type: str,
    summary: str,
    payload: dict[str, Any],
    status: str,
    approved_by: str | None,
    tokens_used: int,
    estimated_cost_usd: float,
) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO meta.agent_proposals (
                run_id, agent_name, proposal_type, summary, payload,
                status, approved_by, tokens_used, estimated_cost_usd
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                run_id,
                agent_name,
                proposal_type,
                summary,
                Json(payload),
                status,
                approved_by,
                tokens_used,
                estimated_cost_usd,
            ),
        )


def fetch_dicts(conn: psycopg2.extensions.connection, query: str, params: tuple = ()) -> list[dict[str, Any]]:
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(query, params)
        return [dict(row) for row in cur.fetchall()]
