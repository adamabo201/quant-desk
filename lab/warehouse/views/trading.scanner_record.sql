-- Each scanner's shadow record (scanners.signals): signals, settled, wins, P&L and mean edge.
-- needs: scanners.signals
CREATE VIEW trading.scanner_record AS
SELECT scanner, count(*) AS signals, count(resolved_at) AS settled, count(*) FILTER (WHERE pnl > 0) AS wins,
       round(sum(pnl), 2) AS pnl, round(avg(edge), 4) AS mean_edge, min(created_at) AS first_at, max(created_at) AS last_at
FROM scanners.signals
GROUP BY scanner;
