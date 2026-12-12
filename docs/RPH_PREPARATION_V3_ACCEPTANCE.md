# RPH-Preparation V3 acceptance

## Checkout and execution boundaries

The implementation is in the existing RPH worktree `rph-p/minimal-v1` at base
`0689c7c`. This worktree already contained ACV contracts, Tier 0 kernels, and the
Service implementation as local changes. Preparation uses the existing canonical
contract and topology packages. The standalone distribution ships the same
Preparation source and installs shared kernels as dependencies.

The ACP integration worktree is a separate protected checkout. The ACV patch was
generated against the files in its active working tree and passed an application
check against that snapshot. Its renderer reuses the existing RPH workbench and
ELK. The scoped Service projection publishes the new graph and depicts canonical
atom IDs without writing scientific state during a read.

## Verified

| Surface | Evidence |
| --- | --- |
| Independent CLI | Three wheels installed in an isolated Windows Python 3.12 environment with an empty working directory. `capabilities`, `run`, `verify` and dependency checks passed. The environment contained RDKit 2026.09.3, NetworkX 3.3 and Pydantic 2.14.4. |
| Contracts | JSON Schema is authoritative. Python and TypeScript bindings regenerate byte-for-byte. Compatibility vectors and the existing contract suite passed. |
| Preparation | Explicit atoms, isotope-preserving replay, stoichiometry, exact stereo-aware equivalence, coverage bounds, Petri witnesses, reference groups, observation isolation and checksummed CLI artifacts. |
| RPH Service | Real Service commands published, imported and reread immutable graphs. Mixed batches recovered an interrupted row, and proposal replay exposed only newly generated intent IDs. |
| ComputePort | Three published real-substrate graphs each submitted one selected declared-inventory `species_minimum` as an L3 dry run. All three returned complete, collected six artifact references and resumed with zero re-executed jobs. Evidence is synthetic. |
| ACV | 28 workbench, 112 network and 72 other frontend tests passed. An in-process E-to-ACV exercise rendered a published graph using the authenticated route callables, actual RDKit atom coordinates and the existing ELK dependency. |
| ElectronFlow adapters | Synthetic SN2 verifies agreement between native Bookkeeper single-electron arrows, FlowER net matrix edits and the explicit-atom replay validator. |

## Chemistry evidence

| Input set | Result at Preparation |
| --- | --- |
| 19 archived Phobol nitrone records | 10 produced candidates, 9 returned partial. A separate audit used 11 previously verified direct inputs and matched product connectivity for all 11. Exact recorded partial stereo compatibility was 7/11 in that audit. The two audits used different intake paths. |
| 12 archived [4+3] exports | 12 returned partial. The exports omit a structured explicit oxidant and contain no declared charge-separated active oxyallyl species. |
| 20 published [4+3] entries with declared DMDO | 20 balanced product-connectivity matches, from 17 furan and 3 diene entries. Seven matched the recorded stereograph. The other 13 require a pre-existing stereocenter left unspecified in the input. |
| Nitrone condensation followed by [3+2] | The reported Meng case produced both observed product connectivities and explicit water. |

All 52 checked graphs passed chemical graph validation, including partial graph
records. Direct nitrone, condensation and DMDO activation each passed the Service
E→P publication and restart readback with reviewed-envelope test records. The
source benchmark data and historical QC results stay in their existing data
locations. Literature sources for the normalized DMDO and condensation examples
are linked below. [Xiong et al.](https://doi.org/10.1021/ja030416n) [Meng et al.](https://doi.org/10.1002/ejoc.200801211)

## Release gates still open

- **M0** requires locally verifying SynKit wheel behavior for explicit H,
  stereochemistry and graph replay. Package download failed in the current
  network environment. The current covalent rewrite backend is RDKit.
  [SynKit](https://github.com/TieuLongPhan/SynKit)
- **M1** has targeted golden checks and historical connectivity comparisons.
  Comprehensive stereochemical recall, additional stepwise pathways, complex
  coordination, resonance proof coverage and physical search equivalence remain
  beyond the current rule set.
- **M2** has Service E→P publication, selected declared-inventory minimum
  dry runs through ComputePort, and ACV snapshot-side acceptance. V2 TS
  intent admission, real execution and protected ACP checkout deployment
  remain open.
- **M3** has result normalizers and deterministic proposal replay. Available
  local weights and actual official inference remain unverified. The documented
  aromatic Bookkeeper example requires a supported explicitly localized Lewis
  state before replay. [FlowER 2.0.0](https://github.com/FongMunHong/FlowER/tree/2.0.0) [Bookkeeper](https://github.com/scaoyx/bookkeeper)
- **M4** requires real C evidence through F/M, included failed physical attempts,
  and retirement of the old P graph consumers. Historical CLI arguments remain
  available in the full RPH checkout until those consumers migrate.
