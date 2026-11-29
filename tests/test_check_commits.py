from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from check_commits import (
    EXCEPTIONS,
    cleaned,
    main,
    message_problems,
    problems,
    reported,
)

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "message",
    [
        "docs: add the project brief, roadmap and phase plans\n\nWhy it was done.\n",
        "feat(data): build the universe\n\nBody.\n\nCo-Authored-By: Someone <someone@example.com>\n",
        "fix(backtest): fill at the open\n\nBody.\n\nResults: phase 2 net Sharpe of the headline moves by 0.01.\n",
        "docs(phase-02): write the review",
        "refactor!: rename the runners",
        "Merge pull request #1 from somewhere",
    ],
)
def test_conventional_messages_pass(message: str) -> None:
    assert problems(message) == []


@pytest.mark.parametrize(
    ("message", "fragment"),
    [
        ("Add the backlog", "subject is not"),
        ("feature: add the backlog", "subject is not"),
        ("docs(Phase 2): write the review", "subject is not"),
        ("docs:add the backlog", "subject is not"),
        ("docs: " + "x" * 70, "more than 72"),
        ("docs: add the backlog.", "full stop"),
        ("docs: add the backlog\nno blank line", "no blank line"),
        ("fix(data): correct a dividend\n\nBody.\n\nResults:\n", "says nothing"),
    ],
)
def test_bad_messages_are_caught(message: str, fragment: str) -> None:
    assert any(fragment in p for p in problems(message))


LOGGED = "447f85eee3df29c120843868f496a37b4d6f1579"
LONG = "feat(models): run the phase 5 development walk-forward through every rule"


def test_an_exception_allows_only_its_own_problem_on_its_own_commit() -> None:
    assert len(LONG) == 73 and LOGGED in EXCEPTIONS
    assert reported(LOGGED, LONG + "\n\nBody.\n") == []
    assert any("more than 72" in p for p in reported("0" * 40, LONG))
    assert any("full stop" in p for p in reported(LOGGED, LONG[:-1] + "."))
    assert any("more than 72" in p for p in reported(LOGGED, LONG + "s"))


EDITOR = """docs: add the backlog

Why it was done.

# Please enter the commit message for your changes. Lines starting
# with '#' will be ignored.
#
# ------------------------ >8 ------------------------
# Do not modify or remove the line above.
diff --git a/x b/x
+a line of the diff
"""


def test_a_message_file_is_read_as_git_stores_it() -> None:
    assert cleaned(EDITOR) == "docs: add the backlog\n\nWhy it was done.\n"
    assert message_problems(EDITOR) == []
    assert cleaned("; a comment\ndocs: add it\n", comment=";") == "docs: add it\n"


def test_a_message_file_is_checked_by_the_same_rules() -> None:
    assert any("more than 72" in p for p in message_problems("docs: " + "x" * 70 + "\n# a comment\n"))
    assert any("subject is not" in p for p in message_problems("Add the backlog\n"))


def test_an_autosquash_subject_passes_the_hook_only() -> None:
    assert message_problems("fixup! docs: add the backlog\n") == []
    assert problems("fixup! docs: add the backlog") != []


def test_the_message_mode_exits_with_the_verdict(tmp_path: Path) -> None:
    good, bad = tmp_path / "good", tmp_path / "bad"
    good.write_text("docs: add the backlog\n\nBody.\n")
    bad.write_text("docs: add the backlog.\n")
    assert main(["check_commits.py", "--message", str(good)]) == 0
    assert main(["check_commits.py", "--message", str(bad)]) == 1


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_the_hook_refuses_a_bad_commit_and_lets_a_good_one_through(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    shutil.copy(ROOT / "scripts" / "check_commits.py", repo / "scripts")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env |= {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}

    def git(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["git", "-C", str(repo), *args], check=False, env=env, capture_output=True, text=True)

    git("init", "-q")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.com")
    hook = repo / ".git" / "hooks" / "commit-msg"
    shutil.copy(ROOT / "scripts" / "hooks" / "commit-msg", hook)
    hook.chmod(0o755)
    git("add", "scripts")
    refused = git("commit", "-q", "-m", "Add the checker")
    assert refused.returncode != 0 and "subject is not" in refused.stderr
    assert git("commit", "-q", "-m", "chore: add the checker").returncode == 0
