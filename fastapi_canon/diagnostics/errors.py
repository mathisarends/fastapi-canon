from fastapi_canon.errors import CanonError


class OperationLookupError(CanonError, LookupError):
    pass
