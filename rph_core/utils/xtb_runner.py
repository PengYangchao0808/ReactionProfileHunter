"""
XTB Runner Module
=================

Robust execution wrapper for GFN-xTB calculations.

Provides a clean interface for running XTB optimizations with support for:
- Multi-level executable path verification
- Constrained optimizations (bond length constraints)
- Solvent effects (ALPB model)
- Charge and spin state control
- Parallel execution with proper error handling

Author: QCcalc Team
Date: 2026-01-15
"""

import shutil
import subprocess
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from rph_core.utils.file_io import split_multixyz
from rph_core.utils.launch_guard import require_launch_permit
from rph_core.utils.log_manager import LoggerMixin
from rph_core.utils.data_types import QCResult, ScanResult, PathSearchResult


class XTBRunner(LoggerMixin):
    """
    GFN-xTB calculation executor with robust error handling.

    Features:
    - Automatic executable discovery (config -> PATH -> fallback paths)
    - Bond length constraint support
    - Solvent model integration (GFN2-ALPB)
    - Comprehensive logging and error reporting
    - Output validation with file size checks

    Example:
        >>> runner = XTBRunner(config)
        >>> result = runner.optimize(
        ...     structure=Path("input.xyz"),
        ...     constraints={"1 5": 2.1},
        ...     solvent="acetone",
        ...     charge=0,
        ...     uhf=0
        ... )
        >>> if result.success:
        ...     print(f"Energy: {result.energy}")
    """

    FALLBACK_PATHS = ["/opt/xtb/bin/xtb", "/usr/local/bin/xtb"]
    _ENERGY_VALUE_PATTERN = re.compile(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?")
    _ENERGY_LINE_PATTERNS = (
        re.compile(r"\*?\s*total\s+energy(?!\s+gain)\s*:?\s*([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)", re.IGNORECASE),
        re.compile(r"\benergy\s*[=:]\s*([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)", re.IGNORECASE),
        re.compile(r"\bscf\s+done\s*:\s*e\([^)]*\)\s*=\s*([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)", re.IGNORECASE),
    )

    def __init__(self, config: Dict[str, Any], work_dir: Optional[Path] = None):
        """
        Initialize XTB runner with configuration.

        Args:
            config: Configuration dictionary containing:
                - executables.xtb.path: Preferred xtb executable path
                - resources.nproc: Number of parallel cores
            work_dir: Working directory for calculations (optional)

        Raises:
            RuntimeError: If XTB executable cannot be found
        """
        self.config = config
        self.xtb_path = self._verify_executable()
        self._xtb_path = self.xtb_path

        if work_dir is None:
            self.work_dir = Path.cwd()
        else:
            self.work_dir = Path(work_dir)

        self.work_dir.mkdir(parents=True, exist_ok=True)

        self.logger.info(f"XTBRunner initialized: {self.xtb_path}")
        self.logger.debug(f"Working directory: {self.work_dir}")

    def _verify_executable(self) -> str:
        """
        Verify XTB executable location via unified resolver.

        Delegates to ``resource_utils.resolve_executable_config`` so that
        config → env → PATH → known_dirs fallback is consistent with
        CRESTInterface, GaussianInterface and the orchestrator discovery
        report.
        """
        from rph_core.utils.resource_utils import (
            resolve_executable_config,
            _KNOWN_DIRS,
            _ENV_VARS,
        )

        executables_cfg = self.config.get('executables', {}) or {}
        xtb_cfg = executables_cfg.get('xtb', {}) or {}
        if not isinstance(xtb_cfg, dict):
            xtb_cfg = {}

        configured_fallbacks = xtb_cfg.get('fallback_paths', [])
        if not isinstance(configured_fallbacks, list):
            configured_fallbacks = []

        module_dirs = _KNOWN_DIRS.get('xtb', [])
        known_dirs = list(configured_fallbacks) + [
            d for d in module_dirs if d not in configured_fallbacks
        ]

        exe_config = resolve_executable_config(
            self.config, 'xtb',
            env_vars=_ENV_VARS.get('xtb'),
            known_dirs=known_dirs,
            binary_names=['xtb'],
        )

        path = exe_config.get('path')
        if path:
            return str(path)

        error_msg = (
            "XTB executable not found. Searched locations:\n"
            f"  - Config path: {xtb_cfg.get('path')}\n"
            f"  - Environment vars: {_ENV_VARS.get('xtb')}\n"
            f"  - System PATH\n"
            f"  - Known dirs: {known_dirs}\n"
            "Please ensure XTB is installed and accessible."
        )
        self.logger.error(error_msg)
        raise RuntimeError(error_msg)

    def _get_timeout_seconds(self) -> Optional[float]:
        timeout_cfg = self.config.get('optimization_control', {}).get('timeout', {})
        if not timeout_cfg.get('enabled', False):
            return None
        timeout_value = timeout_cfg.get('default_seconds')
        if timeout_value is None:
            return None
        try:
            return float(timeout_value)
        except (TypeError, ValueError):
            self.logger.warning(f"Invalid timeout value for XTB optimize: {timeout_value}")
            return None

    def _write_constraint_input(
        self,
        constraints: Dict[str, float],
        force_constant: float = 1.0,
        keepaway_constraints: Optional[Dict[str, float]] = None
    ) -> Path:
        """
        Write XTB constraint file from dictionary.

        Converts bond length constraints to XTB $constrain block format.
        Supports both forming-bond constraints and keep-away constraints.

        Args:
            constraints: Dictionary with format {"atom1_idx atom2_idx": distance}
                        (e.g., {"1 5": 2.1, "10 15": 2.3})
            force_constant: Harmonic constraint force constant (default: 1.0)
            keepaway_constraints: Optional additional constraints to prevent
                                  unintended bond formation (same format)

        Returns:
            Path to constraint file

        Example:
            >>> constraints = {"1 5": 2.1, "10 15": 2.3}
            >>> constraint_file = self._write_constraint_input(constraints)
            >>> # Generates: $constrain ... distance: 1, 5, 2.100 ... $end
        """
        constraint_file = self.work_dir / "constraints.inp"

        with constraint_file.open('w') as f:
            f.write("$constrain\n")
            f.write(f"  force constant={force_constant:.3f}\n")

            # Write primary constraints (forming bonds)
            for atoms, distance in constraints.items():
                atom1, atom2 = map(int, atoms.split())
                f.write(f"  distance: {atom1}, {atom2}, {distance:.3f}\n")

            # Write keep-away constraints (to prevent unintended bonds)
            if keepaway_constraints:
                for atoms, distance in keepaway_constraints.items():
                    atom1, atom2 = map(int, atoms.split())
                    f.write(f"  distance: {atom1}, {atom2}, {distance:.3f}\n")

            f.write("$end\n")

        total_constraints = len(constraints) + (len(keepaway_constraints) if keepaway_constraints else 0)
        self.logger.debug(f"Wrote constraint file: {constraint_file} "
                         f"({len(constraints)} forming, "
                         f"{len(keepaway_constraints) if keepaway_constraints else 0} keep-away, "
                         f"force_constant={force_constant:.3f})")
        return constraint_file

    def _write_fix_input(self, frozen_indices: List[int]) -> Path:
        fix_file = self.work_dir / "xcontrol.inp"
        with fix_file.open('w') as f:
            f.write("$fix\n")
            atoms_str = ",".join(str(idx + 1) for idx in frozen_indices)
            f.write(f"   atoms: {atoms_str}\n")
            f.write("$end\n")
        self.logger.debug(f"Wrote $fix file: {fix_file} (atoms: {len(frozen_indices)})")
        return fix_file

    def optimize(
        self,
        structure: Path,
        constraints: Optional[Dict[str, float]] = None,
        frozen_indices: Optional[List[int]] = None,
        solvent: Optional[str] = None,
        charge: int = 0,
        uhf: int = 0,
        constraint_force_constant: float = 1.0,
        keepaway_constraints: Optional[Dict[str, float]] = None,
        *,
        timeout: Optional[float] = None,
        cycles: Optional[int] = None,
        opt_level: Optional[str] = None,
        method: str = "gfn2",
    ) -> QCResult:
        """
        Run XTB geometry optimization.

        ``method`` selects the Hamiltonian: the historical GFN2 default or
        ``gfnff`` (``--gff``) for the L4 ETKDG seed refinement.  GFN-FF has no
        2-xTB SCF and does not accept an ALPB solvent keyword here.

        Args:
            structure: Input XYZ file path
            constraints: Optional bond length constraints
                         Format: {"atom1_idx atom2_idx": distance}
            frozen_indices: Optional list of atom indices (0-based) to freeze
            solvent: Solvent name for ALPB model (e.g., "acetone")
            charge: Molecular charge (default: 0)
            uhf: Number of unpaired electrons (default: 0)
            constraint_force_constant: Force constant for constraints (default: 1.0)
            keepaway_constraints: Optional keep-away constraints to prevent
                                  unintended bond formation

        Returns:
            QCResult object with optimization results
        """
        # No external program may start without a qc launch permit (plan §11.1).
        require_launch_permit("utils.xtb_runner.XTBRunner.optimize", "qc")
        structure = Path(structure)
        if not structure.exists():
            return QCResult(
                success=False,
                error_message=f"XTB input structure not found: {structure}"
            )

        local_structure = self.work_dir / structure.name
        if local_structure.resolve() != structure.resolve():
            local_structure.write_text(structure.read_text())

        # Build XTB command
        method_key = str(method or "gfn2").strip().lower().replace("-", "").replace("_", "")
        is_gfnff = method_key in {"gfnff", "gff"}
        cmd = [self.xtb_path, local_structure.name, "--gff", "--opt"] if is_gfnff else [
            self.xtb_path,
            local_structure.name,
            "--opt",
        ]
        level = str(opt_level or "").strip().lower()
        if level and level != "normal":
            cmd.append(level)
        if cycles is not None:
            cmd.extend(["--cycles", str(max(1, int(cycles)))])

        # Add parallel processing parameter
        nproc = self.config.get('resources', {}).get('nproc', 1)
        if nproc == 1:
            self.logger.warning("Single-core optimization (nproc=1). "
                                "Consider increasing nproc for faster performance.")
        cmd.extend(["-P", str(nproc)])

        # Add electronic parameters
        cmd.extend(["--chrg", str(charge)])
        if uhf > 0:
            cmd.extend(["--uhf", str(uhf)])

        # Add solvent model (GFN-FF is gas-phase only in this path)
        if solvent and not is_gfnff:
            cmd.extend(["--gfn", "2", "--alpb", str(solvent)])
            self.logger.debug(f"Using solvent model: ALPB-{solvent}")

        # Add constraints if provided
        constraint_file = None
        if constraints or keepaway_constraints:
            constraint_file = self._write_constraint_input(
                constraints or {},
                force_constant=constraint_force_constant,
                keepaway_constraints=keepaway_constraints
            )
            cmd.extend(["--input", constraint_file.name])
            self.logger.debug(f"Applying constraints: {constraints}, keepaway: {keepaway_constraints}")

        if frozen_indices:
            fix_file = self._write_fix_input(frozen_indices)
            cmd.extend(["--input", fix_file.name])
            self.logger.debug(f"Freezing {len(frozen_indices)} atoms")

        self.logger.info(f"Running XTB optimization: {' '.join(cmd)}")

        try:
            # Execute XTB
            result = subprocess.run(
                cmd,
                cwd=self.work_dir,
                capture_output=True,
                text=True,
                check=True,
                timeout=float(timeout) if timeout is not None else self._get_timeout_seconds(),
            )
            (self.work_dir / "xtb.out").write_text(
                (result.stdout or "") + (("\n" + result.stderr) if result.stderr else ""),
                encoding="utf-8",
                errors="replace",
            )

            # Check for output file
            output_file = self.work_dir / "xtbopt.xyz"

            if not output_file.exists():
                return QCResult(
                    success=False,
                    error_message="Optimization completed but xtbopt.xyz not found"
                )

            # Check for empty file
            if output_file.stat().st_size == 0:
                return QCResult(
                    success=False,
                    error_message="xtbopt.xyz file is empty"
                )

            # Parse output for energy
            energy = self._parse_energy(output_file)

            self.logger.info(f"XTB optimization successful. Energy: {energy:.6f} Hartree")
            self.logger.debug(f"Output file: {output_file}")

            return QCResult(
                success=True,
                energy=energy,
                coordinates=output_file,
                converged=True,
                output_file=output_file
            )

        except subprocess.CalledProcessError as e:
            # Enhanced error logging
            error_msg = (
                f"XTB optimization failed with return code {e.returncode}\n"
                f"Command: {' '.join(e.cmd)}\n"
                f"STDERR:\n{e.stderr}\n"
                f"STDOUT (last 500 chars):\n{e.stdout[-500:] if len(e.stdout) > 500 else e.stdout}"
            )
            self.logger.error(error_msg)
            (self.work_dir / "xtb.out").write_text(
                (e.stdout or "") + (("\n" + e.stderr) if e.stderr else ""),
                encoding="utf-8",
                errors="replace",
            )

            return QCResult(
                success=False,
                error_message=f"XTB failed: {e.stderr}"
            )

    def single_point(
        self,
        structure: Path,
        *,
        solvent: Optional[str] = None,
        charge: int = 0,
        uhf: int = 0,
        gfn_level: int = 2,
        timeout: Optional[float] = None,
    ) -> QCResult:
        """Run one ``xtb --sp`` and parse the total energy."""

        # No external program may start without a qc launch permit (plan §11.1).
        require_launch_permit("utils.xtb_runner.XTBRunner.single_point", "qc")
        structure = Path(structure)
        if not structure.exists():
            return QCResult(
                success=False,
                error_message=f"XTB input structure not found: {structure}",
            )
        local_structure = self.work_dir / structure.name
        if local_structure.resolve() != structure.resolve():
            local_structure.write_text(structure.read_text())

        nproc = int(self.config.get("resources", {}).get("nproc", 1))
        cmd = [
            self.xtb_path,
            local_structure.name,
            "--sp",
            "--gfn",
            str(int(gfn_level)),
            "-P",
            str(nproc),
            "--chrg",
            str(int(charge)),
        ]
        if int(uhf) > 0:
            cmd.extend(["--uhf", str(int(uhf))])
        if solvent:
            cmd.extend(["--alpb", str(solvent)])

        log_path = self.work_dir / "xtb_sp.out"
        self.logger.info("Running XTB single point: %s", " ".join(cmd))
        try:
            result = subprocess.run(
                cmd,
                cwd=self.work_dir,
                capture_output=True,
                text=True,
                check=True,
                timeout=float(timeout) if timeout is not None else self._get_timeout_seconds(),
            )
        except subprocess.CalledProcessError as exc:
            log_path.write_text(
                (exc.stdout or "") + (("\n" + exc.stderr) if exc.stderr else ""),
                encoding="utf-8",
                errors="replace",
            )
            return QCResult(
                success=False,
                error_message=f"XTB single point failed: {exc.stderr}",
                output_file=log_path,
            )
        except subprocess.TimeoutExpired as exc:
            log_path.write_text(
                (exc.stdout or "") + (("\n" + exc.stderr) if exc.stderr else ""),
                encoding="utf-8",
                errors="replace",
            )
            return QCResult(
                success=False,
                error_message=f"XTB single point timed out after {timeout}s",
                output_file=log_path,
            )

        log_path.write_text(
            (result.stdout or "") + (("\n" + result.stderr) if result.stderr else ""),
            encoding="utf-8",
            errors="replace",
        )
        energy = None
        for line in (result.stdout or "").splitlines():
            energy = self._extract_energy_from_line(line)
            if energy is not None:
                break
        if energy is None:
            energy = self._parse_energy(log_path)
        return QCResult(
            success=energy is not None,
            energy=energy,
            output_file=log_path,
            error_message=None if energy is not None else "could not parse xtb --sp energy",
        )

    def hessian(
        self,
        structure: Path,
        solvent: Optional[str] = None,
        charge: int = 0,
        uhf: int = 0,
        gfn_level: int = 2,
    ) -> QCResult:
        """
        Run an XTB Hessian calculation and return vibrational frequencies.

        Executes ``xtb <xyz> --hess`` (no geometry relaxation) and parses
        frequencies from ``g98.out`` (primary) or ``vibspectrum`` (fallback).
        Imaginary modes appear as negative values.

        Returns:
            QCResult with ``frequencies`` (tuple of cm^-1 values) on success.
        """
        structure = Path(structure)
        if not structure.exists():
            return QCResult(
                success=False,
                error_message=f"XTB hessian input structure not found: {structure}"
            )

        local_structure = self.work_dir / structure.name
        if local_structure.resolve() != structure.resolve():
            local_structure.write_text(structure.read_text())

        cmd = [self.xtb_path, local_structure.name, "--hess"]
        nproc = self.config.get('resources', {}).get('nproc', 1)
        cmd.extend(["-P", str(nproc)])
        cmd.extend(["--chrg", str(charge)])
        if uhf > 0:
            cmd.extend(["--uhf", str(uhf)])
        if solvent:
            cmd.extend(["--gfn", str(int(gfn_level)), "--alpb", str(solvent)])
        elif int(gfn_level) != 2:
            cmd.extend(["--gfn", str(int(gfn_level))])

        hessian_log = self.work_dir / "xtb_hessian.log"
        self.logger.info("Running XTB hessian: %s", " ".join(cmd))

        try:
            self._run_command(cmd, log_file=hessian_log)
        except subprocess.CalledProcessError as e:
            return QCResult(
                success=False,
                error_message=f"XTB hessian failed: {e.stderr}",
                output_file=hessian_log,
            )

        frequencies = self._parse_g98_frequencies(self.work_dir / "g98.out")
        if not frequencies:
            frequencies = self._parse_vibspectrum_frequencies(self.work_dir / "vibspectrum")
        if not frequencies:
            return QCResult(
                success=False,
                error_message="XTB hessian finished but no frequencies parsed "
                              "(g98.out / vibspectrum missing or unreadable)",
                output_file=hessian_log,
            )

        energy = None
        try:
            for line in hessian_log.read_text(errors="replace").splitlines():
                energy = self._extract_energy_from_line(line)
                if energy is not None:
                    break
        except OSError:
            energy = None

        return QCResult(
            success=True,
            energy=energy,
            frequencies=tuple(frequencies),
            output_file=hessian_log,
        )

    def _parse_g98_frequencies(self, g98_file: Path) -> List[float]:
        """Parse frequencies from the Gaussian98-style mock output xTB writes."""
        frequencies: List[float] = []
        try:
            if not g98_file.is_file():
                return frequencies
            for line in g98_file.read_text(errors="replace").splitlines():
                if "Frequencies --" not in line:
                    continue
                for token in line.split("--", 1)[1].split():
                    try:
                        frequencies.append(float(token))
                    except ValueError:
                        continue
        except OSError as exc:
            self.logger.warning("Failed to parse %s: %s", g98_file, exc)
        return frequencies

    def _parse_vibspectrum_frequencies(self, vibspectrum_file: Path) -> List[float]:
        """Parse frequencies from the TurboMole-style ``vibspectrum`` file.

        Data rows hold: mode index, optional symmetry label, frequency (cm^-1),
        IR intensity. The first float after the integer mode index is the
        frequency (symmetry labels are non-numeric).
        """
        frequencies: List[float] = []
        try:
            if not vibspectrum_file.is_file():
                return frequencies
            for line in vibspectrum_file.read_text(errors="replace").splitlines():
                stripped = line.strip()
                if not stripped or stripped.startswith(("#", "$")):
                    continue
                tokens = stripped.split()
                if not tokens[0].isdigit():
                    continue
                for token in tokens[1:]:
                    try:
                        frequencies.append(float(token))
                        break
                    except ValueError:
                        continue
        except OSError as exc:
            self.logger.warning("Failed to parse %s: %s", vibspectrum_file, exc)
        return frequencies

    def _run_command(self, cmd: List[str], log_file: Optional[Path] = None) -> subprocess.CompletedProcess[str]:
        # No external program may start without a qc launch permit (plan §11.1).
        require_launch_permit("utils.xtb_runner.XTBRunner._run_command", "qc")
        try:
            result = subprocess.run(
                cmd,
                cwd=self.work_dir,
                capture_output=True,
                text=True,
                check=True
            )

            if log_file:
                log_file.write_text(result.stdout + ("\n" + result.stderr if result.stderr else ""))

            return result

        except subprocess.CalledProcessError as e:
            if log_file:
                stdout = e.stdout or ""
                stderr = e.stderr or ""
                log_file.write_text(stdout + ("\n" + stderr if stderr else ""))

            self.logger.error(
                "XTB command failed with return code %s: %s",
                e.returncode,
                " ".join(e.cmd) if isinstance(e.cmd, list) else str(e.cmd)
            )
            raise

    def run_scan(
        self,
        input_xyz: Path,
        constraints: Dict[str, float],
        scan_range: Tuple[float, float],
        scan_steps: int,
        scan_mode: str = "concerted",
        scan_force_constant: float = 1.0,
        solvent: Optional[str] = None,
        gfn_level: int = 2,
        etemp: Optional[float] = None,
        charge: int = 0,
        uhf: int = 0,
        fixed_constraints: Optional[Dict[str, float]] = None,
    ) -> ScanResult:
        input_xyz = Path(input_xyz)
        if not input_xyz.exists():
            self.logger.error("XTB scan input structure not found: %s", input_xyz)
            return ScanResult(success=False)

        local_structure = self.work_dir / input_xyz.name
        if local_structure.resolve() != input_xyz.resolve():
            local_structure.write_text(input_xyz.read_text())

        scan_input = self._write_scan_input(
            constraints=constraints,
            fixed_constraints=fixed_constraints,
            scan_range=scan_range,
            scan_steps=scan_steps,
            scan_mode=scan_mode,
            scan_force_constant=scan_force_constant,
        )

        cmd = [self._xtb_path, local_structure.name, "--opt", "--input", scan_input.name]

        nproc = self.config.get('resources', {}).get('nproc', 1)
        cmd.extend(["-P", str(nproc)])
        cmd.extend(["--chrg", str(charge)])
        if uhf > 0:
            cmd.extend(["--uhf", str(uhf)])

        if solvent:
            cmd.extend(["--gfn", str(int(gfn_level)), "--alpb", str(solvent)])
        elif gfn_level != 2:
            cmd.extend(["--gfn", str(int(gfn_level))])

        if etemp is not None:
            cmd.extend(["--etemp", str(float(etemp))])

        scan_log = self.work_dir / "xtb_scan.log"
        self.logger.info("Running XTB scan: %s", " ".join(cmd))

        try:
            self._run_command(cmd, log_file=scan_log)
            parsed = self._parse_scan_log(scan_log)

            if isinstance(parsed, ScanResult):
                if parsed.scan_log is None:
                    parsed.scan_log = scan_log
                return parsed

            if isinstance(parsed, dict):
                parsed.setdefault("scan_log", scan_log)
                return ScanResult(**parsed)

            self.logger.error("_parse_scan_log returned unsupported type: %s", type(parsed).__name__)
            return ScanResult(success=False, scan_log=scan_log)

        except subprocess.CalledProcessError:
            return ScanResult(success=False, scan_log=scan_log)

    def _parse_energy(self, output_file: Path) -> Optional[float]:
        """
        Parse total energy from XTB output (xyz or log).

        Two-pass strategy:
        1. Fast path — check line 2 for xyz comment-line energy
           (e.g. ``energy: -67.3747... xtb: 6.7.1``).
        2. Fallback — scan with ``_ENERGY_LINE_PATTERNS`` for log files
           where energy appears deep in stdout
           (e.g. ``:: total energy  -67.37476105 Eh ::``).

        Args:
            output_file: Path to xtbopt.xyz or xTB stdout log file.

        Returns:
            Energy in Hartree, or None if parsing fails.
        """
        try:
            lines = output_file.read_text().splitlines()

            # Fast path: XYZ comment line (line 2)
            if len(lines) >= 2:
                energy_match = re.search(r'-?\d+\.\d+', lines[1])
                if energy_match:
                    return float(energy_match.group())

            # Fallback: scan with explicit energy-line patterns
            for line in lines:
                for pattern in self._ENERGY_LINE_PATTERNS:
                    match = pattern.search(line)
                    if match is not None:
                        try:
                            return float(match.group(1))
                        except (TypeError, ValueError):
                            continue

        except Exception as e:
            self.logger.warning(f"Failed to parse energy from output: {e}")

        return None

    def _write_scan_input(
        self,
        constraints: Dict[str, float],
        scan_range: Tuple[float, float],
        scan_steps: int,
        scan_mode: str = "concerted",
        scan_force_constant: float = 1.0,
        fixed_constraints: Optional[Dict[str, float]] = None,
    ) -> Path:
        if not constraints:
            raise ValueError("scan constraints must not be empty")

        if scan_steps <= 0:
            raise ValueError(f"scan_steps must be positive, got {scan_steps}")

        if scan_force_constant <= 0:
            raise ValueError(f"scan_force_constant must be positive, got {scan_force_constant}")

        mode = scan_mode.strip().lower()
        if mode not in {"concerted", "sequential"}:
            raise ValueError(f"unsupported scan mode: {scan_mode}")

        start, end = scan_range
        maxcycle = self.config.get("optimization_control", {}).get("max_cycles", 100)
        scan_file = self.work_dir / "scan.inp"

        parsed_constraints: List[Tuple[int, int, float]] = []
        for atoms, distance in constraints.items():
            atom1_raw, atom2_raw = map(int, atoms.split())
            atom1 = atom1_raw + 1
            atom2 = atom2_raw + 1
            parsed_constraints.append((atom1, atom2, distance))
        parsed_fixed_constraints: List[Tuple[int, int, float]] = []
        for atoms, distance in (fixed_constraints or {}).items():
            atom1_raw, atom2_raw = map(int, atoms.split())
            atom1 = atom1_raw + 1
            atom2 = atom2_raw + 1
            parsed_fixed_constraints.append((atom1, atom2, float(distance)))

        with scan_file.open("w") as f:
            f.write("$constrain\n")
            f.write(f"  force constant={scan_force_constant:.3f}\n")
            for atom1, atom2, distance in parsed_constraints:
                f.write(f"  distance: {atom1}, {atom2}, {distance:.3f}\n")
            for atom1, atom2, distance in parsed_fixed_constraints:
                f.write(f"  distance: {atom1}, {atom2}, {distance:.3f}\n")

            f.write("$scan\n")
            f.write(f"  mode={mode}\n")
            for idx in range(1, len(parsed_constraints) + 1):
                f.write(f"  {idx}: {start:.3f}, {end:.3f}, {scan_steps}\n")

            f.write("$opt\n")
            f.write(f"  maxcycle={maxcycle}\n")
            f.write("$end\n")

        self.logger.debug(
            "Wrote scan input file: %s (scan_constraints=%d, fixed_constraints=%d, mode=%s, steps=%d)",
            scan_file,
            len(parsed_constraints),
            len(parsed_fixed_constraints),
            mode,
            scan_steps,
        )
        return scan_file

    def _parse_scan_log(self, scan_log: Path) -> ScanResult:
        primary_log = Path(scan_log)
        xtbscan_log = primary_log.parent / "xtbscan.log"
        candidate_logs: List[Path] = [xtbscan_log, primary_log]

        parsed_candidates: List[Tuple[Path, List[float], List[List[str]]]] = []
        checked_logs: List[str] = []

        for candidate in candidate_logs:
            if candidate in [item[0] for item in parsed_candidates]:
                continue

            checked_logs.append(str(candidate))
            if not candidate.exists() or not candidate.is_file() or candidate.stat().st_size == 0:
                continue

            parsed_payload = self._parse_scan_frames(candidate)
            if parsed_payload is None:
                continue

            energies, frames = parsed_payload
            parsed_candidates.append((candidate, energies, frames))

        if not parsed_candidates:
            self.logger.error("No readable scan log found. Checked: %s", [str(p) for p in candidate_logs])
            return ScanResult(success=False, scan_log=Path(scan_log))

        log_path, energies, frames = max(parsed_candidates, key=lambda item: len(item[1]))

        if len(parsed_candidates) > 1:
            details = ", ".join(f"{item[0].name}:{len(item[1])}" for item in parsed_candidates)
            self.logger.info(
                "Multiple scan logs parsed (%s). Selected %s with %d points",
                details,
                log_path.name,
                len(energies),
            )
        elif checked_logs and log_path.name != Path(checked_logs[0]).name:
            self.logger.info(
                "Selected fallback scan log %s (parsed points=%d)",
                log_path.name,
                len(energies),
            )

        max_energy_index = max(range(len(energies)), key=energies.__getitem__)
        ts_guess_xyz = self.work_dir / "xtb_scan_ts_guess.xyz"
        frame_dir = self.work_dir / "scan_frames"
        frame_dir.mkdir(parents=True, exist_ok=True)
        frame_paths: List[Path] = []

        for idx, frame_lines in enumerate(frames):
            frame_path = frame_dir / f"frame_{idx:03d}.xyz"
            frame_path.write_text("\n".join(frame_lines) + "\n")
            frame_paths.append(frame_path)

        try:
            _ = ts_guess_xyz.write_text("\n".join(frames[max_energy_index]) + "\n")
        except Exception as exc:
            self.logger.error("Parsed scan but failed to write TS guess xyz: %s", exc)
            return ScanResult(
                success=False,
                energies=energies,
                geometries=frame_paths,
                max_energy_index=max_energy_index,
                scan_log=log_path,
            )

        self.logger.info(
            "Parsed %d scan points from %s; max energy index=%d, energy=%.8f",
            len(energies),
            log_path,
            max_energy_index,
            energies[max_energy_index],
        )
        return ScanResult(
            success=True,
            energies=energies,
            geometries=frame_paths,
            max_energy_index=max_energy_index,
            ts_guess_xyz=ts_guess_xyz,
            scan_log=log_path,
        )

    def _parse_scan_frames(self, log_path: Path) -> Optional[Tuple[List[float], List[List[str]]]]:
        try:
            lines = log_path.read_text(errors="replace").splitlines()
        except Exception as exc:
            self.logger.error("Failed to read scan log %s: %s", log_path, exc)
            return None

        energies: List[float] = []
        frames: List[List[str]] = []

        i = 0
        total_lines = len(lines)
        while i < total_lines:
            raw_line = lines[i].strip()
            if not raw_line:
                i += 1
                continue

            try:
                atom_count = int(raw_line)
            except ValueError:
                i += 1
                continue

            frame_end = i + 2 + atom_count
            if atom_count <= 0 or frame_end > total_lines:
                self.logger.warning(
                    "Skip malformed frame at line %d in %s (atom_count=%s)",
                    i + 1,
                    log_path,
                    atom_count,
                )
                i += 1
                continue

            comment_line = lines[i + 1]
            energy = self._extract_energy_from_line(comment_line)
            if energy is None:
                energy = self._find_nearby_energy(lines=lines, frame_start_index=i)

            if energy is None:
                self.logger.warning(
                    "Cannot parse energy for frame at line %d in %s, frame skipped",
                    i + 1,
                    log_path,
                )
                i = frame_end
                continue

            energies.append(energy)
            frame_lines = [lines[i], lines[i + 1]] + lines[i + 2:frame_end]
            frames.append(frame_lines)
            i = frame_end

        if not energies:
            self.logger.warning("No valid scan frame with energy parsed from %s", log_path)
            return None

        return energies, frames

    def _extract_energy_from_line(self, line: str) -> Optional[float]:
        for pattern in self._ENERGY_LINE_PATTERNS:
            match = pattern.search(line)
            if match is None:
                continue
            try:
                return float(match.group(1))
            except (TypeError, ValueError):
                continue

        lowered_line = line.lower()
        skip_markers = ("energy gain", "kcal/mol", "kw/mol")
        if any(marker in lowered_line for marker in skip_markers):
            return None

        preferred_tokens = ("scf", "done", "energy", "e=", "e(")
        if not any(token in lowered_line for token in preferred_tokens):
            return None

        tokens = self._ENERGY_VALUE_PATTERN.findall(line)
        if not tokens:
            return None

        try:
            return float(tokens[-1])
        except ValueError:
            return None

    def _find_nearby_energy(self, lines: List[str], frame_start_index: int, lookback: int = 120) -> Optional[float]:
        start = max(0, frame_start_index - lookback)
        for idx in range(frame_start_index - 1, start - 1, -1):
            energy = self._extract_energy_from_line(lines[idx])
            if energy is not None:
                return energy
        return None

    def run_path(
        self,
        start_xyz: Path,
        end_xyz: Path,
        nrun: int = 1,
        npoint: int = 25,
        anopt: int = 10,
        kpush: float = 0.003,
        kpull: float = -0.015,
        ppull: float = 0.05,
        alp: float = 1.2,
        gfn_level: int = 2,
        solvent: Optional[str] = None,
        charge: int = 0,
        uhf: int = 0,
        etemp: Optional[float] = None,
    ) -> PathSearchResult:
        start_xyz = Path(start_xyz)
        end_xyz = Path(end_xyz)
        if not start_xyz.exists():
            return PathSearchResult(success=False, error_message=f"start_xyz not found: {start_xyz}")
        if not end_xyz.exists():
            return PathSearchResult(success=False, error_message=f"end_xyz not found: {end_xyz}")

        local_start = self.work_dir / start_xyz.name
        local_end = self.work_dir / end_xyz.name
        if local_start.resolve() != start_xyz.resolve():
            local_start.write_text(start_xyz.read_text())
        if local_end.resolve() != end_xyz.resolve():
            local_end.write_text(end_xyz.read_text())

        path_input = self.work_dir / "path.inp"
        with path_input.open("w") as f:
            f.write("$path\n")
            f.write(f"   nrun={nrun}\n")
            f.write(f"   npoint={npoint}\n")
            f.write(f"   anopt={anopt}\n")
            f.write(f"   kpush={kpush}\n")
            f.write(f"   kpull={kpull}\n")
            f.write(f"   ppull={ppull}\n")
            f.write(f"   alp={alp}\n")
            f.write("$end\n")

        cmd = [self._xtb_path, local_start.name, "--path", local_end.name, "--input", path_input.name]
        nproc = self.config.get("resources", {}).get("nproc", 1)
        cmd.extend(["-P", str(nproc)])
        cmd.extend(["--chrg", str(charge)])
        if uhf > 0:
            cmd.extend(["--uhf", str(uhf)])
        if solvent:
            cmd.extend(["--gfn", str(gfn_level), "--alpb", str(solvent)])
        elif gfn_level != 2:
            cmd.extend(["--gfn", str(gfn_level)])
        if etemp is not None:
            cmd.extend(["--etemp", str(etemp)])

        path_log = self.work_dir / "xtb_path.log"
        self.logger.info("Running xTB path search: %s", " ".join(cmd))

        try:
            self._run_command(cmd, log_file=path_log)
            parsed = self._parse_path_log(path_log)

            # 读取最终 refined 路径 xtbpath.xyz，拆分为单帧文件
            # 参考: xTB path 输出中 xtbpath.xyz 是经过 refinement 的最终路径，
            # 而 xtbpath_N.xyz 是不同 trial bias 下的完整 trial path（multi-XYZ）。
            # 详见 docs/WSL_TEST_PLAN_V4.md 或 xTB 官方文档。
            final_path = self.work_dir / "xtbpath.xyz"
            if final_path.exists():
                frames_dir = self.work_dir / "path_frames"
                path_xyz_files = split_multixyz(final_path, frames_dir, prefix="path_frame")
            else:
                # fallback: 无 xtbpath.xyz 时使用 xtbpath_0.xyz (pre-refinement 路径)
                fallback_path = self.work_dir / "xtbpath_0.xyz"
                if fallback_path.exists():
                    frames_dir = self.work_dir / "path_frames"
                    path_xyz_files = split_multixyz(fallback_path, frames_dir, prefix="path_frame")
                else:
                    path_xyz_files = []

            if not path_xyz_files:
                return PathSearchResult(
                    success=False,
                    path_xyz_files=path_xyz_files,
                    path_log=path_log,
                    error_message="xtbpath.xyz contains zero frames or is missing",
                )

            # 验证帧数合理性
            npath = parsed.get("reported_path_npoints", 0)
            if npath > 0 and abs(len(path_xyz_files) - npath) > 3:
                self.logger.warning(
                    "xTB PATH frame count mismatch: %d frames in xtbpath.xyz vs %d reported by xTB",
                    len(path_xyz_files), npath,
                )

            # TS guess: xtbpath_ts.xyz 是 xTB 从最终路径最高能点单独提取的结构
            ts_guess_path = self.work_dir / "xtbpath_ts.xyz"
            if not ts_guess_path.exists():
                return PathSearchResult(
                    success=False,
                    path_xyz_files=path_xyz_files,
                    path_log=path_log,
                    error_message="xtbpath_ts.xyz not found in output",
                )

            return PathSearchResult(
                success=True,
                path_xyz_files=path_xyz_files,
                ts_guess_xyz=ts_guess_path,
                path_log=path_log,
                barrier_forward_kcal=parsed.get("barrier_forward_kcal"),
                barrier_backward_kcal=parsed.get("barrier_backward_kcal"),
                reaction_energy_kcal=parsed.get("reaction_energy_kcal"),
                estimated_ts_point=parsed.get("estimated_ts_point"),
                gradient_norm_at_ts=parsed.get("gradient_norm_at_ts"),
            )

        except Exception as e:
            self.logger.error("xTB path search failed: %s", e)
            return PathSearchResult(success=False, error_message=str(e))

    def _parse_path_log(self, log_path: Path) -> Dict[str, Any]:
        result: Dict[str, Any] = {}
        if not log_path.exists():
            return result

        content = log_path.read_text(errors="replace")

        barrier_fw_match = re.search(r"forward\s+barrier.*?:\s*([-+]?\d*\.?\d+)", content, re.IGNORECASE)
        if barrier_fw_match:
            result["barrier_forward_kcal"] = float(barrier_fw_match.group(1))

        barrier_bw_match = re.search(r"backward\s+barrier.*?:\s*([-+]?\d*\.?\d+)", content, re.IGNORECASE)
        if barrier_bw_match:
            result["barrier_backward_kcal"] = float(barrier_bw_match.group(1))

        rxn_energy_match = re.search(r"reaction\s+energy.*?:\s*([-+]?\d*\.?\d+)", content, re.IGNORECASE)
        if rxn_energy_match:
            result["reaction_energy_kcal"] = float(rxn_energy_match.group(1))

        ts_point_match = re.search(
            r"norm\(g\)\s+at\s+est\.?\s*TS.*?point:\s*[.\d]+\s+(\d+)",
            content, re.IGNORECASE,
        )
        if ts_point_match:
            # xTB reports 1-based point number; convert to 0-based index
            xtb_point_1based = int(ts_point_match.group(1))
            result["estimated_ts_point"] = xtb_point_1based - 1

        grad_norm_match = re.search(
            r"norm\(g\)\s+at\s+est\.?\s*TS.*?:\s*([-+]?\d*\.?\d+(?:[EeDd][+-]?\d+)?)",
            content, re.IGNORECASE,
        )
        if grad_norm_match:
            result["gradient_norm_at_ts"] = float(
                grad_norm_match.group(1).replace("D", "E").replace("d", "e")
            )

        return result
