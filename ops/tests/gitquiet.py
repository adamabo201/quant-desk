"""Quiet temp git repos for the ops tests (#559).

After a commit, merge or fetch git starts `git maintenance run --auto --detach`, and a push into a bare repo runs
`gc --auto` there. The detached process keeps writing into .git/objects after the command returns, so when a
test's TemporaryDirectory cleanup runs at the same moment `rmtree` fails with Errno 39 (directory not empty): a
flake that shows up on a loaded machine and never on a quiet one.

Every temp repo the ops tests create therefore turns both off: `quiet(git)` for a repo built through a git
callable, `GITCONFIG` for a test that writes its own global gitconfig (release.sh and the review tools run git in
that environment too). ops/tests/test_gitquiet.py proves the two settings stop the child process, and that every ops
test module that initialises a repo uses this module, so a new test cannot bring the flake back.
"""
CONFIG = (("gc.auto", "0"), ("maintenance.auto", "false"))
# receive.autogc: older git (2.43, Ubuntu 24.04's, on the self-hosted CI runner) starts `gc --auto` after a push into a
# bare repo whatever gc.auto says; the newer git on GitHub's hosted runners runs auto maintenance there instead.
GITCONFIG = "[gc]\n\tauto = 0\n[maintenance]\n\tauto = false\n[receive]\n\tautogc = false\n"


def quiet(git):
    """Turn automatic gc and maintenance off in the repo `git` works in (call it right after `git init`)."""
    for key, value in CONFIG:
        git("config", key, value)
