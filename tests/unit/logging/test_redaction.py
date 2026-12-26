import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from html import escape
from typing import Any, NamedTuple
from urllib.parse import quote, quote_plus
from uuid import UUID

import pytest
from pydantic import BaseModel, Field, SecretBytes, SecretStr

from fastapi_canon.integrations import Redaction
from fastapi_canon.logging import register_secrets

SECRET = "s3cr3tValue99"
MASK = "[REDACTED]"
JWT = f"eyJhbGciOiJub25lIn0.eyJzdWIiOiJ0ZXN0In0.{SECRET}"
KEY_BODY = "\n".join([f"MIIE{SECRET}AAAAAAAAAAAAAAAA"] * 3)
PEM = f"-----BEGIN PRIVATE KEY-----\n{KEY_BODY}\n-----END PRIVATE KEY-----"


def mask(value: object, redaction: Redaction | None = None) -> Any:
    event = {"value": value}
    return (redaction or Redaction()).processor()(None, "info", event)["value"]


@pytest.mark.parametrize(
    "name",
    [
        "authorization",
        "X-Api-Key",
        "id_token",
        "client_secret",
        "apiKey",
        "private_key",
        "session_token",
        "x-auth-token",
        "db_password",
        "passwd",
        "accessToken",
        "x-goog-api-key",
        "AWS_SECRET_ACCESS_KEY",
        "sessionCookie",
        "password2",
        b"authorization",
    ],
)
def test_secret_fields_are_masked(name: str | bytes) -> None:
    label = name.decode() if isinstance(name, bytes) else name
    assert mask([{name: SECRET}]) == [{label: MASK}]


@pytest.mark.parametrize(
    "fields",
    [
        pytest.param(
            {"max_tokens": 5, "input_tokens": 7, "token_count": 3}, id="counts"
        ),
        pytest.param(
            {"page_token": "p2", "nextPageToken": "p3", "continuation_token": "p4"},
            id="cursors",
        ),
        pytest.param(
            {"has_password": True, "session_token": None, "time_to_first_token": 0.3},
            id="flags-and-timings",
        ),
        pytest.param(
            {"primary_key": "a", "public_key": "b", "token_type": "bearer"},
            id="other-keys",
        ),
        pytest.param(
            {"status": 401, "route": "/tokens/{token_id}", "pwd": "/app"},
            id="request-details",
        ),
    ],
)
def test_ordinary_fields_are_kept(fields: dict[str, object]) -> None:
    assert mask(fields) == fields


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Bearer {}", "Bearer [REDACTED]"),
        ("Authorization: Basic {}", "Authorization: Basic [REDACTED]"),
        ("Authorization: token {}", "Authorization: token [REDACTED]"),
        ("Authorization: Custom {}\nnext", "Authorization: [REDACTED]\nnext"),
        (
            'Authorization: Digest username="u", response="{}" status=401',
            "Authorization: Digest [REDACTED] status=401",
        ),
        ("Cookie: session={}; b={} ok", "Cookie: [REDACTED] ok"),
        ("x-api-key: {}", "x-api-key: [REDACTED]"),
        ("[(b'x-api-key', b'{}')]", "[(b'x-api-key', b'[REDACTED]')]"),
        ("postgresql://u:{}@db/x", "postgresql://u:[REDACTED]@db/x"),
        ("postgresql://u:a/{}@db/x", "postgresql://u:[REDACTED]@db/x"),
        ("redis://:{}@cache:6379/0", "redis://:[REDACTED]@cache:6379/0"),
        ("https://{}:@api.test/x", "https://[REDACTED]:@api.test/x"),
        ("https://{0}{0}@git.test/x", "https://[REDACTED]@git.test/x"),
        ("https://a.test/#access_token={}", "https://a.test/#access_token=[REDACTED]"),
        ("/v1?access%5Ftoken={}&a=1", "/v1?access%5Ftoken=[REDACTED]&a=1"),
        ("/v1?X-Amz-Signature={}&a=1", "/v1?X-Amz-Signature=[REDACTED]&a=1"),
        ("grant=x&refresh_token={}", "grant=x&refresh_token=[REDACTED]"),
        ("password={}, user=x", "password=[REDACTED], user=x"),
        ("failed\\ntoken={}\\nnext", "failed\\ntoken=[REDACTED]\\nnext"),
        ("api_key: {}", "api_key: [REDACTED]"),
        ("password='it\\'s{}' a=1", "password='[REDACTED]' a=1"),
        ("'api_keys': ['{0}', '{0}'], 'a': 1", "'api_keys': [REDACTED], 'a': 1"),
        ('"password": "{}', '"password": "[REDACTED]'),
    ],
)
def test_secrets_in_text_are_masked(text: str, expected: str) -> None:
    assert mask(text.format(SECRET, SECRET)) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param(json.dumps({"api_key": SECRET}), {"api_key": MASK}, id="json"),
        pytest.param(
            json.dumps({"body": json.dumps({"password": f'a"{SECRET}'})}),
            {"body": json.dumps({"password": MASK})},
            id="nested-json",
        ),
    ],
)
def test_masked_json_stays_valid(text: str, expected: object) -> None:
    assert json.loads(mask(text)) == expected


@pytest.mark.parametrize(
    "token",
    [
        pytest.param(JWT, id="jwt"),
        pytest.param(f"sk-proj-{SECRET * 3}", id="prefixed-key"),
        pytest.param(PEM, id="private-key"),
        pytest.param(repr(PEM)[1:-1], id="escaped-private-key"),
        pytest.param(quote(PEM), id="encoded-private-key"),
        pytest.param(PEM.partition("\n-----END")[0], id="truncated-private-key"),
    ],
)
def test_recognizable_tokens_are_masked(token: str) -> None:
    assert mask(f"value {token} end") == f"value {MASK} end"


def test_basic_credentials_are_masked_without_a_header() -> None:
    assert mask("sent Basic dTpzM2NyM3Q= twice") == f"sent Basic {MASK} twice"


@pytest.mark.parametrize(
    "text",
    [
        "max_tokens=5 input_tokens: 3 token_count=7",
        "/items?page_token=abc123&code=404&has_token=true",
        "http://localhost:8080/a@b?x=1 https://[::1]:8080/a@b",
        "https://example.test:443/@user/x mailed bob@example.test",
        "GET /tokens/{token_id} 404 12.3ms",
        "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01",
        "Invalid token: expired",
        "scope secrets:write api_key:read",
        "Basic authentication failed",
        "sk-loading-spinner-container-2",
        "tests/test_token.py::test_x auth::token::Foo",
        "2026-12-23T10:00:00Z primary_key=5 cache_key=user:1",
        "password_reset_url=https://example.test/reset has_password=True",
        '{"a":"http://h:80","b":"x@y"}',
    ],
)
def test_ordinary_text_is_kept(text: str) -> None:
    assert mask(text) == text


@pytest.mark.parametrize(
    ("text", "redaction"),
    [
        pytest.param(
            f"/callback?code={SECRET}",
            Redaction(query_params=["code"]),
            id="authorization-code",
        ),
        pytest.param(
            f"https://api.telegram.org/bot1:{SECRET}/x",
            Redaction(patterns=[re.compile(r"(?<=/bot)\d+:[\w-]+")]),
            id="provider-url",
        ),
        pytest.param(f"tenantPin={SECRET}", Redaction(keys=["tenant-pin"]), id="key"),
    ],
)
def test_application_rules_cover_ambiguous_formats(
    text: str, redaction: Redaction
) -> None:
    assert SECRET in mask(text)
    assert MASK in mask(text, redaction) and SECRET not in mask(text, redaction)


@pytest.mark.parametrize("secret", ["p@ss/w0rd +x&\"'<é\\z", "correcthorse"])
@pytest.mark.parametrize(
    "encode",
    [
        pytest.param(str, id="raw"),
        pytest.param(quote, id="quote"),
        pytest.param(lambda value: quote(value, safe=""), id="quote-all"),
        pytest.param(quote_plus, id="quote-plus"),
        pytest.param(escape, id="html"),
        pytest.param(lambda value: json.dumps(value)[1:-1], id="json"),
        pytest.param(lambda value: repr(value)[1:-1], id="repr"),
        pytest.param(lambda value: repr(value.encode())[2:-1], id="bytes"),
    ],
)
def test_known_secrets_are_masked_in_every_encoding(
    secret: str, encode: Callable[[str], str]
) -> None:
    redaction = Redaction(secrets=[SecretStr(f"{secret}\n")])
    assert mask(f"sent <{encode(secret)}> to x", redaction) == f"sent <{MASK}> to x"


def test_unset_secrets_are_skipped() -> None:
    redaction = Redaction(secrets=[None, SecretStr("long-enough-secret")])
    assert (
        mask("sent long-enough-secret and None", redaction) == f"sent {MASK} and None"
    )


class ServiceSettings(BaseModel):
    signing: SecretStr = Field(repr=False, exclude=True)
    values: dict[str, list[SecretBytes | None]]
    label: str


class SharedSettings(BaseModel):
    services: tuple[ServiceSettings, ...]
    additional: frozenset[SecretStr]


def test_processor_tracks_nested_settings_and_preserves_local_rules() -> None:
    settings = ServiceSettings(
        signing=SecretStr("nested/signing value"),
        values={"service": [SecretBytes(b"binary-setting"), None]},
        label="ordinary-setting",
    )
    register_secrets(settings)
    redact = Redaction(
        secrets=[SecretStr("local-prefix")], patterns=[re.compile(r"provider-\d+")]
    ).processor()
    event = {"event": "local-prefix-rotated provider-42", "detail": settings.label}
    assert redact(None, "info", event)["event"] == f"{MASK}-rotated {MASK}"

    register_secrets(
        SharedSettings(
            services=(settings,),
            additional=frozenset(
                {SecretStr("local-prefix-rotated"), SecretStr("ready")}
            ),
        )
    )
    event["ready"] = "nested%2Fsigning+value binary-setting"
    assert redact(None, "info", event) == {
        "event": f"{MASK} {MASK}",
        "detail": "ordinary-setting",
        "ready": f"{MASK} {MASK}",
    }
    assert mask("local-prefix provider-42") == "local-prefix provider-42"


class CyclicSettings(BaseModel):
    items: list[object]


def test_registration_handles_cyclic_settings() -> None:
    settings = CyclicSettings(items=[])
    settings.items.extend([settings, SecretStr("cycle-setting")])
    register_secrets(settings)
    assert mask("loaded cycle-setting") == f"loaded {MASK}"


def test_secret_source_is_read_once_per_event_and_stays_local() -> None:
    first = frozenset({SecretStr("supplied-first")})
    snapshots = iter([first, first | {SecretStr("supplied-second")}])
    redact = Redaction(secret_source=lambda: next(snapshots)).processor()
    event = {"event": "supplied-first", "detail": ["supplied-second"]}
    assert redact(None, "info", event) == {"event": MASK, "detail": ["supplied-second"]}
    assert redact(None, "info", event) == {"event": MASK, "detail": [MASK]}
    assert mask(event) == event


def test_failed_secret_source_hides_the_entire_event_and_recovers() -> None:
    def load() -> frozenset[SecretBytes]:
        if not available:
            raise RuntimeError("sensitive source failure")
        return frozenset({SecretBytes(b"supplied-binary")})

    available = True
    redact = Redaction(secret_source=load).processor()
    event = {"event": "retry", "detail": "supplied-binary"}
    assert redact(None, "warning", event) == {"event": "retry", "detail": MASK}
    available = False
    assert redact(None, "warning", event) == {"event": MASK}
    available = True
    assert redact(None, "warning", event) == {"event": "retry", "detail": MASK}


@pytest.mark.parametrize(
    "values",
    [
        pytest.param([SecretStr("mutable-value")], id="mutable"),
        pytest.param(frozenset({"plain-text"}), id="unwrapped"),
        pytest.param(frozenset({SecretStr("short")}), id="short"),
    ],
)
def test_invalid_secret_source_never_passes_through_the_event(values: Any) -> None:
    redact = Redaction(secret_source=lambda: values).processor()
    assert redact(None, "info", {"event": "sensitive", "detail": SECRET}) == {
        "event": MASK
    }


def test_known_secrets_are_masked_in_keys_numbers_and_binary_values() -> None:
    redaction = Redaction(
        secrets=[
            SecretStr("known-value"),
            SecretStr("known-value-extended"),
            SecretStr("12345678"),
            SecretStr(str(UUID(int=7))),
            SecretBytes(b"\xffbinary-value"),
        ]
    )
    event = {
        "known-value": "known-value-extended",
        "numbers": [12345678, 1234567],
        "id": UUID(int=7),
        "body": b"\xffbinary-value",
    }
    assert mask(event, redaction) == {
        MASK: MASK,
        "numbers": [MASK, 1234567],
        "id": MASK,
        "body": f"b'{MASK}'",
    }


class Credentials(BaseModel):
    api_key: str
    label: str
    hidden: str = Field(default=SECRET, repr=False)


@dataclass
class Login:
    password: str
    user: str
    owner: object = None
    hidden: str = field(default=SECRET, repr=False)


class Pair(NamedTuple):
    user: str
    password: str


class Opaque(BaseModel):
    value: str

    def __repr__(self) -> str:
        return "Opaque()"


def test_objects_are_masked_by_field() -> None:
    login = Login(SECRET, "ada", Credentials(api_key=SECRET, label="main"))
    assert mask(login) == {
        "password": MASK,
        "user": "ada",
        "owner": {"api_key": MASK, "label": "main"},
    }
    assert mask([Pair("ada", SECRET), ("x-api-key", SECRET)]) == [
        ["ada", MASK],
        ["x-api-key", MASK],
    ]
    assert mask(Opaque(value=SECRET)) == "Opaque()"
    assert mask({f"Bearer {SECRET}": 1}) == {f"Bearer {MASK}": 1}


def test_cyclic_and_deep_objects_are_cut_off() -> None:
    cycle = Login(SECRET, "ada")
    cycle.owner = cycle
    assert mask(cycle)["owner"] == MASK
    deep: object = "end"
    for _ in range(100):
        deep = Login(SECRET, "ada", deep)
    assert SECRET not in json.dumps(mask(deep))


class Broken:
    def __repr__(self) -> str:
        raise ValueError(SECRET)


@dataclass
class BrokenField:
    user: str

    def __getattribute__(self, name: str) -> object:
        if name == "user":
            raise ValueError(SECRET)
        return super().__getattribute__(name)


def test_broken_objects_do_not_lose_their_neighbors() -> None:
    values = {"a": Broken(), "b": BrokenField("ada"), Broken(): 1, "c": "kept"}
    assert mask(values) == {
        "a": "<unreadable Broken>",
        "b": "<unreadable BrokenField>",
        "<unreadable Broken>": 1,
        "c": "kept",
    }


@pytest.mark.parametrize(
    "unit",
    [
        "a",
        "://",
        "a://a:",
        "token=",
        "token=[token=(",
        'token="\\"',
        "token=a,",
        "\\",
        "?a",
        "eyJa.",
        "sk-1",
        "basic a",
        "cookie: a;",
        "-----BEGIN PRIVATE KEY-----",
        "-----BEGIN PRIVATE KEY-----\n-----END ",
    ],
)
def test_long_hostile_text_keeps_the_next_line(unit: str) -> None:
    text = unit * (200_000 // len(unit))
    assert mask(f"{text}\nnext line").endswith("next line")
