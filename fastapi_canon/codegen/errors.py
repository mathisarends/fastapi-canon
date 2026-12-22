from fastapi_canon.errors import CanonError


class GenerationError(CanonError, ValueError):
    pass


class UnsupportedContractError(GenerationError):
    pass


class ClientNameError(GenerationError):
    pass


class GeneratedOutputError(GenerationError):
    pass


def located(error: Exception, location: str) -> GenerationError:
    kind = (
        type(error) if isinstance(error, GenerationError) else UnsupportedContractError
    )
    return kind(f"{location}: {error}")
