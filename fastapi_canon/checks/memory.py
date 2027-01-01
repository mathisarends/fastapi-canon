from collections.abc import Callable, Hashable, Mapping
from enum import StrEnum
from typing import NamedTuple, overload


class Topic(StrEnum):
    CLOSURE = "closure"
    CONSTRUCTIONS = "constructions"
    DEFINITION = "definition"
    IMPLEMENTATIONS = "implementations"
    IMPLEMENTERS = "implementers"
    MEMBERS = "members"
    MODULE = "module"
    PROVIDED = "provided"
    REPLACED = "replaced"
    SIGNATURE = "signature"
    SOURCE = "source"
    SUBCLASSES = "subclasses"


class ProjectFact(NamedTuple):
    topic: Topic
    name: str


type Input = str | ProjectFact


class RecordedNames[T](dict[str, T]):
    def __init__(self, names: Mapping[str, T], record: Callable[[str], None]) -> None:
        super().__init__(names)
        self._record = record

    def __contains__(self, name: object) -> bool:
        if isinstance(name, str):
            self._record(name)
        return super().__contains__(name)

    def __getitem__(self, name: str) -> T:
        self._record(name)
        return super().__getitem__(name)

    @overload
    def get(self, name: str, default: None = None, /) -> T | None: ...
    @overload
    def get(self, name: str, default: T, /) -> T: ...
    @overload
    def get[D](self, name: str, default: D, /) -> T | D: ...
    def get(self, name: str, default: object = None, /) -> object:
        self._record(name)
        return super().get(name, default)


class Result(NamedTuple):
    inputs: frozenset[Input]
    value: object


class Memory:
    def __init__(self) -> None:
        self.results: dict[Hashable, Result] = {}
        self.fingerprints: dict[Input, object] = {}


class Recall:
    def __init__(self, memory: Memory, fingerprint: Callable[[Input], object]) -> None:
        self._memory = memory
        self._earlier = memory.results
        self._fingerprint = fingerprint
        self._results: dict[Hashable, Result] = {}
        self._unchanged: set[Input] = set()
        self._changed: set[Input] = set()

    def get(self, key: Hashable) -> Result | None:
        result = self._results.get(key)
        if result is not None:
            return result
        earlier = self._earlier.get(key)
        if earlier is None or not self._applies(earlier.inputs):
            return None
        self._results[key] = earlier
        return earlier

    def store(self, key: Hashable, result: Result) -> None:
        self._results[key] = result

    def commit(self) -> None:
        inputs: set[Input] = set()
        for result in self._results.values():
            inputs.update(result.inputs)
        fingerprints = {item: self._fingerprint(item) for item in inputs}
        self._memory.results = self._results
        self._memory.fingerprints = fingerprints

    def _applies(self, inputs: frozenset[Input]) -> bool:
        if not inputs.isdisjoint(self._changed):
            return False
        for item in inputs - self._unchanged:
            if self._fingerprint(item) != self._memory.fingerprints[item]:
                self._changed.add(item)
                return False
            self._unchanged.add(item)
        return True
