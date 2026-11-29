-- One row per grower settlement (grower, month, variety): kilograms, price per
-- kilogram and amount, in the settlement's currency and in euro. BGN before
-- 2026-01-01, EUR after (1.95583), by period_from. Current rows only.
WITH s AS (
    SELECT *, CASE WHEN period_from >= DATE '2026-01-01' THEN 'EUR' ELSE 'BGN' END AS currency
    FROM curated.settlements
    WHERE is_current AND NOT is_deleted
)
SELECT
    CAST(settlement_id AS bigint) AS settlement_id,
    CAST(grower_id AS bigint) AS grower_id,
    CAST(period_from AS date) AS period_from,
    CAST(period_to AS date) AS period_to,
    CAST(year(period_from) AS bigint) AS period_year,
    CAST(kg AS decimal(18,3)) AS kg,
    CAST(currency AS varchar) AS currency,
    CAST(price_per_kg AS decimal(18,4)) AS price_per_kg,
    CAST(CASE currency WHEN 'EUR' THEN price_per_kg ELSE price_per_kg / 1.95583 END AS decimal(18,4)) AS price_per_kg_eur,
    CAST(amount AS decimal(18,2)) AS amount,
    CAST(CASE currency WHEN 'EUR' THEN amount ELSE amount / 1.95583 END AS decimal(18,2)) AS amount_eur
FROM s
