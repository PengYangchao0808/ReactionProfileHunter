# Synthetic feature-extraction fixtures (Agent F)

Everything in this directory is **synthetic** and exists only to exercise
`rph_features` without network, real QC binaries or real research data.

| File | Purpose |
|---|---|
| `fchk_snippet.fchk` | Minimal Gaussian fchk fragment: electron counts, Mulliken/CM5 charges and orbital energies (HOMO = -0.4 Eh, LUMO = 0.1 Eh). |
| `nbo_snippet.nbo` | Minimal NBO output fragment: Natural Population Analysis charges and a Wiberg bond index matrix. |

The pytest module `tests/test_v5_features.py` copies these files into
`tmp_path` and synthesises the fake `qc_asset.v1.json`, XYZ geometries,
refinement manifests and graph JSON around them.  No real workbook, SMILES,
yield or DOI ever enters this directory.
