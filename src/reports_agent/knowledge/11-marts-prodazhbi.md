## Продажби: marts.invoice_lines, marts.monthly_revenue

**`marts.invoice_lines`**: един ред = един продукт в една фактура, кредитно или дебитно известие.

| Колона | Какво е |
|---|---|
| `invoice_line_id` | номер на реда |
| `invoice_id` | номер на документа; брой документи = `count(DISTINCT invoice_id)` |
| `issue_date`, `issue_year`, `issue_month` | дата, година и първият ден на месеца |
| `document_type`, `document_type_name` | 0 `invoice` фактура, 1 `credit note` кредитно известие, 2 `debit note` дебитно известие (капан 2) |
| `corrects_invoice_id` | коя фактура коригира известието; празно за фактура |
| `customer_id`, `customer_name` | клиентът |
| `country` | държавата на клиента (BG, DE, FR, GB) |
| `product_id`, `product_name` | продуктът (вино и бутилка) |
| `variety_name` | сортът на виното |
| `bottles` | бутилки, както са в документа (с минус при връщане) |
| `is_return` | връщане: ред на кредитно известие с отрицателен брой бутилки |
| `sold_bottles` | **продадени бутилки**: от фактурите, минус върнатите. Колоната за количество |
| `currency` | `BGN` до 31.12.2025 г., `EUR` след това |
| `amount_net` | сумата без ДДС във валутата на документа |
| `revenue_net_eur` | **приход без ДДС, в евро**: колоната за приход (капани 2 и 3) |

Приход и продадени бутилки по държава за година:

```sql
SELECT country, sum(sold_bottles) AS bottles, round(sum(revenue_net_eur), 2) AS revenue_eur
FROM marts.invoice_lines
WHERE issue_year = 2025
GROUP BY ROLLUP (country)
ORDER BY 3 DESC
```

**`marts.monthly_revenue`**: един ред = един клиент в един месец. Най-бързият път, когато не трябва разбивка по продукт.

| Колона | Какво е |
|---|---|
| `issue_month`, `issue_year` | месецът и годината |
| `customer_id`, `customer_name`, `country` | клиентът |
| `invoices`, `credit_notes`, `debit_notes` | брой документи от всеки вид |
| `sold_bottles` | продадени бутилки (минус върнатите) |
| `revenue_net_eur` | приход без ДДС в евро; връщанията вече са в него |
| `returns_net_eur` | върнатото, в евро (отрицателно; вече е в прихода) |
