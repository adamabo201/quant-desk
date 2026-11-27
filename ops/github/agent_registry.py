#!/usr/bin/env python3
"""Keep the role agents and skills in sync with `.claude/registry.json` (stdlib only, no network, no AI).

The registry is the desired state of the desk's prompts (docs/process/work-as-code.md "Adding or retiring a role or skill"):
every agent in `.claude/agents/<name>.md` and every skill in `.claude/skills/<name>/SKILL.md` has one entry with its
purpose, triggers, model, focus paths, status (active / retired) and last-reviewed date. This check fails when:

- a prompt file exists without an active entry, an active entry has no file, or a retired entry still has a file;
- a file's frontmatter `name`, `model` or `skills` disagrees with its entry, or a description lacks "Use" (agents)
  or "Use" and "Not for" (skills: a description says when to trigger and when not to);
- a skill body has no `Reads:` or no `Writes:` line (its contract: what it loads and what it leaves behind,
  docs/process/work-as-code.md "Context layers");
- an agent preloads a skill that is not an active skill, or an alias points at no agent;
- a skill is named after a Claude Code built-in command (`HARNESS_BUILTINS`), which would shadow it;
- an agent body is longer than `MAX_AGENT_BODY` lines;
- the PR template's Role list is not the set of active agents;
- the "Agent system map" in docs/process/work-as-code.md lacks an active agent, lists another name, or gives an
  agent other preloads than its frontmatter `skills`.

`Role:` trailers are no longer audited: review-gates dropped the trailer rule (simplification step 7, 2026-11-22).

Usage: `python3 ops/github/agent_registry.py [--root DIR]`. Exit 0 = in sync,
1 = drift (one line per problem). The ops suite runs it against the repository (`ops/tests/test_agent_registry.py`).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

REGISTRY = Path(".claude/registry.json")
AGENTS = Path(".claude/agents")
SKILLS = Path(".claude/skills")
PR_TEMPLATE = Path(".github/pull_request_template.md")
WORK_AS_CODE = Path("docs/process/work-as-code.md")
MAX_AGENT_BODY = 60
SKILL_CONTRACT = {"Reads:": "loads", "Writes:": "leaves behind"}
# Claude Code's own commands. A repo skill of the same name loses to the built-in: a role that preloaded the repo's
# `steward` got the built-in's "Nothing started. /steward starts only from a line that you type" and two roles exited
# with no work (2026-11-24; the skill is `pr-driver` now). Add a name here when a new built-in appears.
HARNESS_BUILTINS = frozenset({"steward", "ship", "code-review", "simplify", "loop", "schedule", "run", "init",
                              "security-review", "update-config"})


def frontmatter(text: str) -> tuple[dict[str, str], list[str]]:
    """The `key: value` lines between the leading `---` fences, and the body lines after them."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, lines
    for end in range(1, len(lines)):
        if lines[end].strip() == "---":
            meta = {}
            for line in lines[1:end]:
                key, sep, value = line.partition(":")
                if sep and not line.startswith((" ", "\t")):
                    meta[key.strip()] = value.strip()
            return meta, lines[end + 1:]
    return {}, lines


def split_list(value: str) -> list[str]:
    return [item.strip() for item in value.strip("[]").split(",") if item.strip()]


def prompt_files(root: Path) -> tuple[dict[str, Path], dict[str, Path]]:
    agents = {p.stem: p for p in sorted((root / AGENTS).glob("*.md"))}
    skills = {p.parent.name: p for p in sorted((root / SKILLS).glob("*/SKILL.md"))}
    return agents, skills


def system_map(text: str) -> dict[str, list[str]]:
    """{role: preloaded skills} from the first table under "## Agent system map" (`Role | Preloads | ...`)."""
    section = text.partition("\n## Agent system map\n")[2].split("\n## ", 1)[0]
    rows, in_table = {}, False
    for line in section.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if not line.startswith("|"):
            if in_table:
                break
            continue
        if cells[0] == "Role":
            in_table = True
        elif in_table and not set(cells[0]) <= set("-: "):
            rows[cells[0].strip("`")] = re.findall(r"`([^`]+)`", cells[1]) if len(cells) > 1 else []
    return rows


def check(root: Path) -> list[str]:
    problems: list[str] = []
    try:
        reg = json.loads((root / REGISTRY).read_text())
    except (OSError, ValueError) as exc:
        return [f"{REGISTRY.as_posix()}: unreadable ({exc})"]
    entries = {"agent": reg.get("agents", {}), "skill": reg.get("skills", {})}
    files = dict(zip(("agent", "skill"), prompt_files(root)))
    active = {kind: {n for n, e in entries[kind].items() if e.get("status") == "active"} for kind in entries}

    for kind in ("agent", "skill"):
        for name, entry in sorted(entries[kind].items()):
            status = entry.get("status")
            if status not in ("active", "retired"):
                problems.append(f"{kind} {name}: status must be active or retired, not {status!r}")
            missing = [k for k in ("purpose", "last_reviewed") if not entry.get(k)]
            if status == "active":
                missing += [k for k in ("triggers", "model") if not entry.get(k)]
            if status == "retired" and not entry.get("replaced_by"):
                missing.append("replaced_by")
            if missing:
                problems.append(f"{kind} {name}: registry entry lacks {', '.join(missing)}")
            if status == "retired" and name in files[kind]:
                problems.append(f"{kind} {name}: retired in the registry but {files[kind][name].relative_to(root).as_posix()} exists")
            if status == "active" and name not in files[kind]:
                problems.append(f"{kind} {name}: active in the registry but has no file")
        for name, path in files[kind].items():
            if name not in entries[kind]:
                problems.append(f"{path.relative_to(root).as_posix()}: no entry in {REGISTRY.as_posix()} (add one, or delete the file)")
    for name in sorted(HARNESS_BUILTINS & (set(files["skill"]) | set(entries["skill"]))):
        problems.append(f"skill {name}: named after a Claude Code built-in command, which shadows it (rename the skill)")

    for kind, names in files.items():
        for name, path in names.items():
            entry = entries[kind].get(name)
            if not entry:
                continue
            rel = path.relative_to(root).as_posix()
            meta, body = frontmatter(path.read_text())
            if meta.get("name") != name:
                problems.append(f"{rel}: frontmatter name {meta.get('name')!r} is not {name!r}")
            desc = meta.get("description", "")
            need = ("Use",) if kind == "agent" else ("Use", "Not for")
            for word in need:
                if word not in desc:
                    problems.append(f"{rel}: description must say when to use it ({word!r} missing)")
            if len(desc) > 1024:
                problems.append(f"{rel}: description is {len(desc)} characters (max 1024)")
            if kind == "skill":
                if "model" in meta and meta["model"] != entry.get("model"):
                    problems.append(f"{rel}: frontmatter model {meta['model']!r} != registry {entry.get('model')!r}")
                for label, what in SKILL_CONTRACT.items():
                    if not any(line.startswith(label) and line[len(label):].strip() for line in body):
                        problems.append(f"{rel}: no `{label}` line (say what the skill {what})")
                continue
            if meta.get("model") != entry.get("model"):
                problems.append(f"{rel}: frontmatter model {meta.get('model')!r} != registry {entry.get('model')!r}")
            fm_skills = split_list(meta.get("skills", ""))
            if fm_skills != list(entry.get("skills", [])):
                problems.append(f"{rel}: frontmatter skills {fm_skills} != registry {entry.get('skills', [])}")
            for skill in fm_skills:
                if skill not in active["skill"]:
                    problems.append(f"{rel}: preloads skill {skill!r}, which is not an active skill")
            if len(body) > MAX_AGENT_BODY:
                problems.append(f"{rel}: body is {len(body)} lines (max {MAX_AGENT_BODY})")

    aliases = {k.lower(): v for k, v in reg.get("aliases", {}).items()}
    for alias, target in sorted(aliases.items()):
        if target not in entries["agent"]:
            problems.append(f"alias {alias}: points at {target!r}, which is no agent")

    template = root / PR_TEMPLATE
    if template.exists():
        match = re.search(r"\*\*Role:\*\*\s*<!--(.*?)-->", template.read_text())
        listed = {r.strip() for r in match.group(1).split("|")} if match else set()
        if listed != active["agent"]:
            problems.append(f"{PR_TEMPLATE}: Role list {sorted(listed)} != active agents {sorted(active['agent'])}")

    doc = root / WORK_AS_CODE
    if doc.exists():
        mapped = system_map(doc.read_text(encoding="utf-8"))
        for name in sorted(active["agent"] - set(mapped)):
            problems.append(f"{WORK_AS_CODE.as_posix()}: Agent system map has no row for {name}")
        for name, preloads in sorted(mapped.items()):
            if name not in active["agent"]:
                problems.append(f"{WORK_AS_CODE.as_posix()}: Agent system map lists {name!r}, which is no active agent")
            elif preloads != list(entries["agent"][name].get("skills", [])):
                problems.append(f"{WORK_AS_CODE.as_posix()}: Agent system map preloads {preloads} for {name} "
                                f"!= its skills {entries['agent'][name].get('skills', [])}")
    return problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--root", default=str(Path(__file__).resolve().parents[2]))
    args = ap.parse_args(argv)
    root = Path(args.root)
    problems = check(root)
    for line in problems:
        print(line)
    if not problems:
        reg = json.loads((root / REGISTRY).read_text())
        counts = {k: sum(e["status"] == "active" for e in reg[k].values()) for k in ("agents", "skills")}
        print(f"registry in sync: {counts['agents']} agents, {counts['skills']} skills active")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
