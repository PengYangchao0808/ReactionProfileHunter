"""E -> P hand-off mapping (R3-1a S4).

``rph_e.mapping.rph_p_record`` converts verified ChemEx V2 reactions into the
frozen ``rph_p_record.v1`` P input and writes the E -> P bundle (literature
graph + observation evidence + P records). The white-listed ``PredictInput``
builder is R3-2's scope and is not part of this slice.
"""

from __future__ import annotations

from rph_e.mapping.rph_p_record import (
    ROLE_MAP,
    SCHEMA_RPH_P_RECORD,
    RphPRecordError,
    export_e_to_p_handoff,
    reaction_to_rph_p_record,
    validate_rph_p_record,
    write_rph_p_record,
)

__all__ = [
    "ROLE_MAP",
    "SCHEMA_RPH_P_RECORD",
    "RphPRecordError",
    "export_e_to_p_handoff",
    "reaction_to_rph_p_record",
    "validate_rph_p_record",
    "write_rph_p_record",
]
