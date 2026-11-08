-- Read-only Zabbix diagnostics for empty Collector items and DDOS-806 s.2 candidate.
-- 684069 is a diagnostic candidate only; do not register without Zabbix confirmation.

-- 1) Item identity, host, value_type, state and last sample.
-- value_type: 0=float/history; 1=character/history_str; 2=log/history_log;
--             3=unsigned/history_uint; 4=text/history_text.
SELECT i.itemid,h.host AS technical_host,h.name AS visible_host,i.name AS item_name,i.key_,
       i.value_type,
       CASE i.value_type WHEN 0 THEN 'float -> history' WHEN 1 THEN 'character -> history_str'
            WHEN 2 THEN 'log -> history_log' WHEN 3 THEN 'unsigned -> history_uint'
            WHEN 4 THEN 'text -> history_text' ELSE 'unknown value_type' END AS value_type_storage,
       i.status,i.state,i.error,i.lastclock,FROM_UNIXTIME(i.lastclock) AS last_sample,i.lastvalue
FROM items AS i JOIN hosts AS h ON h.hostid=i.hostid
WHERE i.itemid IN (819522,819553,819593,819596,667134,684061,684069,684070,684071,684072)
ORDER BY i.itemid;

-- 2) Retained sample availability per physical history/trends table.
SELECT 'history' AS source_table,itemid,COUNT(*) AS rows_count,MIN(clock) AS first_clock,MAX(clock) AS last_clock,
       FROM_UNIXTIME(MIN(clock)) AS first_sample,FROM_UNIXTIME(MAX(clock)) AS last_sample
FROM history WHERE itemid IN (819522,819553,819593,819596,667134,684061,684069,684070,684071,684072) GROUP BY itemid
UNION ALL
SELECT 'history_uint',itemid,COUNT(*),MIN(clock),MAX(clock),FROM_UNIXTIME(MIN(clock)),FROM_UNIXTIME(MAX(clock))
FROM history_uint WHERE itemid IN (819522,819553,819593,819596,667134,684061,684069,684070,684071,684072) GROUP BY itemid
UNION ALL
SELECT 'history_str',itemid,COUNT(*),MIN(clock),MAX(clock),FROM_UNIXTIME(MIN(clock)),FROM_UNIXTIME(MAX(clock))
FROM history_str WHERE itemid IN (819522,819553,819593,819596,667134,684061,684069,684070,684071,684072) GROUP BY itemid
UNION ALL
SELECT 'history_log',itemid,COUNT(*),MIN(clock),MAX(clock),FROM_UNIXTIME(MIN(clock)),FROM_UNIXTIME(MAX(clock))
FROM history_log WHERE itemid IN (819522,819553,819593,819596,667134,684061,684069,684070,684071,684072) GROUP BY itemid
UNION ALL
SELECT 'history_text',itemid,COUNT(*),MIN(clock),MAX(clock),FROM_UNIXTIME(MIN(clock)),FROM_UNIXTIME(MAX(clock))
FROM history_text WHERE itemid IN (819522,819553,819593,819596,667134,684061,684069,684070,684071,684072) GROUP BY itemid
UNION ALL
SELECT 'trends',itemid,COUNT(*),MIN(clock),MAX(clock),FROM_UNIXTIME(MIN(clock)),FROM_UNIXTIME(MAX(clock))
FROM trends WHERE itemid IN (819522,819553,819593,819596,667134,684061,684069,684070,684071,684072) GROUP BY itemid
UNION ALL
SELECT 'trends_uint',itemid,COUNT(*),MIN(clock),MAX(clock),FROM_UNIXTIME(MIN(clock)),FROM_UNIXTIME(MAX(clock))
FROM trends_uint WHERE itemid IN (819522,819553,819593,819596,667134,684061,684069,684070,684071,684072) GROUP BY itemid
ORDER BY itemid,source_table;
