"""Shared deterministic, fixed-ID STL data for the test suite."""
from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Callable

import pytest

FIXED_ID_NAMES = ("ORTPSS-001", "ORTPSS-002")
_DEFAULT_FIXED_ID_DIR = Path(__file__).resolve().parent / "data" / "fixed_id"

# 遗留 preview/detail 测试：仍引用已移除的 PreviewStatus / DetailUpdated 契约，
# 收集或导入即报 ImportError。文件保留在原处以便日后恢复这些功能，
# 但默认不参与收集，避免拖垮全量套件。
collect_ignore = [
    "test_preview_queue.py",
    "test_viewport_detail.py",
    "test_viewport_preview_policy.py",
]


def pytest_configure() -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(autouse=True)
def deterministic_workbench_memory(monkeypatch):
    """Model tests can run independently of background pressure on the test host."""
    from service import service_manager
    from service.execution.one_shot_compute.model_memory_budget import GIB, MemorySample

    sample = MemorySample(32 * GIB, 24 * GIB, 30 * GIB, 40 * GIB, "test fixture")
    monkeypatch.setattr(service_manager, "sample_windows_memory", lambda: sample)


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("ortpss test data")
    group.addoption(
        "--fixed-id-dir",
        action="store",
        default=None,
        metavar="PATH",
        help="directory containing ORTPSS-001.stl and ORTPSS-002.stl",
    )


def _select_fixed_id_dir(
    cli_value: str | None, environ: Mapping[str, str] | None = None, *, invocation_dir: Path | None = None,
) -> Path:
    """Resolve a custom data directory or the repository's bundled fixtures."""
    environ = os.environ if environ is None else environ
    selected = cli_value or environ.get("ORTPSS_FIXED_ID_DIR")
    path = Path(selected).expanduser() if selected else _DEFAULT_FIXED_ID_DIR
    if selected and not path.is_absolute():
        path = (invocation_dir or Path.cwd()) / path
    return path.resolve()


def _fixed_id_path(directory: Path, model_id: str) -> Path:
    if model_id not in FIXED_ID_NAMES:
        allowed = ", ".join(FIXED_ID_NAMES)
        raise pytest.UsageError(f"Unknown fixed STL ID {model_id!r}; supported IDs: {allowed}.")
    if not directory.exists():
        raise pytest.UsageError(
            f"Fixed-ID STL data directory does not exist: {directory}. "
            "Pass --fixed-id-dir PATH or set ORTPSS_FIXED_ID_DIR."
        )
    if not directory.is_dir():
        raise pytest.UsageError(f"Fixed-ID STL data path is not a directory: {directory}")
    path = directory / f"{model_id}.stl"
    if not path.is_file():
        raise pytest.UsageError(
            f"Missing fixed-ID STL sample {path}. Expected both: "
            + ", ".join(f"{name}.stl" for name in FIXED_ID_NAMES)
        )
    return path


@pytest.fixture(scope="session")
def fixed_id_stl_dir(pytestconfig: pytest.Config) -> Path:
    """Directory selected by --fixed-id-dir, ORTPSS_FIXED_ID_DIR, or bundled data."""
    return _select_fixed_id_dir(
        pytestconfig.getoption("--fixed-id-dir"), invocation_dir=pytestconfig.invocation_params.dir,
    )


@pytest.fixture(scope="session")
def fixed_id_stl(fixed_id_stl_dir: Path) -> Callable[[str], Path]:
    """Resolve a supported model ID directly to its correspondingly named STL."""
    return lambda model_id: _fixed_id_path(fixed_id_stl_dir, model_id)


@pytest.fixture(scope="session")
def fixed_id_stl_paths(fixed_id_stl: Callable[[str], Path]) -> tuple[Path, ...]:
    """Resolve just the suite's named IDs in stable order; ignore extra STL files."""
    return tuple(fixed_id_stl(model_id) for model_id in FIXED_ID_NAMES)
