-- Close-to-close daily returns per symbol from the bar cache (market.bars).
-- needs: market.bars
CREATE VIEW market.daily_returns AS
SELECT symbol, date, close, close / lag(close) OVER (PARTITION BY symbol ORDER BY date) - 1 AS ret
FROM market.bars;
