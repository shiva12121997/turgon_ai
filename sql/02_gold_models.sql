-- ==========================================
-- GOLD: Business-Ready Analytical Models
-- ==========================================

-- 1. SLA Compliance & Backlog by Canonical Category and Priority
DROP TABLE IF EXISTS gold.sla_compliance_by_category_priority;
CREATE TABLE gold.sla_compliance_by_category_priority AS
SELECT
    canonical_category,
    priority,
    COUNT(*) AS total_tickets,
    COUNT(*) FILTER (WHERE status IN ('Resolved', 'Closed')) AS resolved_tickets,
    COUNT(*) FILTER (WHERE status NOT IN ('Resolved', 'Closed')) AS open_backlog,
    COUNT(*) FILTER (WHERE sla_met IS TRUE) AS sla_met_count,
    COUNT(*) FILTER (WHERE sla_met IS FALSE) AS sla_breached_count,
    ROUND(
        100.0 * COUNT(*) FILTER (WHERE sla_met IS TRUE)
        / NULLIF(COUNT(*) FILTER (WHERE sla_met IS NOT NULL), 0),
        2
    ) AS sla_compliance_pct,
    ROUND(AVG(resolution_hours) FILTER (WHERE resolution_hours IS NOT NULL), 2) AS avg_resolution_hours,
    ROUND(
        PERCENTILE_CONT(0.95) WITHIN GROUP (ORDER BY resolution_hours)
        FILTER (WHERE resolution_hours IS NOT NULL)::numeric,
        2
    ) AS p95_resolution_hours
FROM silver.tickets
GROUP BY canonical_category, priority
ORDER BY total_tickets DESC, canonical_category, priority;

-- 2. Building Maintenance Cost & Risk Summary
DROP TABLE IF EXISTS gold.building_maintenance_cost_summary;
CREATE TABLE gold.building_maintenance_cost_summary AS
SELECT
    COALESCE(building, 'Unknown') AS building,
    is_valid_building,
    COUNT(*) AS total_tickets,
    COUNT(*) FILTER (WHERE priority = 'Critical') AS critical_tickets,
    COUNT(*) FILTER (WHERE status = 'Escalated') AS escalated_tickets,
    ROUND(COALESCE(SUM(cost_usd), 0), 2) AS total_cost_usd,
    ROUND(AVG(cost_usd) FILTER (WHERE cost_usd IS NOT NULL), 2) AS avg_cost_usd,
    MODE() WITHIN GROUP (ORDER BY canonical_category) AS top_issue_category
FROM silver.tickets
GROUP BY COALESCE(building, 'Unknown'), is_valid_building
ORDER BY total_cost_usd DESC;

-- 3. Vendor & Team Performance Scorecard
DROP TABLE IF EXISTS gold.vendor_and_team_performance;
CREATE TABLE gold.vendor_and_team_performance AS
SELECT
    COALESCE(assigned_to, 'Unassigned') AS assigned_to,
    COUNT(*) AS assigned_tickets,
    COUNT(*) FILTER (WHERE status IN ('Resolved', 'Closed')) AS resolved_tickets,
    ROUND(
        100.0 * COUNT(*) FILTER (WHERE status IN ('Resolved', 'Closed'))
        / NULLIF(COUNT(*), 0),
        2
    ) AS resolution_rate_pct,
    ROUND(
        100.0 * COUNT(*) FILTER (WHERE sla_met IS TRUE)
        / NULLIF(COUNT(*) FILTER (WHERE sla_met IS NOT NULL), 0),
        2
    ) AS sla_compliance_pct,
    ROUND(AVG(resolution_hours) FILTER (WHERE resolution_hours IS NOT NULL), 2) AS avg_resolution_hours,
    ROUND(COALESCE(SUM(cost_usd), 0), 2) AS total_spend_usd,
    ROUND(AVG(cost_usd) FILTER (WHERE cost_usd IS NOT NULL), 2) AS avg_ticket_cost_usd
FROM silver.tickets
GROUP BY COALESCE(assigned_to, 'Unassigned')
ORDER BY assigned_tickets DESC;
