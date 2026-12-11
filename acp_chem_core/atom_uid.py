"""The AtomUID ruling: identity versus source order versus XYZ order.

Ruling (full text with the rejected alternative: ``README.md``)
---------------------------------------------------------------
An :class:`AtomUID` is ``<species_id>:<i>`` where ``i`` is the 0-based position
of the atom in the *re-parsed canonical SMILES* of the species.  That is the
RPH-P Minimal convention frozen in ``rph_core/v5/mechanism/minimal/models.py``
and it stays unchanged: an atom's identity must not depend on the order in
which some source file happened to list its atoms.

The *source file order* (the order of the ACP/source SMILES, V4
``smiles_idx``) and the *XYZ position* (the line a QC engine reads) are
presentations of the same atoms, not identities.  They are bound to the
identity by one reversible :class:`AtomOrderMap`::

    AtomUID --canonical_to_source--> source position --source_to_xyz--> XYZ position

so any index a file carries can be resolved to an atom and back.  Nothing is
re-hashed and no geometry is reordered.

Moved from RPH
--------------
* :class:`AtomUID` / :func:`atom_uid` -- verbatim from
  ``minimal/models.py`` (frozen dataclass, ``order=True``, ``parse``).
* The permutation machinery lives in :mod:`acp_chem_core.mapping`; the
  RDKit step that derives a canonical-to-source permutation from a source
  SMILES is :func:`acp_chem_core.topology.species.canonical_to_source_permutation`.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from acp_chem_core._canonical import ContractError
from acp_chem_core.mapping import _as_index, invert_permutation, validate_permutation

__all__ = ["AtomOrderMap", "AtomUID", "ATOM_ORDER_SCHEMA", "atom_order", "atom_uid"]

#: Schema identifier of the serialised order map.
ATOM_ORDER_SCHEMA = "atom_order_map.v1"


@dataclass(frozen=True, order=True)
class AtomUID:
    """One atom *occurrence* inside a chemical system.

    ``atom_index`` is the 0-based position in the species' canonical SMILES
    parse order; it is inherited through every edit of that atom.  The original
    input index (RDKit input order, external map number, XYZ index) never enters
    the UID.
    """

    species_id: str
    atom_index: int

    def __str__(self) -> str:  # pragma: no cover - trivial
        return f"{self.species_id}:{int(self.atom_index)}"

    @classmethod
    def parse(cls, value: str | "AtomUID") -> "AtomUID":
        if isinstance(value, AtomUID):
            return value
        text = str(value).strip()
        species_id, separator, index = text.rpartition(":")
        if not separator or not species_id or not index.isdigit():
            raise ContractError(f"invalid AtomUID {value!r}; expected '<species_id>:<index>'")
        return cls(species_id=species_id, atom_index=int(index))


def atom_uid(species_id: str, atom_index: int) -> AtomUID:
    """Build an :class:`AtomUID` (verbatim from ``minimal/models.py``)."""

    return AtomUID(
        species_id="" if species_id is None else str(species_id).strip(),
        atom_index=int(atom_index),
    )


def _text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


@dataclass(frozen=True)
class AtomOrderMap:
    """Reversible mapping ``AtomUID <-> source position <-> XYZ position``.

    ``canonical_to_source[c] = s``: the atom at canonical position ``c`` is the
    ``s``-th atom of the source order (a permutation of ``range(n)``).
    ``source_to_xyz[s] = x``: the ``s``-th source atom is on XYZ line ``x``
    (injective; source atoms may be fewer than XYZ lines when the geometry
    carries extra atoms such as appended hydrogens).

    Lookups of a position that is not an atom of the species (an appended
    hydrogen, a solvent molecule) raise ``LookupError`` -- they are never
    mapped onto some "nearest" atom.
    """

    species_id: str
    canonical_to_source: tuple[int, ...]
    source_to_xyz: tuple[int, ...]

    def __post_init__(self) -> None:
        species_id = _text(self.species_id)
        if not species_id:
            raise ValueError("species_id must be non-empty")
        canonical_to_source = validate_permutation(
            self.canonical_to_source, label="canonical_to_source"
        )
        try:
            source_to_xyz = tuple(_as_index(item, "source_to_xyz") for item in self.source_to_xyz)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"source_to_xyz must contain integers: {exc}") from exc
        if any(item < 0 for item in source_to_xyz):
            raise ValueError("source_to_xyz must be non-negative")
        if len(set(source_to_xyz)) != len(source_to_xyz):
            raise ValueError("source_to_xyz must be injective (one XYZ position per source atom)")
        if canonical_to_source and max(canonical_to_source) >= len(source_to_xyz):
            raise ValueError(
                "every canonical atom needs a source position with an XYZ position: "
                f"{len(canonical_to_source)} canonical atoms, {len(source_to_xyz)} source atoms"
            )
        object.__setattr__(self, "species_id", species_id)
        object.__setattr__(self, "canonical_to_source", canonical_to_source)
        object.__setattr__(self, "source_to_xyz", source_to_xyz)

    @property
    def atom_count(self) -> int:
        """Number of atoms in the canonical SMILES (atoms that have an AtomUID)."""

        return len(self.canonical_to_source)

    @property
    def source_atom_count(self) -> int:
        return len(self.source_to_xyz)

    @property
    def source_to_canonical(self) -> tuple[int, ...]:
        """Inverse permutation: ``source_to_canonical[s] = c``."""

        return invert_permutation(self.canonical_to_source)

    @property
    def xyz_to_source(self) -> dict[int, int]:
        """``{xyz position: source position}`` for every source atom."""

        return {xyz: source for source, xyz in enumerate(self.source_to_xyz)}

    def _canonical_index(self, uid: AtomUID | str) -> int:
        parsed = AtomUID.parse(uid)
        if parsed.species_id != self.species_id:
            raise ValueError(
                f"AtomUID {parsed} does not belong to species {self.species_id!r}"
            )
        if not 0 <= parsed.atom_index < self.atom_count:
            raise LookupError(
                f"AtomUID {parsed}: atom index {parsed.atom_index} is outside the "
                f"{self.atom_count} atoms of the canonical SMILES"
            )
        return parsed.atom_index

    def uid_to_source(self, uid: AtomUID | str) -> int:
        """0-based position of the atom in the source file order."""

        return self.canonical_to_source[self._canonical_index(uid)]

    def uid_to_xyz(self, uid: AtomUID | str) -> int:
        """0-based XYZ line of the atom."""

        return self.source_to_xyz[self.uid_to_source(uid)]

    def source_to_uid(self, source_position: int) -> AtomUID:
        """AtomUID of the atom at ``source_position`` of the source order."""

        position = int(source_position)
        if not 0 <= position < self.atom_count:
            raise LookupError(
                f"source position {position} is not one of the {self.atom_count} atoms "
                "of the canonical SMILES (e.g. an explicit hydrogen)"
            )
        return atom_uid(self.species_id, self.source_to_canonical[position])

    def xyz_to_uid(self, xyz_position: int) -> AtomUID:
        """AtomUID of the atom on XYZ line ``xyz_position``."""

        source = self.xyz_to_source.get(int(xyz_position))
        if source is None:
            raise LookupError(
                f"XYZ position {int(xyz_position)} is not an atom of species "
                f"{self.species_id!r} in the source order (e.g. an appended hydrogen)"
            )
        return self.source_to_uid(source)

    def source_positions_to_xyz(self, positions: Iterable[int]) -> tuple[int, ...]:
        """Map source positions to XYZ positions (e.g. a bond pair)."""

        return tuple(self.source_to_xyz[int(item)] for item in positions)

    def to_payload(self) -> dict[str, Any]:
        """JSON-compatible payload (versions the schema; nothing is hashed)."""

        return {
            "schema_version": ATOM_ORDER_SCHEMA,
            "species_id": self.species_id,
            "canonical_to_source": list(self.canonical_to_source),
            "source_to_xyz": list(self.source_to_xyz),
        }

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any]) -> "AtomOrderMap":
        """Rebuild from :meth:`to_payload`; a foreign schema version is rejected."""

        schema = _text(payload.get("schema_version")) or ATOM_ORDER_SCHEMA
        if schema != ATOM_ORDER_SCHEMA:
            raise ValueError(
                f"unsupported atom order schema {schema!r}; expected {ATOM_ORDER_SCHEMA!r}"
            )
        return cls(
            species_id=_text(payload.get("species_id")),
            canonical_to_source=tuple(payload.get("canonical_to_source") or ()),
            source_to_xyz=tuple(payload.get("source_to_xyz") or ()),
        )


def atom_order(
    species_id: str,
    canonical_to_source: Iterable[int],
    source_to_xyz: Iterable[int] | None = None,
    *,
    atom_count: int | None = None,
) -> AtomOrderMap:
    """Build an :class:`AtomOrderMap`.

    ``source_to_xyz=None`` means "source position == XYZ position", the
    convention of the V4 generation sidecar
    (``rph_core/utils/atom_mapping.py::write_smiles_to_xyz_mapping``:
    ``smiles_idx == xyz_idx``).  Pass the explicit sequence for geometries
    whose atom order differs (e.g. V5 ``embed_species``: heavy atoms first,
    hydrogens appended).  ``atom_count`` (the atom count of the species'
    canonical SMILES) pins the expected size, so a truncated permutation is
    rejected instead of silently describing fewer atoms.
    """

    permutation = validate_permutation(
        canonical_to_source, size=atom_count, label="canonical_to_source"
    )
    if source_to_xyz is None:
        source_to_xyz = tuple(range(len(permutation)))
    # The map validates and coerces source_to_xyz itself (one error message for both paths).
    return AtomOrderMap(
        species_id=species_id,
        canonical_to_source=permutation,
        source_to_xyz=tuple(source_to_xyz),
    )
