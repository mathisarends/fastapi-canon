import re
from base64 import b64decode
from collections.abc import Sequence
from typing import NamedTuple

from .literals import REDACTED, MaskKnownSecrets
from .names import SecretNames, is_authorization, is_cookie, is_password

_START = r"(?:(?<![\w-])|(?<=\\[nrt])|(?<=%[0-9A-Fa-f]{2}))"
_PRIVATE_KEY = r"[A-Z0-9 +%]{0,40}PRIVATE(?: |\+|%20)KEY(?:(?: |\+|%20)BLOCK)?-----"
_PEM = re.compile(
    rf"-----BEGIN{_PRIVATE_KEY}"
    rf"(?:(?:[^-]|-(?!----))*+-----END{_PRIVATE_KEY}"
    r"|(?:(?:\\[nrt]|%0[ADad]|\s)*+[A-Za-z0-9+/=]{16,}+)*+)"
)
_JWT = re.compile(_START + r"eyJ[\w-]++\.[\w-]++(?:\.[\w-]*+){1,3}")
_PREFIXED_KEY = re.compile(_START + r"sk-[\w-]{20,}+")
_DENSE = re.compile(r"[A-Za-z0-9]{16}")
_BEARER = re.compile(r"""Bearer[ \t]+[^\s,;'"]+""", re.IGNORECASE)
_BASIC = re.compile(r"(\bBasic[ \t]+)([A-Za-z0-9+/_-]{4,}+={0,2})", re.IGNORECASE)
_USERINFO = re.compile(
    r"""://([^\s/?#@:'"\[]*+)"""
    r"""(?::((?:[^\s/?#'"]|['"](?=\w))*|(?!\d{1,5}(?:\W|$))[^\s'"@]{0,256}))?@"""
)
_QUERY = re.compile(r"""([?&#])([^?&#=\s'"]+)=([^&#\s'"]*(?:['"](?=\w)[^&#\s'"]*)*)""")
_ASSIGNMENT = re.compile(
    r"(?:(?<![\w.%\\-])|(?<=\\[nrt]))(?P<name>[\w.%-]++)"
    r"""(?P<quote>\\{0,7}["'])?\]?[ \t]*+"""
    r"""(?P<sign>=>|:=|=(?!=)|:(?!:|//)|,(?=[ \t]*+b?["']))[ \t]*+"""
)
_TUPLE_STARTS = ("('", '("', "(b'", '(b"')
_OPENING = re.compile(r"""(?:\w{1,40}\()?[bBrRuU]{0,2}(\\{0,7})(["'])""")
_QUOTED = {
    '"': re.compile(r'[^"\\]*+(?:\\.[^"\\]*+)*+', re.DOTALL),
    "'": re.compile(r"[^'\\]*+(?:\\.[^'\\]*+)*+", re.DOTALL),
}
_CONTAINER = re.compile(
    r"(?:\[(?:[^\[\]]|\[[^\[\]]*+\])*+\]"
    r"|\{(?:[^{}]|\{[^{}]*+\})*+\}"
    r"|\((?:[^()]|\([^()]*+\))*+\))(?!\w)"
)
_BARE = re.compile(
    r"""(?:[^\s&;,'"\\)\]}]"""
    r"|,(?!\s|$|[\w.-]++[=:])"
    r"""|[)\]}'"](?=\w)"""
    r"""|\\(?![nrt'"]))++"""
)
_HEADER_PART = r"""(?:="[^"\r\n]*+"|[^\s,;'"\\]|\\(?![nrt'"]))++"""
_HEADER = re.compile(rf"{_HEADER_PART}(?:[ \t]*+[,;][ \t]*+{_HEADER_PART})*+")
_SCHEME = re.compile(r"([A-Za-z][\w-]{0,31})[ \t]++(?=\S)")
_SCHEMES = frozenset(
    {
        "apikey",
        "aws4-hmac-sha256",
        "basic",
        "bearer",
        "digest",
        "dpop",
        "hawk",
        "negotiate",
        "ntlm",
        "signature",
        "token",
    }
)
_FLAGS = frozenset({"None", "True", "False", "null", "true", "false"})
_PROSE = re.compile(r"[A-Za-z_]{1,24}[.!?:]?")
_LONG_USERNAME = 20


class _Span(NamedTuple):
    start: int
    end: int


class TextMask:
    def __init__(
        self,
        names: SecretNames,
        known: MaskKnownSecrets,
        patterns: Sequence[re.Pattern[str]],
    ) -> None:
        self._names = names
        self._known = known
        self._patterns = patterns

    def __call__(self, text: str) -> str:
        text = self._known(text)
        if not text.isidentifier() and not text.isalnum():
            text = self._structured(text)
        for pattern in self._patterns:
            text = pattern.sub(REDACTED, text)
        return text

    def _structured(self, text: str) -> str:
        if "-----BEGIN" in text:
            text = _PEM.sub(REDACTED, text)
        if "eyJ" in text:
            text = _JWT.sub(REDACTED, text)
        if "sk-" in text:
            text = _PREFIXED_KEY.sub(_prefixed_key, text)
        lowered = text.lower()
        if "bearer" in lowered:
            text = _BEARER.sub("Bearer " + REDACTED, text)
        if "basic" in lowered:
            text = _BASIC.sub(_basic, text)
        if "://" in text:
            text = _USERINFO.sub(_userinfo, text)
        if "=" in text:
            text = _QUERY.sub(self._query, text)
        if self._names.mentioned(lowered):
            text = self._assignments(text)
        return text

    def _query(self, match: re.Match[str]) -> str:
        start, name, value = match.groups()
        if not self._names.query_param(name) or (
            value in _FLAGS and not self._names.exact(name)
        ):
            return match[0]
        return f"{start}{name}={REDACTED}"

    def _assignments(self, text: str) -> str:
        parts: list[str] = []
        copied = position = 0
        while match := _ASSIGNMENT.search(text, position):
            position = match.end()
            if not self._names.secret(match["name"]) or not _assigns(match):
                continue
            start, end = self._value(match)
            if start == end:
                continue
            parts += (text[copied:start], REDACTED)
            copied = position = end
        return "".join((*parts, text[copied:])) if parts else text

    def _value(self, assignment: re.Match[str]) -> _Span:  # noqa: PLR0911 -- one branch per value type
        text, start, name = assignment.string, assignment.end(), assignment["name"]
        if text.startswith(REDACTED, start):
            return _Span(start, start + len(REDACTED))
        if opening := _OPENING.match(text, start):
            return _Span(opening.end(), _closing(text, opening))
        if container := _CONTAINER.match(text, start):
            return _Span(*container.span())
        if is_authorization(name):
            return _authorization(text, start)
        value = (_HEADER if is_cookie(name) else _BARE).match(text, start)
        if value is None or (value[0] in _FLAGS and not self._names.exact(name)):
            return _Span(start, start)
        if _is_prose(assignment, value[0]):
            return _Span(start, start)
        return _Span(*value.span())


def _prefixed_key(match: re.Match[str]) -> str:
    is_key = _DENSE.search(match[0]) and any(map(str.isdigit, match[0]))
    return REDACTED if is_key else match[0]


def _basic(match: re.Match[str]) -> str:
    try:
        credentials = b64decode(match[2] + "==", altchars=b"-_").decode()
    except ValueError:
        return match[0]
    return match[1] + REDACTED if ":" in credentials else match[0]


def _userinfo(match: re.Match[str]) -> str:
    user, password = match.groups()
    if user and (password == "" or len(user) >= _LONG_USERNAME):
        user = REDACTED
    if password:
        password = REDACTED
    return f"://{user}@" if password is None else f"://{user}:{password}@"


def _assigns(match: re.Match[str]) -> bool:
    if match["sign"] != ",":
        return True
    before = match.string[max(0, match.start() - 3) : match.start()]
    return match["quote"] is not None and before.endswith(_TUPLE_STARTS)


def _closing(text: str, opening: re.Match[str]) -> int:
    start, (slashes, quote) = opening.end(), opening.groups()
    if slashes:
        delimiter = re.compile(rf"(?<!\\){re.escape(slashes + quote)}")
        if closing := delimiter.search(text, start):
            return closing.start()
    elif (value := _QUOTED[quote].match(text, start)) and value.end() < len(text):
        return value.end()
    line_end = text.find("\n", start)
    return len(text) if line_end < 0 else line_end


def _authorization(text: str, start: int) -> _Span:
    credentials = start
    if scheme := _SCHEME.match(text, start):
        credentials = scheme.end()
        if scheme[1].casefold() in _SCHEMES:
            start = credentials
    value = _HEADER.match(text, credentials)
    return _Span(start, value.end() if value else credentials)


def _is_prose(assignment: re.Match[str], value: str) -> bool:
    name = assignment["name"]
    if assignment["sign"] != ":" or assignment["quote"] is not None:
        return False
    if "-" in name or is_cookie(name) or is_password(name):
        return False
    return _PROSE.fullmatch(value) is not None
