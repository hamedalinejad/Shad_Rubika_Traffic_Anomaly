-- Read-only Zabbix diagnostics for the Collector's previously empty source ItemIDs.
-- Run against the Zabbix database. These queries do not modify any records.

-- 1) Item existence, host, enabled/unsupported state, last sample and last value.
SELECT
    i.itemid,
    h.host AS technical_host,
    h.name AS visible_host,
    i.name AS item_name,
    i.key_,
    i.value_type,
    i.status,
    i.state,
    i.error,
    i.lastclock,
    FROM_UNIXTIME(i.lastclock) AS last_sample,
    i.lastvalue
FROM items AS i
JOIN hosts AS h
    ON h.hostid = i.hostid
WHERE i.itemid IN (
    819522,
    819553,
    819593,
    819596,
    667134
)
ORDER BY i.itemid;


-- 2) Actual sample availability by physical Zabbix history/trends table.
-- Zero history rows with old trends rows usually indicates retention/roll-up,
-- while zero rows in all applicable tables points to an Item/source problem.
SELECT
    'history_uint' AS source_table,
    itemid,
    COUNT(*) AS rows_count,
    MIN(clock) AS first_clock,
    MAX(clock) AS last_clock,
    FROM_UNIXTIME(MIN(clock)) AS first_sample,
    FROM_UNIXTIME(MAX(clock)) AS last_sample
FROM history_uint
WHERE itemid IN (819522, 819553, 819593, 819596, 667134)
GROUP BY itemid

UNION ALL

SELECT
    'history' AS source_table,
    itemid,
    COUNT(*) AS rows_count,
    MIN(clock) AS first_clock,
    MAX(clock) AS last_clock,
    FROM_UNIXTIME(MIN(clock)) AS first_sample,
    FROM_UNIXTIME(MAX(clock)) AS last_sample
FROM history
WHERE itemid IN (819522, 819553, 819593, 819596, 667134)
GROUP BY itemid

UNION ALL

SELECT
    'trends_uint' AS source_table,
    itemid,
    COUNT(*) AS rows_count,
    MIN(clock) AS first_clock,
    MAX(clock) AS last_clock,
    FROM_UNIXTIME(MIN(clock)) AS first_sample,
    FROM_UNIXTIME(MAX(clock)) AS last_sample
FROM trends_uint
WHERE itemid IN (819522, 819553, 819593, 819596, 667134)
GROUP BY itemid

UNION ALL

SELECT
    'trends' AS source_table,
    itemid,
    COUNT(*) AS rows_count,
    MIN(clock) AS first_clock,
    MAX(clock) AS last_clock,
    FROM_UNIXTIME(MIN(clock)) AS first_sample,
    FROM_UNIXTIME(MAX(clock)) AS last_sample
FROM trends
WHERE itemid IN (819522, 819553, 819593, 819596, 667134)
GROUP BY itemid

ORDER BY itemid, source_table;
