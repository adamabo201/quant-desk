-- Every experiment's trials (trials.jsonl): count, first and last run, best and median Sharpe, worst drawdown.
-- needs: research.trials
CREATE VIEW research.trial_summary AS
SELECT experiment, count(*) AS trials, min("at") AS first_at, max("at") AS last_at,
       round(max(sharpe), 3) AS best_sharpe, round(median(sharpe), 3) AS median_sharpe, round(min(max_dd), 4) AS worst_max_dd
FROM research.trials
GROUP BY experiment;
