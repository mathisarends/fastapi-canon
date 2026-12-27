from fastapi_canon.errors import CanonError


class DatabaseStateError(CanonError, RuntimeError):
    pass


class SchemaCleanupError(DatabaseStateError):
    pass
