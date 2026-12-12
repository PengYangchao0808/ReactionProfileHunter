"""Shared helpers of the acp-qc-io tests (not collected by pytest)."""

from __future__ import annotations

import hashlib
from pathlib import Path

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures"


def fixture_bytes(name: str) -> bytes:
    return (FIXTURE_DIR / name).read_bytes()


def fixture_text(name: str) -> str:
    return fixture_bytes(name).decode("utf-8")


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write_bytes(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def mirror_xyz(text: str) -> str:
    """Mirror every coordinate of each XYZ frame through the origin."""

    out: list[str] = []
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        count = int(lines[index].strip())
        out.append(lines[index])
        out.append(lines[index + 1])
        for row in lines[index + 2 : index + 2 + count]:
            parts = row.split()
            x, y, z = (float(value) for value in parts[1:4])
            out.append(f"{parts[0]} {-x:.8f} {-y:.8f} {-z:.8f}")
        index += count + 2
    return "\n".join(out) + "\n"
