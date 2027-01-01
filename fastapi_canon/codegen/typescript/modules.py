from collections.abc import Sequence
from typing import NamedTuple

from fastapi_canon.codegen.features import FeaturePath, directory

from .layout import WIDTH

_CLIENT_TYPES = frozenset(
    {
        "AbortSignal",
        "ArrayBuffer",
        "Blob",
        "HttpOptions",
        "Parameters",
        "Promise",
        "QueryHttpOptions",
        "Record",
        "Resource",
        "Response",
        "ReturnType",
        "Root",
        "SessionResource",
        "Sse",
        "Uint8Array",
        "WebRtc",
        "WebSocketConnectOptions",
        "WebSocketRequestOptions",
        "WebSocketStream",
    }
)


def client_type(name: str) -> str:
    session = name != "Session" and name.endswith("Session")
    if name in _CLIENT_TYPES or name.endswith("Client") or session:
        return name + "Model"
    return name


class Module(NamedTuple):
    path: FeaturePath
    name: str

    def relative(self, origin: FeaturePath) -> str:
        root = 0
        while (
            root < min(len(origin), len(self.path)) and origin[root] == self.path[root]
        ):
            root += 1
        prefix = "../" * (len(origin) - root) or "./"
        return prefix + directory(self.path[root:]) + self.name + ".ts"


def import_lines(
    names: Sequence[str], module: str, statement: str = "import"
) -> list[str]:
    line = f'{statement} {{ {", ".join(names)} }} from "{module}";'
    if len(line) <= WIDTH or len(names) == 1:
        return [line]
    return [
        f"{statement} {{",
        *(f"  {name}," for name in names),
        f'}} from "{module}";',
    ]
