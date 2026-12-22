from fastapi_canon.errors import CanonError


class DatabaseStateError(CanonError):
    pass


class MigrationError(DatabaseStateError):
    pass


class SchemaCleanupError(DatabaseStateError):
    pass
