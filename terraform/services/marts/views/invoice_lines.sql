-- One row per line of an invoice (0), credit note (1) or debit note (2), with
-- the customer, product and variety. Revenue is every line summed as stored:
-- credit notes are stored negative, nothing is subtracted or flipped.
-- sold_bottles: bottles on invoices plus returns (credit-note lines with
-- negative bottles); debit notes are charges, not bottles. Money: BGN before
-- 2026-01-01, EUR after (1.95583), by issue_date; revenue_net_eur in euro.
WITH l AS (
    SELECT l.invoice_line_id, l.invoice_id, i.issue_date, i.document_type, i.corrects_invoice_id,
           i.customer_id, c.customer_name, c.country, l.product_id, p.product_name, v.variety_name,
           l.bottles, l.amount_net,
           CASE WHEN i.issue_date >= DATE '2026-01-01' THEN 'EUR' ELSE 'BGN' END AS currency
    FROM curated.invoice_lines l
    JOIN curated.invoices i ON i.invoice_id = l.invoice_id AND i.is_current AND NOT i.is_deleted
    LEFT JOIN curated.customers c ON c.customer_id = i.customer_id AND c.is_current
    LEFT JOIN curated.products p ON p.product_id = l.product_id AND p.is_current
    LEFT JOIN curated.varieties v ON v.variety_id = p.variety_id AND v.is_current
    WHERE l.is_current AND NOT l.is_deleted
)
SELECT
    CAST(invoice_line_id AS bigint) AS invoice_line_id,
    CAST(invoice_id AS bigint) AS invoice_id,
    CAST(issue_date AS date) AS issue_date,
    CAST(year(issue_date) AS bigint) AS issue_year,
    CAST(date_trunc('month', issue_date) AS date) AS issue_month,
    CAST(document_type AS integer) AS document_type,
    CAST(CASE document_type WHEN 0 THEN 'invoice' WHEN 1 THEN 'credit note' WHEN 2 THEN 'debit note'
              ELSE 'unknown' END AS varchar) AS document_type_name,
    CAST(corrects_invoice_id AS bigint) AS corrects_invoice_id,
    CAST(customer_id AS bigint) AS customer_id,
    CAST(customer_name AS varchar) AS customer_name,
    CAST(country AS varchar) AS country,
    CAST(product_id AS bigint) AS product_id,
    CAST(product_name AS varchar) AS product_name,
    CAST(variety_name AS varchar) AS variety_name,
    CAST(bottles AS integer) AS bottles,
    CAST(document_type = 1 AND bottles < 0 AS boolean) AS is_return,
    CAST(CASE WHEN document_type = 0 THEN bottles
              WHEN document_type = 1 AND bottles < 0 THEN bottles ELSE 0 END AS integer) AS sold_bottles,
    CAST(currency AS varchar) AS currency,
    CAST(amount_net AS decimal(18,2)) AS amount_net,
    CAST(CASE currency WHEN 'EUR' THEN amount_net ELSE amount_net / 1.95583 END AS decimal(18,2)) AS revenue_net_eur
FROM l
