from pathlib import Path
from textwrap import dedent, indent

import pytest

from fastapi_canon.checks import analyze_error_contracts

PRELUDE = """
from typing import Self

from fastapi_canon import Error, Feature, Router

class Full(Exception):
    pass

class Torn(Exception):
    pass

full = Error(error=Full, status=507, code="full", title="Full")
router = Router()
feature = Feature(name="api", routers=[router])

class Base:
    @classmethod
    def create(cls) -> Self:
        disk = cls()
        disk.load()
        return disk

    def run(self) -> int:
        return self.load()

    def load(self) -> int:
        return 1

class Disk(Base):
    def __enter__(self) -> Self:
        return self

    def __exit__(self, *details: object) -> None:
        return None

    def __call__(self) -> int:
        return self.load()

    @property
    def size(self) -> int:
        return self.load()

    def load(self) -> int:
        raise Full()

    def following(self) -> Disk | None:
        return pick()

class Flaky(Disk):
    def load(self) -> int:
        raise Torn()

    def following(self) -> Disk | None:
        raise Torn()

def pick() -> Disk:
    return Flaky()

def find() -> Disk | None:
    return Flaky()
"""


def raised(tmp_path: Path, body: str, *, declarations: str = "") -> list[str]:
    source = "\n".join(
        [
            dedent(PRELUDE),
            dedent(declarations),
            "@router.get('/', raises=[full])",
            "def endpoint(flag: bool, given: Disk, kind: type[Disk]) -> None:",
            indent(dedent(body).strip(), "    "),
        ]
    )
    (tmp_path / "api.py").write_text(source, encoding="utf-8")
    [operation] = analyze_error_contracts([tmp_path]).operations
    return [f"{item.code} {item.message}" for item in operation.diagnostics]


TORN = ["CAN002 api.Torn: no Error mapping in raises or the application catalog"]


@pytest.mark.parametrize(
    "body",
    [
        "disk = Disk()\ndisk.load()",
        "disk: Disk = Disk()\ndisk.load()",
        "disk, name = Disk(), 'weekly'\ndisk.load()",
        "if (disk := Disk()):\n    disk.load()",
        "factory = Disk\ndisk = factory()\ndisk.load()",
        "from api import Disk as Local\ndisk = Local()\ndisk.load()",
        "disk = Disk()\ndisk.run()",
        "Disk().run()",
        "disk = Disk()\ndisk()",
        "disk = Disk()\ndisk.size",
        "load = Disk().load\nload()",
        "Disk.create()",
        "with Disk() as disk:\n    disk.load()",
        "if flag:\n    disk = Disk()\nelse:\n    disk = Disk()\ndisk.load()",
        "disk = Disk()\nfor _ in range(2):\n    disk.load()\n    disk = Disk()",
        "disk = Disk()\ndef read():\n    disk.load()\nread()",
    ],
)
def test_constructed_object_keeps_its_class(tmp_path: Path, body: str) -> None:
    assert raised(tmp_path, body) == []


@pytest.mark.parametrize(
    "body",
    [
        "given.load()",
        "given.run()",
        "given()",
        "given.size",
        "disk = given\ndisk.load()",
        "disk: Disk = given\ndisk.load()",
        "disk = pick()\ndisk.load()",
        "disk = kind()\ndisk.load()",
        "disk = type(given)()\ndisk.load()",
        "kind.create()",
        "with given as disk:\n    disk.load()",
        "disk = Disk() if flag else given\ndisk.load()",
    ],
)
def test_receiver_without_a_construction_follows_overrides(
    tmp_path: Path, body: str
) -> None:
    assert raised(tmp_path, body) == TORN


@pytest.mark.parametrize(
    "body",
    [
        "disk = Disk()\nif flag:\n    disk = given\ndisk.load()",
        "disk = Disk()\nfor _ in range(2):\n    disk.load()\n    disk = given",
        "disk = Disk()\nfor _ in range(2):\n    disk = given\ndisk.load()",
        "disk = Disk()\nwhile disk.load():\n    disk = given",
        "disk = Disk()\nmatch flag:\n    case True:\n        disk = given\ndisk.load()",
        "other = disk = Disk()\nfor _ in range(3):\n    disk.load()\n    disk = other\n    other = given",
        "disk = Disk()\ntry:\n    if flag:\n        disk = given\nfinally:\n    disk.load()",
        "disk = Disk()\ntry:\n    disk = given\n    int('x')\nexcept ValueError:\n    disk.load()",
        "(disk := find()) or (disk := Disk())\nif disk:\n    disk.load()",
        "disk = given\nflag and (disk := Disk())\ndisk.load()",
        "disk = Disk()\n[(disk := given) for _ in range(2)]\ndisk.load()",
        "disk = Disk()\ndef read():\n    disk.load()\ndisk = given\nread()",
        "disk = Disk()\nwhile (disk := disk.following()):\n    print(disk)",
        "disk = Disk()\ndisk.load()\n[disk := disk.following() for _ in range(2)]",
        "disk = Disk()\ndef swap():\n    nonlocal disk\n    disk = given\nswap()\ndisk.load()",
    ],
)
def test_reassigned_variable_follows_overrides(tmp_path: Path, body: str) -> None:
    assert raised(tmp_path, body) == TORN


SERVICE = """
class Service:
    def __init__(self) -> None:
        self.disk{annotation} = Disk()

    def run(self) -> int:
        return self.disk.load()
"""


@pytest.mark.parametrize("annotation", ["", ": Disk"])
def test_field_constructed_once_keeps_its_class(
    tmp_path: Path, annotation: str
) -> None:
    service = SERVICE.format(annotation=annotation)

    assert raised(tmp_path, "Service().run()", declarations=service) == []


@pytest.mark.parametrize(
    "replacement",
    [
        """
    def use(self, disk: Disk) -> None:
        self.disk = disk
""",
        """
class Chaos(Service):
    def __init__(self) -> None:
        self.disk = Flaky()
""",
        """
    @classmethod
    def using(cls, disk: Disk) -> Self:
        service = cls()
        service.disk = disk
        return service
""",
        """
    def use(self, disk: Disk) -> None:
        setattr(self, "disk", disk)
""",
        """
class Chaos(Service):
    @property
    def disk(self) -> Disk:
        return Flaky()
""",
    ],
    ids=["method", "subclass", "factory", "setattr", "property"],
)
def test_reassigned_field_follows_overrides(tmp_path: Path, replacement: str) -> None:
    service = SERVICE.format(annotation="") + replacement

    assert raised(tmp_path, "Service().run()", declarations=service) == TORN


@pytest.mark.parametrize(
    ("declarations", "expected"),
    [
        ("shared = Disk()", []),
        ("shared: Disk = Disk()", []),
        (
            """
shared = Disk()

def configure(disk: Disk) -> None:
    global shared
    shared = disk
""",
            TORN,
        ),
    ],
    ids=["constructed", "annotated", "replaced"],
)
def test_module_variable_keeps_its_class_until_replaced(
    tmp_path: Path, declarations: str, expected: list[str]
) -> None:
    assert raised(tmp_path, "shared.load()", declarations=declarations) == expected


def test_constructor_follows_the_constructed_class(tmp_path: Path) -> None:
    opened = """
class Opened(Disk):
    def __init__(self) -> None:
        self.load()

class Broken(Opened):
    def load(self) -> int:
        raise Torn()
"""

    assert raised(tmp_path, "Opened()", declarations=opened) == []


def test_explicit_base_call_keeps_the_receiver_open(tmp_path: Path) -> None:
    archive = """
class Archive(Base):
    def run(self) -> int:
        return Base.run(self)

    def load(self) -> int:
        raise Torn()
"""

    assert raised(tmp_path, "Archive().run()", declarations=archive)[0] == TORN[0]


CHOICE = """
class Service:
    def __init__(self, disk: Disk | None = None) -> None:
        if disk is None:
            self.disk = Disk()
        else:
            self.disk = {other}

    def run(self) -> int:
        return self.disk.load()
"""


@pytest.mark.parametrize("other", ["disk", "pick()"])
def test_field_constructed_in_one_branch_keeps_its_type(
    tmp_path: Path, other: str
) -> None:
    service = CHOICE.format(other=other)

    assert raised(tmp_path, "Service().run()", declarations=service) == TORN


def test_constructor_that_selects_a_subclass_follows_overrides(tmp_path: Path) -> None:
    automatic = """
class Auto(Disk):
    def __new__(cls) -> Self:
        return super().__new__(Fast)

class Fast(Auto):
    def load(self) -> int:
        raise Torn()
"""

    body = "disk = Auto()\ndisk.load()"
    assert TORN[0] in raised(tmp_path, body, declarations=automatic)


def test_recursion_into_another_object_follows_overrides(tmp_path: Path) -> None:
    folder = """
class Folder:
    def __init__(self, parent: "Folder | None" = None) -> None:
        self.parent = parent

    def walk(self) -> None:
        self.check()
        if self.parent is not None:
            self.parent.walk()

    def check(self) -> None:
        raise Full()

class Locked(Folder):
    def check(self) -> None:
        raise Torn()
"""

    assert raised(tmp_path, "Folder(Locked()).walk()", declarations=folder) == TORN


@pytest.mark.parametrize("calls", ["Job().go()\njob.go()", "job.go()\nJob().go()"])
def test_nested_function_follows_each_receiver(tmp_path: Path, calls: str) -> None:
    job = """
class Job(Disk):
    def go(self) -> None:
        def read() -> None:
            self.load()
        read()

class Broken(Job):
    def load(self) -> int:
        raise Torn()

def create() -> Job:
    return Broken()
"""

    assert raised(tmp_path, "Job().go()", declarations=job) == []
    assert raised(tmp_path, f"job = create()\n{calls}", declarations=job) == TORN
