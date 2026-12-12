"""RDKit-dependent functions: canonical SMILES, stereo perception, embedding,
species-from-SMILES and the canonical <-> source atom-order step.

Importing this package does **not** import RDKit; each submodule does::

    from acp_chem_core.topology import species, embedding   # needs the `topology` extra

Nothing in the numpy-only base may import anything from here.
"""

__all__ = ["embedding", "species"]
