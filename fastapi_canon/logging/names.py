from collections.abc import Sequence
from functools import lru_cache
from urllib.parse import unquote_plus

_EXACT = (
    "authorization",
    "proxy_authorization",
    "cookie",
    "set_cookie",
    "password",
    "secret",
    "client_secret",
    "token",
    "api_key",
    "x_api_key",
    "access_token",
    "refresh_token",
    "id_token",
    "credentials",
)
_ENDINGS = (
    "password",
    "passwords",
    "passwordhash",
    "passwd",
    "passphrase",
    "secret",
    "secrets",
    "token",
    "apikey",
    "apikeys",
    "privatekey",
    "secretkey",
    "accesskey",
    "signingkey",
    "encryptionkey",
    "credential",
    "credentials",
    "authorization",
    "cookie",
    "cookies",
    "jwt",
    "pwd",
)
_HARMLESS_ENDINGS = (
    "pagetoken",
    "nexttoken",
    "continuationtoken",
    "pertoken",
    "firsttoken",
    "lasttoken",
)
_WORKING_DIRECTORIES = ("pwd", "oldpwd")
_PASSWORD_ENDINGS = ("password", "passwd", "passphrase", "pwd")
_SEPARATORS = str.maketrans("", "", "_-. []")
_DIGITS = "0123456789"
_LONGEST_NAME = 128
_HINTS = (
    "key",
    "token",
    "secret",
    "passw",
    "passphrase",
    "pwd",
    "credential",
    "authorization",
    "cookie",
    "jwt",
)


class SecretNames:
    def __init__(self, keys: Sequence[str], query_params: Sequence[str]) -> None:
        self._exact = frozenset(map(_squashed, (*_EXACT, *keys)))
        self._params = frozenset(map(_squashed, (*query_params, "sig")))
        self._hints = (*_HINTS, *map(_squashed, keys))

    def exact(self, name: str) -> bool:
        return _squashed(name) in self._exact

    def secret(self, name: str) -> bool:
        squashed = _squashed(name)
        return squashed in self._exact or _has_secret_ending(squashed)

    def mentioned(self, lowered: str) -> bool:
        squashed = lowered.replace("_", "").replace("-", "").replace(".", "")
        return any(map(squashed.__contains__, self._hints))

    def query_param(self, name: str) -> bool:
        squashed = _squashed(name)
        return (
            squashed in self._exact
            or squashed in self._params
            or squashed.endswith("signature")
            or _has_secret_ending(squashed)
        )


def is_authorization(name: str) -> bool:
    return _squashed(name).endswith("authorization")


def is_cookie(name: str) -> bool:
    return _squashed(name).endswith(("cookie", "cookies"))


def is_password(name: str) -> bool:
    return _squashed(name).rstrip(_DIGITS).endswith(_PASSWORD_ENDINGS)


def _has_secret_ending(squashed: str) -> bool:
    stem = squashed.rstrip(_DIGITS)
    return (
        stem.endswith(_ENDINGS)
        and not stem.endswith(_HARMLESS_ENDINGS)
        and stem not in _WORKING_DIRECTORIES
    )


def _squashed(name: str) -> str:
    return _cached_squashed(name[-_LONGEST_NAME:])


@lru_cache(maxsize=1024)
def _cached_squashed(name: str) -> str:
    if "%" in name:
        name = unquote_plus(name)
    return name.translate(_SEPARATORS).casefold()
