"""Tests for fixed-ID fixture selection and custom data directory handling."""

import pytest

from conftest import FIXED_ID_NAMES, _fixed_id_path, _select_fixed_id_dir


def test_selected_fixed_id_samples_are_stable_and_valid_paths(fixed_id_stl_paths):
    assert [path.stem for path in fixed_id_stl_paths] == list(FIXED_ID_NAMES)
    assert all(path.is_file() and path.suffix == ".stl" for path in fixed_id_stl_paths)


def test_extra_files_do_not_change_direct_fixed_id_lookup(tmp_path):
    for name in FIXED_ID_NAMES:
        (tmp_path / f"{name}.stl").write_text("solid model\nendsolid model\n")
    (tmp_path / "unrelated.stl").write_text("not selected")

    assert _fixed_id_path(tmp_path, "ORTPSS-001").name == "ORTPSS-001.stl"


def test_missing_fixed_id_has_actionable_error(tmp_path):
    with pytest.raises(pytest.UsageError, match="Missing fixed-ID STL sample"):
        _fixed_id_path(tmp_path, "ORTPSS-002")


def test_unknown_fixed_id_is_rejected(tmp_path):
    with pytest.raises(pytest.UsageError, match="Unknown fixed STL ID"):
        _fixed_id_path(tmp_path, "other")


def test_relative_custom_path_resolves_from_invocation_directory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    directory = tmp_path / "inputs"
    directory.mkdir()
    assert _select_fixed_id_dir("inputs", {}) == directory.resolve()


def test_environment_path_is_used_when_cli_path_is_absent(tmp_path):
    assert _select_fixed_id_dir(None, {"ORTPSS_FIXED_ID_DIR": str(tmp_path)}) == tmp_path.resolve()


def test_cli_path_takes_priority_over_environment(tmp_path):
    environment = {"ORTPSS_FIXED_ID_DIR": str(tmp_path / "environment")}
    assert _select_fixed_id_dir("数据 集", environment, invocation_dir=tmp_path) == tmp_path / "数据 集"


def test_invalid_data_locations_have_distinct_errors(tmp_path):
    with pytest.raises(pytest.UsageError, match="does not exist"):
        _fixed_id_path(tmp_path / "missing", "ORTPSS-001")

    file_path = tmp_path / "file.stl"
    file_path.touch()
    with pytest.raises(pytest.UsageError, match="not a directory"):
        _fixed_id_path(file_path, "ORTPSS-001")
