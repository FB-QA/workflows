# FB-QA workflows

Central **reusable** GitHub Actions workflows shared across FB-QA repositories.

## Claude PR review

`.github/workflows/claude-code-review.yml` reviews pull requests with Claude. Each
repo carries only a thin caller:

```yaml
name: Claude code review
on:
  pull_request:
    types: [opened, synchronize, reopened, ready_for_review]
concurrency:
  group: claude-review-${{ github.event.pull_request.number }}
  cancel-in-progress: true
jobs:
  review:
    permissions:
      contents: read
      pull-requests: write
      issues: write
      id-token: write
      actions: read
    uses: FB-QA/workflows/.github/workflows/claude-code-review.yml@main
    secrets:
      CLAUDE_CODE_OAUTH_TOKEN: ${{ secrets.CLAUDE_CODE_OAUTH_TOKEN }}
```

Edit the reusable workflow here once; the change reaches every caller on its next PR.

Each repo also commits a short **`REVIEW.md`** at its root: what the app is, its known
traps, and what counts as P1 there. It is read from the base branch, never from the PR.

### How a review runs

1. **Prepare** (shell): works out the files to review and writes them, their diff, the
   PR description, `REVIEW.md` and Claude's earlier findings to `.claude-review/`. A
   PR that is opened, reopened or marked ready gets a full review. Later pushes review
   only the files changed since the last review that **completed**, so a cancelled
   run never leaves a push unreviewed.
2. **Review** (Claude, `opus`, high effort): opens every file in scope in full, reads
   the callers of what changed, goes through a fixed checklist (logic, data, access,
   timing, failure, contract, platform), verifies each suspicion against the code and
   posts every P1 and P2 inline.
3. **Gate** (shell): reads Claude's own transcript, checks every file in scope was
   actually opened, and writes the summary comment, posted fresh at the bottom of the
   PR each run and headed **🔄 in progress**, then **✅ Claude review of `abc1234` complete: passed**, **👀 ... not passed**
   or **⚠️ incomplete** (`N of N files read`, counts by severity, turns, cost). The job **fails** if the review did not finish or skipped
   files, so a skim can no longer pass as green.

**Reactions on the PR description** show the state at a glance, one at a time:
👀 while a review runs and whenever it has not passed (incomplete, or any P1/P2 still
open and unresolved, from this run or an earlier one); 👍 only when it passed. Each
run removes the other one.

**Everything posts as `claude[bot]`.** The first step mints the Claude GitHub App
token (the same OIDC exchange the action uses) and hands it to the action, so the
summary, reactions and inline findings share one identity and the token lives until
the last step revokes it. If the exchange fails, the run falls back to the workflow
token and posts as `github-actions[bot]`.

Do not add `track_progress`: it forces the action's tag mode, which turns the review
prompt into "custom instructions" under a generic task. That is why, until December
2026, reviews ran 5-7 turns on the default model and never ran the review procedure.

### What a review comment looks like

Findings are posted as **inline** comments, never as one summary. Each one leads with
a plain-English lede capped at **60 words** and folds the forensics into a `<details>`
block, so the surface of a PR stays scannable by someone who does not read the code:

```
**P1 · Save and Cancel become untappable** — `12-mobile.css:214`

On any screen with a Delete button, Save and Cancel get pushed off the edge of the
card on a phone. You can see them; you can't tap them.

**Fix:** add `min-width: 0` to `.foot-right` — the new `flex-wrap: nowrap` collides
with its existing `width: 100%`.

<details><summary>Technical detail</summary>
...full analysis, evidence, line references, suggested code — uncapped...
</details>
```

Three rules keep the thread readable, all enforced from the prompt:

- **Fixed severity scale.** `P1` (a real user hits this and something breaks),
  `P2` (wrong under plausible conditions), `P3` (worth knowing). No other labels —
  an invented vocabulary per run cannot be triaged.
- **Every P1 and P2 is posted**; at most 5 P3s. Findings that cannot be anchored to a
  diff line are listed on the summary comment.
- **Dedupe across pushes.** Inline comments accumulate on every `synchronize` and are
  never resolved, so the reviewer is given its own earlier findings and does not
  repeat them.

### Tests

`tests/check_review_workflow.py` (no dependencies, run it with `python3`) guards two
things that fail *silently* in production:

1. Every `gh` command the prompt tells the reviewer to run has a matching
   `--allowedTools` entry. On a runner nobody can approve a permission prompt, so an
   ungranted command is denied, retried, and exhausts the turn budget before anything
   is posted — the instruction reads fine and does nothing.
2. No prompted command carries a **shell variable, command substitution, or `&&`/`||`
   chaining**. An allowlist entry is necessary but not sufficient: the sandbox cannot
   statically match a command it cannot read, so those are denied however correct the
   entry looks. This is not hypothetical — run `31489080897` on `FB-QA/bbbk` died at
   `error_max_turns` with `permission_denials_count: 6`, all of them a reaction-removal
   line whose allowlist entry was perfect. Check 1 passed it; check 2 exists because of
   it.
3. The output contract and the depth rules are still present: the P1/P2/P3 scale, the
   lede and fold, "open every file", callers, the Gate step that fails the job, a
   pinned `--model`, and no `track_progress`, `Task`/`Agent`, `gh` or `Write` grant.

CI runs it on every push and PR to this repo.

**This repo is public** so any FB-QA repo (private or not) can call it. It contains
**no secrets** — each caller passes its own `CLAUDE_CODE_OAUTH_TOKEN`. Per-repo setup:
install the Claude GitHub App, add that secret (`claude setup-token`), and commit a
`REVIEW.md`. The token draws on that Claude subscription's usage limits; a full Opus
review of a large PR is several dollars of usage, which is why later pushes review
only what changed.
