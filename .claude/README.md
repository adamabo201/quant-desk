# .claude
> Purpose: the desk's prompts as code: who works on the repo and how.
> Owner: devops-engineer · Last reviewed: 2026-11-27

## What's here
| Entry | What |
|---|---|
| [`agents/`](agents/) | one role prompt per file; its frontmatter sets the model and preloaded skills |
| [`skills/`](skills/) | one folder per skill, its `SKILL.md` the steps a session follows |
| [`registry.json`](registry.json) | the desired state of every role and skill: purpose, triggers, model, status |
| [`hooks/`](hooks/) | the Claude Code hooks and status line |
| [`settings.json`](settings.json) | Claude Code permissions and hooks for this repository |
| [`launch.json`](launch.json) | launch configurations for the local terminal service |

The private project also kept its plans, a handover state file and a lessons log here; they are not in this snapshot.

## How to run and test
`python3 ops/github/agent_registry.py` fails when the files and `registry.json` disagree; the ops suite runs it through
`ops/tests/test_agent_registry.py` (commands: [`CLAUDE.md`](../CLAUDE.md) "Run, test, deploy").

## See also
- [`AGENTS.md`](../AGENTS.md): the binding rules every role works under.
