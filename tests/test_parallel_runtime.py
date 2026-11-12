"""Regression checks for CPU budgeting and the STL/PCA math path."""

from pathlib import Path
import os
import subprocess
import sys
from threading import Barrier, current_thread
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from core.runtime_cpu import available_cpu_count
from interaction.input.input_interactor import InputInteractor
from main import _check_blas, _configure_native_threads
from service.execution.one_shot_compute.pca_lib import compute_pca
from service.execution.thread_processor import ThreadProcessor


def test_default_workers_use_available_cpus_and_can_run_more_than_four(monkeypatch):
    monkeypatch.setattr("service.execution.thread_processor.available_cpu_count", lambda: 16)
    pool = ThreadProcessor()
    assert pool.max_workers == 16
    barrier = Barrier(pool.max_workers)

    def run():
        barrier.wait(timeout=5)
        return current_thread().name

    pool.start()
    try:
        jobs = [pool.submit(run) for _ in range(pool.max_workers)]
        assert len({job.result(timeout=6) for job in jobs}) == 16
    finally:
        pool.stop()
    assert ThreadProcessor(max_workers=3).max_workers == 3


def test_cpu_count_uses_process_budget(monkeypatch):
    monkeypatch.setattr(os, "process_cpu_count", lambda: 3, raising=False)
    assert available_cpu_count() == 3


def test_blas_probe_retains_failure_details(monkeypatch):
    monkeypatch.setattr(
        subprocess, "run",
        lambda command, **kwargs: subprocess.CompletedProcess(
            command, 7, stdout=b"", stderr=b"MKL dependency load failed",
        ),
    )
    with pytest.raises(RuntimeError) as caught:
        _check_blas()
    assert "退出码 7" in str(caught.value)
    assert sys.executable in str(caught.value)
    assert "MKL dependency load failed" in str(caught.value)


def test_native_thread_budget_and_overrides(monkeypatch):
    for setting in (
        "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "BLIS_NUM_THREADS",
        "OMP_NUM_THREADS", "VTK_SMP_MAX_THREADS",
    ):
        monkeypatch.delenv(setting, raising=False)
    monkeypatch.setenv("MKL_NUM_THREADS", "3")
    _configure_native_threads(8, 8, None)
    assert os.environ["OPENBLAS_NUM_THREADS"] == "1"
    assert os.environ["MKL_NUM_THREADS"] == "3"
    assert os.environ["VTK_SMP_MAX_THREADS"] == "8"
    _configure_native_threads(8, 4, 2)
    assert os.environ["OPENBLAS_NUM_THREADS"] == os.environ["MKL_NUM_THREADS"] == "2"


def test_batch_file_open_has_unique_low_frequency_request_ids(monkeypatch):
    monkeypatch.setattr("interaction.input.input_interactor.time.monotonic_ns", lambda: 100)
    received = []
    interactor = InputInteractor(sink=lambda signal: received.append(signal) or True)
    for index in range(16):
        assert interactor.handle_file_open(f"part-{index}.stl", file_type="stl")
    assert len(received) == len({signal["task_id"] for signal in received}) == 16


def test_pca_covariance_matches_previous_kernel_with_large_coordinates():
    import numpy as np

    vertices = np.random.default_rng(77).normal(size=(2000, 3)) * [1, 2, 5] + 1e12
    pca = compute_pca(SimpleNamespace(vertices=vertices))
    axes = np.asarray(pca["axes"])
    covariance = axes.T @ np.diag(pca["values"]) @ axes
    np.testing.assert_allclose(pca["center"], vertices.mean(axis=0), rtol=0, atol=0)
    np.testing.assert_allclose(covariance, np.cov((vertices - vertices.mean(axis=0)).T), atol=1e-12)


def test_pca_large_path_matches_small_path(monkeypatch):
    import numpy as np
    from service.execution.one_shot_compute import pca_lib

    vertices = np.random.default_rng(8).normal(size=(1000, 3)) * [2, 3, 5] + 1e9
    mesh = SimpleNamespace(vertices=vertices)
    expected = compute_pca(mesh)
    monkeypatch.setattr(pca_lib, "_CHUNKED_PCA_VERTEX_THRESHOLD", 10)
    monkeypatch.setattr(pca_lib, "_PCA_CHUNK_SIZE", 137)
    actual = compute_pca(mesh)
    np.testing.assert_allclose(actual["center"], expected["center"], rtol=0, atol=1e-5)
    np.testing.assert_allclose(actual["values"], expected["values"], rtol=1e-7)
    np.testing.assert_allclose(np.abs(actual["axes"]), np.abs(expected["axes"]), atol=1e-7)
