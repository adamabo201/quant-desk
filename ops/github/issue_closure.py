"""Close explicitly named issues after a develop merge; PR text is data only."""
import json
import os
from pathlib import Path
import re
import subprocess


DIRECTIVE = re.compile(
    r"(?:Closes|Fixes|Resolves) (#[1-9][0-9]*(?:, #[1-9][0-9]*)*)",
    re.IGNORECASE,
)
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")


def closing_issues(body):
    """Accept only a standalone directive paragraph, outside comments/fences.

    Deliberately not a general Markdown parser. Whole paragraphs must match, so
    prose, lazy blockquote continuations, indentation and inline markup fail closed.
    Mask comments rather than deleting them to avoid manufacturing a directive.
    """
    body = re.sub(r"<!--.*?(?:-->|\Z)", "\n[comment]\n", body or "", flags=re.S)
    visible = []
    fence = None
    for line in body.splitlines():
        marker = FENCE.fullmatch(line)
        if fence:
            if marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence) and not marker[2].strip():
                fence = None
            visible.append("[code]")
        elif marker:
            fence = marker[1]
            visible.append("[code]")
        else:
            visible.append(line)
    issues = set()
    for paragraph in re.split(r"\n[ \t]*\n", "\n".join(visible)):
        match = DIRECTIVE.fullmatch(paragraph.strip("\r\n"))
        if match:
            issues.update(int(number[1:]) for number in match[1].split(", "))
    return sorted(issues)


def close_from_event(event, repository):
    """Only a closed, merged develop PR can reach the issue mutation."""
    pr = event.get("pull_request") or {}
    if (event.get("action") != "closed" or pr.get("merged") is not True
            or pr.get("base", {}).get("ref") != "develop"
            or pr.get("base", {}).get("repo", {}).get("full_name") != repository):
        return
    number = pr.get("number")
    if type(number) is not int or number < 1:
        raise ValueError("Invalid PR number")
    for issue in closing_issues(pr.get("body")):
        state = subprocess.run([
            "gh", "issue", "view", str(issue), "--repo", repository, "--json", "state",
        ], check=True, capture_output=True, text=True)
        if json.loads(state.stdout)["state"] == "CLOSED":
            continue
        subprocess.run([
            "gh", "issue", "close", str(issue), "--repo", repository,
            "--comment", f"Closed by #{number} (merged into develop; it ships with the next release PR).",
        ], check=True)


def main():
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    close_from_event(event, os.environ["GITHUB_REPOSITORY"])


if __name__ == "__main__":
    main()
