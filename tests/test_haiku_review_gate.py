"""The deterministic PR gate in .github/scripts/haiku_review.py.

The Haiku reviewer auto-merges forge/* skill PRs, so the checks that must never
depend on the model live here: every changed path is inspected, deletions and
renames are held, symlinks and submodules are held, content is read from the PR
head commit rather than the checked-out base tree, and secrets past the prompt
truncation cap still hold the PR. The workflow test pins the trigger, base-only
checkout, HEAD_SHA and --match-head-commit.
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import types
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / ".github" / "scripts" / "haiku_review.py"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "haiku-skill-review.yml"


@pytest.fixture(scope="module")
def haiku_review():
    """Import the review script without needing the anthropic SDK installed.

    The workflow pip-installs it; the unit under test never touches the real
    client.
    """
    fake_anthropic = types.ModuleType("anthropic")
    fake_anthropic.Anthropic = None
    sys.modules["anthropic"] = fake_anthropic
    spec = importlib.util.spec_from_file_location("haiku_review", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )


def make_repo(tmp_path: Path) -> tuple[Path, str]:
    """A repo with a base commit and a synthetic origin/main at that commit."""
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "gate@example.com")
    git(repo, "config", "user.name", "Gate Test")
    (repo / "skills" / "demo").mkdir(parents=True)
    (repo / "skills" / "demo" / "SKILL.md").write_text(
        "---\nname: demo\ndescription: demo skill\n---\n"
    )
    (repo / "skills" / "demo" / "skill-registry.yaml").write_text("name: demo\n")
    (repo / "README.md").write_text("base\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "base")
    base = git(repo, "rev-parse", "HEAD").stdout.strip()
    git(repo, "update-ref", "refs/remotes/origin/main", base)
    return repo, base


def commit_head(repo: Path, message: str = "head") -> str:
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", message)
    return git(repo, "rev-parse", "HEAD").stdout.strip()


def run_gate(
    module,
    monkeypatch,
    repo: Path,
    head_sha: str,
    base_ref: str = "main",
) -> tuple[str, str]:
    monkeypatch.chdir(repo)
    monkeypatch.setenv("BASE_REF", base_ref)
    monkeypatch.setenv("HEAD_SHA", head_sha)
    output = repo / "gh_output"
    if output.exists():
        output.unlink()
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))

    assert module.main() == 0
    decisions = [
        line.split("=", 1)[1]
        for line in output.read_text(encoding="utf-8").splitlines()
        if line.startswith("decision=")
    ]
    assert decisions
    return decisions[-1], (repo / "review_body.md").read_text(encoding="utf-8")


def forbid_model(monkeypatch, module) -> None:
    def boom():
        raise AssertionError("the model must not be called for a deterministic hold")

    monkeypatch.setattr(module.anthropic, "Anthropic", boom)


def install_fake_model(monkeypatch, module, captured: list[dict]) -> None:
    """Approve every request while recording what the model was shown."""

    class FakeClient:
        def __init__(self) -> None:
            self.messages = self

        def create(self, **kwargs):
            captured.append(kwargs)
            text = json.dumps(
                {
                    "decision": "approve",
                    "summary": "fake approval",
                    "blocking_issues": [],
                    "secrets_found": False,
                }
            )
            return types.SimpleNamespace(
                content=[types.SimpleNamespace(type="text", text=text)]
            )

    monkeypatch.setattr(module.anthropic, "Anthropic", lambda: FakeClient())


def test_holds_a_pr_that_touches_a_path_outside_skills(
    haiku_review, tmp_path, monkeypatch
):
    repo, _ = make_repo(tmp_path)
    (repo / "src").mkdir()
    (repo / "src" / "unrelated.py").write_text("print('not a skill')\n")
    (repo / "skills" / "demo" / "SKILL.md").write_text(
        "---\nname: demo\ndescription: changed\n---\n"
    )
    head = commit_head(repo)
    forbid_model(monkeypatch, haiku_review)

    decision, body = run_gate(haiku_review, monkeypatch, repo, head)

    assert decision == "request_changes"
    assert "outside `skills/`" in body
    assert "`src/unrelated.py`" in body


def test_holds_a_deletion(haiku_review, tmp_path, monkeypatch):
    repo, _ = make_repo(tmp_path)
    (repo / "skills" / "demo" / "skill-registry.yaml").unlink()
    head = commit_head(repo)
    forbid_model(monkeypatch, haiku_review)

    decision, body = run_gate(haiku_review, monkeypatch, repo, head)

    assert decision == "request_changes"
    assert "is deleted" in body
    assert "`skills/demo/skill-registry.yaml`" in body


def test_holds_a_rename(haiku_review, tmp_path, monkeypatch):
    repo, _ = make_repo(tmp_path)
    git(repo, "mv", "skills/demo/SKILL.md", "skills/demo/SKILL-renamed.md")
    head = commit_head(repo)
    forbid_model(monkeypatch, haiku_review)

    decision, body = run_gate(haiku_review, monkeypatch, repo, head)

    assert decision == "request_changes"
    assert "is renamed" in body
    assert "SKILL-renamed.md" in body


def test_holds_a_copy_reported_by_the_diff_parser(haiku_review):
    # `git diff --name-status` without -C never emits C, so feed the exact
    # NUL-delimited record git would produce through the real parser.
    raw = "C100\0skills/demo/SKILL.md\0skills/demo/SKILL-copy.md\0"
    entries = haiku_review.parse_name_status_z(raw)
    assert len(entries) == 1
    entry = entries[0]._replace(mode="100644")

    issues = haiku_review.structural_holds([entry], [])

    copied = next(issue for issue in issues if "is copied to" in issue)
    assert "`skills/demo/SKILL.md`" in copied
    assert "`skills/demo/SKILL-copy.md`" in copied


def test_holds_a_symlink(haiku_review, tmp_path, monkeypatch):
    repo, _ = make_repo(tmp_path)
    (repo / "skills" / "demo" / "reference.md").symlink_to("../../README.md")
    head = commit_head(repo)
    forbid_model(monkeypatch, haiku_review)

    decision, body = run_gate(haiku_review, monkeypatch, repo, head)

    assert decision == "request_changes"
    assert "is a symlink (mode 120000)" in body


def test_holds_a_submodule(haiku_review, tmp_path, monkeypatch):
    repo, base = make_repo(tmp_path)
    git(repo, "update-index", "--add", "--cacheinfo", f"160000,{base},vendor/dep")
    git(repo, "commit", "-qm", "add gitlink")
    head = git(repo, "rev-parse", "HEAD").stdout.strip()
    forbid_model(monkeypatch, haiku_review)

    decision, body = run_gate(haiku_review, monkeypatch, repo, head)

    assert decision == "request_changes"
    assert "is a submodule (mode 160000)" in body


def test_holds_a_secret_past_the_truncation_cap(
    haiku_review, tmp_path, monkeypatch
):
    repo, _ = make_repo(tmp_path)
    references = repo / "skills" / "demo" / "references"
    references.mkdir()
    secret = "sk-ant-" + ("A" * 30)
    padding = "filler\n" * 10_000
    assert len(padding) > haiku_review.MAX_CONTENT_CHARS
    (references / "large.md").write_text(padding + secret + "\n")
    head = commit_head(repo)
    # The secret sits past the cap, so it is never in the prompt. A model
    # forbidden from running proves the full-file scan caught it.
    forbid_model(monkeypatch, haiku_review)

    decision, body = run_gate(haiku_review, monkeypatch, repo, head)

    assert decision == "request_changes"
    assert "Potential secret detected" in body


def test_added_byte_identical_copy_is_scanned_from_the_head_commit(
    haiku_review, tmp_path, monkeypatch
):
    repo, _ = make_repo(tmp_path)
    # The secret lives in the base copy of SKILL.md, so the head commit can add
    # a byte-identical copy while the original stays unmodified in the diff.
    original = repo / "skills" / "demo" / "SKILL.md"
    secret = "sk-ant-" + ("B" * 30)
    original.write_text(
        "---\nname: demo\ndescription: demo skill\n---\n" + secret + "\n"
    )
    git(repo, "commit", "-qam", "base with secret")
    base_with_secret = git(repo, "rev-parse", "HEAD").stdout.strip()
    git(repo, "update-ref", "refs/remotes/origin/main", base_with_secret)

    copied = repo / "skills" / "demo" / "SKILL-copy.md"
    copied.write_bytes(original.read_bytes())
    head = commit_head(repo, "add byte-identical copy")
    # Remove the working-tree copy: only the git object store still has it, so
    # a working-tree read cannot produce the secret that holds the PR.
    copied.unlink()
    assert not copied.exists()

    # Without copy detection git reports the new path as an addition, so the
    # structural gate must not hold it; the secret scan is what catches it.
    monkeypatch.chdir(repo)
    entries = haiku_review.changed_entries("main", head)
    assert [(entry.status, entry.path) for entry in entries] == [
        ("A", "skills/demo/SKILL-copy.md")
    ]
    assert haiku_review.structural_holds(entries, []) == []

    forbid_model(monkeypatch, haiku_review)
    decision, body = run_gate(haiku_review, monkeypatch, repo, head)

    assert decision == "request_changes"
    assert "Potential secret detected" in body


def test_reads_content_from_head_sha_not_the_working_tree(
    haiku_review, tmp_path, monkeypatch
):
    repo, _ = make_repo(tmp_path)
    (repo / "skills" / "demo" / "SKILL.md").write_text(
        "---\nname: demo\ndescription: head version\n---\nHEAD ONLY CONTENT\n"
    )
    head = commit_head(repo)
    # Uncommitted change: a working-tree read would review this instead.
    (repo / "skills" / "demo" / "SKILL.md").write_text("WORKING TREE CONTENT\n")
    captured: list[dict] = []
    install_fake_model(monkeypatch, haiku_review, captured)

    decision, _ = run_gate(haiku_review, monkeypatch, repo, head)

    assert decision == "approve"
    prompt = captured[0]["messages"][0]["content"]
    assert "HEAD ONLY CONTENT" in prompt
    assert "WORKING TREE CONTENT" not in prompt


def test_holds_when_head_sha_is_missing(haiku_review, tmp_path, monkeypatch):
    repo, _ = make_repo(tmp_path)
    monkeypatch.chdir(repo)
    output = repo / "gh_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.delenv("HEAD_SHA", raising=False)
    forbid_model(monkeypatch, haiku_review)

    assert haiku_review.main() == 0
    assert "decision=request_changes" in output.read_text(encoding="utf-8")


def test_sidecar_gate_uses_the_head_tree(haiku_review):
    assert haiku_review.missing_sidecars(
        ["skills/brand-new/SKILL.md"], {"skills/brand-new/SKILL.md"}
    ) == ["skills/brand-new"]


def test_sidecar_gate_passes_a_skill_that_ships_its_sidecar(haiku_review):
    head_paths = {
        "skills/well-formed/SKILL.md",
        "skills/well-formed/skill-registry.yaml",
    }
    assert (
        haiku_review.missing_sidecars(
            ["skills/well-formed/SKILL.md", "skills/well-formed/skill-registry.yaml"],
            head_paths,
        )
        == []
    )


def test_sidecar_gate_ignores_files_that_are_not_skill_manifests(haiku_review):
    assert (
        haiku_review.missing_sidecars(
            ["skills/existing/references/notes.md"],
            {"skills/existing/references/notes.md"},
        )
        == []
    )


def test_sidecar_gate_reports_every_offender(haiku_review):
    head_paths = {"skills/alpha/SKILL.md", "skills/beta/SKILL.md"}
    assert haiku_review.missing_sidecars(
        ["skills/beta/SKILL.md", "skills/alpha/SKILL.md"], head_paths
    ) == ["skills/alpha", "skills/beta"]


def test_workflow_runs_base_code_and_pins_the_reviewed_commit():
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    triggers = workflow.get("on")
    if triggers is None:  # PyYAML 1.1 reads an unquoted `on` as boolean True
        triggers = workflow.get(True)
    assert "pull_request_target" in triggers
    assert "pull_request" not in triggers

    trigger = triggers["pull_request_target"]
    assert trigger["types"] == ["opened", "synchronize", "reopened"]
    assert trigger["paths"] == ["skills/**"]

    job = workflow["jobs"]["review"]
    assert "startsWith(github.head_ref, 'forge/')" in job["if"]
    steps = job["steps"]

    checkouts = [
        step
        for step in steps
        if str(step.get("uses", "")).startswith("actions/checkout")
    ]
    assert len(checkouts) == 1
    checkout = checkouts[0]["with"]
    assert checkout["ref"] == "${{ github.event.pull_request.base.ref }}"
    assert "head" not in checkout["ref"]

    fetches = [step for step in steps if "git fetch" in step.get("run", "")]
    assert len(fetches) == 1
    fetch = fetches[0]
    assert fetch["env"]["HEAD_SHA"] == "${{ github.event.pull_request.head.sha }}"
    assert "pull/${PR}/head" in fetch["run"]
    assert "git checkout" not in fetch["run"]

    review = next(step for step in steps if step.get("id") == "review")
    assert review["env"]["HEAD_SHA"] == "${{ github.event.pull_request.head.sha }}"
    assert (
        review["env"]["BASE_REF"] == "${{ github.event.pull_request.base.ref }}"
    )

    merge = next(step for step in steps if "gh pr merge" in step.get("run", ""))
    assert "--match-head-commit" in merge["run"]
    assert '"$HEAD_SHA"' in merge["run"]
    assert merge["env"]["HEAD_SHA"] == "${{ github.event.pull_request.head.sha }}"

    # Nothing may run code from, or install from, the PR head.
    for step in steps:
        run = step.get("run", "")
        assert "git checkout" not in run
        if "pip install" in run:
            assert run.strip() == "pip install anthropic"
