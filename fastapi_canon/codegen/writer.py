import json
import tempfile
from collections.abc import Mapping
from pathlib import Path, PurePosixPath

from .errors import GeneratedOutputError


def write_generated_files(
    output: Path,
    files: Mapping[str, str],
    *,
    manifest: str | None = None,
    legacy_manifests: tuple[str, ...] = (),
    package_manifests: tuple[str, ...] = (),
    check: bool = False,
    protect_unowned: bool = False,
    remove_empty_directories: bool = False,
) -> tuple[Path, ...]:
    package = PurePosixPath(manifest).parent if manifest else PurePosixPath()
    previous = set(_manifest_files(output, manifest)) if manifest else set()
    for name in legacy_manifests:
        if _owned_path(output, name).exists():
            previous.update(_manifest_files(output, name))
            previous.add(name)
    for local in package_manifests:
        name = (package / local).as_posix()
        if _owned_path(output, name).exists():
            previous.update(
                (package / path).as_posix() for path in _manifest_files(output, name)
            )
            previous.add(name)
    paths = {name: _owned_path(output, name) for name in set(files) | previous}
    if package.parts:
        root = (output / package).resolve()
        for name, path in paths.items():
            if name not in legacy_manifests and (
                path == root or not path.is_relative_to(root)
            ):
                raise GeneratedOutputError(
                    f"Generated path escapes output package: {name!r}"
                )
    if protect_unowned:
        for name in sorted(files.keys() - previous):
            if paths[name].exists():
                raise GeneratedOutputError(
                    f"Existing file is not owned by the generator: {paths[name]}"
                )
    changed: list[Path] = []
    for name, content in sorted(files.items()):
        path = paths[name]
        if path.is_file() and path.read_bytes() == content.encode("utf-8"):
            continue
        changed.append(path)
        if not check:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary: Path | None = None
            try:
                with tempfile.NamedTemporaryFile(
                    dir=path.parent, delete=False
                ) as handle:
                    temporary = Path(handle.name)
                    handle.write(content.encode("utf-8"))
                temporary.replace(path)
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
    for name in sorted(previous - set(files)):
        path = paths[name]
        if path.is_file():
            changed.append(path)
            if not check:
                path.unlink()
                if remove_empty_directories:
                    _remove_empty_parents(path.parent, output)
    return tuple(changed)


def json_file(value: object) -> str:
    return json.dumps(value, indent=2, ensure_ascii=True) + "\n"


def _manifest_files(output: Path, name: str) -> tuple[str, ...]:
    path = _owned_path(output, name)
    if not path.exists():
        return ()
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError) as error:
        raise GeneratedOutputError(f"Invalid generated manifest: {path}") from error
    names = value.get("files") if isinstance(value, dict) else None
    if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
        raise GeneratedOutputError(f"Invalid generated manifest: {path}")
    return tuple(names)


def require_regular_output(path: Path) -> None:
    if any(
        part.is_symlink() or part.is_junction() for part in (path, *path.parents)
    ) or (path.exists() and not path.is_file()):
        raise GeneratedOutputError(
            f"Generated output must be a regular file without symlinks or junctions: {path}"
        )


def _owned_path(root: Path, relative: str) -> Path:
    path = PurePosixPath(relative)
    if path.is_absolute() or ".." in path.parts or "\\" in relative or ":" in relative:
        raise GeneratedOutputError(f"Unsafe generated path: {relative!r}")
    if not path.parts:
        raise GeneratedOutputError(f"Unsafe generated path: {relative!r}")
    require_regular_output(root / relative)
    resolved_root = root.resolve()
    resolved = (root / relative).resolve()
    if not resolved.is_relative_to(resolved_root) or resolved == resolved_root:
        raise GeneratedOutputError(
            f"Generated path escapes output directory: {relative!r}"
        )
    return resolved


def _remove_empty_parents(directory: Path, output: Path) -> None:
    root = output.resolve()
    while directory != root and directory.is_relative_to(root):
        try:
            directory.rmdir()
        except OSError:
            return
        directory = directory.parent
