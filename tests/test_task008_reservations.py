from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import trimesh

from core.dynamic_memory.block.dynamic_memory_block import DynamicMemoryBlock
from core.dynamic_memory.manager.dynamic_memory_manager import DynamicMemoryManager
from service.execution.one_shot_compute.model_display_reservations import ModelDisplayReservations


def _setup():
    manager = DynamicMemoryManager()
    block = DynamicMemoryBlock("part")
    manager.attach_block("part", block)
    mesh = trimesh.creation.box()
    mesh.metadata.update(source_path="part.stl")
    version = block.set_many({"mesh": mesh, "source": "part.stl", "workpiece_frame_id": "frame"})
    ledger = ModelDisplayReservations(manager)
    return manager, block, version, mesh, ledger


def _plan(ledger, block, version, mesh, operation):
    _, values = block.snapshot(("mesh", "source", "workpiece_frame_id"))
    return ledger.plan("session", operation, block, version, values, restoring=False, size=100)


def test_superseded_claim_stays_reserved_until_stop_settles():
    _, block, version, mesh, ledger = _setup()
    first = _plan(ledger, block, version, mesh, "first")
    ledger.install(first, 100)
    assert ledger.claim(first.identity, first.reservation_id) is not None
    second = _plan(ledger, block, version, mesh, "second")
    ledger.install(second, 200)
    assert ledger.pending_bytes == 300
    assert ledger.claim(first.identity, first.reservation_id) is None
    assert ledger.settle(first.identity, first.reservation_id, completed=False)
    assert ledger.pending_bytes == 200
    assert ledger.claim(second.identity, second.reservation_id) is not None


def test_stale_duplicate_settlement_cannot_remove_new_reservation():
    _, block, version, mesh, ledger = _setup()
    first = _plan(ledger, block, version, mesh, "first")
    ledger.install(first, 100)
    ledger.claim(first.identity, first.reservation_id)
    second = _plan(ledger, block, version, mesh, "second")
    ledger.install(second, 200)
    assert ledger.settle(first.identity, first.reservation_id, completed=False)
    assert ledger.pending_bytes == 200
    assert ledger.claim(second.identity, second.reservation_id).version == version
    assert ledger.settle(second.identity, second.reservation_id, completed=True)
    assert ledger.pending_bytes == 0
    assert ledger.settle(first.identity, first.reservation_id, completed=False)
    assert ledger.pending_bytes == 0

