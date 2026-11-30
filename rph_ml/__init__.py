"""V5 stage-1 training package (Agent T: labels, folds, OOF, coverage).

The package turns the nitrone ``[3+2]`` source workbook into the versioned
training assets described in ``docs/V5_STAGE1_IMPLEMENTATION_CONTRACT.md``
(section 3.4):

* :mod:`rph_ml.workbook` -- read-only workbook access with explicit expansion of
  the Excel-declared merged regions (anchor/original cell/number format kept);
* :mod:`rph_ml.labels` -- yield / dr / condition label normalization;
* :mod:`rph_ml.observations` -- the ``observations.parquet`` ledger;
* :mod:`rph_ml.folds` -- frozen outer/inner group folds (no substrate leakage);
* :mod:`rph_ml.features` -- design-matrix assembly from the F feature bundle;
* :mod:`rph_ml.baselines` -- B0-B3 baselines fitted per training fold;
* :mod:`rph_ml.selectivity` -- derived ``ln(A/B)`` targets and one-sided bounds;
* :mod:`rph_ml.metrics`, :mod:`rph_ml.oof`, :mod:`rph_ml.ablation`,
  :mod:`rph_ml.coverage`, :mod:`rph_ml.audit` -- evaluation and reporting;
* :mod:`rph_ml.api` -- the public ``import_workbook`` / ``fit_models`` /
  ``evaluate`` / ``coverage_report`` surface;
* :mod:`rph_ml.cli` -- ``rph-t`` command layer.

Only the standard exchange contracts (:mod:`rph_core.v5.contracts`) are shared
with the other V5 workstreams; this package never imports P/C/F code.
"""

from __future__ import annotations

from rph_ml.api import coverage_report, evaluate, fit_models, import_workbook
from rph_ml.version import __version__

__all__ = [
    "__version__",
    "coverage_report",
    "evaluate",
    "fit_models",
    "import_workbook",
]
