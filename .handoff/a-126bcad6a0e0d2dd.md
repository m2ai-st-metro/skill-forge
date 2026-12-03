Attempt-Id: proj-862327ba-5223-441a-aa98-4661ec816d1e:c1:a1:rework:2
Attempt-Key: a-126bcad6a0e0d2dd

## Where we are

The three files are changed and committed on `ttn/a-126bcad6a0e0d2dd` as `eedf933`. Working tree is clean. `python3 -m pytest -q -p no:cacheprovider` passes 393 tests, including 13 in `tests/test_haiku_review_gate.py`. No push was made.

## What we decided

- `haiku_review.py` now reads `HEAD_SHA` from env and diffs every path with `git diff --name-status -z origin/BASE_REF...HEAD_SHA`. Any path outside `skills/`, any delete, rename, copy, type change, symlink (120000) or submodule (160000) produces `request_changes` before the model is constructed.
- File content comes only from `git show HEAD_SHA:path`; `git ls-tree` on the head commit supplies modes and sidecar presence. The working tree is never read.
- `SECRET_PATTERNS` runs over the full content of every changed readable file before `MAX_CONTENT_CHARS` truncation. Large files are still scanned even when the model prompt is truncated.
- The workflow now triggers on `pull_request_target` with the same types and `skills/**` paths, checks out only the base ref, fetches `pull/<n>/head` as data and verifies it equals `HEAD_SHA`, then merges with `gh pr merge --match-head-commit "$HEAD_SHA"`. The `forge/` branch condition remains.
- `MODEL`, the Anthropic SDK call and `SECRET_PATTERNS` are unchanged.

## Next step

Review the committed diff and, if accepted, merge the attempt branch. The handoff file is intentionally untracked so the base diff contains only the three scoped files.

## Claims to verify

- `python3 -m pytest -q -p no:cacheprovider`
- `python3 -m pytest -q -p no:cacheprovider tests/test_haiku_review_gate.py`
- `git diff --stat origin/main...HEAD`
- `git show --stat --oneline HEAD`
