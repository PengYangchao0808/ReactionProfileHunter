"""The only file access of the kernel: ``parse_file``.

Parser functions take ``str`` or ``bytes``.  :func:`parse_file` reads the bytes
of a path and delegates -- nothing more: no globbing, no directory listing, no
writing.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import TypeVar, Union

from acp_qc_io._core import Parser, SourceText, build_result
from acp_qc_io.types import UNREADABLE_INPUT, Diagnostic, UNKNOWN_TERMINATION, ParseResult

__all__ = ["parse_file"]

T = TypeVar("T")

_EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()


def parse_file(path: Union[str, Path], parser: Parser[T]) -> ParseResult[T]:
    """Read ``path`` as bytes and hand them to ``parser``.

    An unreadable path yields ``failed`` / ``None`` / ``UNREADABLE_INPUT``
    without calling the parser.  No bytes are read in that case, so
    ``source_sha256`` is the digest of zero bytes.
    """

    try:
        data = Path(path).read_bytes()
    except OSError as exc:
        return build_result(
            None,
            [Diagnostic(UNREADABLE_INPUT, message=f"{type(exc).__name__}: {exc}")],
            source=SourceText(text="", sha256=_EMPTY_SHA256),
            termination=UNKNOWN_TERMINATION,
        )
    return parser(data)
