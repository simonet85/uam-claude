"""In-memory secret filtering for UAM.

Only the text returned by :meth:`FilterResult.require_text` may be written to
PostgreSQL or sent to the embedding model. Rejected events have no text, and
neither results, exceptions nor rejection logs retain a detected value.
"""
from __future__ import annotations

import logging
import math
import re
from collections import Counter
from dataclasses import dataclass

logger = logging.getLogger(__name__)

API_KEY = "api_key"
PASSWORD = "password"
CONNECTION_STRING = "connection_string"
PRIVATE_KEY = "private_key"
SENSITIVE_FILE = "sensitive_file"
HIGH_ENTROPY = "high_entropy"

DEFAULT_REJECT_THRESHOLD = 3

_PRIVATE_KEY_BLOCK_RE = re.compile(
    r"-----BEGIN (?:[A-Z0-9]+ )?PRIVATE KEY-----"
    r"[\s\S]*?"
    r"-----END (?:[A-Z0-9]+ )?PRIVATE KEY-----",
    re.IGNORECASE,
)
_PRIVATE_KEY_OPEN_RE = re.compile(
    r"-----BEGIN (?:[A-Z0-9]+ )?PRIVATE KEY-----[\s\S]*\Z",
    re.IGNORECASE,
)

_URI_CREDENTIALS_RE = re.compile(
    r"(?i)\b(?P<scheme>"
    r"(?:postgres(?:ql)?|mysql|mariadb|mongodb(?:\+srv)?|redis|rediss|"
    r"amqp|amqps|mssql|oracle)"
    r")://(?P<userinfo>[^\s/]+:[^\s/]+)@"
)
_JDBC_PASSWORD_RE = re.compile(
    r"(?i)\bjdbc:[a-z0-9]+:[^\s\"']*?[?;&](?:password|pwd)="
    r"(?P<value>[^;&\s\"']+)"
)
_DATASOURCE_PASSWORD_RE = re.compile(
    r"(?i)\b(?:spring|quarkus)\.datasource\.(?:password|secret)"
    r"\s*[:=]\s*(?P<value>[^\s#;]+)"
)

_API_KEY_PATTERNS = (
    re.compile(r"(?<![A-Za-z0-9_-])sk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"(?<![A-Za-z0-9_])sk_(?:live|test)_[A-Za-z0-9]{16,}"),
    re.compile(r"(?<![A-Za-z0-9_])gh[pousr]_[A-Za-z0-9]{30,}"),
    re.compile(r"(?<![A-Za-z0-9_])github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"(?<![A-Za-z0-9])AKIA[0-9A-Z]{16}(?![A-Za-z0-9])"),
    re.compile(r"(?<![A-Za-z0-9])ASIA[0-9A-Z]{16}(?![A-Za-z0-9])"),
    re.compile(r"(?<![A-Za-z0-9])xox[baprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"(?<![A-Za-z0-9])glpat-[A-Za-z0-9_-]{20,}"),
    re.compile(r"(?<![A-Za-z0-9])AIza[0-9A-Za-z_-]{35}"),
)
_AUTH_HEADER_RE = re.compile(
    r"(?i)\bAuthorization\s*:\s*(?:Bearer|Basic|Token)\s+"
    r"(?P<secret>[^\s\"',;]+)"
)
_BEARER_RE = re.compile(
    r"(?i)\bBearer\s+(?P<secret>[A-Za-z0-9._~+/=-]{16,})"
)

_QUOTED_OR_BARE = (
    r"(?P<value>"
    r"\"(?:[^\"\\\r\n]|\\.)*\"|"
    r"'(?:[^'\\\r\n]|\\.)*'|"
    r"[^\s,;]+"
    r")"
)
# Keys may carry a prefix joined by '_' or '-' (MAIL_PASSWORD, j_password,
# DEEPL_API_KEY): '_' is a word character, so \b alone would miss them.
_KEY_PREFIX = r"(?<![A-Za-z0-9])(?:[A-Za-z0-9]+[_-])*"
_PASSWORD_ASSIGNMENT_RE = re.compile(
    r"(?i)" + _KEY_PREFIX
    + r"(?:password|passwd|pwd|passphrase|secret|client[_-]?secret)\b"
    r"\s*[:=]\s*" + _QUOTED_OR_BARE
)
_API_KEY_ASSIGNMENT_RE = re.compile(
    r"(?i)" + _KEY_PREFIX
    + r"(?:api[_-]?key|apikey|access[_-]?token|refresh[_-]?token|"
    r"auth[_-]?token)\b\s*[:=]\s*" + _QUOTED_OR_BARE
)
# Tools prefix the lines they read with a number: "55:", "  12→" or "7\t".
_LINE_NUMBER_PREFIX = r"(?:\d+(?::|→|\t)[ \t]*)?"
_ENV_ASSIGNMENT_RE = re.compile(
    r"(?im)^[ \t]*" + _LINE_NUMBER_PREFIX + r"(?:export[ \t]+)?"
    r"(?P<key>[A-Z][A-Z0-9_]*"
    r"(?:PASSWORD|PASSWD|PWD|SECRET|TOKEN|API_KEY|ACCESS_KEY|CREDENTIALS?)"
    r"[A-Z0-9_]*)"
    r"[ \t]*=[ \t]*(?P<value>[^\r\n]+)"
)

_HIGH_ENTROPY_CANDIDATE_RE = re.compile(
    r"(?<![A-Za-z0-9+/=_-])[A-Za-z0-9+/=_-]{32,}(?![A-Za-z0-9+/=_-])"
)
_HEX_RE = re.compile(r"[0-9a-fA-F]+")
# Word fragments: camelCase humps, lowercase runs, acronyms and digit runs.
_WORD_FRAGMENT_RE = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|[0-9]+")
_WORDY_MIN_MEAN_FRAGMENT = 3.0
_WORDY_MAX_DIGIT_RATIO = 0.2
_PATH_MIN_WORD_SEGMENTS_RATIO = 0.6
_UUID_RE = re.compile(
    r"[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}"
)
_REDACTION_MARKER_RE = re.compile(r"\[REDACTED:[a-z_]+\]")


class SecretRejectedError(RuntimeError):
    """Raised when callers ask for text that the filter refused."""

    def __init__(self, kinds: tuple[str, ...], threshold: int) -> None:
        counts = Counter(kinds)
        summary = ", ".join(f"{kind}={counts[kind]}" for kind in sorted(counts))
        super().__init__(
            f"secret filter rejected content ({summary or 'none'}; "
            f"threshold={threshold})"
        )
        self.kinds = kinds
        self.threshold = threshold


@dataclass(frozen=True, slots=True)
class Redaction:
    kind: str
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class FilterResult:
    text: str | None
    redactions: tuple[Redaction, ...]
    reject_threshold: int

    @property
    def redacted(self) -> bool:
        return bool(self.redactions)

    @property
    def rejected(self) -> bool:
        return self.text is None

    @property
    def kinds(self) -> tuple[str, ...]:
        return tuple(redaction.kind for redaction in self.redactions)

    def require_text(self) -> str:
        if self.text is None:
            raise SecretRejectedError(self.kinds, self.reject_threshold)
        return self.text


@dataclass(frozen=True, slots=True)
class _Match:
    start: int
    end: int
    kind: str
    priority: int


def _group_match(
    match: re.Match[str], group: int | str, kind: str, priority: int
) -> _Match:
    start, end = match.span(group)
    return _Match(start, end, kind, priority)


def _matches(
    pattern: re.Pattern[str], text: str, kind: str, priority: int, group: int | str = 0
) -> list[_Match]:
    return [
        _group_match(match, group, kind, priority)
        for match in pattern.finditer(text)
        if match.span(group)[1] > match.span(group)[0]
    ]


def _find_private_keys(text: str) -> list[_Match]:
    matches = _matches(_PRIVATE_KEY_BLOCK_RE, text, PRIVATE_KEY, 100)
    matches.extend(_matches(_PRIVATE_KEY_OPEN_RE, text, PRIVATE_KEY, 99))
    return matches


def _find_connection_strings(text: str) -> list[_Match]:
    matches = [
        match
        for match in _matches(
            _URI_CREDENTIALS_RE, text, CONNECTION_STRING, 90, "userinfo"
        )
        if _has_content(text[match.start : match.end])
    ]
    matches.extend(
        match
        for match in _matches(
            _JDBC_PASSWORD_RE, text, CONNECTION_STRING, 90, "value"
        )
        if _has_content(text[match.start : match.end])
    )
    matches.extend(
        match
        for match in _matches(
            _DATASOURCE_PASSWORD_RE, text, CONNECTION_STRING, 90, "value"
        )
        if _has_content(text[match.start : match.end])
    )
    return matches


def _find_api_keys(text: str) -> list[_Match]:
    matches: list[_Match] = []
    for pattern in _API_KEY_PATTERNS:
        matches.extend(_matches(pattern, text, API_KEY, 80))
    matches.extend(
        match
        for match in _matches(_AUTH_HEADER_RE, text, API_KEY, 80, "secret")
        if _has_content(text[match.start : match.end])
    )
    matches.extend(_matches(_BEARER_RE, text, API_KEY, 80, "secret"))
    return matches


def _has_content(value: str) -> bool:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1].strip()
    return bool(value) and _REDACTION_MARKER_RE.fullmatch(value) is None


def _find_assigned_secrets(text: str) -> list[_Match]:
    matches = [
        match
        for match in _matches(_PASSWORD_ASSIGNMENT_RE, text, PASSWORD, 80, "value")
        if _has_content(text[match.start : match.end])
    ]
    matches.extend(
        match
        for match in _matches(
            _API_KEY_ASSIGNMENT_RE, text, API_KEY, 80, "value"
        )
        if _has_content(text[match.start : match.end])
    )
    matches.extend(
        match
        for match in _matches(
            # Above the inline detectors: the env value runs to end of line.
            _ENV_ASSIGNMENT_RE, text, SENSITIVE_FILE, 85, "value"
        )
        if _has_content(text[match.start : match.end])
    )
    return matches


def _shannon_entropy(value: str) -> float:
    counts = Counter(value)
    length = len(value)
    return -sum(
        (count / length) * math.log2(count / length) for count in counts.values()
    )


def _looks_like_words(value: str) -> bool:
    """True for paths and identifiers built from words, not random tokens.

    File paths (src/main/java/...), camelCase or snake_case names and
    kebab-case slugs split into long word fragments with few digits; random
    keys split into one- or two-character fragments. On real sessions this
    removed about 5,900 false positives (75% of the high-entropy hits) while
    every random token of the test suite stays flagged. Prefixed keys,
    passwords and PEM blocks have their own detectors.
    """
    fragments = _WORD_FRAGMENT_RE.findall(value)
    if not fragments:
        return False
    total = sum(len(part) for part in fragments)
    digits = sum(len(part) for part in fragments if part.isdigit())
    return (
        total / len(fragments) >= _WORDY_MIN_MEAN_FRAGMENT
        and digits <= _WORDY_MAX_DIGIT_RATIO * total
    )


def _is_word_segment(segment: str) -> bool:
    if segment.isalpha() and (segment.islower() or segment.istitle()):
        return True
    return _looks_like_words(segment)


def _looks_like_path(value: str) -> list[str] | None:
    """Return the segments of a word-based path, or None.

    A path such as /Users/me/Temp/<hex>/<uuid>/tasks/<id> is mostly words
    with a few opaque ids. Base64 also contains '/', but its segments are
    random, so it never passes the majority-of-words test.
    """
    segments = [part for part in value.split("/") if part]
    if len(segments) < 3:
        return None
    words = sum(1 for part in segments if _is_word_segment(part))
    if words < _PATH_MIN_WORD_SEGMENTS_RATIO * len(segments):
        return None
    return segments


def _is_high_entropy(value: str) -> bool:
    if len(value) < 32 or _UUID_RE.fullmatch(value):
        return False
    if _UUID_RE.search(value):
        # A UUID is an identifier, not a secret: judge what surrounds it.
        return any(
            _is_high_entropy(part) for part in _UUID_RE.split(value) if part
        )
    if "/" in value:
        segments = _looks_like_path(value)
        if segments is not None:
            # Only a long random segment of the path can be a secret.
            return any(_is_high_entropy(part) for part in segments)
    entropy = _shannon_entropy(value)
    if entropy < 3.5:
        return False
    has_digit = any(char.isdigit() for char in value)
    has_lower = any(char.islower() for char in value)
    has_upper = any(char.isupper() for char in value)
    if _HEX_RE.fullmatch(value):
        return True
    if _looks_like_words(value):
        return False
    if has_digit and (has_lower or has_upper):
        return True
    return has_lower and has_upper and entropy >= 4.0


def _find_high_entropy(text: str) -> list[_Match]:
    matches: list[_Match] = []
    for match in _HIGH_ENTROPY_CANDIDATE_RE.finditer(text):
        if _is_high_entropy(match.group(0)):
            matches.append(_Match(match.start(), match.end(), HIGH_ENTROPY, 10))
    return matches


_JSON_ESCAPE_RE = re.compile(r'\\+([nrt"])')
_JSON_ESCAPE_SEPARATOR = {"n": "\n", "r": "\r", "t": "\t", '"': '"'}


def _json_escape_separator(match: re.Match[str]) -> str:
    escape = match.group(0)
    return " " * (len(escape) - 1) + _JSON_ESCAPE_SEPARATOR[match.group(1)]


def _detection_view(text: str) -> str:
    """Return ``text`` with JSON escapes turned into real separators.

    Tool inputs reach the filter as serialized JSON, where a newline is the
    two characters ``\\n``: the ``n`` then glues to the next word and defeats
    the detectors' word boundaries (``\\npassword=…`` was missed). JSON
    nested in JSON doubles the backslashes (``\\\\n``), so any run of
    backslashes before ``n``, ``r``, ``t`` or ``"`` counts as a separator;
    a Windows path such as ``C:\\\\new`` is merely split, which can only add
    detections. Each escape keeps its length, so match positions found in the
    view apply unchanged to the original text.
    """
    if "\\" not in text:
        return text
    return _JSON_ESCAPE_RE.sub(_json_escape_separator, text)


def _select_matches(matches: list[_Match]) -> list[_Match]:
    ordered = sorted(
        matches,
        key=lambda match: (-match.priority, -(match.end - match.start), match.start),
    )
    selected: list[_Match] = []
    for match in ordered:
        if match.end <= match.start:
            continue
        if any(
            match.start < kept.end and kept.start < match.end for kept in selected
        ):
            continue
        selected.append(match)
    selected.sort(key=lambda match: match.start)
    return selected


def _apply_redactions(text: str, matches: list[_Match]) -> str:
    pieces: list[str] = []
    cursor = 0
    for match in matches:
        pieces.append(text[cursor : match.start])
        pieces.append(f"[REDACTED:{match.kind}]")
        cursor = match.end
    pieces.append(text[cursor:])
    return "".join(pieces)


def _is_sensitive_path(source_path: str) -> bool:
    name = source_path.replace("\\", "/").rsplit("/", 1)[-1].lower()
    if name in {".env.example", ".env.sample", ".env.template"}:
        return False
    if name == ".env" or name.startswith(".env."):
        return True
    return name.startswith("application") and name.endswith(
        (".properties", ".yml", ".yaml")
    )


class SecretFilter:
    def __init__(
        self,
        *,
        reject_threshold: int = DEFAULT_REJECT_THRESHOLD,
    ) -> None:
        if (
            isinstance(reject_threshold, bool)
            or not isinstance(reject_threshold, int)
            or reject_threshold < 0
        ):
            raise ValueError("reject_threshold must be an integer >= 0")
        self.reject_threshold = reject_threshold

    def filter(
        self,
        text: str,
        *,
        source_path: str | None = None,
        session_id: str | None = None,
        line_number: int | None = None,
    ) -> FilterResult:
        if not isinstance(text, str):
            raise TypeError("text must be a string")

        if source_path is not None and _is_sensitive_path(source_path):
            is_marker = _REDACTION_MARKER_RE.fullmatch(text) is not None
            matches = (
                [_Match(0, len(text), SENSITIVE_FILE, 100)]
                if text and not is_marker
                else []
            )
        else:
            view = _detection_view(text)
            matches = []
            matches.extend(_find_private_keys(view))
            matches.extend(_find_connection_strings(view))
            matches.extend(_find_api_keys(view))
            matches.extend(_find_assigned_secrets(view))
            matches.extend(_find_high_entropy(view))

        selected = _select_matches(matches)
        redactions = tuple(
            Redaction(match.kind, match.start, match.end) for match in selected
        )

        if len(selected) > self.reject_threshold:
            self._log_rejection(
                selected,
                session_id=session_id,
                line_number=line_number,
                source_path=source_path,
            )
            return FilterResult(None, redactions, self.reject_threshold)

        return FilterResult(
            _apply_redactions(text, selected), redactions, self.reject_threshold
        )

    def _log_rejection(
        self,
        matches: list[_Match],
        *,
        session_id: str | None,
        line_number: int | None,
        source_path: str | None,
    ) -> None:
        counts = Counter(match.kind for match in matches)
        kinds = ",".join(f"{kind}:{counts[kind]}" for kind in sorted(counts))
        logger.warning(
            "secret filter rejected event: detections=%d kinds=%s threshold=%d "
            "session=%s line=%s path=%s",
            len(matches),
            kinds,
            self.reject_threshold,
            session_id or "-",
            line_number if line_number is not None else "-",
            source_path or "-",
        )


DEFAULT_FILTER = SecretFilter()


def filter_secrets(
    text: str,
    *,
    source_path: str | None = None,
    session_id: str | None = None,
    line_number: int | None = None,
) -> FilterResult:
    return DEFAULT_FILTER.filter(
        text,
        source_path=source_path,
        session_id=session_id,
        line_number=line_number,
    )


__all__ = [
    "API_KEY",
    "CONNECTION_STRING",
    "DEFAULT_FILTER",
    "DEFAULT_REJECT_THRESHOLD",
    "FilterResult",
    "HIGH_ENTROPY",
    "PASSWORD",
    "PRIVATE_KEY",
    "Redaction",
    "SENSITIVE_FILE",
    "SecretFilter",
    "SecretRejectedError",
    "filter_secrets",
]
