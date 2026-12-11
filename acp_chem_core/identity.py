"""Six identity levels as explicit, separate types and builders.

===========  =========================================================  ===========================
level        what makes two things the same                          existing builder moved
===========  =========================================================  ===========================
molecule     connectivity + stereo of the structure                  ``minimal/models.py`` /
             (atom maps ignored)                                     ``utils/artifact_reconciler.py``
species      molecule + charge + multiplicity (each may be ``None``)  ``minimal/models.py::
                                                                      species_id_for`` ("minimal" namespace),
                                                                      ``mechanism/checks.py`` ("v5")
conformer    species + geometry SHA-256 (+ ensemble label)           asset fields ``species_id`` /
                                                                      ``conformer_id`` / ``geometry_sha256``
reaction     canonical reactant >> product + type + cyclo mode        ``utils/reaction_identity.py::
                                                                      generate_reaction_id``
computation  job + options + electronic state + input geometry        ``planning/integrity.py::
             + upstream digests (rule A3)                            input_fingerprint_payload``
asset        job key + attempt (one QC result per attempt)            ``planning/assets.py::asset_id_for``
===========  =========================================================  ===========================

Rules
-----
* **``None`` means unknown.**  Every builder takes ``charge`` and
  ``multiplicity`` as *required keyword arguments* that may be ``None``; a
  ``None`` is carried through unchanged into payloads, ids and hashes.  No
  builder substitutes ``0``, ``1`` or an inferred "radicals + 1" multiplicity.
  An unresolved species therefore never shares an id with its neutral/singlet
  sibling.
* **No silent re-hashing.**  The ids/hashes are byte-identical with the
  existing RPH builders listed above; the equivalence tests prove it.
* Two species-id namespaces exist in RPH and both are kept, selected
  explicitly: ``"minimal"`` hashes ``{"smiles", "charge", "multiplicity"}``
  (RPH-P Minimal), ``"v5"`` hashes ``{"canonical_smiles", "charge",
  "multiplicity"}`` (V5 mechanism compile).  They never produce the same id.
* The ``"v5"`` namespace cannot express an unresolved identity (the original
  calls ``int(None)``): the kernel raises :class:`ContractError` where the
  original raised ``TypeError``.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from acp_chem_core._canonical import ContractError, hash_json, stable_id

__all__ = [
    "AssetIdentity",
    "ComputationIdentity",
    "ConformerIdentity",
    "ContractError",
    "INPUT_FINGERPRINT_SCHEMA",
    "MoleculeIdentity",
    "ReactionIdentity",
    "SPECIES_NAMESPACES",
    "SpeciesIdentity",
    "asset_identity",
    "computation_fingerprint",
    "computation_fingerprint_payload",
    "computation_identity",
    "conformer_identity",
    "hash_json",
    "identity_int",
    "molecule_identity",
    "reaction_identity",
    "species_identity",
    "stable_id",
]

#: Species-id namespaces kept from RPH (see module docstring).
SPECIES_NAMESPACES = ("minimal", "v5")

#: Schema of the rule-A3 computation fingerprint (``planning/integrity.py``).
INPUT_FINGERPRINT_SCHEMA = "input_fingerprint.v1"

_SHA256_RE = re.compile(r"^(?:sha256:)?[0-9a-f]{64}$")


def _text(value: Any, default: str = "") -> str:
    if value is None:
        return default
    return str(value).strip()


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _is_sha256(value: Any) -> bool:
    return isinstance(value, str) and bool(_SHA256_RE.match(value))


# ---------------------------------------------------------------------------
# charge / multiplicity coercion
# ---------------------------------------------------------------------------


def identity_int(value: Any) -> int | None:
    """Normalize a declared charge/multiplicity, keeping explicit ``None``.

    Identity null semantics (design section 6.5): ``None`` means "not resolved"
    and must stay distinguishable from ``0``/``1`` in hashes and payloads.  Any
    other non-integer value is a contract violation, not a default.

    Verbatim from ``rph_core/v5/mechanism/minimal/models.py::_identity_int``
    (an identical copy lives in ``planning/obligations.py::_identity_int``).
    """

    if value is None:
        return None
    if isinstance(value, bool):
        raise ContractError(f"charge/multiplicity must be an integer or null, got {value!r}")
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ContractError(
            f"charge/multiplicity must be an integer or null, got {value!r}"
        ) from exc


# ---------------------------------------------------------------------------
# level 1: molecule
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class MoleculeIdentity:
    """The structure itself: canonical isomeric SMILES with atom maps ignored.

    The canonical SMILES *is* the identity; no new hash is introduced.  The
    RDKit step that produces it is
    ``acp_chem_core.topology.species.canonical_molecule_identity``.
    """

    canonical_smiles: str

    def __post_init__(self) -> None:
        text = _text(self.canonical_smiles)
        if not text:
            raise ContractError("molecule identity needs a non-empty canonical SMILES")
        object.__setattr__(self, "canonical_smiles", text)

    def to_payload(self) -> dict[str, Any]:
        return {"canonical_smiles": self.canonical_smiles}


def molecule_identity(canonical_smiles: str) -> MoleculeIdentity:
    """Build the molecule level from an already-canonical isomeric SMILES."""

    return MoleculeIdentity(canonical_smiles=canonical_smiles)


# ---------------------------------------------------------------------------
# level 2: species
# ---------------------------------------------------------------------------


def _declared_int(value: Any, field: str) -> int | None:
    """``identity_int`` for builders: a non-integral number is a violation, not a truncation.

    ``identity_int`` keeps the original behaviour (``int(1.5) == 1``) for
    characterisation; a *builder* must not turn a declared 1.5 into charge 1.
    """

    if isinstance(value, float) and not value.is_integer():
        raise ContractError(
            f"charge/multiplicity must be an integer or null, got {value!r} ({field})"
        )
    return identity_int(value)


@dataclass(frozen=True)
class SpeciesIdentity:
    """Molecule plus its electronic state; ``charge``/``multiplicity`` may be ``None``."""

    canonical_smiles: str
    charge: int | None
    multiplicity: int | None

    def __post_init__(self) -> None:
        text = _text(self.canonical_smiles)
        if not text:
            raise ContractError("species identity needs a non-empty canonical SMILES")
        object.__setattr__(self, "canonical_smiles", text)
        # Validate the declaration now (bool / non-integer -> ContractError) but
        # never replace a None.
        object.__setattr__(self, "charge", _declared_int(self.charge, "charge"))
        object.__setattr__(self, "multiplicity", _declared_int(self.multiplicity, "multiplicity"))

    @property
    def unresolved_fields(self) -> tuple[str, ...]:
        """Names of the identity fields that are not resolved (``None``)."""

        return tuple(
            name
            for name, value in (("charge", self.charge), ("multiplicity", self.multiplicity))
            if value is None
        )

    def _namespace(self, namespace: str) -> str:
        if namespace not in SPECIES_NAMESPACES:
            raise ValueError(
                f"unknown species namespace {namespace!r}; expected one of {list(SPECIES_NAMESPACES)}"
            )
        return namespace

    def payload(self, namespace: str = "minimal") -> dict[str, Any]:
        """The hashed payload of ``namespace`` (its keys differ between namespaces)."""

        if self._namespace(namespace) == "minimal":
            return {
                "smiles": str(self.canonical_smiles).strip(),
                "charge": identity_int(self.charge),
                "multiplicity": identity_int(self.multiplicity),
            }
        if self.charge is None or self.multiplicity is None:
            raise ContractError(
                "the 'v5' species namespace cannot express an unresolved "
                "(null) charge/multiplicity; use the 'minimal' namespace"
            )
        return {
            "canonical_smiles": self.canonical_smiles,
            "charge": int(self.charge),
            "multiplicity": int(self.multiplicity),
        }

    def id(self, namespace: str = "minimal") -> str:
        """``sp_<12 hex>`` content id (``species_id_for`` / ``checks.compile_species``)."""

        return stable_id("sp", self.payload(namespace), length=12)

    def hash(self, namespace: str = "minimal") -> str:
        """``sha256:<hex>`` content hash (``species_identity_hash``)."""

        return "sha256:" + hash_json(self.payload(namespace))


def species_identity(
    canonical_smiles: str,
    *,
    charge: int | None,
    multiplicity: int | None,
) -> SpeciesIdentity:
    """Build the species level.

    ``charge`` and ``multiplicity`` are required keyword arguments on purpose:
    the caller must state them, even when the answer is ``None`` ("not
    resolved").  The canonical SMILES must already be canonical; the RDKit
    step is ``acp_chem_core.topology.species.species_identity_from_smiles``.
    """

    return SpeciesIdentity(
        canonical_smiles=canonical_smiles,
        charge=charge,
        multiplicity=multiplicity,
    )


# ---------------------------------------------------------------------------
# level 3: conformer
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ConformerIdentity:
    """One geometry of a species: the asset's ``(species_id, geometry_sha256, conformer_id)``.

    These are exactly the fields a ``qc_asset.v1`` entry and
    ``geometry_index.json`` already carry; no new hash is introduced.  The
    digest is accepted in either spelling RPH writes (bare hex or
    ``sha256:``-prefixed) and is kept verbatim.
    """

    species: SpeciesIdentity
    geometry_sha256: str
    conformer_id: str | None = None

    def __post_init__(self) -> None:
        if not _is_sha256(self.geometry_sha256):
            raise ContractError(
                f"conformer identity needs a SHA-256 geometry digest, got {self.geometry_sha256!r}"
            )
        if self.conformer_id is not None and not _text(self.conformer_id):
            raise ContractError("conformer_id must be a non-empty string or null")

    def key(self, namespace: str) -> tuple[str, str, str | None]:
        """``(species_id, geometry_sha256, conformer_id)``; the namespace must be stated."""

        return (self.species.id(namespace), self.geometry_sha256, self.conformer_id)

    def to_payload(self, namespace: str) -> dict[str, Any]:
        return {
            "species_id": self.species.id(namespace),
            "geometry_sha256": self.geometry_sha256,
            "conformer_id": self.conformer_id,
        }


def conformer_identity(
    species: SpeciesIdentity,
    geometry_sha256: str,
    *,
    conformer_id: str | None = None,
) -> ConformerIdentity:
    """Build the conformer level from a species and the digest of its geometry."""

    return ConformerIdentity(
        species=species,
        geometry_sha256=geometry_sha256,
        conformer_id=conformer_id,
    )


# ---------------------------------------------------------------------------
# level 4: reaction
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ReactionIdentity:
    """A reaction as RPH V4 keys it: canonical reactant >> product, type, cyclo mode."""

    reactant_smiles_canon: str
    product_smiles_canon: str
    reaction_type: str
    cyclo_mode: str

    def id(self) -> str:
        """``RXN_<8 hex>`` (``reaction_identity.generate_reaction_id``)."""

        payload = (
            f"{self.reactant_smiles_canon}>>{self.product_smiles_canon}"
            f"|{self.reaction_type.strip()}"
            f"|{self.cyclo_mode.strip()}"
        )
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:8]
        return f"RXN_{digest}"

    def cache_key(self, *, theory_signature: str) -> str:
        """``RCACHE_<16 hex>`` (``reaction_identity.generate_reaction_cache_key``)."""

        payload = (
            f"{self.reactant_smiles_canon}>>{self.product_smiles_canon}"
            f"|{self.reaction_type.strip()}"
            f"|{self.cyclo_mode.strip()}"
            f"|{theory_signature}"
        )
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
        return f"RCACHE_{digest}"


def reaction_identity(
    *,
    reactant_smiles_canon: str,
    product_smiles_canon: str,
    reaction_type: str,
    cyclo_mode: str,
) -> ReactionIdentity:
    """Build the reaction level (all four parts are required keyword arguments)."""

    return ReactionIdentity(
        reactant_smiles_canon=reactant_smiles_canon,
        product_smiles_canon=product_smiles_canon,
        reaction_type=reaction_type,
        cyclo_mode=cyclo_mode,
    )


# ---------------------------------------------------------------------------
# level 5: computation
# ---------------------------------------------------------------------------


def _normalized_upstream(upstream_assets: Sequence[Mapping[str, Any]] = ()) -> list[dict[str, Any]]:
    """Normalize upstream dependency assets to deterministic references."""

    entries: list[dict[str, Any]] = []
    for asset in upstream_assets:
        if not isinstance(asset, Mapping):
            continue
        entries.append(
            {
                "obligation_id": _text(asset.get("obligation_id")) or None,
                "asset_id": _text(asset.get("asset_id")) or None,
                "output_digest": _text(asset.get("output_digest")) or None,
            }
        )
    entries.sort(key=lambda entry: (entry["obligation_id"] or "", entry["asset_id"] or ""))
    return entries


def computation_fingerprint_payload(
    obligation: Mapping[str, Any],
    *,
    input_geometry_sha256: str | None,
    upstream_assets: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """Return the canonical rule-A3 fingerprint payload of one obligation.

    Every field is known *before* dispatch (decision D-017): the job identity,
    the effective job options, the declared electronic state (kept verbatim --
    an unresolved ``None`` stays ``None``), the input geometry SHA-256, the
    upstream asset ids + output digests and the engine label with its
    configured expected version.

    Verbatim from ``rph_core/v5/planning/integrity.py::input_fingerprint_payload``.
    """

    options = _mapping(obligation.get("job_options"))
    engine_id = _text(obligation.get("engine")) or _text(options.get("engine"))
    expected_version = _text(obligation.get("engine_version")) or _text(
        options.get("engine_version")
    )
    payload: dict[str, Any] = {
        "schema_version": INPUT_FINGERPRINT_SCHEMA,
        "job_key": _text(obligation.get("job_key")),
        "job_type": _text(obligation.get("job_type")),
        "job_spec": _text(obligation.get("job_spec")),
        "level": _text(obligation.get("level")),
        "profile_id": _text(obligation.get("profile_id")),
        "engine": {
            "id": engine_id,
            "expected_version": expected_version or None,
        },
        "electronic_state": {
            "charge": obligation.get("charge"),
            "multiplicity": obligation.get("multiplicity"),
        },
        "job_options": dict(options),
        "input_geometry_sha256": input_geometry_sha256,
        "upstream": _normalized_upstream(upstream_assets),
    }
    return payload


def computation_fingerprint(
    obligation: Mapping[str, Any],
    *,
    input_geometry_sha256: str | None,
    upstream_assets: Sequence[Mapping[str, Any]] = (),
) -> str | None:
    """Return ``sha256:<digest>`` for the rule-A3 fingerprint, or ``None``.

    ``None`` means the input geometry could not be resolved before dispatch, so
    nothing may be reused (a conservative fail-closed decision); an unknown
    input is never hashed into a number.

    Verbatim from ``integrity.py::input_fingerprint_from_sha256`` (the
    file-reading variant ``input_fingerprint`` is IO and stays with qc-io).
    """

    if not input_geometry_sha256:
        return None
    payload = computation_fingerprint_payload(
        obligation,
        input_geometry_sha256=input_geometry_sha256,
        upstream_assets=upstream_assets,
    )
    return "sha256:" + hash_json(payload)


@dataclass(frozen=True)
class ComputationIdentity:
    """One planned QC job: its fingerprint payload and digest (``None`` = unresolved input)."""

    payload: dict[str, Any]
    fingerprint: str | None

    def __post_init__(self) -> None:
        object.__setattr__(self, "payload", dict(self.payload))

    def to_payload(self) -> dict[str, Any]:
        return {"fingerprint": self.fingerprint, "payload": dict(self.payload)}


def computation_identity(
    obligation: Mapping[str, Any],
    *,
    input_geometry_sha256: str | None,
    upstream_assets: Sequence[Mapping[str, Any]] = (),
) -> ComputationIdentity:
    """Build the computation level (rule A3) from an obligation mapping."""

    payload = computation_fingerprint_payload(
        obligation,
        input_geometry_sha256=input_geometry_sha256,
        upstream_assets=upstream_assets,
    )
    fingerprint = None
    if input_geometry_sha256:
        fingerprint = "sha256:" + hash_json(payload)
    return ComputationIdentity(payload=payload, fingerprint=fingerprint)


# ---------------------------------------------------------------------------
# level 6: asset
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class AssetIdentity:
    """One QC result: ``qc_<12 hex>`` derived from the job key and the attempt."""

    asset_id: str
    job_key: str
    attempt: int


def asset_identity(job_key: str, *, attempt: int = 1) -> AssetIdentity:
    """Build the asset level (verbatim from ``planning/assets.py::asset_id_for``).

    The attempt only enters the id when it is greater than one, exactly as
    before, so a first attempt keeps its historical id.
    """

    payload: dict[str, Any] = {"job_key": str(job_key)}
    if int(attempt) > 1:
        payload["attempt"] = int(attempt)
    return AssetIdentity(
        asset_id=stable_id("qc", payload),
        job_key=str(job_key),
        attempt=int(attempt),
    )
