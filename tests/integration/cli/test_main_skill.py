import subprocess
import sys
from pathlib import Path

import pytest

_OLD_SKILL = "---\nname: fastapi-canon\n---\nOld skill"


@pytest.mark.parametrize("agent", [".agents", ".claude"])
def test_install_bundled_skill_in_consumer_project(tmp_path: Path, agent: str) -> None:
    result = subprocess.run(
        [sys.executable, "-I", "-m", "fastapi_canon", "skill", "install"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    skill = tmp_path / agent / "skills/fastapi-canon"
    assert {
        path.relative_to(skill).as_posix()
        for path in skill.rglob("*")
        if path.is_file()
    } == {
        "SKILL.md",
        "agents/openai.yaml",
        "references/feature.md",
        "references/layout.md",
        "references/resources.md",
        "references/testing.md",
        "references/transports.md",
    }
    assert "name: fastapi-canon" in (skill / "SKILL.md").read_text("utf-8")
    commands = (skill / "references/testing.md").read_text("utf-8")
    assert "inspect --app backend.app:create_app" in commands
    resources = (skill / "references/resources.md").read_text("utf-8")
    assert "Inject[Scoped[T]]" in resources
    assert "async with services.open() as service:" in resources


def test_install_refuses_existing_destination_without_changing_it(
    tmp_path: Path,
) -> None:
    destination = tmp_path / "custom-skill"
    destination.mkdir()
    existing = destination / "SKILL.md"
    existing.write_text("User customizations", encoding="utf-8")
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-m",
            "fastapi_canon",
            "skill",
            "install",
            "--destination",
            str(destination),
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 2
    assert "Could not install skill" in result.stderr
    assert existing.read_text("utf-8") == "User customizations"
    assert list(destination.iterdir()) == [existing]


def test_install_skill_at_custom_destination(tmp_path: Path) -> None:
    destination = tmp_path / "agent skills/canon"
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-m",
            "fastapi_canon",
            "skill",
            "install",
            "--destination",
            str(destination),
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert (destination / "SKILL.md").is_file()
    assert (destination / "references/feature.md").is_file()
    assert not (tmp_path / ".agents").exists()
    assert not (tmp_path / ".claude").exists()


@pytest.mark.parametrize("agent", [".agents", ".claude"])
def test_default_install_checks_all_destinations_before_writing(
    tmp_path: Path, agent: str
) -> None:
    destination = tmp_path / agent / "skills/fastapi-canon"
    destination.mkdir(parents=True)
    existing = destination / "SKILL.md"
    existing.write_text(_OLD_SKILL, encoding="utf-8")

    result = _run_skill(tmp_path)

    assert result.returncode == 2
    assert "--force" in result.stderr
    assert existing.read_text("utf-8") == _OLD_SKILL
    assert sorted(
        path.relative_to(tmp_path).as_posix() for path in tmp_path.rglob("*")
    ) == [
        agent,
        f"{agent}/skills",
        f"{agent}/skills/fastapi-canon",
        f"{agent}/skills/fastapi-canon/SKILL.md",
    ]


def test_force_refreshes_both_copies_and_restores_missing_resources(
    tmp_path: Path,
) -> None:
    assert _run_skill(tmp_path).returncode == 0
    agents = tmp_path / ".agents/skills/fastapi-canon"
    claude = tmp_path / ".claude/skills/fastapi-canon"
    expected = _contents(agents)
    (agents / "SKILL.md").write_text(_OLD_SKILL, encoding="utf-8")
    (agents / "references/feature.md").unlink()
    (claude / "references/obsolete.md").write_text("Obsolete", encoding="utf-8")
    unrelated = claude.parent / "another-skill/SKILL.md"
    unrelated.parent.mkdir()
    unrelated.write_text("Keep me", encoding="utf-8")

    result = _run_skill(tmp_path, "--force")

    assert result.returncode == 0, result.stderr
    assert _contents(agents) == expected
    assert _contents(claude) == expected
    assert unrelated.read_text("utf-8") == "Keep me"
    assert _run_skill(tmp_path, "--force").returncode == 0
    assert _contents(agents) == _contents(claude) == expected


def test_force_installs_a_missing_agent_directory(tmp_path: Path) -> None:
    agents = tmp_path / ".agents/skills/fastapi-canon"
    agents.mkdir(parents=True)
    (agents / "SKILL.md").write_text(_OLD_SKILL, encoding="utf-8")

    result = _run_skill(tmp_path, "--force")

    assert result.returncode == 0, result.stderr
    assert _contents(agents) == _contents(tmp_path / ".claude/skills/fastapi-canon")
    assert (agents / "references/feature.md").is_file()


def test_force_refreshes_only_a_custom_destination(tmp_path: Path) -> None:
    destination = tmp_path / "custom skill"
    destination.mkdir()
    (destination / "SKILL.md").write_text(_OLD_SKILL, encoding="utf-8")
    (destination / "old.md").write_text("Old", encoding="utf-8")

    result = _run_skill(tmp_path, "--destination", str(destination), "--force")

    assert result.returncode == 0, result.stderr
    assert (destination / "SKILL.md").is_file()
    assert (destination / "references/feature.md").is_file()
    assert not (destination / "old.md").exists()
    assert not (tmp_path / ".agents").exists()
    assert not (tmp_path / ".claude").exists()


def test_force_stages_all_resources_before_changing_existing_skills(
    tmp_path: Path,
) -> None:
    agents = tmp_path / ".agents/skills/fastapi-canon"
    agents.mkdir(parents=True)
    existing = agents / "SKILL.md"
    existing.write_text(_OLD_SKILL, encoding="utf-8")
    (tmp_path / ".claude").write_text("Not a directory", encoding="utf-8")

    result = _run_skill(tmp_path, "--force")

    assert result.returncode == 2
    assert "Could not install skill" in result.stderr
    assert existing.read_text("utf-8") == _OLD_SKILL
    assert list(agents.iterdir()) == [existing]
    assert list(agents.parent.iterdir()) == [agents]


@pytest.mark.parametrize("arguments", [(), ("--force",)], ids=["install", "force"])
@pytest.mark.parametrize("destination", ["skills", "skills/other"])
def test_install_keeps_other_skills_and_names_the_likely_destination(
    tmp_path: Path, destination: str, arguments: tuple[str, ...]
) -> None:
    other = tmp_path / "skills/other/SKILL.md"
    other.parent.mkdir(parents=True)
    other.write_text("---\nname: other\n---\nKeep me", encoding="utf-8")

    result = _run_skill(tmp_path, "--destination", destination, *arguments)

    assert result.returncode == 2
    assert "Did you mean --destination skills/fastapi-canon?" in result.stderr
    assert "Keep me" in other.read_text("utf-8")
    assert [path for path in tmp_path.rglob("*") if path.is_file()] == [other]


def test_force_refuses_a_foreign_skill_at_the_default_destination(
    tmp_path: Path,
) -> None:
    foreign = tmp_path / ".agents/skills/fastapi-canon/SKILL.md"
    foreign.parent.mkdir(parents=True)
    foreign.write_text("---\nname: other\n---\nname: fastapi-canon", encoding="utf-8")

    result = _run_skill(tmp_path, "--force")

    assert result.returncode == 2
    assert "Move it away first" in result.stderr
    assert [path for path in tmp_path.rglob("*") if path.is_file()] == [foreign]


@pytest.mark.parametrize(
    ("filename", "content"),
    [
        pytest.param(
            "SKILL.md",
            "# Notes\n\n---\nname: fastapi-canon\n---\n",
            id="example-in-the-body",
        ),
        pytest.param("SKILL.md", "---\nname: fastapi-canon\n", id="unclosed"),
        pytest.param(
            "SKILL.md",
            "---\nname: other\nname: fastapi-canon\n---\n",
            id="two-names",
        ),
        pytest.param("skill.md", _OLD_SKILL, id="lowercase-file"),
    ],
)
def test_force_keeps_directories_that_only_resemble_the_skill(
    tmp_path: Path, filename: str, content: str
) -> None:
    directory = tmp_path / "notes"
    directory.mkdir()
    (directory / filename).write_text(content, encoding="utf-8")
    (directory / "unrelated.txt").write_text("Keep me", encoding="utf-8")
    before = _contents(tmp_path)

    result = _run_skill(tmp_path, "--destination", "notes", "--force")

    assert result.returncode == 2
    assert "notes is not a fastapi-canon skill" in result.stderr
    assert _contents(tmp_path) == before


def test_force_fills_an_empty_directory(tmp_path: Path) -> None:
    (tmp_path / "canon").mkdir()

    result = _run_skill(tmp_path, "--destination", "canon", "--force")

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "canon/SKILL.md").is_file()


@pytest.mark.parametrize("destination", [".", ".."])
def test_force_refuses_to_replace_the_project_or_its_parent(
    tmp_path: Path, destination: str
) -> None:
    marker = tmp_path / "keep.txt"
    marker.write_text("Project data", encoding="utf-8")

    result = _run_skill(tmp_path, "--destination", destination, "--force")

    assert result.returncode == 2
    assert "contains the project or bundle" in result.stderr
    assert marker.read_text("utf-8") == "Project data"
    assert list(tmp_path.iterdir()) == [marker]


def _run_skill(project: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-I", "-m", "fastapi_canon", "skill", "install", *arguments],
        cwd=project,
        capture_output=True,
        text=True,
        timeout=30,
    )


def _contents(directory: Path) -> dict[str, bytes]:
    return {
        path.relative_to(directory).as_posix(): path.read_bytes()
        for path in directory.rglob("*")
        if path.is_file()
    }
