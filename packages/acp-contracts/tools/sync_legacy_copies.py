#!/usr/bin/env python
"""Re-copy the three legacy hash algorithms into ``acp_contracts.legacy`` byte for byte.

Dev-time tool.  It is NOT imported by the ``acp_contracts`` package (the package
purity gate forbids what tools may do: reading files outside the package).  Run
it from anywhere::

    python packages/acp-contracts/tools/sync_legacy_copies.py          # rewrite the copies
    python packages/acp-contracts/tools/sync_legacy_copies.py --check  # exit 1 on drift
    python packages/acp-contracts/tools/sync_legacy_copies.py --out DIR  # write the copies into DIR

The kernel may not import ``rph_core`` / ``rph_e`` / ``rph_service``, so each
legacy wrapper is a VERBATIM copy of the existing pure function(s).  This tool
does the copying so nothing is retyped: it reads the cited line ranges of the
original files, writes them into the copy module between marker comments and
records the SHA-256 of the copied text and of the whole source file in the
module header.  Line endings are normalised to LF (the original files are kept
untouched).  ``tests/test_acp_contracts_legacy_sources.py`` re-reads the same
ranges and proves each copy is still identical to its source.
"""

from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path

#: RPH root relative to this file: tools -> acp-contracts -> packages -> RPH.
RPH_ROOT = Path(__file__).resolve().parents[3]
PACKAGE_DIR = Path(__file__).resolve().parents[1]  # packages/acp-contracts (distribution project)
#: The import package lives at the repository root (next to rph_core / rph_e).
LEGACY_DIR = RPH_ROOT / "acp_contracts" / "legacy"

#: copy module -> source path inside RPH, title, line ranges, imports, public names
COPIES = {
    "_jcs.py": {
        "source": "rph_e/contracts/v2/jcs.py",
        "title": "legacy RFC 8785 (JCS) canonical JSON + SHA-256 (ChemEx V2, vendored in rph_e)",
        "ranges": [(30, 176)],
        "imports": ["import hashlib", "import math", "from typing import Any"],
        "all": ["MAX_SAFE_INTEGER", "ContractError", "canonical_json", "sha256_hex"],
    },
    "_v5.py": {
        "source": "rph_core/v5/contracts.py",
        "title": "legacy RPH V5 canonical JSON (floats rounded to 8 decimals) + SHA-256",
        "ranges": [(75, 76), (101, 102), (459, 460), (463, 464), (478, 527)],
        "imports": ["import hashlib", "import json", "import math", "from typing import Any, Mapping"],
        "all": [
            "HASH_FLOAT_DECIMALS",
            "ContractError",
            "canonical_json",
            "hash_json",
            "normalize_payload",
            "sha256_bytes",
            "sha256_text",
        ],
    },
    "_service.py": {
        "source": "rph_service/util.py",
        "title": "legacy RPH Service sorted JSON + SHA-256",
        "ranges": [(47, 48), (51, 61), (64, 67)],
        "imports": ["import hashlib", "import json", "from typing import Any"],
        "all": ["canonical_json", "payload_digest", "sha256_hex"],
    },
}


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def read_blocks(spec: dict) -> tuple[list[str], str]:
    """Return the verbatim line blocks of one source (LF-normalised) and the whole-file sha256."""

    raw = (RPH_ROOT / spec["source"]).read_bytes()
    lines = raw.decode("utf-8").replace("\r\n", "\n").splitlines(keepends=True)
    blocks: list[str] = []
    for first, last in spec["ranges"]:
        block = "".join(lines[first - 1 : last])
        if not block.endswith("\n"):
            block += "\n"
        blocks.append(block)
    return blocks, sha256_text("".join(lines))


def render(name: str, spec: dict) -> str:
    blocks, source_sha = read_blocks(spec)
    copied = "\n".join(blocks)
    range_text = ", ".join(f"{first}-{last}" for first, last in spec["ranges"])
    names = ", ".join(f'"{item}"' for item in spec["all"])
    text = f'''"""VERBATIM COPY -- {spec["title"]}.  Do not edit.

Legacy algorithm, frozen.  This module reproduces an EXISTING implementation so
that digests computed before this package existed can still be verified by
name.  It is not the contracts-protocol algorithm (that is
``acp.canonical-json.v1`` in ``acp_contracts.canonical``); the two are not
interchangeable and no existing id or digest is re-hashed.

Source    : RPH/{spec["source"]} lines {range_text}
Source sha: {source_sha}  (whole source file, LF-normalised)
Copy sha  : {sha256_text(copied)}  (the copied text, LF-normalised)
Copied by : packages/acp-contracts/tools/sync_legacy_copies.py

Only the code between the marker comments is copied; everything above the first
marker (this docstring and the imports) is packaging.  Line endings are
normalised to LF; the original file is never modified.
"""

from __future__ import annotations

{chr(10).join(spec["imports"])}

__all__ = [{names}]

'''
    for (first, last), block in zip(spec["ranges"], blocks):
        text += f"# ---- verbatim: RPH/{spec['source']} lines {first}-{last} ----\n{block}\n"
    return text


def sync(*, check: bool, out: Path | None = None) -> int:
    status = 0
    for name, spec in COPIES.items():
        text = render(name, spec)
        target = (LEGACY_DIR if out is None else out) / name
        if check:
            current = target.read_text(encoding="utf-8") if target.is_file() else None
            if current != text:
                status = 1
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("w", encoding="utf-8", newline="\n") as handle:
                handle.write(text)
    return status


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Re-copy the legacy hash algorithms verbatim.")
    parser.add_argument("--check", action="store_true", help="exit 1 when a copy differs")
    parser.add_argument("--out", type=Path, default=None, help="write the copies into this directory instead")
    args = parser.parse_args(argv)
    return sync(check=args.check, out=args.out)


if __name__ == "__main__":
    sys.exit(main())
