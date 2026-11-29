"""Check commit messages against the rules in CLAUDE.md, "Commits".

Usage: python scripts/check_commits.py <revision range>, for example
`main..HEAD`. CI runs it on every pull request over the commits the pull
request adds. Standard library only, so it needs no dependency.

With `--message FILE` it checks one message file instead, as git's
commit-msg hook passes it; `scripts/hooks/commit-msg` calls it that way.
"""

from __future__ import annotations

import re
import subprocess
import sys

TYPES = ("feat", "fix", "docs", "test", "refactor", "perf", "build", "ci", "chore")
SUBJECT = re.compile(rf"^(?:{'|'.join(TYPES)})(?:\([a-z0-9][a-z0-9-]*\))?!?: \S")
MAX_SUBJECT = 72

# Commits whose message breaks a rule but cannot be reworded, by full hash: the
# problems each may have, matched as fragments of `problems`' text. A commit an
# experiment log names in its `git_commit` keeps its hash, since rewording it
# would change that hash and every later one the logs record.
EXCEPTIONS = {
    # Phase 5's first development run, 26 entries in reports/phase-05/experiments.jsonl.
    "447f85eee3df29c120843868f496a37b4d6f1579": ("subject is 73 characters",),
    # Phase 6's signal fix: phase 2's rerun after it, 735 entries in reports/phase-02/experiments.jsonl.
    "7cecc3d07d57a3888f52125c61af90275db7c089": ("subject is 80 characters",),
}


def problems(message: str) -> list[str]:
    """What is wrong with one commit message, or an empty list."""
    lines = message.rstrip("\n").split("\n")
    subject = lines[0]
    found = []
    if subject.startswith("Merge "):
        return found
    if not SUBJECT.match(subject):
        found.append(f"subject is not `type(scope): summary` with a type from {', '.join(TYPES)}: {subject!r}")
    if len(subject) > MAX_SUBJECT:
        found.append(f"subject is {len(subject)} characters, more than {MAX_SUBJECT}")
    if subject.endswith("."):
        found.append("subject ends with a full stop")
    if len(lines) > 1 and lines[1].strip():
        found.append("no blank line between the subject and the body")
    for line in lines[1:]:
        if line.startswith("Results:") and not line.removeprefix("Results:").strip():
            found.append("`Results:` footer says nothing about what moved")
    return found


def reported(sha: str, message: str) -> list[str]:
    """`problems`, less those `EXCEPTIONS` allows for this commit."""
    allowed = EXCEPTIONS.get(sha, ())
    return [p for p in problems(message) if not any(a in p for a in allowed)]


SCISSORS = "------------------------ >8 ------------------------"
# Subjects `git rebase --autosquash` folds away. CI still refuses one left in a pull request.
SQUASHED = ("fixup! ", "squash! ", "amend! ")


def cleaned(text: str, comment: str = "#") -> str:
    """A message file as git stores it: cut at the scissors line, comment lines dropped."""
    lines = []
    for line in text.split("\n"):
        if line.startswith(comment) and SCISSORS in line:
            break
        if not line.startswith(comment):
            lines.append(line)
    return "\n".join(lines).strip("\n") + "\n"


def message_problems(text: str, comment: str = "#") -> list[str]:
    """`problems` for a message file before git commits it, less the autosquash subjects."""
    message = cleaned(text, comment)
    if message.startswith(SQUASHED):
        return []
    return problems(message)


def comment_char() -> str:
    """git's comment character, `#` unless `core.commentChar` names another."""
    out = subprocess.run(
        ["git", "config", "--get", "core.commentChar"], check=False, capture_output=True, text=True,
    ).stdout.strip()
    return out if out and out != "auto" else "#"


def messages(revisions: str) -> list[tuple[str, str]]:
    """(full hash, message) for each commit in a revision range, oldest first."""
    out = subprocess.run(
        ["git", "log", "--reverse", "--format=%H%x00%B%x1e", revisions],
        check=True, capture_output=True, text=True,
    ).stdout
    entries = [e.strip("\n") for e in out.split("\x1e") if e.strip()]
    return [tuple(e.split("\x00", 1)) for e in entries]


def main(argv: list[str]) -> int:
    if len(argv) == 3 and argv[1] == "--message":
        with open(argv[2], encoding="utf-8") as f:
            found = message_problems(f.read(), comment_char())
        for problem in found:
            print(f"commit message: {problem}", file=sys.stderr)
        if found:
            print(f"The message is in {argv[2]}. To commit anyway: git commit --no-verify", file=sys.stderr)
        return 1 if found else 0
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    failed = 0
    for sha, message in messages(argv[1]):
        for problem in reported(sha, message):
            print(f"{sha[:7]}: {problem}")
            failed += 1
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
