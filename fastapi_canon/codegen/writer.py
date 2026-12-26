import hashlib
import json
import tempfile
from collections.abc import Mapping
from pathlib import Path, PurePosixPath

from .errors import GeneratedOutputError


def write_generated_files(  # noqa: C901, PLR0912 -- checks each file before the first write
    output: Path,
    files: Mapping[str, str],
    *,
    manifest: str | None = None,
    legacy_manifests: tuple[str, ...] = (),
    package_manifests: tuple[str, ...] = (),
    check: bool = False,
    protect_unowned: bool = True,
    remove_empty_directories: bool = False,
) -> tuple[Path, ...]:
    package = PurePosixPath(manifest).parent if manifest else PurePosixPath()
    legacy = {name: PurePosixPath() for name in legacy_manifests}
    for local in package_manifests:
        legacy[(package / local).as_posix()] = package
    previous = _previous_files(output, manifest, legacy)
    pending = _owned_path(output, manifest + ".pending") if manifest else None
    recovery = _recover(output, pending)
    paths = {
        name: _owned_path(output, name)
        for name in set(files) | previous | recovery.keys()
    }
    if package.parts:
        root = (output / package).resolve()
        for name, path in paths.items():
            if name not in legacy_manifests and (
                path == root or not path.is_relative_to(root)
            ):
                raise GeneratedOutputError(
                    f"Generated path escapes output package: {name!r}"
                )
    _check_names(files, paths, pending)
    owned = previous | recovery.keys()
    renamed = _renamed_files(paths, owned, files)
    protected = protect_unowned and (not check or manifest)
    updates = []
    for name, content in sorted(files.items()):
        path = paths[name]
        if path.is_file():
            kept = name not in renamed and (not manifest or name in owned)
            if kept and path.read_bytes() == content.encode("utf-8"):
                continue
            if protected and name not in owned and name not in renamed:
                raise GeneratedOutputError(
                    f"Existing file is not owned by the generator: {path}"
                )
        updates.append(name)
    current = {paths[name] for name in files}
    stale = sorted(
        name
        for name in owned - files.keys() - set(renamed.values())
        if paths[name] not in current and paths[name].is_file()
    )
    changed = tuple(paths[name] for name in (*updates, *stale))
    if check:
        return changed
    if pending:
        for name in sorted(set(updates) - previous - renamed.keys()):
            if name != manifest:
                recovery.setdefault(name, []).append(
                    _digest(files[name].encode("utf-8"))
                )
        if recovery:
            _replace(pending, json_file({"pending": recovery}))
    for name in updates:
        if name != manifest:
            _replace(paths[name], files[name])
    for name in stale:
        if name not in legacy:
            _remove(paths[name], output, clean=remove_empty_directories)
    if manifest and manifest in updates:
        _replace(paths[manifest], files[manifest])
    for name in stale:
        if name in legacy:
            _remove(paths[name], output, clean=remove_empty_directories)
    if pending and pending.exists():
        pending.unlink()
    return changed


def _previous_files(
    output: Path,
    manifest: str | None,
    legacy: Mapping[str, PurePosixPath],
) -> set[str]:
    previous = set(_manifest_files(output, manifest)) if manifest else set()
    if manifest and _owned_path(output, manifest).exists():
        previous.add(manifest)
    for name, prefix in legacy.items():
        if _owned_path(output, name).exists():
            previous.update(
                (prefix / path).as_posix() for path in _manifest_files(output, name)
            )
            previous.add(name)
    return previous


def _check_names(
    files: Mapping[str, str], paths: Mapping[str, Path], pending: Path | None
) -> None:
    seen: dict[str, str] = {}
    for name in sorted(files):
        key = PurePosixPath(name).as_posix().casefold()
        if key in seen:
            raise GeneratedOutputError(
                f"Conflicting generated paths: {seen[key]!r} and {name!r}"
            )
        seen[key] = name
    if pending in paths.values():
        raise GeneratedOutputError(f"Reserved recovery path: {pending}")


def _renamed_files(
    paths: Mapping[str, Path], owned: set[str], files: Mapping[str, str]
) -> dict[str, str]:
    candidates = {name.casefold(): name for name in owned - files.keys()}
    renamed = {}
    for name in files.keys() - owned:
        old = candidates.get(name.casefold())
        if old is None or not paths[old].is_file() or not paths[name].is_file():
            continue
        if paths[old].samefile(paths[name]):
            renamed[name] = old
    return renamed


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _recover(output: Path, pending: Path | None) -> dict[str, list[str]]:
    if pending is None or not pending.exists():
        return {}
    try:
        value = json.loads(pending.read_bytes())
        entries = value.get("pending") if isinstance(value, dict) else None
        if not isinstance(entries, dict) or not all(
            isinstance(items, list) and all(isinstance(item, str) for item in items)
            for items in entries.values()
        ):
            raise GeneratedOutputError(f"Invalid recovery file: {pending}")
    except (json.JSONDecodeError, UnicodeDecodeError, OSError) as exc:
        raise GeneratedOutputError(f"Invalid recovery file: {pending}") from exc
    return {
        name: [digest]
        for name, hashes in entries.items()
        if (path := _owned_path(output, name)).is_file()
        and (digest := _digest(path.read_bytes())) in hashes
    }


def json_file(value: object) -> str:
    return json.dumps(value, indent=2, ensure_ascii=True) + "\n"


def _replace(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(content.encode("utf-8"))
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _remove(path: Path, output: Path, *, clean: bool) -> None:
    path.unlink()
    if clean:
        _remove_empty_parents(path.parent, output)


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
    return tuple(PurePosixPath(item).as_posix() for item in names)


def require_regular_output(path: Path) -> None:
    if any(
        part.is_symlink() or part.is_junction() for part in (path, *path.parents)
    ) or (path.exists() and not path.is_file()):
        raise GeneratedOutputError(
            "Generated output must be a regular file without symlinks or "
            f"junctions: {path}"
        )


def _owned_path(root: Path, relative: str) -> Path:
    path = PurePosixPath(relative)
    platform_specific = "\\" in relative or ":" in relative
    if platform_specific or path.is_absolute() or ".." in path.parts:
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
    return resolved_root / relative


def _remove_empty_parents(directory: Path, output: Path) -> None:
    root = output.resolve()
    while directory != root and directory.is_relative_to(root):
        try:
            directory.rmdir()
        except OSError:
            return
        directory = directory.parent
