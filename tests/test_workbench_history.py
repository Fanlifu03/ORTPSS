from interaction.workflows.workbench_history import WorkbenchHistory


def _step(h, label):
    return h.record(label, lambda: True, lambda: True)


def test_async_reservations_are_input_ordered_and_pending_older_does_not_block_newer():
    h = WorkbenchHistory()
    a = h.reserve("A")
    b = h.reserve("B")
    h.complete(b, effective=True, undo=lambda: True, redo=lambda: True)
    assert h.begin_move("undo") is not None
    move = h._move
    h.resolve_move(move.move_id, committed=True)
    h.complete(a, effective=True, undo=lambda: True, redo=lambda: True)
    assert [r.label for r in h.records] == ["A", "B"]


def test_four_in_flight_move_outcomes_with_later_effective_step():
    cases = [
        ("undo", True, 0, ["A", "C"]),
        ("undo", False, 0, ["A", "B", "C"]),
        ("redo", True, 1, ["A", "B", "C"]),
        ("redo", False, 1, ["A", "C"]),
    ]
    for direction, committed, undo_first, expected in cases:
        h = WorkbenchHistory()
        _step(h, "A")
        _step(h, "B")
        for _ in range(undo_first):
            move = h.begin_move("undo")
            h.resolve_move(move.move_id, committed=True)
        move = h.begin_move(direction)
        assert move is not None
        _step(h, "C")
        h.resolve_move(move.move_id, committed=committed)
        assert [r.label for r in h.records] == expected


def test_failed_or_no_effect_input_preserves_redo_branch():
    h = WorkbenchHistory()
    _step(h, "A")
    _step(h, "B")
    move = h.begin_move("undo")
    h.resolve_move(move.move_id, committed=True)
    token = h.reserve("no effect")
    h.complete(token, effective=False)
    assert [r.label for r in h.records] == ["A", "B"]
    assert h.can_redo


def test_invalidation_removes_only_dependent_history_and_barrier_marks_limit():
    h = WorkbenchHistory(limit=2)
    _step(h, "independent")
    h.record("A", lambda: True, lambda: True, dependencies={"a"})
    assert h.invalidate_dependency("a", "released") == 1
    assert [r.label for r in h.records] == ["independent"]
    h.barrier("unsupported camera", "camera history is unsupported")
    assert h.undo_label == "unsupported camera" and not h.can_undo
    assert h.reason("undo") == "camera history is unsupported"
