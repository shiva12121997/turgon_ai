import hashlib
import json
import logging
import re
from typing import Any

import psycopg2
from psycopg2.extras import Json, execute_values

from src.db import fetch_dicts, log_proposal
from src.llm_client import LLMClient

logger = logging.getLogger(__name__)

CANONICAL_CATEGORIES = [
    "HVAC",
    "Electrical",
    "Plumbing",
    "Fire Safety",
    "Pest Control",
    "Security & Access",
    "Elevators & Transport",
    "Janitorial & Grounds",
    "IT & Network",
    "General Maintenance",
    "Other",
]

CATEGORY_SYSTEM_PROMPT = f"""You are a facility operations taxonomy classifier.
Map each raw ticket category string to exactly ONE canonical category from:
{CANONICAL_CATEGORIES}
Return strict JSON: {{"mappings": {{"<raw_category>": "<canonical_category>", ...}}}}"""


def _deterministic_category_map(raw: str) -> str:
    s = (raw or "").strip().lower()
    if not s:
        return "Other"
    rules = [
        (["hvac", "a/c", "ac ", "air cond", "heating", "cooling", "vent", "thermostat", "chiller"], "HVAC"),
        (["power", "electr", "breaker", "outage", "lighting", "light ", "outlet", "wiring", "generator"], "Electrical"),
        (["plumb", "water", "leak", "pipe", "drain", "toilet", "sink", "restroom", "sewer"], "Plumbing"),
        (["fire", "sprinkler", "smoke", "alarm", "extinguisher", "exit sign"], "Fire Safety"),
        (["pest", "exterminator", "rodent", "insect", "bug", "ant", "roach", "termite"], "Pest Control"),
        (["security", "access", "badge", "lock", "door", "keycard", "camera", "cctv", "gate"], "Security & Access"),
        (["elevator", "lift", "escalator", "vertical transport"], "Elevators & Transport"),
        (["clean", "janitor", "housekeep", "trash", "custod", "sanit", "ground", "landscape"], "Janitorial & Grounds"),
        (["it ", "network", "wifi", "wi-fi", "internet", "printer", "av ", "audio", "badge reader"], "IT & Network"),
        (["maint", "repair", "carpentry", "paint", "drywall", "roof", "window", "general"], "General Maintenance"),
    ]
    for keywords, canonical in rules:
        if any(kw in s for kw in keywords):
            return canonical
    return "Other"


def _cache_key(task_type: str, text: str) -> str:
    return hashlib.sha256(f"{task_type}::{text}".encode("utf-8")).hexdigest()


def build_category_lookup(
    conn: psycopg2.extensions.connection,
    llm: LLMClient,
    run_id: str,
    batch_size: int = 40,
) -> dict[str, str]:
    rows = fetch_dicts(
        conn,
        "SELECT DISTINCT COALESCE(TRIM(category), '') AS raw_cat FROM bronze.raw_tickets",
    )
    distinct_cats = [r["raw_cat"] for r in rows]

    # 1. Load existing cache hits from meta.semantic_cache
    cached_rows = fetch_dicts(
        conn,
        "SELECT input_text, output_json FROM meta.semantic_cache WHERE task_type = 'category_norm'",
    )
    lookup: dict[str, str] = {
        r["input_text"]: r["output_json"].get("canonical", "Other")
        for r in cached_rows
    }

    uncached = [c for c in distinct_cats if c not in lookup]
    total_tokens = 0
    total_cost = 0.0

    # 2. Batch uncached categories to minimize LLM round-trips
    for i in range(0, len(uncached), batch_size):
        batch = uncached[i : i + batch_size]

        def fallback(b: list[str] = batch) -> dict[str, Any]:
            return {"mappings": {cat: _deterministic_category_map(cat) for cat in b}}

        resp = llm.complete_json(
            CATEGORY_SYSTEM_PROMPT,
            f"Classify these {len(batch)} raw categories:\n{json.dumps(batch)}",
            fallback_fn=fallback,
        )
        total_tokens += resp.tokens_used
        total_cost += resp.estimated_cost_usd
        mappings = (resp.parsed_json or {}).get("mappings", {}) if isinstance(resp.parsed_json, dict) else {}

        cache_inserts = []
        for cat in batch:
            canonical = mappings.get(cat)
            if canonical not in CANONICAL_CATEGORIES:
                canonical = _deterministic_category_map(cat)
            lookup[cat] = canonical
            cache_inserts.append(
                (_cache_key("category_norm", cat), "category_norm", cat, Json({"canonical": canonical}), resp.model)
            )

        if cache_inserts:
            with conn.cursor() as cur:
                execute_values(
                    cur,
                    """
                    INSERT INTO meta.semantic_cache (cache_key, task_type, input_text, output_json, model)
                    VALUES %s
                    ON CONFLICT (cache_key) DO NOTHING
                    """,
                    cache_inserts,
                )

    log_proposal(
        conn,
        run_id=run_id,
        agent_name="SemanticClassificationAgent",
        proposal_type="CATEGORY_TAXONOMY_MAPPING",
        summary=(
            f"Normalized {len(distinct_cats)} distinct raw categories into {len(CANONICAL_CATEGORIES)} "
            f"canonical groups (cache_hits={len(distinct_cats) - len(uncached)}, uncached={len(uncached)})"
        ),
        payload={"distinct_raw_count": len(distinct_cats), "sample_mappings": dict(list(lookup.items())[:15])},
        status="APPROVED",
        approved_by="auto_cached_taxonomy",
        tokens_used=total_tokens,
        estimated_cost_usd=total_cost,
    )
    logger.info(
        "SemanticAgent category lookup ready: total=%d, cache_hits=%d, newly_classified=%d, tokens=%d",
        len(distinct_cats),
        len(distinct_cats) - len(uncached),
        len(uncached),
        total_tokens,
    )
    return lookup


def extract_text_enrichment(description: str | None, resolution_notes: str | None) -> tuple[str, str, bool]:
    """Fast hybrid text enrichment (keyword/regex tier) for per-row scale."""
    desc = (description or "").lower()
    notes = (resolution_notes or "").lower()
    combined = f"{desc} {notes}"

    is_dup = bool(re.search(r"\bduplicate\b|\bdup of\b", combined))

    if any(k in combined for k in ("critical", "server room", "production", "gas", "fire", "smoke", "flood", "spark", "hazard", "trapped")):
        urgency = "Critical"
    elif any(k in combined for k in ("urgent", "asap", "outage", "broken", "tripping", "leak", "offline")):
        urgency = "High"
    else:
        urgency = "Normal"

    if is_dup:
        root_cause = "Duplicate/False Alarm"
    elif any(k in combined for k in ("leak", "water", "pipe", "flood", "drain")):
        root_cause = "Leak/Water"
    elif any(k in combined for k in ("power", "breaker", "outage", "surge", "electrical")):
        root_cause = "Power/Outage"
    elif any(k in combined for k in ("pest", "rodent", "insect", "bee", "roach")):
        root_cause = "Pest"
    elif any(k in combined for k in ("badge", "access", "lock", "keycard")):
        root_cause = "Access/Badge"
    elif any(k in combined for k in ("fire", "smoke", "exit sign", "alarm", "hazard")):
        root_cause = "Safety Hazard"
    elif any(k in combined for k in ("valve", "compressor", "motor", "sensor", "broken", "burnt", "malfunction")):
        root_cause = "Equipment Failure"
    else:
        root_cause = "Routine/Other"

    return urgency, root_cause, is_dup
