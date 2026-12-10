# pyGSM host install (V5 `path_scan`)

The V5 product-driven reverse SE-GSM backend is installed **outside** the repo
`.venv`, in a dedicated environment, so pyGSM's old numpy/setuptools pins cannot
perturb ORCA/CREST/xTB jobs.

| Item | Value |
|---|---|
| python env | `/home/xieningke/RPH/.v5_local/tools/pygsm-venv` |
| pyGSM checkout | `/home/xieningke/RPH/.v5_local/tools/pyGSM` (ZimmermanGroup/pyGSM @ `1b4d5a5`) |
| entry point | `/home/xieningke/RPH/.v5_local/tools/pygsm-venv/bin/gsm` |
| config | `executables.gsm.path` in `config/defaults.yaml` |

The environment is local, not committed: a fresh clone must reinstall it.

## Install

```bash
cd /home/xieningke/RPH
git clone --depth 1 https://github.com/ZimmermanGroup/pyGSM.git .v5_local/tools/pyGSM
python3.11 -m venv .v5_local/tools/pygsm-venv
PIP_CACHE_DIR=$PWD/.v5_local/tools/pip-cache \
  .v5_local/tools/pygsm-venv/bin/pip install -i https://pypi.tuna.tsinghua.edu.cn/simple \
  numpy scipy matplotlib networkx six typing-extensions xtb
# pyGSM imports pkg_resources (removed in setuptools>=81) and calls
# ndarray.tostring() (removed in numpy>=2).  Pin both:
PIP_CACHE_DIR=$PWD/.v5_local/tools/pip-cache \
  .v5_local/tools/pygsm-venv/bin/pip install "numpy<2" "setuptools<81"
PIP_CACHE_DIR=$PWD/.v5_local/tools/pip-cache \
  .v5_local/tools/pygsm-venv/bin/pip install -e .v5_local/tools/pyGSM --no-deps --no-build-isolation
```

`xtb` comes from the PyPI wheel (22.1) and bundles the xTB library; no external
`xtb` binary is needed by this backend.

## pyGSM invocation details that the adapter fixes

- `-xyz_output_format multixyz` is required. pyGSM's default writer is
  **Molden even for `*.xyz` filenames**; without this flag `opt_converged_000.xyz`
  starts with `[Molden Format]` and cannot be parsed as a path.
- `-reactant_geom_fixed` fixes the single-ended starting structure (the product
  for the reverse search); driving coordinates are 1-based XYZ indices.
- `setuptools<81` restores `pkg_resources`; `numpy<2` restores `ndarray.tostring()`.
- The child process gets `LD_LIBRARY_PATH` from `executables.gsm.ld_library_path`
  only; the adapter never mutates the batch process environment.

## Real acceptance evidence

Run on 2026-12-09, through the repo adapter
`rph_core.utils.gsm_interface.run_reverse_se_gsm`:

- system: cyclopropane product, reverse `BREAK 1 3`;
- result: `status=complete`, 7 path nodes, 23.7 s, drive progress
  1.50 -> 2.49 A, `TSnode_0.xyz` written, `validated_ts=false`.

Then through `rph_core.v5.planning.executor.RealExecutor` on the L2 fixture
(`path_scan`, 15-atom C4H9NO product):

- result: `done`, 32.8 s, six path frames, two `BREAK` drives progressed
  1.51 -> 3.54 A and 1.43 -> 3.07 A, `ts_seed.xyz` published.

Artifacts are under `.v5_local/gsm_real_test/` (gitignored).

## After install

```bash
# resolution is now silent (no gsm_unavailable warning)
rph-c plan --graph graph.json --level L2 --out plan_L2

# re-key an old L2 edge that fell back to PEB, without recomputing minima/SP
rph-c plan --graph graph.json --level L2 --out plan_L2 --recompute search
```

The `path_scan` job remains a **candidate generator**: `TSnode_0.xyz` is
`validated_ts=false` until the subsequent OptTS/Freq accepts it.
