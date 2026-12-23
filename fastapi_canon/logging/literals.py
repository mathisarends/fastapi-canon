import json
import re
import sys
from collections.abc import Iterator, Sequence
from html import escape
from urllib.parse import quote_from_bytes, quote_plus

from pydantic import SecretBytes, SecretStr

from fastapi_canon.errors import FeatureConfigurationError

REDACTED = "[REDACTED]"
_SHORTEST_SECRET = 8
_URL_SAFE = ("", "/", "/:@!$&'()*+,;=")
_PERCENT_ESCAPE = re.compile("%[0-9A-F]{2}")


class MaskKnownSecrets:
    def __init__(self, secrets: Sequence[SecretStr | SecretBytes | None]) -> None:
        variants: set[str] = set()
        for secret in secrets:
            if secret is not None:
                variants.update(_variants(secret.get_secret_value()))
        self._variants = sorted(variants, key=len, reverse=True)
        self._shortest = min(map(len, variants), default=sys.maxsize)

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
