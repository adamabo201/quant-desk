-- AI spend per job and UTC day: runs, model calls, tokens and dollars (job_runs).
-- needs: desk.job_runs
CREATE VIEW ai.daily_cost AS
SELECT day, job, count(*) AS runs, count(*) FILTER (WHERE status = 'llm') AS llm_runs,
       sum(tokens_in) AS tokens_in, sum(tokens_out) AS tokens_out, round(sum(cost_usd), 4) AS cost_usd
FROM desk.job_runs
GROUP BY day, job;
