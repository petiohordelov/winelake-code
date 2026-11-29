-- Traceability: one row per delivery in a wine batch. From a batch back to the
-- deliveries and their growers (codes only), or from a grower forward to the
-- batches. Current rows only; a deleted delivery drops out with its row.
SELECT
    CAST(b.batch_id AS bigint) AS batch_id,
    CAST(b.batch_no AS varchar) AS batch_no,
    CAST(b.start_date AS date) AS batch_start_date,
    CAST(bv.variety_name AS varchar) AS batch_variety_name,
    CAST(i.delivery_id AS bigint) AS delivery_id,
    CAST(d.delivery_date AS date) AS delivery_date,
    CAST(d.grower_id AS bigint) AS grower_id,
    CAST(s.station_name AS varchar) AS station_name,
    CAST(i.kg AS decimal(18,3)) AS kg
FROM curated.batch_inputs i
JOIN curated.wine_batches b ON b.batch_id = i.batch_id AND b.is_current AND NOT b.is_deleted
JOIN curated.deliveries d ON d.delivery_id = i.delivery_id AND d.is_current AND NOT d.is_deleted
LEFT JOIN curated.varieties bv ON bv.variety_id = b.variety_id AND bv.is_current
LEFT JOIN curated.stations s ON s.station_id = d.station_id AND s.is_current
WHERE i.is_current AND NOT i.is_deleted
