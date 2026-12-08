# Agent conduct

DO
- Start every task in Planning mode. Produce an Implementation Plan and Task List before editing files.
- Work only inside the directories your role owns (see 01-roles.md). If you need a change elsewhere, write it as a request in `docs/HANDOFFS.md` and stop.
- Keep changes small and reviewable: one task, one commit, one clear message (conventional commits).
- Run the relevant tests and linter before marking a task done. Paste the actual output into the Walkthrough artifact.
- When something is ambiguous, pick the simplest option that satisfies the brief, record it in `docs/DECISIONS.md` (decision, alternatives, reason), and continue.
- Report honestly. If a test fails or a metric is poor, say so with numbers.

DO NOT
- Do not add dependencies, services or frameworks that are not in the stack without writing a decision record first.
- Do not rewrite or reformat files you do not own.
- Do not delete or weaken a test to make it pass. Fix the code or report the issue.
- Do not fabricate metrics, sample outputs, screenshots or test results. Only report what was run.
- Do not hardcode paths, secrets, API keys or sample data inside source files.
- Do not leave TODO stubs that pretend to work. Unfinished work must raise `NotImplementedError` and be listed in the handoff.
- Do not run destructive commands (drop database, rm -rf outside build folders, force push) without asking.
- Do not exceed the scope: no auth providers, no multi-tenant billing, no extra features that are not in the brief until all required deliverables pass.
