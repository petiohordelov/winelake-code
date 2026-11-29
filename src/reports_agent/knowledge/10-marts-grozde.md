## Грозде, ведомости и проследимост: marts.deliveries, marts.settlements, marts.batch_traceability

Всички таблици тук са само с текущите редове. Лозарите са с код: в отговора ги пишете като `[[контрагент:код]]`.

**`marts.deliveries`**: един ред = една доставка грозде.

| Колона | Какво е |
|---|---|
| `delivery_id` | номер на доставката |
| `delivery_date`, `delivery_year` | датата и годината |
| `grower_id` | кодът на лозаря |
| `station_id`, `station_name` | приемният пункт |
| `variety_id`, `variety_name`, `colour` | сортът и цветът му (червено, бяло) |
| `kg` | килограми грозде |
| `sugar_brix` | захар, °Bx (капан 4) |
| `acidity_g_per_l` | киселинност, г/л (капан 4) |

Килограми и средна захар по сорт за една година, с общия ред:

```sql
SELECT variety_name, sum(kg) AS kg, round(sum(sugar_brix * kg) / sum(kg), 1) AS sugar_brix
FROM marts.deliveries
WHERE delivery_year = 2025
GROUP BY ROLLUP (variety_name)
ORDER BY 2 DESC
```

**`marts.settlements`**: един ред = една ведомост за един лозар, един месец и един сорт.

| Колона | Какво е |
|---|---|
| `settlement_id` | номер на ведомостта |
| `grower_id` | кодът на лозаря |
| `period_from`, `period_to`, `period_year` | месецът на ведомостта |
| `kg` | платените килограми |
| `currency` | `BGN` до 2025 г., `EUR` от 2026 г. |
| `price_per_kg`, `price_per_kg_eur` | цена на килограм, във валутата и в евро |
| `amount`, `amount_eur` | сумата, във валутата и в евро. `kg` × `price_per_kg` = `amount` |

Средна цена на килограм за година е `sum(amount_eur) / sum(kg)`, не средното на цените.

```sql
SELECT period_year, sum(kg) AS kg, round(sum(amount_eur), 2) AS amount_eur,
       round(sum(amount_eur) / sum(kg), 4) AS price_per_kg_eur
FROM marts.settlements
GROUP BY ROLLUP (period_year)
ORDER BY 1
```

**`marts.batch_traceability`**: един ред = една доставка, вложена в една партида вино.

| Колона | Какво е |
|---|---|
| `batch_id`, `batch_no` | партидата вино (номер W-ГГГГ-ННН) |
| `batch_start_date` | кога е започната |
| `batch_variety_name` | сортът на партидата |
| `delivery_id`, `delivery_date` | доставката |
| `grower_id` | лозарят на доставката (код) |
| `station_name` | пунктът на доставката |
| `kg` | килограмите от тази доставка в партидата |

От кои лозари е една партида:

```sql
SELECT grower_id, sum(kg) AS kg
FROM marts.batch_traceability
WHERE batch_no = 'W-2025-031'
GROUP BY ROLLUP (grower_id)
ORDER BY 2 DESC
```
