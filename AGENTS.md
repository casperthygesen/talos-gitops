# Notes for coding agents in this repository

- **Forks are disabled.** Every pull request comes from a branch in this repository, so it can use the repository's secrets and
  variables. Do not add fork handling to workflows, and do not mention forks in pull requests, issues, reviews or answers.
- **Pull requests:** follow `.github/PULL_REQUEST_TEMPLATE.md` (Summary, Validation, Rollout and rollback, Checklist) and describe the
  final state of the change, not how it got there. Say what was not verified.
- **GitHub Actions:** reuse the actions the workflows already use. Do not add a new third-party action without asking. Pin every action
  to a commit SHA with the version in a comment.
- **Changed files:** a workflow that should only run for some files gets a `changes` job with `tj-actions/changed-files` (`files_yaml`
  for several sets), as `validate.yaml` and `mirror-images.yaml` do, not `paths:` filters on the trigger.
- **Tools:** CLI tools the workflows use are pinned in `mise.toml` and installed with `jdx/mise-action` (`install_args`), not with
  `apt`, `pip`, `npm` or a `setup-*` action, when mise has them.
- **Step summaries:** a workflow that copies, scans or deletes writes a readable `$GITHUB_STEP_SUMMARY` (status, counts, a table, and
  the items that failed).
- **Comments:** short, and about what the code does now. No history ("now", "no longer", "replaces") and no comments about what is not
  there yet.
