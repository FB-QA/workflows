#!/usr/bin/env python3
"""Guard the reusable review workflow's prompt against silent failure.

Two classes of bug this catches, both of which have actually happened:

1. The prompt tells the reviewer to run a `gh` command that is not in
   `--allowedTools`. On a runner nobody can approve a permission prompt, so the
   call is DENIED, the agent retries, and the turn budget is gone before it
   posts anything. The instruction reads fine and does nothing. A dedupe step
   was written this way once — hence this check.

2. The output contract or the depth rules drift back out. The whole point of the prompt is that
   inline comments have a fixed severity scale, a plain-English lede, a word
   ceiling and a finding cap. Delete any one of those and the reviewer reverts
   to 200-word forensic prose, which is what it does when unconstrained.

No third-party dependencies on purpose — this must run anywhere with python3.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/claude-code-review.yml"

# Commands the reviewer is told to run, but which we deliberately do NOT grant.
# Nothing here yet; kept so an intentional exemption has an obvious home.
EXEMPT_PREFIXES: tuple[str, ...] = ()

failures: list[str] = []


def check(condition: bool, message: str) -> None:
    if not condition:
        failures.append(message)


def allowlist_prefixes(source: str) -> list[str]:
    """Every `Bash(<prefix>:*)` entry in --allowedTools, as bare prefixes."""
    match = re.search(r'--allowedTools\s+"([^"]*)"', source)
    if match is None:
        failures.append("--allowedTools is missing or not double-quoted on one line")
        return []
    # Split on commas that are not inside Bash( ... ) parentheses.
    entries, depth, current = [], 0, ""
    for char in match.group(1):
        if char == "," and depth == 0:
            entries.append(current)
            current = ""
            continue
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        current += char
    entries.append(current)

    prefixes = []
    for entry in (e.strip() for e in entries):
        bash = re.fullmatch(r"Bash\((.*)\)", entry)
        if bash:
            prefixes.append(re.sub(r":\*$", "", bash.group(1)))
    return prefixes


def prompt_block(source: str) -> str:
    """The `prompt: |` folded scalar, up to the next same-indent key."""
    match = re.search(r"\n(\s*)prompt: \|\n(.*?)\n\1[a-z_]+:", source, re.DOTALL)
    if match is None:
        failures.append("could not locate the `prompt: |` block")
        return ""
    return match.group(2)


def main() -> int:
    source = WORKFLOW.read_text()
    prompt = prompt_block(source)
    prefixes = allowlist_prefixes(source)

    # 1. Every gh/git command the prompt asks for must be covered by the allowlist.
    for command in re.findall(r"\bgh (?:api|pr|issue|search)\b[^\n]*", prompt):
        command = command.strip()
        if command.startswith(EXEMPT_PREFIXES):
            continue
        check(
            any(command.startswith(prefix) for prefix in prefixes),
            f"prompt runs `{command[:90]}` but no --allowedTools entry covers it "
            "— it will be DENIED on the runner and burn the turn budget",
        )

    # 1b. An allowlist entry is necessary but NOT sufficient. The sandbox will not
    # prefix-match a command it cannot read statically, so shell variables, command
    # substitution and && / || chaining defeat the grant even when the entry is
    # textually correct. Run 31489080897 on FB-QA/bbbk died at error_max_turns with
    # permission_denials_count 6, every one of them the reaction-removal line
    # (`[ -n "$EID" ] && gh api --method DELETE .../reactions/$EID || true`) whose
    # allowlist entry looked perfect. Check 1 passed it. This is why 1b exists.
    for line in prompt.splitlines():
        stripped = line.strip()
        if not re.match(r"^(?:\S+=)?\$?\(?\s*(?:gh|git)\b", stripped) and "gh " not in stripped:
            continue
        if not re.search(r"\b(?:gh|git)\s+(?:api|pr|issue|search|diff|log|show|blame)\b", stripped):
            continue
        for pattern, label in (
            (r"\$\{?[A-Za-z_]", "a shell variable"),
            (r"\$\(", "command substitution"),
            (r"&&|\|\|", "&& / || chaining"),
        ):
            # GitHub Actions expressions are substituted before the shell ever sees
            # them, so they are static from the sandbox's point of view.
            probe = re.sub(r"\$\{\{.*?\}\}", "X", stripped)
            check(
                re.search(pattern, probe) is None,
                f"prompt line `{stripped[:80]}` uses {label}; the sandbox cannot "
                "statically match that against --allowedTools and will DENY it, "
                "however correct the entry looks",
            )

    # 2. The output contract. Each of these is load-bearing; see module docstring.
    check(re.search(r"\bP1\b.*\n?.*\bP2\b", prompt, re.DOTALL) is not None,
          "the fixed P1/P2/P3 severity scale is missing — without it the reviewer "
          "invents a new label vocabulary on every run")
    check("<details>" in prompt,
          "the <details> fold is missing — the forensics belong behind it, not in the lede")
    check(re.search(r"\b60 words\b", prompt) is not None,
          "the 60-word ceiling on the visible lede is missing")
    check("earlier-findings.txt" in prompt,
          "the dedupe input (earlier-findings.txt) is missing from the prompt")
    check("confirmed: true" in prompt,
          "inline comments must be posted with confirmed: true, or the action buffers "
          "and may drop them")

    # 3. Depth. The 2026-12 audit found reviews that read 3 of 36 files and called
    # it done. The prompt must demand every file and the callers; the Gate step
    # must check it from the transcript and fail the job when it is not met.
    check("Open EVERY file" in prompt,
          "the prompt no longer requires opening every file in scope")
    check(re.search(r"callers", prompt) is not None,
          "the prompt no longer requires checking the callers of changed code "
          "(that is where regressions are caught)")
    check("Gate" in source and "sys.exit(0 if complete else 1)" in source,
          "the Gate step that fails the job on an incomplete review is missing")
    check("glob.has_magic" in source,
          "the Gate no longer expands shell globs: `cat -n dir/*.ts` reads every file "
          "it matches, and without expansion a full review is marked incomplete "
          "(FB-QA/recipe PR 103, 2026-12-09)")
    check("walk_results" in source and "probes" in source,
          "the Gate no longer counts a file as opened from what came back in tool "
          "output; command parsing alone misses `for f in dir/*.ts; do cat -n $f; done` "
          "(FB-QA/recipe PR 103 re-run, 2026-12-09)")
    check("--json-schema" in source,
          "--json-schema is missing — the Gate step reads the result from structured_output")
    check(re.search(r"--model\s+\S+", source) is not None,
          "no --model in claude_args — the action would fall back to its default model")

    # 3b. Reactions on the PR description: 👀 until passed, 👍 only when passed,
    # never both (Freddi, 2026-12-09). The Gate decides; Prepare resets to 👀.
    check("reactions.py eyes" in source and '"+1" if passed else "eyes"' in source and "verdict" in source,
          "the 👀/👍 reaction handling is missing — the PR description must show "
          "the review state, one reaction at a time")
    # 3c. Summary and reactions post as claude[bot]: the App token is minted once
    # and handed to the action, so the action does not revoke it mid-job.
    check("github-app-token-exchange" in source and "github_token: ${{ env.GH_TOKEN }}" in source
          and "Revoke Claude token" in source,
          "the Claude App token is not minted up front, passed to the action and revoked at the end")

    # 4. Mode. track_progress FORCES tag mode, which demotes `prompt` to custom
    # instructions under the action's own task: the review procedure never runs.
    check(re.search(r"^\s*track_progress:", source, re.MULTILINE) is None,
          "track_progress is back — it forces tag mode and the review prompt stops "
          "being the task (FB-QA/recipe audit, 2026-12-09)")

    # 5. The no-delegation rule, and its backstop. A subagent starts in the
    # BACKGROUND and reports asynchronously; a one-shot runner has no "later", so
    # ending the turn kills every outstanding agent and the review posts nothing.
    # FB-QA/bbbk #228 died this way six runs in a row, green every time.
    check(re.search(r"Do NOT delegate to a subagent", prompt) is not None,
          "the no-delegation rule is missing from the prompt")
    check(re.search(r"\bBACKGROUND\b", prompt) is not None,
          "the prompt no longer explains WHY delegation fails")
    allowed = re.search(r'--allowedTools\s+"([^"]*)"', source)
    allowed_text = allowed.group(1) if allowed else ""
    check(not re.search(r"(^|,)\s*(Task|Agent)\b", allowed_text),
          "`Task`/`Agent` is in --allowedTools — the reviewer must not delegate in a one-shot run")
    check("Bash(gh" not in allowed_text,
          "a `gh` command is back in --allowedTools — the Prepare step hands the model "
          "everything it needs from GitHub as files, so the model needs no gh")
    check("Write" not in re.split(r"[,(]", allowed_text),
          "Write is in --allowedTools — the reviewer must not change files")

    for failure in failures:
        print(f"FAIL: {failure}", file=sys.stderr)
    if failures:
        print(f"\n{len(failures)} check(s) failed in {WORKFLOW.name}", file=sys.stderr)
        return 1
    print(f"OK: {WORKFLOW.name} — allowlist covers every prompted command, "
          "output contract intact")
    return 0


if __name__ == "__main__":
    sys.exit(main())
