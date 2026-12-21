from typing import ClassVar

from fastapi_canon.integration import Integration


class McpIntegration(Integration):
    __slots__ = ()


class Mount:
    __slots__ = ()
    integration: ClassVar[type[Integration]]
