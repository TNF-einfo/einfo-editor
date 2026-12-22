"""Commit message checks for this repository: English Conventional Commits.

    python .githooks/check_commit.py msg <commit-message-file>   # commit-msg hook
    python .githooks/check_commit.py title "<pull request title>"  # a pull request title, before merging
    python .githooks/check_commit.py range <base-sha> <head-sha>   # every commit in a range
    python .githooks/check_commit.py selftest

Rules: the title is `type(scope): summary` or `type: summary` (an optional `!` marks a breaking change), at most 72 characters,
with no trailing period; the whole message is in English (no CJK characters). Merge, revert, fixup! and squash! titles that git
writes itself are accepted.
"""
import re
import subprocess
import sys

TYPES = ("feat", "fix", "docs", "style", "refactor", "perf", "test", "build", "ci", "chore", "revert")
TITLE = re.compile(r"^(%s)(\([a-z0-9._/-]+\))?!?: \S.*$" % "|".join(TYPES))
GIT_MADE = re.compile(r"^(Merge |Revert \"|fixup! |squash! |amend! )")
# CJK radicals, punctuation, kana, ideographs, hangul, compatibility ideographs and full-width forms, written as code points
# so this file stays plain ASCII.
CJK_RANGES = ((0x2E80, 0x2FDF), (0x3000, 0x30FF), (0x3100, 0x31FF), (0x3400, 0x4DBF), (0x4E00, 0x9FFF),
              (0xAC00, 0xD7AF), (0xF900, 0xFAFF), (0xFE30, 0xFE4F), (0xFF00, 0xFFEF))
MAX_TITLE = 72


def has_cjk(text):
    return any(lo <= ord(c) <= hi for c in text for lo, hi in CJK_RANGES)


def title_problems(title):
    if GIT_MADE.match(title):
        return []
    problems = []
    if not TITLE.match(title):
        problems.append("title is not `type(scope): summary` with type one of " + ", ".join(TYPES))
    if len(title) > MAX_TITLE:
        problems.append("title is %d characters, the limit is %d" % (len(title), MAX_TITLE))
    if title.endswith("."):
        problems.append("title ends with a period")
    if has_cjk(title):
        problems.append("title is not in English")
    return problems


def message_problems(text):
    lines = [l for l in text.splitlines() if not l.startswith("#")]
    while lines and not lines[0].strip():
        lines.pop(0)
    if not lines:
        return ["empty commit message"]
    problems = title_problems(lines[0].strip())
    if any(has_cjk(l) for l in lines[1:]):
        problems.append("message body is not in English")
    return problems


def range_problems(base, head):
    shas = subprocess.run(["git", "rev-list", "--no-merges", "%s..%s" % (base, head)], capture_output=True, text=True,
                          check=True).stdout.split()
    problems = []
    for sha in shas:
        msg = subprocess.run(["git", "log", "-1", "--format=%B", sha], capture_output=True, text=True, encoding="utf-8",
                             errors="replace", check=True).stdout
        problems += ["commit %s: %s" % (sha[:7], p) for p in message_problems(msg)]
    return problems


def report(problems):
    for p in problems:
        print("check_commit: " + p, file=sys.stderr)
    return 1 if problems else 0


def selftest():
    zh = chr(0x4E2D) + chr(0x6587)
    assert message_problems("feat(gdoc): match captions to images\n\n- why\n") == []
    assert message_problems("fix!: drop the old login\n") == []
    assert message_problems("# comment\n\ndocs: fix typo\n# " + zh + "\n") == []
    assert message_problems("Merge branch 'main' into feat/x\n") == []
    assert message_problems("Revert \"feat: x\"\n") == []
    assert message_problems("update stuff\n")
    assert message_problems("feat: " + zh + "\n")
    assert message_problems("feat: ok\n\n- " + zh + "\n")
    assert message_problems("feat: ends with a period.\n")
    assert message_problems("feat: " + "x" * 80 + "\n")
    assert message_problems("Feat: capitalised type\n")
    assert message_problems("\n\n") == ["empty commit message"]
    print("selftest ok")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "msg" and len(sys.argv) == 3:
        with open(sys.argv[2], encoding="utf-8", errors="replace") as f:
            sys.exit(report(message_problems(f.read())))
    elif cmd == "title" and len(sys.argv) == 3:
        sys.exit(report(title_problems(sys.argv[2].strip())))
    elif cmd == "range" and len(sys.argv) == 4:
        sys.exit(report(range_problems(sys.argv[2], sys.argv[3])))
    elif cmd == "selftest":
        selftest()
    else:
        sys.exit(__doc__)
