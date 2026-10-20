"""Runtime discovery and immutable binding for the ThermoLib backend."""
from __future__ import annotations

import hashlib
import os
import platform
from pathlib import Path

from .core import OperatorError


class ThermoLibRuntime:
    """Locate bundled native assets without accepting paths from flow JSON."""

    def __init__(self, root: str | Path | None = None):
        # Runtime assets belong to the chemical module, not to an individual
        # flowsheet or to the repository root.
        default_root = Path(__file__).resolve().parents[1] / "thermolib_runtime"
        self.root = Path(root or default_root).resolve()
        self._property_digest: str | None = None

    @property
    def bin_dir(self) -> Path:
        return self.root / "assets" / "bin"

    def check_platform(self) -> None:
        if platform.system() != "Linux" or platform.machine() != "x86_64":
            raise RuntimeError("ThermoLib requires Linux x86_64 (use compatible WSL2 on Windows)")
        family, version = platform.libc_ver()
        try:
            version_tuple = tuple(int(part) for part in version.split(".")[:2])
        except ValueError as exc:
            raise RuntimeError(f"cannot determine glibc version: {family} {version}") from exc
        if family != "glibc" or version_tuple < (2, 34):
            raise RuntimeError(f"ThermoLib requires glibc >= 2.38; found {family} {version}")

    def solver_path(self) -> Path:
        path = self.bin_dir / "ipopt"
        if not path.is_file() or not os.access(path, os.X_OK):
            raise FileNotFoundError(f"bundled IPOPT missing or not executable: {path}")
        return path

    def configure_solver(self) -> Path:
        self.check_platform()
        path = self.solver_path()
        # The bundled IPOPT executable is not self-contained: it loads
        # libipoptamplinterface, MUMPS, BLAS/LAPACK and the ThermoLib
        # libraries from the same asset directory.  Keep the deployment
        # self-contained by adding that directory to the dynamic loader path
        # while preserving any caller-provided entries.
        os.environ["PATH"] = str(path.parent) + os.pathsep + os.environ.get("PATH", "")
        os.environ["LD_LIBRARY_PATH"] = (
            str(path.parent)
            + os.pathsep
            + os.environ.get("LD_LIBRARY_PATH", "")
        )
        try:
            from pyomo.common.fileutils import Executable
            Executable("ipopt").set_path(str(path))
        except ImportError as exc:
            raise RuntimeError("configuring bundled IPOPT requires pyomo") from exc
        return path

    def library_path(self, safe: bool = True) -> Path:
        name = "libThermoLibSafe.so" if safe else "libThermoLib.so"
        path = self.bin_dir / name
        if not path.is_file():
            raise FileNotFoundError(f"bundled ThermoLib library missing: {path}")
        return path

    def function_catalog_path(self) -> Path:
        path = self.root / "assets" / "properties" / "function_catalog.json"
        if not path.is_file():
            raise FileNotFoundError(f"ThermoLib function catalog missing: {path}")
        return path

    def bind_property_file(self, property_file: str | Path) -> Path:
        source = Path(property_file).resolve(strict=True)
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        if self._property_digest is not None and digest != self._property_digest:
            raise OperatorError("a ThermoLib process can bind only one immutable property file")
        self._property_digest = digest
        os.environ["THERMOLIB_PROPERTY_FILE"] = str(source)
        return source
