-- Read-only diagnostics for the known empty Zabbix items.
-- Run both statements in Grafana Explore using MySQL datasource UID 32DK0lc4z.
-- Do not change Registry enabled flags until these results are reviewed.

-- 1) Verify item existence, value type, enabled/support state and latest item metadata.
SELECT
    i.itemid,
    i.name,
    i.key_,
    i.value_type,
    CASE i.value_type
        WHEN 0 THEN 'history'
        WHEN 1 THEN 'history_str'
        WHEN 2 THEN 'history_log'
        WHEN 3 THEN 'history_uint'
        WHEN 4 THEN 'history_text'
        WHEN 5 THEN 'history_bin'
        WHEN 6 THEN 'history_json'
        ELSE 'unknown'
    END AS expected_history_table,
    i.status,
    i.state,
    i.lastclock,
    i.lastvalue
FROM zabbix.items AS i
WHERE i.itemid IN (819522, 819593, 819596, 667134)
ORDER BY i.itemid;

-- 2) Check where rows actually exist and when the last value was stored.
-- A missing group means that item has no retained rows in that table.
SELECT 'history' AS history_table, itemid, COUNT(*) AS row_count, MAX(clock) AS last_clock
FROM zabbix.history
WHERE itemid IN (819522, 819593, 819596, 667134)
GROUP BY itemid
UNION ALL
SELECT 'history_uint', itemid, COUNT(*), MAX(clock)
FROM zabbix.history_uint
WHERE itemid IN (819522, 819593, 819596, 667134)
GROUP BY itemid
UNION ALL
SELECT 'history_str', itemid, COUNT(*), MAX(clock)
FROM zabbix.history_str
WHERE itemid IN (819522, 819593, 819596, 667134)
GROUP BY itemid
UNION ALL
SELECT 'history_log', itemid, COUNT(*), MAX(clock)
FROM zabbix.history_log
WHERE itemid IN (819522, 819593, 819596, 667134)
GROUP BY itemid
UNION ALL
SELECT 'history_text', itemid, COUNT(*), MAX(clock)
FROM zabbix.history_text
WHERE itemid IN (819522, 819593, 819596, 667134)
GROUP BY itemid
ORDER BY itemid, history_table;
