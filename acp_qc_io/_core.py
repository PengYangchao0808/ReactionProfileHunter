"""Internal helpers shared by every parser (bytes/bytes digest, jobs, results).

Nothing in this module is public API.  Parsers accept ``str`` or ``bytes``:

* ``bytes`` are decoded as UTF-8 with ``errors="replace"`` and the SHA-256 is
  computed from the *exact bytes received* -- never from a re-encoded string.
  A byte that is not valid UTF-8 becomes U+FFFD, so a corrupt byte inside a
  number can only make that number unparseable; it can never silently change
  its digits (the legacy ``errors="ignore"`` readers drop the byte).
* ``str`` input has no original bytes; its UTF-8 encoding is hashed.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Callable, Sequence, TypeVar

from acp_qc_io.types import (
    EMPTY_INPUT,
    INVALID_ENCODING,
    PARSER_VERSION,
    Diagnostic,
    ParseResult,
    TerminationEvidence,
    resolve_parse_state,
)

__all__ = [
    "SourceText",
    "build_result",
    "combined_sha256",
    "decode_source",
    "line_number",
    "source_sha256",
    "strip_comments",
    "with_value",
]

T = TypeVar("T")


@dataclass(frozen=True)
class SourceText:
    """Decoded text plus the digest of the bytes it came from."""

    text: str
    sha256: str
    #: number of U+FFFD characters produced by lossy byte decoding
    replaced_chars: int = 0

    @property
    def is_empty(self) -> bool:
        return not self.text.strip()


def source_sha256(source: str | bytes) -> str:
    """SHA-256 hex digest of the exact bytes that will be parsed."""

    if isinstance(source, (bytes, bytearray, memoryview)):
        return hashlib.sha256(bytes(source)).hexdigest()
    if isinstance(source, str):
        try:
            return hashlib.sha256(source.encode("utf-8")).hexdigest()
        except UnicodeEncodeError as exc:  # lone surrogates have no byte form
            raise ValueError(
                "text contains unpaired surrogates and has no UTF-8 byte form; "
                "pass the original bytes instead"
            ) from exc
    raise TypeError(f"expected str or bytes, got {type(source).__name__}")


def decode_source(source: str | bytes) -> SourceText:
    """Normalise ``str``/``bytes`` input into text plus the digest of its bytes."""

    if isinstance(source, (bytes, bytearray, memoryview)):
        raw = bytes(source)
        text = raw.decode("utf-8", errors="replace")
        return SourceText(
            text=text,
            sha256=hashlib.sha256(raw).hexdigest(),
            replaced_chars=text.count("\ufffd"),
        )
    if isinstance(source, str):
        return SourceText(text=source, sha256=source_sha256(source))
    raise TypeError(f"expected str or bytes, got {type(source).__name__}")


def combined_sha256(*sources: str | bytes) -> str:
    """Digest of several inputs (a parse that reads two texts at once).

    Defined as ``sha256(":".join(per-input digest))`` -- a deterministic
    function of the exact bytes of every input, without re-encoding them.
    """

    joined = ":".join(source_sha256(item) for item in sources).encode("ascii")
    return hashlib.sha256(joined).hexdigest()


def line_number(text: str, offset: int) -> int:
    """1-based line number of the character at ``offset``."""

    return text.count("\n", 0, max(0, offset)) + 1


def strip_comments(line: str) -> str:
    return line.rstrip("\r\n")


def build_result(
    value: T | None,
    diagnostics: Sequence[Diagnostic],
    *,
    source: SourceText,
    termination: TerminationEvidence,
) -> ParseResult[T]:
    """Assemble a :class:`ParseResult` from what a parser read and diagnosed."""

    unique: list[Diagnostic] = []
    for item in diagnostics:
        if item not in unique:
            unique.append(item)
    state = resolve_parse_state(value is not None, unique)
    return ParseResult(
        value=value,
        parse_state=state,
        source_sha256=source.sha256,
        parser_version=PARSER_VERSION,
        diagnostics=tuple(unique),
        termination=termination,
    )


def with_value(result: ParseResult[T], value: T | None) -> ParseResult[T]:
    """Re-wrap ``value`` with the provenance and diagnostics of ``result``.

    Used when one parse (the frame walk) feeds several public values (last
    frame text, frame count); the state is derived again for the new value.
    """

    return ParseResult(
        value=value,
        parse_state=resolve_parse_state(value is not None, result.diagnostics),
        source_sha256=result.source_sha256,
        parser_version=result.parser_version,
        diagnostics=result.diagnostics,
        termination=result.termination,
    )


def empty_input_diagnostics(source: SourceText) -> list[Diagnostic]:
    """Diagnostics that apply to every parser (empty / corrupt input)."""

    if source.is_empty:
        return [Diagnostic(EMPTY_INPUT, message="the input contains no text")]
    if source.replaced_chars:
        return [
            Diagnostic(
                INVALID_ENCODING,
                severity="warning",
                message=(
                    f"{source.replaced_chars} byte(s) were not valid UTF-8 and were "
                    "replaced by U+FFFD; affected numbers are rejected, not guessed"
                ),
            )
        ]
    return []


Parser = Callable[[str | bytes], ParseResult[T]]
