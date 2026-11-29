-- Revenue per month and customer, in euro, from marts.invoice_lines: every
-- document summed as stored, so returns and credit notes are already in it.
SELECT
    issue_month,
    issue_year,
    customer_id,
    customer_name,
    country,
    CAST(count(DISTINCT invoice_id) FILTER (WHERE document_type = 0) AS bigint) AS invoices,
    CAST(count(DISTINCT invoice_id) FILTER (WHERE document_type = 1) AS bigint) AS credit_notes,
    CAST(count(DISTINCT invoice_id) FILTER (WHERE document_type = 2) AS bigint) AS debit_notes,
    CAST(sum(sold_bottles) AS bigint) AS sold_bottles,
    CAST(sum(revenue_net_eur) AS decimal(18,2)) AS revenue_net_eur,
    CAST(coalesce(sum(revenue_net_eur) FILTER (WHERE is_return), 0) AS decimal(18,2)) AS returns_net_eur
FROM marts.invoice_lines
GROUP BY issue_month, issue_year, customer_id, customer_name, country
