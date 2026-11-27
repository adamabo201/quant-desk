-- Fills split to their strategies (ledger fill_alloc): per UTC day, strategy, venue and symbol, the count, signed
-- quantity and gross notional at the fill price.
-- needs: ledger.fills, ledger.fill_alloc
CREATE VIEW trading.fills_by_strategy AS
SELECT CAST(f."at" AS DATE) AS day, a.strategy, f.venue, f.symbol, count(*) AS fills, sum(a.qty) AS qty,
       round(sum(abs(a.qty) * f.price), 2) AS notional_usd
FROM ledger.fill_alloc a
JOIN ledger.fills f ON f.id = a.fill_id
GROUP BY ALL;
