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
* :mod:`rph_ml.admission` -- rule-A6 ``admission_report.v1``: real training only
  uses verified labels and real, integrity-verified feature provenance, and the
  F-2 input digests make stale OOF/fold reuse a hard error;
* :mod:`rph_ml.api` -- the public ``import_workbook`` / ``fit_models`` /
  ``evaluate`` / ``coverage_report`` surface;
* :mod:`rph_ml.cli` -- ``rph-t`` command layer.

The package reads the F-owned exchange artifacts (``features.v1.json`` +
``feature_provenance.v1.json``) and never imports P/C execution code; the only
shared contracts are :mod:`rph_core.v5.contracts` and the additive F artifacts.
"""

from __future__ import annotations

from rph_ml.admission import (
    DEFAULT_TRAINING_MODE,
    TRAINING_MODES,
    build_admission_report,
)
from rph_ml.api import coverage_report, evaluate, fit_models, import_workbook
from rph_ml.version import __version__

__all__ = [
    "DEFAULT_TRAINING_MODE",
    "TRAINING_MODES",
    "__version__",
    "build_admission_report",
    "coverage_report",
    "evaluate",
    "fit_models",
    "import_workbook",
]
