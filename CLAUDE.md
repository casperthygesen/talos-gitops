# Writing docs and comments

- Docs, code comments and config descriptions describe the current state only. No change tracking, history or other ephemeral content: no "added X", "now does Y", "previously Z", no dates, run numbers or incident narratives.
- Such context belongs in the PR description or commit message, and only when it matters to a reviewer.
- Don't document what the code already says. Comment only the non-obvious why (a constraint, a trap, a surprising choice) that can't be read from the code.
