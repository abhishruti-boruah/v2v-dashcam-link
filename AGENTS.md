# V2V Dashcam Link

## Clean up after project updates

Before finishing an edit, run `python -B scripts/clean_project_cache.py` from the checkout. It removes ignored Python bytecode caches in the project's source directories. Use `--preview` to list candidates without deleting them. This checkout also runs the script after a Git commit.

When the update replaces a project file, check its callers, dashboard discovery, packaging, tests and documentation before removing it. Include confirmed obsolete files from that update in its diff. Preserve user edits, recordings, models, reports, session data and archives unless their removal is specifically requested. Treat a missing code reference or a Git ignore rule alone as insufficient evidence for deletion.

## Publish completed Codex changes to GitHub

The repository owner wants completed Codex edits from the VS Code checkout published automatically to `jbora890/v2v-dashcam-link`. Include publication in each editing task unless the user requests a local-only change.

1. Before editing, record the current branch (`git branch --show-current`), the full starting commit (`git rev-parse HEAD`), and existing staged and unstaged changes (`git status --short`).
2. After editing, run the relevant checks and review the diff. For files wholly changed by the task, use explicit Git paths and a path-limited commit so unrelated staged files stay out. For mixed files, isolate the task hunks and review the commit contents. Review new files and generated output before staging, and keep credentials and private recordings out of this public repository. Respect the existing Git LFS rules for intentional asset updates.
3. Once the task is complete and committed, run `python scripts/publish_codex_commit.py --branch <starting-branch> --base <starting-commit>` from the project root. Substitute the values recorded before editing. Use the project's Python interpreter if `python` points elsewhere. The script sends the task commit to the same branch on GitHub and verifies its SHA.
4. In the final response, report the published branch and commit link, or the specific reason publishing failed. Read-only tasks and tasks with no changes need no commit or push.

Use a single commit for the task. If the checkout or remote has diverged, keep the local work and report the conflict. Avoid force pushes and automatic merges.
