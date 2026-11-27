from src.service.execution.one_shot_compute.model_memory_budget import (
    FALLBACK, GIB, MIB, MemorySample, _MEMORYSTATUSEX, display_size,
    evaluate_budget, sample_windows_memory,
)


def test_full_sample_uses_live_headroom_and_history_cap():
    sample = MemorySample(32 * GIB, 18 * GIB, 20 * GIB, 40 * GIB, "now", valid_fields=("T", "A", "K"))
    result = evaluate_budget(sample, retained_bytes=2 * GIB, added_bytes=6 * GIB,
                             retained_items=2, display_bytes=5 * GIB)
    assert result.pressure_ok and result.history_ok
    assert result.details["H"] == 14 * GIB
    assert result.details["C"] == 16 * GIB
    assert result.details["L"] == 16 * GIB


def test_partial_sample_conservatively_uses_any_current_field():
    sample = MemorySample(commit_available_bytes=64 * MIB, sampled_at="now")
    result = evaluate_budget(sample, retained_bytes=0, added_bytes=0, retained_items=0,
                             display_bytes=128 * MIB)
    assert result.details["H"] == 64 * MIB - 2 * GIB
    assert not result.pressure_ok
    assert result.details["C"] == FALLBACK


def test_explicit_zero_cap_and_display_only():
    sample = MemorySample(8 * GIB, 8 * GIB, 8 * GIB, 10 * GIB)
    result = evaluate_budget(sample, retained_bytes=0, added_bytes=0, retained_items=0, max_bytes=0)
    assert result.history_ok
    result = evaluate_budget(sample, retained_bytes=0, added_bytes=1, retained_items=64,
                             max_bytes=0, display_only=True)
    assert result.history_ok and result.pressure_ok


def test_contradictory_samples_rejected_and_old_sample_tightens_partial():
    bad = MemorySample(1 * GIB, 2 * GIB, 1 * GIB, 3 * GIB)
    assert not evaluate_budget(bad, retained_bytes=0, added_bytes=0, retained_items=0).pressure_ok
    old = MemorySample(32 * GIB, 3 * GIB, 3 * GIB, 40 * GIB, "old")
    partial = MemorySample(available_bytes=20 * GIB, sampled_at="new")
    got = evaluate_budget(partial, retained_bytes=0, added_bytes=0, retained_items=0,
                          last_full_sample=old)
    assert got.details["last_full_time"] == "old"
    assert got.details["H"] == 3 * GIB - 4 * GIB


def test_injected_native_sampler_and_display_size():
    def api(ptr):
        status = ptr._obj
        status.ullTotalPhys = 32 * GIB
        status.ullAvailPhys = 18 * GIB
        status.ullTotalPageFile = 40 * GIB
        status.ullAvailPageFile = 20 * GIB
        return 1
    sampled = sample_windows_memory(api)
    assert sampled.complete
    class Array:
        nbytes = 10
    class Mesh:
        vertices = Array()
        faces = Array()
    assert display_size(Mesh()) == 64 * MIB + 40

