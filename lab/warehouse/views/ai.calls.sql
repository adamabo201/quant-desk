-- Every AI job run with what was sent and what came back: the prompt (llm_prompts) joined to its run (job_runs).
-- needs: desk.job_runs, desk.llm_prompts
CREATE VIEW ai.calls AS
SELECT r.id, r.job, r.started_at, r.day, r.status, r.model, r.fallback, r.tokens_in, r.tokens_out, r.cost_usd,
       r.latency_ms, r.run_id, r.prompt_hash, p.chars AS prompt_chars, p.system, p.prompt, r.output
FROM desk.job_runs r
LEFT JOIN desk.llm_prompts p ON p.prompt_hash = r.prompt_hash;
