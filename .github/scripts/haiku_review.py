#!/usr/bin/env python3
"""Haiku-powered review gate for automated skill PRs.

Reviews the skills added/modified in a forge/* pull request and decides whether
the PR is safe to auto-merge. The bar is deliberately narrow: structural
validity of the skill, no leaked secrets, no obvious garbage. Anything the
reviewer is unsure about is left for a human (decision = "request_changes").

Deterministic holds run before the model and cannot be overridden by it:

  * any changed path outside ``skills/``
  * any deletion, rename, copy, type change, symlink or submodule
  * a missing ``skill-registry.yaml`` sidecar
  * a hit from ``SECRET_PATTERNS`` anywhere in the full changed content

The diff and every file body come from the git object store, never from the
working tree. The workflow checks out the base ref, so reading the working tree
would otherwise review base-branch files instead of the PR head.

Outputs (consumed by the workflow):
  - writes a Markdown review to review_body.md
  - sets `decision=approve|request_changes` on $GITHUB_OUTPUT

Required env:
  ANTHROPIC_API_KEY   Anthropic API key (repo secret)
  BASE_REF            base branch name, e.g. "main"
  HEAD_SHA            PR head commit, from github.event.pull_request.head.sha
  GITHUB_OUTPUT       path GitHub Actions exposes for step outputs
"""

from __future__ import annotations

import json
import os
import posixpath
import re
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

import anthropic

# Haiku 4.5 — verified via the claude-api reference. Do not append a date suffix.
MODEL = "claude-haiku-4-5"

# Only files under these prefixes are considered skill content worth reviewing.
SKILL_PREFIXES = ("skills/",)

# Cap how much skill text we send so a huge PR can't blow the token budget.
MAX_CONTENT_CHARS = 50_000

# Obvious secret shapes. A hit here is an automatic hold, independent of Haiku —
# defense in depth alongside the workspace gitleaks layers.
SECRET_PATTERNS = [
    r"sk-ant-[A-Za-z0-9_\-]{20,}",          # Anthropic
    r"sk-[A-Za-z0-9]{32,}",                  # OpenAI-style
    r"ghp_[A-Za-z0-9]{36}",                  # GitHub PAT
    r"github_pat_[A-Za-z0-9_]{50,}",         # GitHub fine-grained PAT
    r"AKIA[0-9A-Z]{16}",                     # AWS access key id
    r"AIza[0-9A-Za-z\-_]{35}",               # Google API key
    r"xox[baprs]-[A-Za-z0-9-]{10,}",         # Slack
    r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----",
]

# A PR head always arrives as a hex commit id. Reject anything else before it
# reaches a git argument.
HEAD_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,64}$")

SYMLINK_MODE = "120000"
SUBMODULE_MODE = "160000"
NON_CONTENT_MODES = (SYMLINK_MODE, SUBMODULE_MODE)

REVIEW_SCHEMA = {
    "type": "object",
    "properties": {
        "decision": {"type": "string", "enum": ["approve", "request_changes"]},
        "summary": {"type": "string"},
        "blocking_issues": {"type": "array", "items": {"type": "string"}},
        "secrets_found": {"type": "boolean"},
    },
    "required": ["decision", "summary", "blocking_issues", "secrets_found"],
    "additionalProperties": False,
}

SYSTEM = """You are an automated reviewer for a public skills library (skill-forge).
Each pull request adds or edits one or more skills under skills/<name>/.

Approve ONLY when ALL of these hold:
- Every added skill has a SKILL.md with non-empty YAML frontmatter containing at
  least `name` and `description`.
- The skill content is coherent and non-empty (not a stub, not placeholder text,
  not obviously truncated or corrupted).
- No secrets, API keys, tokens, private keys, or credentials appear anywhere.
- No personal/client-identifying data that does not belong in a public repo.

If anything is missing, malformed, ambiguous, or you are unsure, choose
"request_changes" and explain why. A human will handle those. Be strict: this
auto-merges to a public repository.

Return your verdict via the structured output schema. `blocking_issues` must be
empty when decision is "approve"."""


class DiffEntry(NamedTuple):
    """One entry from ``git diff --name-status -z``, plus its mode at HEAD."""

    status: str
    old_path: str
    path: str
    mode: str = ""


def run(cmd: list[str]) -> str:
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        errors="replace",
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"command failed ({proc.returncode}): {' '.join(cmd)}\n{proc.stderr.strip()}"
        )
    return proc.stdout


def parse_name_status_z(raw: str) -> list[DiffEntry]:
    """Parse NUL-delimited name-status output.

    Normal entries are ``STATUS\\0PATH\\0``; renames and copies are
    ``R100\\0OLD\\0NEW\\0`` (same for C).
    """
    tokens = raw.split("\0")
    entries: list[DiffEntry] = []
    i = 0
    while i < len(tokens):
        status = tokens[i]
        if not status:
            i += 1
            continue
        letter = status[0]
        if letter in ("R", "C"):
            if i + 2 >= len(tokens):
                raise RuntimeError(f"malformed rename/copy entry: {status!r}")
            entries.append(DiffEntry(status, tokens[i + 1], tokens[i + 2]))
            i += 3
        else:
            if i + 1 >= len(tokens):
                raise RuntimeError(f"malformed diff entry: {status!r}")
            entries.append(DiffEntry(status, tokens[i + 1], tokens[i + 1]))
            i += 2
    return entries


def head_mode(head_sha: str, path: str) -> str:
    """Mode of ``path`` at ``head_sha`` (100644, 120000, 160000, ...)."""
    # `:(literal)` stops git from treating characters in the filename as a
    # pathspec pattern, which could otherwise hide a symlink behind a glob.
    raw = run(
        ["git", "ls-tree", "--full-tree", "-z", head_sha, "--", f":(literal){path}"]
    )
    if not raw:
        return ""
    meta = raw.split("\0", 1)[0].split("\t", 1)[0]
    return meta.split(" ", 1)[0]


def changed_entries(base_ref: str, head_sha: str) -> list[DiffEntry]:
    """Every path changed between origin/<base_ref> and the PR head commit.

    Not just skills/: a PR that also edits .github/, src/ or tests/ must be
    held, so the caller has to see all of it.
    """
    raw = run(
        [
            "git",
            "diff",
            "--name-status",
            "-z",
            f"origin/{base_ref}...{head_sha}",
        ]
    )
    entries = parse_name_status_z(raw)
    return [
        entry._replace(mode=head_mode(head_sha, entry.path))
        if not entry.status.startswith("D")
        else entry
        for entry in entries
    ]


def tracked_paths(head_sha: str) -> set[str]:
    """All paths in the PR head tree, read from the object store."""
    raw = run(["git", "ls-tree", "-r", "--name-only", "-z", head_sha])
    return {path for path in raw.split("\0") if path}


def read_head_file(head_sha: str, path: str) -> str:
    """File content at the PR head commit, never from the working tree."""
    return run(["git", "show", f"{head_sha}:{path}"])


def changed_file_contents(
    entries: list[DiffEntry], head_sha: str
) -> tuple[dict[str, str], list[str]]:
    """Full text of every changed normal file, plus paths that could not be read.

    ``MAX_CONTENT_CHARS`` is applied later, when building the model prompt, so
    the secret scan below sees the whole file.
    """
    contents: dict[str, str] = {}
    unreadable: list[str] = []
    for entry in entries:
        if entry.status.startswith("D"):
            continue
        if entry.mode == SUBMODULE_MODE:
            continue
        try:
            contents[entry.path] = read_head_file(head_sha, entry.path)
        except RuntimeError:
            unreadable.append(entry.path)
    return contents, unreadable


def structural_holds(entries: list[DiffEntry], unreadable: list[str]) -> list[str]:
    """Deterministic reasons to hold before the model is even consulted."""
    issues: list[str] = []
    for entry in entries:
        for path in {entry.path, entry.old_path}:
            if path and not path.startswith(SKILL_PREFIXES):
                issues.append(
                    f"`{path}` is outside `skills/`. This gate only reviews skill "
                    "changes; a human must review the rest of this PR."
                )
        letter = entry.status[0]
        if letter == "D":
            issues.append(
                f"`{entry.path}` is deleted. Deletions are not auto-mergeable."
            )
        elif letter == "R":
            issues.append(
                f"`{entry.old_path}` is renamed to `{entry.path}`. Renames are not "
                "auto-mergeable."
            )
        elif letter == "C":
            issues.append(
                f"`{entry.old_path}` is copied to `{entry.path}`. Copies are not "
                "auto-mergeable."
            )
        elif letter == "T":
            issues.append(
                f"`{entry.path}` changes file type. Type changes are not "
                "auto-mergeable."
            )
        elif letter not in ("A", "M"):
            issues.append(
                f"`{entry.path}` has unexpected diff status `{entry.status}`."
            )

        if entry.mode == SYMLINK_MODE:
            issues.append(
                f"`{entry.path}` is a symlink (mode 120000). Symlinks are not "
                "auto-mergeable."
            )
        elif entry.mode == SUBMODULE_MODE:
            issues.append(
                f"`{entry.path}` is a submodule (mode 160000). Submodules are not "
                "auto-mergeable."
            )
        elif not entry.status.startswith("D") and not entry.mode:
            issues.append(
                f"Could not determine the git mode of `{entry.path}` at the PR head."
            )

    for path in unreadable:
        issues.append(
            f"Could not read `{path}` from the PR head commit, so its content "
            "cannot be reviewed for secrets."
        )
    return issues


def gather_content(files: list[str], contents: dict[str, str]) -> str:
    """Truncated prompt body, built only from content already read at HEAD."""
    chunks: list[str] = []
    total = 0
    for path in files:
        text = contents.get(path)
        if text is None:
            continue
        block = f"\n===== FILE: {path} =====\n{text}\n"
        if total + len(block) > MAX_CONTENT_CHARS:
            chunks.append(f"\n[Remaining files truncated at {MAX_CONTENT_CHARS} chars]\n")
            break
        chunks.append(block)
        total += len(block)
    return "".join(chunks)


def missing_sidecars(files: list[str], head_paths: set[str]) -> list[str]:
    """Skill dirs in this PR that add/edit a SKILL.md but carry no sidecar.

    A skill without skill-registry.yaml is skipped by src/build_registry.py, so
    it never reaches registry.yaml and is invisible to every registry consumer.
    49 skills accumulated this way before anyone noticed (MAI-28), so this is a
    deterministic hold like the secret scan: the model does not get a vote.

    ``head_paths`` is the full tree at the PR head, read from git, not the
    working tree.
    """
    dirs = {
        posixpath.dirname(p)
        for p in files
        if posixpath.basename(p) == "SKILL.md"
    }
    return sorted(
        d for d in dirs if f"{d}/skill-registry.yaml" not in head_paths
    )


def scan_secrets(content: str) -> list[str]:
    hits = []
    for pat in SECRET_PATTERNS:
        if re.search(pat, content):
            hits.append(pat)
    return hits


def write_output(decision: str, body: str) -> None:
    Path("review_body.md").write_text(body, encoding="utf-8")
    gh_out = os.environ.get("GITHUB_OUTPUT")
    if gh_out:
        with open(gh_out, "a", encoding="utf-8") as fh:
            fh.write(f"decision={decision}\n")


def hold(issues: list[str], reviewed: int = 0) -> int:
    """Emit request_changes without consulting the model."""
    issue_md = "\n".join(f"- {i}" for i in issues)
    body = (
        "🤖 **Haiku review: NEEDS HUMAN** — not auto-merging.\n\n"
        "A deterministic gate held this PR; the model was not asked.\n\n"
        f"**Blocking issues:**\n{issue_md}\n\n"
        f"_Reviewed {reviewed} file(s) under `skills/` without {MODEL}._"
    )
    write_output("request_changes", body)
    print(
        f"decision=request_changes; files={reviewed}; "
        f"deterministic_holds={len(issues)}"
    )
    return 0


def main() -> int:
    base_ref = os.environ.get("BASE_REF", "main")
    head_sha = os.environ.get("HEAD_SHA", "").strip()

    if not HEAD_SHA_RE.match(head_sha):
        return hold(
            [
                "`HEAD_SHA` is missing or is not a commit id. The workflow must "
                "pass `github.event.pull_request.head.sha`."
            ]
        )

    try:
        entries = changed_entries(base_ref, head_sha)
        if not entries:
            return hold(["No changed files found between the base ref and `HEAD_SHA`."])
        contents, unreadable = changed_file_contents(entries, head_sha)
        head_paths = tracked_paths(head_sha)
    except RuntimeError as exc:
        return hold([f"Could not inspect the PR head with git: {exc}"])

    # Scan full content before any truncation. A secret past MAX_CONTENT_CHARS
    # in a large file must still hold the PR, and the model never gets a vote.
    regex_hits = scan_secrets("\n".join(contents.values()))

    # Structural holds are deterministic and stop the model from ever voting.
    holds = structural_holds(entries, unreadable)
    if regex_hits:
        holds.append(
            "Potential secret detected in the full changed content "
            f"({len(regex_hits)} pattern(s) matched). A human must verify before "
            "this can merge."
        )
    if holds:
        return hold(holds)

    skill_files = [
        entry.path
        for entry in entries
        if entry.path.startswith(SKILL_PREFIXES)
        and not entry.status.startswith("D")
        and entry.mode not in NON_CONTENT_MODES
    ]

    if not skill_files:
        return hold(
            [
                "No skill files changed under `skills/`. Leaving this for a human "
                "to look at."
            ]
        )

    sidecar_gaps = missing_sidecars(skill_files, head_paths)
    content = gather_content(skill_files, contents)

    client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY from env
    response = client.messages.create(
        model=MODEL,
        max_tokens=2000,
        system=SYSTEM,
        messages=[
            {
                "role": "user",
                "content": (
                    "Review the following skill files for this PR.\n\n"
                    f"Changed files: {', '.join(skill_files)}\n"
                    f"{content}"
                ),
            }
        ],
        output_config={"format": {"type": "json_schema", "schema": REVIEW_SCHEMA}},
    )
    text = next((b.text for b in response.content if b.type == "text"), "{}")
    verdict = json.loads(text)

    decision = verdict.get("decision", "request_changes")
    issues = list(verdict.get("blocking_issues", []))
    summary = verdict.get("summary", "")

    # Regex secret hits are already a deterministic hold; the model can still
    # flag a secret it noticed in the (truncated) content it was shown.
    if verdict.get("secrets_found"):
        decision = "request_changes"
        issues.append(
            "Potential secret detected (model flag). "
            "A human must verify before this can merge."
        )

    # A skill with no sidecar never reaches registry.yaml. Deterministic hold.
    if sidecar_gaps:
        decision = "request_changes"
        for skill_dir in sidecar_gaps:
            issues.append(
                f"`{skill_dir}` has a SKILL.md but no `skill-registry.yaml`. "
                "Without a sidecar the skill is skipped by `src/build_registry.py` "
                "and will not appear in `registry.yaml`."
            )

    if decision == "approve":
        body = (
            "🤖 **Haiku review: APPROVE** — auto-merging.\n\n"
            f"{summary}\n\n"
            f"_Reviewed {len(skill_files)} file(s) under `skills/` with {MODEL}._"
        )
    else:
        issue_md = "\n".join(f"- {i}" for i in issues) or "- (see summary above)"
        body = (
            "🤖 **Haiku review: NEEDS HUMAN** — not auto-merging.\n\n"
            f"{summary}\n\n"
            f"**Blocking issues:**\n{issue_md}\n\n"
            f"_Reviewed {len(skill_files)} file(s) under `skills/` with {MODEL}._"
        )

    write_output(decision, body)
    print(
        f"decision={decision}; files={len(skill_files)}; "
        f"regex_hits={len(regex_hits)}; sidecar_gaps={len(sidecar_gaps)}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
