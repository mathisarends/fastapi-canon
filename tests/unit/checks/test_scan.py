from pathlib import Path

from fastapi_canon.checks.scan import parse_module, read_files_once, retain_syntax


def test_checks_of_one_request_see_the_same_file_content(tmp_path: Path) -> None:
    path = tmp_path / "jobs.py"
    path.write_text("first = 1", encoding="utf-8")
    with retain_syntax():
        with read_files_once():
            parsed = parse_module(path)
            path.write_text("second = 2", encoding="utf-8")
            assert parse_module(path) is parsed
        with read_files_once():
            changed = parse_module(path)
            assert changed.text == "second = 2"
        assert parse_module(path) is changed
