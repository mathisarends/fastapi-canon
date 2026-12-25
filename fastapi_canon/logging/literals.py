import json
import re
import sys
from collections.abc import Callable, Iterator, Mapping, Sequence
from html import escape
from threading import Lock
from urllib.parse import quote_from_bytes, quote_plus

from pydantic import BaseModel, SecretBytes, SecretStr

from fastapi_canon.errors import FeatureConfigurationError

REDACTED = "[REDACTED]"
_SHORTEST_SECRET = 8
_URL_SAFE = ("", "/", "/:@!$&'()*+,;=")
_PERCENT_ESCAPE = re.compile("%[0-9A-F]{2}")
_lock = Lock()
_registered: frozenset[SecretStr | SecretBytes] = frozenset()
_EMPTY: frozenset[SecretStr | SecretBytes] = frozenset()
type SecretSource = Callable[[], frozenset[SecretStr | SecretBytes]]


def register_secrets(source: BaseModel | SecretStr | SecretBytes) -> None:
    global _registered
    if not isinstance(source, (BaseModel, SecretStr, SecretBytes)):
        raise FeatureConfigurationError(
            "register_secrets expects a Pydantic model, SecretStr or SecretBytes"
        )
    found = frozenset(
        secret
        for secret in _secrets_in(source)
        if len(secret.get_secret_value().strip()) >= _SHORTEST_SECRET
    )
    if not found:
        return
    with _lock:
        if not found <= _registered:
            _registered |= found


def _secrets_in(source: object) -> Iterator[SecretStr | SecretBytes]:
    pending: list[object] = [source]
    seen: set[int] = set()
    while pending:
        value = pending.pop()
        if id(value) in seen:
            continue
        seen.add(id(value))
        match value:
            case SecretStr() | SecretBytes():
                yield value
            case BaseModel():
                pending.extend(vars(value).values())
                if value.model_extra:
                    pending.extend(value.model_extra.values())
            case Mapping():
                pending.extend(value.keys())
                pending.extend(value.values())
            case list() | tuple() | set() | frozenset():
                pending.extend(value)


def supplied_secrets(source: SecretSource | None) -> frozenset[SecretStr | SecretBytes]:
    if source is None:
        return _EMPTY
    supplied: object = source()
    if not isinstance(supplied, frozenset):
        raise FeatureConfigurationError(
            "redaction.secret_source must return a frozenset"
        )
    return supplied


class MaskKnownSecrets:
    def __init__(
        self,
        secrets: Sequence[SecretStr | SecretBytes | None],
        supplied: frozenset[SecretStr | SecretBytes],
    ) -> None:
        self._registered = _registered
        self._supplied = supplied
        variants: set[str] = set()
        extra = checked_secrets(tuple(supplied))
        for secret in (*secrets, *self._registered, *extra):
            if secret is not None:
                variants.update(_variants(secret.get_secret_value()))
        self._variants = sorted(variants, key=len, reverse=True)
        self._shortest = min(map(len, variants), default=sys.maxsize)

    def current(self, supplied: frozenset[SecretStr | SecretBytes]) -> bool:
        return self._registered is _registered and self._supplied == supplied

    def __call__(self, text: str) -> str:
        if len(text) < self._shortest:
            return text
        for variant in self._variants:
            if variant in text:
                text = text.replace(variant, REDACTED)
        return text


def checked_secrets(
    secrets: Sequence[SecretStr | SecretBytes | None],
) -> tuple[SecretStr | SecretBytes | None, ...]:
    if not isinstance(secrets, (list, tuple)) or any(
        secret is not None and not isinstance(secret, (SecretStr, SecretBytes))
        for secret in secrets
    ):
        raise FeatureConfigurationError(
            "redaction.secrets expects SecretStr, SecretBytes or None values"
        )
    for index, secret in enumerate(secrets):
        if (
            secret is not None
            and len(secret.get_secret_value().strip()) < _SHORTEST_SECRET
        ):
            raise FeatureConfigurationError(
                f"redaction.secrets[{index}] is shorter than {_SHORTEST_SECRET} "
                "characters and would mask ordinary text"
            )
    return tuple(secrets)


def _variants(secret: str | bytes) -> Iterator[str]:
    if isinstance(secret, str):
        text = secret.strip()
        raw = text.encode(errors="surrogatepass")
    else:
        raw = secret.strip()
        text = raw.decode(errors="backslashreplace")
    yield text
    yield json.dumps(text)[1:-1]
    yield json.dumps(text, ensure_ascii=False)[1:-1]
    yield repr(text)[1:-1]
    yield repr(raw)[2:-1]
    yield repr(f"\"'{text}")[4:-1]
    markup = escape(text)
    yield markup
    yield escape(text, quote=False)
    yield markup.replace("&quot;", "&#34;").replace("&#x27;", "&#39;")
    for encoded in (
        *(quote_from_bytes(raw, safe) for safe in _URL_SAFE),
        quote_plus(raw),
    ):
        yield encoded
        yield _PERCENT_ESCAPE.sub(lambda match: match[0].lower(), encoded)
