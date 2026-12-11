# AGENTS.md

This repo publishes vendored C source tarballs as immutable GitHub releases.
`party.py` is the only tool. Run `./party.py --help` first: it is the full
reference for the model, the manifest format, and every command. This file
only adds the rules and what to do when something fails.

## Rules

- Ask the user before running `./party.py release`, `git push`, or any `gh`
  command that writes. Publishing is permanent: the repo has GitHub immutable
  releases on, so a published file can never be changed or deleted.
- Only `add` and `drop` change `manifest.json`. Never hand-edit a hash, and
  never remove a released entry.
- Never use `gh release delete`, `gh release upload --clobber`, or
  `gh release edit` yourself. `release` handles drafts on its own.
- Never touch the legacy releases: `latest`, `2026-03-04`, `2026-03-05`.
- Never commit tarballs. `tarball/` is gitignored.
- When a command reports a mismatch or a problem with a published release,
  stop and tell the user. Do not work around it.

## Recovery

| Problem | What to do |
| --- | --- |
| `add` picked a bad name, e.g. from a `.../archive/v1.2.3.tar.gz` URL | It refused the name. Rerun with `--name <lib>-<version>`. |
| A bad entry was added and is not released | `./party.py drop <name>`, then `add` again. |
| `local sha256 ... does not match manifest` on a released entry | Delete `tarball/<name>`, then `./party.py pull`. |
| `local sha256 ... does not match manifest` on an unreleased entry | Ask the user. The local file or the manifest is wrong, and only they know which. |
| `release`: not released and `tarball/<name>` is missing | Put the original file back at `tarball/<name>` (sha256 must match), or `drop` and `add` again. |
| `release`: uncommitted changes, or HEAD not pushed | Commit `manifest.json` and `README.md`, ask the user, then push. |
| `check` shows `(draft; ...)` | A release was interrupted. Ask the user, then rerun `./party.py release` to finish it. |
| `more than one release uses tag ...`, or `draft` blocks `drop` | Ask the user. They must delete the extra draft on GitHub. |
| Any error about a published release (missing asset, not immutable, remote mismatch) | Ask the user. Published releases cannot be fixed by party. |
| `another party command is running` | Wait for the other run to finish. Never delete `.party.lock` while one is running. |
| `gh ... failed` (auth, network) | Report it. `gh auth status` shows the login state. |
