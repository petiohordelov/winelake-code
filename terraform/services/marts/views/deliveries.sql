-- One row per grape delivery: the grower (code only), the station and the
-- variety by name, the kilograms and what the station measured. Current rows
-- only; lookups on is_current alone, so a renamed station keeps old rows.
SELECT
    CAST(d.delivery_id AS bigint) AS delivery_id,
    CAST(d.delivery_date AS date) AS delivery_date,
    CAST(year(d.delivery_date) AS bigint) AS delivery_year,
    CAST(d.grower_id AS bigint) AS grower_id,
    CAST(d.station_id AS bigint) AS station_id,
    CAST(s.station_name AS varchar) AS station_name,
    CAST(d.variety_id AS bigint) AS variety_id,
    CAST(v.variety_name AS varchar) AS variety_name,
    CAST(v.colour AS varchar) AS colour,
    CAST(d.kg AS decimal(18,3)) AS kg,
    CAST(d.sugar_brix AS decimal(5,1)) AS sugar_brix,
    CAST(d.acidity_g_per_l AS decimal(5,1)) AS acidity_g_per_l
FROM curated.deliveries d
LEFT JOIN curated.stations s ON s.station_id = d.station_id AND s.is_current
LEFT JOIN curated.varieties v ON v.variety_id = d.variety_id AND v.is_current
WHERE d.is_current AND NOT d.is_deleted
