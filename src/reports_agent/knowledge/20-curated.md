## Таблиците в curated

Изгледите в `marts` покриват почти всеки въпрос; вземайте ги първо. В `curated` са подредените таблици от програмата на винарната, с история: всеки ред има `is_current` и `is_deleted`. Филтърът `is_current AND NOT is_deleted` е задължителен. Те са: `curated.varieties`, `curated.stations`, `curated.growers` (само код, пункт и дата на регистрация), `curated.deliveries`, `curated.settlements`, `curated.wine_batches`, `curated.batch_inputs`, `curated.customers`, `curated.products`, `curated.invoices`, `curated.invoice_lines`.

**Историята.** Когато нещо се промени в програмата, старият ред остава с `is_current = false`, а новият е текущ; изтрит ред остава с `is_deleted = true`. Колоните `valid_from` и `valid_to` казват от коя до коя нощ е бил верен. Така може да се види какво е било на една дата.

```sql
SELECT invoice_id, total_gross, valid_from, valid_to, is_current
FROM curated.invoices
WHERE invoice_id = 306
ORDER BY valid_from
```
