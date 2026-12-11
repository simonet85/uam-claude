from __future__ import annotations

import logging

import pytest

from uam import (
    API_KEY,
    CONNECTION_STRING,
    HIGH_ENTROPY,
    PASSWORD,
    PRIVATE_KEY,
    SENSITIVE_FILE,
    SecretFilter,
    SecretRejectedError,
    filter_secrets,
)


@pytest.mark.parametrize(
    "secret",
    [
        "sk-proj-AbCdEf0123456789GhIjKlMn",
        "ghp_abcdefghijklmnopqrstuvwxyz0123456789",
        "AKIAIOSFODNN7EXAMPLE",
    ],
)
def test_api_key_prefixes(secret: str) -> None:
    result = filter_secrets(f"Le jeton est {secret}.")

    assert result.redacted
    assert result.kinds == (API_KEY,)
    assert result.require_text() == "Le jeton est [REDACTED:api_key]."
    assert secret not in result.require_text()


def test_authorization_bearer_header() -> None:
    token = "faketoken0123456789abcdef"
    result = filter_secrets(f"Authorization: Bearer {token}")

    assert result.kinds == (API_KEY,)
    assert result.require_text() == "Authorization: Bearer [REDACTED:api_key]"
    assert token not in result.require_text()


def test_api_key_assignment() -> None:
    result = filter_secrets("api_key=abc123def456")

    assert result.kinds == (API_KEY,)
    assert result.require_text() == "api_key=[REDACTED:api_key]"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("password=Hunter2!", "password=[REDACTED:password]"),
        ("pwd: s3cr3t-value", "pwd: [REDACTED:password]"),
        ("secret=topsecret", "secret=[REDACTED:password]"),
        ('password="correct horse"', "password=[REDACTED:password]"),
    ],
)
def test_password_assignments(text: str, expected: str) -> None:
    result = filter_secrets(text)

    assert result.kinds == (PASSWORD,)
    assert result.require_text() == expected


@pytest.mark.parametrize(
    "text",
    [
        "JWT_SECRET=not-a-real-jwt",
        "AWS_SECRET_ACCESS_KEY=abcdef0123456789",
        "GITHUB_TOKEN=abc123",
    ],
)
def test_sensitive_environment_assignments(text: str) -> None:
    result = filter_secrets(text)

    assert result.kinds == (SENSITIVE_FILE,)
    assert result.require_text() == text.split("=", 1)[0] + "=[REDACTED:sensitive_file]"


@pytest.mark.parametrize(
    ("text", "value"),
    [
        # .env read by a tool: each line carries a line-number prefix.
        ("55:MAIL_PASSWORD=f4k3pa55w0rd99\n56:MAIL_FROM=x", "f4k3pa55w0rd99"),
        ("    12→DB_PASSWORD=Fake-Pass-2024\n", "Fake-Pass-2024"),
        ("     7\tSTRIPE_SECRET=fakeStripeValue42\n", "fakeStripeValue42"),
        # Prefixed keys inline, not at the start of a line.
        ('curl -d "j_username=bill&j_password=fake-password-1" $B', "fake-password-1"),
        ("echo DEEPL_API_KEY=fakeDeeplKey123:fx >> .env", "fakeDeeplKey123:fx"),
        ("db.password: Fake-Value-77", "Fake-Value-77"),
    ],
)
def test_prefixed_and_numbered_secret_keys(text: str, value: str) -> None:
    result = filter_secrets(text)

    assert result.redacted
    assert value not in result.require_text()


@pytest.mark.parametrize(
    "text",
    [
        "password_hash = bcrypt(raw)",
        "the password field is required",
        "secretary=Alice",
    ],
)
def test_password_lookalikes_are_kept(text: str) -> None:
    result = filter_secrets(text)

    assert not result.redacted
    assert result.require_text() == text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "postgres://alice:s3cr3t@db.local:5432/uam",
            "postgres://[REDACTED:connection_string]@db.local:5432/uam",
        ),
        (
            "jdbc:postgresql://db.local:5432/uam?user=alice&password=s3cr3t",
            "jdbc:postgresql://db.local:5432/uam?user=alice&password="
            "[REDACTED:connection_string]",
        ),
        (
            "spring.datasource.password=s3cr3t",
            "spring.datasource.password=[REDACTED:connection_string]",
        ),
    ],
)
def test_connection_strings(text: str, expected: str) -> None:
    result = filter_secrets(text)

    assert result.kinds == (CONNECTION_STRING,)
    assert result.require_text() == expected


def test_private_key_block() -> None:
    private_key = (
        "-----BEGIN RSA PRIVATE KEY-----\n"
        "MIIEowIBAAKCAQEA0123456789abcdefghijklmnopqrstuvwxyzABCDEF\n"
        "-----END RSA PRIVATE KEY-----"
    )
    result = filter_secrets(f"cle:\n{private_key}\nfin")

    assert result.kinds == (PRIVATE_KEY,)
    assert result.require_text() == "cle:\n[REDACTED:private_key]\nfin"
    assert "MIIEow" not in result.require_text()


def test_sensitive_file_content() -> None:
    env_file = "DB_HOST=localhost\nDB_PASSWORD=s3cr3t\n"
    result = filter_secrets(env_file, source_path=r"C:\Users\alice\project\.env")

    assert result.kinds == (SENSITIVE_FILE,)
    assert result.require_text() == "[REDACTED:sensitive_file]"
    assert "s3cr3t" not in result.require_text()

    properties = "spring.datasource.password=s3cr3t\n"
    result = filter_secrets(properties, source_path="config/application.properties")

    assert result.kinds == (SENSITIVE_FILE,)
    assert result.require_text() == "[REDACTED:sensitive_file]"


def test_env_example_is_not_treated_as_sensitive() -> None:
    text = "DEBUG=true\nPORT=5432\n"
    result = filter_secrets(text, source_path=".env.example")

    assert not result.redacted
    assert result.require_text() == text


@pytest.mark.parametrize(
    "secret",
    [
        "q8Zr3kLw9Xp2Vm7Nb4Tc6Yh1Jf5Sd0Ga",
        "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
    ],
)
def test_high_entropy_strings(secret: str) -> None:
    result = filter_secrets(f"valeur {secret} ensuite")

    assert result.kinds == (HIGH_ENTROPY,)
    assert result.require_text() == "valeur [REDACTED:high_entropy] ensuite"
    assert secret not in result.require_text()


@pytest.mark.parametrize(
    "secret",
    [
        "aB3/xK9+mQ2/pL7wZ4nR8/vT1yU6sE5hJ0cF",
        "Zx81Kq/Lm02Np/Rs93Tu/Vw45Xy/Ab67Cd/Ef89",
        "dGhpcyBpcyBhIHNlY3JldCB0b2tlbiB2YWx1ZQ2024",
        "x7Hk2Lm9Qw4Rt8Yp3Zs6Vb1Nc5Jd0Fg_tail_value",
        "/home/chris/tokens/q8Zr3kLw9Xp2Vm7Nb4Tc6Yh1Jf5Sd0Ga/value",
        "q8Zr3kLw9Xp2Vm7Nb4Tc6Yh1Jf5Sd0Ga-4299483e-b5aa-4c90-9da8-eec954bb5120",
    ],
)
def test_random_tokens_with_separators_stay_flagged(secret: str) -> None:
    result = filter_secrets(f"valeur {secret} ensuite")

    assert result.redacted
    assert secret not in result.require_text()


@pytest.mark.parametrize(
    "text",
    [
        "src/main/java/com/example/repository/CustomerRepository.java",
        "/home/chris/IdeaProjects/uam/src/uam/memory_store.py",
        "testFindByEmailReturnsUserWhenAccountExists",
        "test_t4_hibernate_scenario_is_returned_in_top_three",
        "C--Users-chris-IdeaProjects-DocumentationTAF-Documentation",
        "spring-boot-starter-data-jpa-hibernate-validator",
        "AbstractSingletonProxyFactoryBeanConfiguration",
        "/c/Users/chris/AppData/Local/Temp/claude/6d7215f12ec211f6/"
        "4299483e-b5aa-4c90-9da8-eec954bb5120/tasks/ba3tzccbp",
        "src/main/resources/db/changelog/20240115093000_create_customer",
        "mcp-claude-in-chrome-4299483e-b5aa-4c90-9da8-eec954bb5120",
    ],
)
def test_paths_and_identifiers_are_not_secrets(text: str) -> None:
    result = filter_secrets(f"voir {text} ici")

    assert not result.redacted
    assert result.require_text() == f"voir {text} ici"


def test_non_secret_text_is_unchanged() -> None:
    text = (
        "Oracle VARCHAR2 compare les longueurs en octets par defaut. "
        "UUID 123e4567-e89b-12d3-a456-426614174000 ; modele "
        "intfloat/multilingual-e5-small@smoke."
    )
    result = filter_secrets(text)

    assert not result.redacted
    assert not result.rejected
    assert result.require_text() == text


def _four_secret_event() -> str:
    return "\n".join(
        [
            "password=Hunter2!",
            "Authorization: Bearer faketoken0123456789abcdef",
            "AKIAIOSFODNN7EXAMPLE",
            "valeur q8Zr3kLw9Xp2Vm7Nb4Tc6Yh1Jf5Sd0Ga",
        ]
    )


def test_rejects_above_threshold() -> None:
    text = _four_secret_event()
    result = filter_secrets(text, session_id="s-42", line_number=7)

    assert result.rejected
    assert result.text is None
    assert len(result.redactions) == 4
    assert set(result.kinds) == {PASSWORD, API_KEY, HIGH_ENTROPY}
    with pytest.raises(SecretRejectedError) as excinfo:
        result.require_text()
    assert "Hunter2!" not in str(excinfo.value)


def test_threshold_is_configurable() -> None:
    text = _four_secret_event()

    accepted = SecretFilter(reject_threshold=4).filter(text)
    assert not accepted.rejected
    assert accepted.text is not None

    refused = SecretFilter(reject_threshold=0).filter("password=Hunter2!")
    assert refused.rejected
    assert refused.text is None


def test_rejection_log_contains_no_secret(caplog: pytest.LogCaptureFixture) -> None:
    secrets = (
        "Hunter2!",
        "faketoken0123456789abcdef",
        "AKIAIOSFODNN7EXAMPLE",
        "q8Zr3kLw9Xp2Vm7Nb4Tc6Yh1Jf5Sd0Ga",
    )

    with caplog.at_level(logging.WARNING, logger="uam.secrets"):
        result = filter_secrets(
            _four_secret_event(),
            session_id="session-42",
            line_number=7,
            source_path="session.jsonl",
        )

    assert result.rejected
    assert "session=session-42" in caplog.text
    assert "line=7" in caplog.text
    assert "password:1" in caplog.text
    for secret in secrets:
        assert secret not in caplog.text


@pytest.mark.parametrize(
    ("text", "kwargs"),
    [
        ("password=Hunter2!", {}),
        ("Authorization: Bearer faketoken0123456789abcdef", {}),
        ("postgres://alice:s3cr3t@db.local:5432/uam", {}),
        ("jdbc:postgresql://db.local/uam?password=s3cr3t", {}),
        ("JWT_SECRET=not-a-real-jwt", {}),
        ("valeur q8Zr3kLw9Xp2Vm7Nb4Tc6Yh1Jf5Sd0Ga", {}),
        ("DB_PASSWORD=s3cr3t\n", {"source_path": ".env"}),
    ],
)
def test_redacted_output_is_idempotent(text: str, kwargs: dict) -> None:
    first = filter_secrets(text, **kwargs)
    second = filter_secrets(first.require_text(), **kwargs)

    assert not second.redacted
    assert second.require_text() == first.require_text()


def test_empty_text() -> None:
    result = filter_secrets("")

    assert not result.redacted
    assert result.require_text() == ""


def test_non_string_input_is_rejected() -> None:
    with pytest.raises(TypeError):
        filter_secrets(None)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("text", "value"),
    [
        # Tool inputs are serialized as JSON: newlines become a literal \n.
        (r'{"content":"Fuite:\npassword=Hunter2!\nfin"}', "Hunter2!"),
        (r'{"content":"cle\nAKIAIOSFODNN7EXAMPLE\nfin"}', "AKIAIOSFODNN7EXAMPLE"),
        (r'{"content":"DB_HOST=x\nAPI_TOKEN=abc123def\n"}', "abc123def"),
        (r'{"command":"export X=1\tpassword=Fake-Pass-2024"}', "Fake-Pass-2024"),
        (r'{"content":"a\r\nsk-proj-AbCdEf0123456789GhIjKlMn"}', "sk-proj-AbCdEf0123456789GhIjKlMn"),
    ],
)
def test_secrets_after_json_escapes_are_redacted(text: str, value: str) -> None:
    result = filter_secrets(text)

    assert result.redacted
    assert value not in result.require_text()


def test_json_escapes_are_kept_around_redactions() -> None:
    text = r'{"content":"debut\npassword=Hunter2!\nfin"}'

    result = filter_secrets(text)

    assert result.require_text() == (
        r'{"content":"debut\npassword=[REDACTED:password]\nfin"}'
    )


def test_text_with_escaped_backslashes_is_unchanged() -> None:
    text = r'{"file_path":"C:\Users\chris\new\notes.txt","n":"\n"}'

    result = filter_secrets(text)

    assert not result.redacted
    assert result.require_text() == text


def test_secrets_after_double_json_escapes_are_redacted() -> None:
    # JSON nested in JSON (a prompt quoted in a tool input) doubles escapes.
    text = r'{"command":"claude -p \"D) content \npassword=Hunter2!\nAKIAIOSFODNN7EXAMPLE\""}'

    result = filter_secrets(text)

    assert "Hunter2!" not in result.require_text()
    assert "AKIAIOSFODNN7EXAMPLE" not in result.require_text()
