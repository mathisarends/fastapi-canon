import difflib
from pathlib import Path


def update_output(
    path: Path, content: str | None, *, report_only: bool, diff: bool
) -> bool:
    previous = path.read_text(encoding="utf-8") if path.exists() else None
    if previous == content:
        return False
    if report_only:
        print(f"Out of date: {path}")
        if diff:
            changes = difflib.unified_diff(
                (previous or "").splitlines(keepends=True),
                (content or "").splitlines(keepends=True),
                fromfile=str(path),
                tofile=str(path),
            )
            print("".join(changes), end="")
    elif content is None:
        path.unlink()
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")
    return True
