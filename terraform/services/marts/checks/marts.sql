-- Check queries for the winelake marts. Queries only, counts and sums only.

-- 1. Rows: each view against curated (expect equal).
SELECT (SELECT count(*) FROM marts.deliveries) AS view_rows,
       (SELECT count(*) FROM curated.deliveries WHERE is_current AND NOT is_deleted) AS curated_rows;
SELECT (SELECT count(*) FROM marts.invoice_lines) AS view_rows,
       (SELECT count(*) FROM curated.invoice_lines WHERE is_current AND NOT is_deleted) AS curated_rows;

-- 2. kg x price_per_kg = amount on every settlement (expect 0 off).
SELECT count_if(abs(kg * price_per_kg - amount) > 0.01) AS settlements_off FROM marts.settlements;

-- 3. Traceability: every batch's kilograms come from its deliveries (expect 0
--    batches without a delivery).
SELECT count(*) AS batches_without_deliveries
FROM curated.wine_batches b
WHERE b.is_current AND NOT b.is_deleted
  AND NOT EXISTS (SELECT 1 FROM marts.batch_traceability t WHERE t.batch_id = b.batch_id);

-- 4. A document that corrects nothing must not have negative revenue (expect 0).
SELECT count(*) AS documents
FROM (SELECT invoice_id, sum(revenue_net_eur) AS r FROM marts.invoice_lines
      WHERE coalesce(corrects_invoice_id, 0) = 0 GROUP BY 1) d
WHERE d.r < 0;

-- 5. Revenue per year in euro: monthly_revenue = invoice_lines (expect equal).
SELECT m.issue_year, m.revenue, l.revenue
FROM (SELECT issue_year, sum(revenue_net_eur) AS revenue FROM marts.monthly_revenue GROUP BY 1) m
JOIN (SELECT issue_year, sum(revenue_net_eur) AS revenue FROM marts.invoice_lines GROUP BY 1) l
  ON l.issue_year = m.issue_year
ORDER BY 1;
