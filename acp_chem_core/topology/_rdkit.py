"""The single place where ``rdkit`` is imported.

Every RDKit-dependent function of this kernel lives under
``acp_chem_core.topology`` and obtains RDKit from here; no other module of the
distribution writes ``import rdkit``.  Without the ``topology`` extra
installed, importing this module raises ``ModuleNotFoundError`` and the
numpy-only base keeps working.
"""

from rdkit import Chem  # noqa: F401  (re-exported to the topology modules)
from rdkit.Chem import AllChem, rdMolAlign, rdMolDescriptors  # noqa: F401
from rdkit.Geometry import Point3D  # noqa: F401

__all__ = ["AllChem", "Chem", "Point3D", "rdMolAlign", "rdMolDescriptors"]
