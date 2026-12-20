import subprocess
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_LIMIT = "word " * 50


def _check(root: Path, guide: str) -> subprocess.CompletedProcess[str]:
    (root / "pyproject.toml").write_text(
        "[project]\ndependencies = []\noptional-dependencies = {}\n", encoding="utf-8"
    )
    path = root / "docs/integrations/guide.md"
    path.parent.mkdir(parents=True)
    path.write_text(guide, encoding="utf-8")
    return subprocess.run(
        [
            sys.executable,
            str(_ROOT / "scripts/check_documentation.py"),
            "--root",
            str(root),
        ],
        capture_output=True,
        text=True,
        timeout=10,
    )


@pytest.mark.parametrize(
    "guide",
    [
        pytest.param(f"# Guide\n\n{_LIMIT}\nextra\n", id="wrapped-paragraph"),
        pytest.param(f"# Guide\n\n- Short\n- {_LIMIT}\n", id="list-item"),
    ],
)
def test_long_prose_is_reported_with_its_line(tmp_path: Path, guide: str) -> None:
    result = _check(tmp_path, guide)

    assert result.returncode == 1
    assert "docs/integrations/guide.md:" in result.stdout
    assert "paragraph has 51 words (limit 50)" in result.stdout


@pytest.mark.parametrize(
    "guide",
    [
        pytest.param(f"{_LIMIT}\n\n{_LIMIT}\n", id="separate-paragraphs"),
        pytest.param(f"```text\n{_LIMIT * 2}\n```\n", id="code-block"),
        pytest.param(f"| {_LIMIT * 2} |\n", id="table"),
    ],
)
def test_short_prose_code_and_tables_pass(tmp_path: Path, guide: str) -> None:
    result = _check(tmp_path, guide)

    assert result.returncode == 0, result.stdout
