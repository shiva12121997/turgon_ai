# Turgon AI — Agent-Accelerated Medallion Pipeline

A PostgreSQL-backed **Bronze → Silver → Gold** data pipeline for messy operational support tickets (`data/raw_tickets.csv`, 10,280 rows), accelerated by four specialized AI agents with **end-to-end lineage**, **metadata auto-tagging**, **semantic caching**, and **human-in-the-loop (HITL) approval gates**.

---

## 1. Architecture Diagram

```
+-----------------------------------------------------------------------------+
|                        data/raw_tickets.csv (10,280 rows)                   |
|                  (untouched source; mixed dates, nulls, $ costs)           |
+--------------------------------------+--------------------------------------+
                                       |
                                       v
+-----------------------------------------------------------------------------+
|  BRONZE LAYER  (bronze.raw_tickets)                                         |
|  - Schema-on-read (all 13 raw columns as TEXT, zero data loss)              |
|  - Lineage: source_file, source_row_num, ingested_at, SHA-256 row_hash      |
|  - Idempotent: ON CONFLICT (row_hash) DO NOTHING                            |
|  - Landing auto-tagging -> meta.column_metadata (PII, sensitivity, domain)  |
+--------------------------------------+--------------------------------------+
                                       |
         +-----------------------------+-----------------------------+
         |                             |                             |
         v                             v                             v
+------------------+        +--------------------+        +-------------------+
| Schema Inference |        | Data Quality Agent |        | Semantic Classif. |
| & Evolution Agent|        | Profiles bronze,   |        | Batches 115 raw   |
| Proposes Silver  |        | proposes rules +   |        | categories -> 11  |
| DDL & checks for |        | why + SQL checks   |        | canonical groups  |
| schema drift     |        |                    |        | (DB-cached!)      |
+--------+---------+        +---------+----------+        +---------+---------+
         |                            |                             |
         +----------------------------+-----------------------------+
                                      |
                                      v
                    [ HITL Approval Gate (--auto-approve or CLI prompt) ]
                                      |
                                      v
+-----------------------------------------------------------------------------+
|  SILVER LAYER  (silver.tickets  +  silver.tickets_quarantine)               |
|  - Deduplicated by ticket_id (keeps most complete/resolved record)          |
|  - Missing ticket_ids & superseded duplicates -> silver.tickets_quarantine  |
|  - Typed timestamps (UTC), non-negative cost_usd, positive sla_hours        |
|  - Normalized priority, status, building (+ is_valid_building flag)         |
|  - Enriched: canonical_category, urgency_signal, root_cause_tag,            |
|              is_duplicate_note, quality_flags[]                             |
+--------------------------------------+--------------------------------------+
                                       |
                                       v
                      +--------------------------------+
                      |   Gold Layer Design Agent      |
                      |   Proposes business models &   |
                      |   SQL from Silver + domain     |
                      +----------------+---------------+
                                       |
                                       v
+-----------------------------------------------------------------------------+
|  GOLD LAYER  (gold.*)                                                       |
|  1. gold.sla_compliance_by_category_priority                                |
|  2. gold.building_maintenance_cost_summary                                  |
|  3. gold.vendor_and_team_performance                                        |
+-----------------------------------------------------------------------------+
                                       ^
                                       |
+-----------------------------------------------------------------------------+
|  META LAYER  (meta.pipeline_runs, meta.lineage_events, meta.agent_proposals,|
|               meta.column_metadata, meta.semantic_cache)                    |
+-----------------------------------------------------------------------------+
```

---

## 2. How to Run

### Option A: Single-command Docker Compose (Recommended)
```bash
docker-compose up --build
```
This starts PostgreSQL 16 (`turgon_postgres`), initializes `meta`, `bronze`, `silver`, and `gold` schemas from `sql/01_init_schemas.sql`, and runs the full pipeline (`python -m src.run_pipeline --auto-approve`).

To re-run the pipeline idempotently after the database is up:
```bash
docker-compose run --rm pipeline
```

### Option B: Postgres in Docker + Local Python
```bash
docker-compose up -d postgres
cp .env.example .env   # optionally set LLM_PROVIDER=gemini|openai|anthropic|ollama and LLM_API_KEY
pip install -r requirements.txt
python -m src.run_pipeline
```
*(Without `--auto-approve`, the pipeline pauses at the Human-in-the-Loop gate so you can review and approve agent proposals.)*

### Run Unit Tests & Agent Eval Harness
```bash
pytest -v
python -m tests.eval_agents
```

---

## 3. Medallion Design & Cleaning Rules

### Layer Separation
All four layers live as dedicated PostgreSQL schemas (`bronze`, `silver`, `gold`, `meta`), giving strict isolation, clean RBAC boundaries, and zero ambiguity about data readiness.

### Silver Cleaning Rules (and Why)
1. **Deduplication & Quarantine (`ticket_id`)**: 19 duplicate `ticket_id`s and 8 rows with missing `ticket_id` exist in the raw CSV. Missing IDs are routed to `silver.tickets_quarantine`; duplicates keep the record with `resolved_at` populated and highest non-null field count, quarantining the superseded row. *Why:* Prevents double-counting in SLA and spend rollups without silently dropping data.
2. **Heterogeneous Timestamp Parsing (`created_at`, `resolved_at`)**: Normalizes 8 observed formats (`YYYY-MM-DD HH:MM:SS`, `ISO-8601`, `DD-Mon-YYYY HH:MM`, `MM/DD/YYYY HH:MM AM/PM`, etc.) to UTC `TIMESTAMPTZ`. If `resolved_at < created_at`, `resolved_at` is nullified and `resolved_before_created` is added to `quality_flags`. *Why:* Negative resolution durations corrupt mean and p95 SLA metrics.
3. **Financial & SLA Sanitization (`cost`, `sla_hours`)**: Strips `$` and commas from `cost`; converts sentinels (`N/A`, `TBD`, `error`) to `NULL`; nullifies negative costs (`negative_cost_nullified`) and `sla_hours <= 0` (`non_positive_sla_nullified`). *Why:* Prevents `SUM`/`AVG` failures and division-by-zero in SLA checks.
4. **Mojibake & Sentinel Cleanup**: Repairs UTF-8/cp1252 mojibake (e.g., `â€”` → `—`) and maps `???`, `unknown`, `NULL` to `NULL` / `Unknown`. Flags `test building` with `is_valid_building = FALSE`.
5. **Idempotency**: Bronze uses `ON CONFLICT (row_hash) DO NOTHING`; Silver deterministically rebuilds `silver.tickets` from Bronze and upserts `silver.tickets_quarantine`; Gold drops and recreates analytical tables from Silver.

### Gold Models (and Why)
1. `gold.sla_compliance_by_category_priority` — Tracks SLA compliance %, average & p95 resolution hours, and open backlog by canonical category and priority to highlight operational bottlenecks.
2. `gold.building_maintenance_cost_summary` — Aggregates total/average maintenance spend, critical/escalated ticket counts, and top issue category per building (retaining `is_valid_building` so test/unknown sites can be filtered).
3. `gold.vendor_and_team_performance` — Compares internal teams vs. external vendors on resolution rate, SLA adherence, average resolution time, and cost per ticket.

---

## 4. Agent Assessment (Honest Take)

All agents share `src/llm_client.py` (supports `gemini`, `openai`, `anthropic`, `ollama`, and a zero-cost `fallback` mode) and log proposals, token counts, and estimated USD cost to `meta.agent_proposals`.

### a) Schema Inference & Evolution Agent (`src/agents/schema_agent.py`)
- **What it does**: Inspects `bronze.raw_tickets` sample rows and `information_schema.columns`, proposes a typed `silver.tickets` DDL, and detects unmapped/drifted columns.
- **Sample Input**: Bronze column list + 5 sample rows.
- **Sample Output**: `{"target_table": "silver.tickets", "columns": [...], "drift_notes": "No unexpected bronze drift detected (unmapped=[])."}`
- **Honest Take**: *Saved ~15 minutes of boilerplate DDL drafting and is genuinely useful as a drift detector in CI, but for a 13-column CSV you still have to manually verify edge-case types (like `NUMERIC(12,2)` vs `INTEGER` for `sla_hours`).*

### b) Data Quality Agent (`src/agents/quality_agent.py`)
- **What it does**: Runs a SQL statistical profile over `bronze.raw_tickets` (null rates, negative costs, sentinel strings, cardinality) and generates natural-language rules, business justifications, and executable `validation_sql` assertions.
- **Sample Input**: `{"total_rows": 10280, "negative_cost_strings": 195, "currency_prefixed_cost": ..., "distinct_categories": 115}`
- **Sample Output**: `{"rule_id": "DQ-02", "column": "cost", "rule": "Strip '$'...", "why_it_matters": "Negative or string costs break SUM/AVG...", "validation_sql": "SELECT COUNT(*) FROM silver.tickets WHERE cost_usd < 0;"}`
- **Honest Take**: *High value. Profiling 10k rows via SQL first and feeding only the 15-number summary to the LLM caught every major anomaly in one pass and gave us runnable post-Silver regression checks.*

### c) Semantic Classification Agent (`src/agents/semantic_agent.py`)
- **What it does**: Normalizes 115 messy `category` strings into 11 canonical categories using **batched LLM calls (40/batch)** + **PostgreSQL caching (`meta.semantic_cache`)**, plus hybrid keyword/regex extraction of `urgency_signal`, `root_cause_tag`, and `is_duplicate_note`.
- **Sample Input**: `["Exterminator", "Fire/Safety", "power issue", "Vertical Transport"]`
- **Sample Output**: `{"Exterminator": "Pest Control", "Fire/Safety": "Fire Safety", "power issue": "Electrical", "Vertical Transport": "Elevators & Transport"}`
- **Honest Take**: *This is where AI saved the most real time. Manually writing a 115-entry mapping dictionary is tedious and brittle to new variants; batching unique values + DB caching meant 10,280 rows required only 3 batched calls on cold start and 0 calls on every re-run.*

### d) Gold Layer Design Agent (`src/agents/gold_agent.py`)
- **What it does**: Takes the `silver.tickets` schema + a plain-English domain description and proposes 3 Gold analytical tables with SQL.
- **Sample Output**: Proposes `sla_compliance_by_category_priority`, `building_maintenance_cost_summary`, and `vendor_and_team_performance` plus `trust_vs_override` notes.
- **Honest Take**: *Useful for brainstorming KPIs quickly, but you must override its SQL details — e.g., ensuring `NULL` `sla_met` values are excluded from the SLA compliance denominator and filtering `is_valid_building = TRUE` for executive spend dashboards.*

---

## 5. What Changes at 100x Scale (1M+ Rows, Daily Incremental Loads)

1. **Incremental Watermarking instead of Full Truncate-Reload**: Replace `TRUNCATE silver.tickets` with `ingested_at > last_watermark` incremental merges (`MERGE` / `INSERT ... ON CONFLICT (ticket_id) DO UPDATE`) and partition `bronze.raw_tickets` & `silver.tickets` by `created_at` month.
2. **Tiered Semantic Enrichment**: Never call an LLM per row at 1M+ rows. Keep the `meta.semantic_cache` lookup for low-cardinality `category` values, use fast deterministic/embedding classifiers for `description` -> `urgency_signal`/`root_cause_tag`, and only route low-confidence edge cases to a small async batch LLM queue.
3. **Storage & Compute**: Move from single-node Postgres to DuckDB/Polars or Spark/BigQuery/Snowflake for vectorized transformations, and materialize Gold tables incrementally or via dbt incremental models.
4. **SLA & Observability Alerting**: Wire `meta.pipeline_runs` and `dq_assertions` to Slack/PagerDuty alerts on null-rate spikes, quarantine ratio > 2%, or schema drift.
