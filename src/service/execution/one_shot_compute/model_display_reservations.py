"""Service-side accounting for workbench model presentation."""

from dataclasses import dataclass, replace
from weakref import WeakKeyDictionary
from uuid import uuid4

from core.contracts.model_messages import ModelDisplayIdentity, ModelDisplayNotice, ModelUpdated


@dataclass
class _Reservation:
    notice: ModelDisplayNotice
    size: int
    claimed: bool = False
    stopping: bool = False


class ModelDisplayReservations:
    """Use the content-history lock for admission, publication and settlement."""

    def __init__(self, manager):
        self._manager = manager
        self._instance = uuid4().hex
        self._sequence = 0
        self._generations = WeakKeyDictionary()
        self._next_generation = 0
        self._current = {}
        self._active = {}

    @property
    def pending_bytes(self):
        return sum(record.size for record in self._active.values())

    def plan(self, session, operation, block, version, values, *, restoring, size, reason=None):
        generation = self._generations.get(block)
        if generation is None:
            self._next_generation += 1
            generation = self._generations[block] = self._next_generation
        identity = ModelDisplayIdentity(session, generation, block.name, values["workpiece_frame_id"], version)
        notice = ModelDisplayNotice(
            identity, operation, values["source"], values["mesh"].metadata.get("source_path"),
            restoring, None, "paused", reason,
        )
        return self._assign(notice) if size else notice

    def _assign(self, notice):
        self._sequence += 1
        return replace(notice, reservation_id=f"{self._instance}:{self._sequence}", state="pending", reason=None)

    def install(self, notice, size):
        key = notice.identity.session, notice.identity.block
        if self._current.get(key) == notice:
            return
        self._discard(*key)
        self._current[key] = notice
        self.hold(notice, size)

    def hold(self, notice, size):
        if notice is not None and notice.reservation_id is not None:
            self._active.setdefault(notice.reservation_id, _Reservation(notice, size))

    def abandon(self, notice):
        if notice is not None and self._current.get((notice.identity.session, notice.identity.block)) != notice:
            self._active.pop(notice.reservation_id, None)

    def _discard(self, session, block):
        notice = self._current.pop((session, block), None)
        record = self._active.get(notice.reservation_id) if notice else None
        if record is not None:
            if record.claimed:
                record.stopping = True
            else:
                self._active.pop(notice.reservation_id)

    def discard_block(self, block):
        generation = self._generations.get(block)
        for (session, name), notice in tuple(self._current.items()):
            if name == block.name and notice.identity.generation == generation:
                self._discard(session, name)

    def close(self, session, *, drained=False):
        for owner, block in tuple(self._current):
            if owner == session:
                self._discard(owner, block)
        if drained:
            for number, record in tuple(self._active.items()):
                if record.notice.identity.session == session:
                    self._active.pop(number)

    def notices(self, session):
        notices = []
        for (owner, name), notice in tuple(self._current.items()):
            if owner == session:
                if self.mesh_values(notice.identity) is None:
                    self._discard(owner, name)
                else:
                    notices.append(notice)
        return notices

    def mesh_values(self, identity):
        block = self._manager.get_block(identity.block)
        if block is None or self._generations.get(block) != identity.generation:
            return None
        with self._manager.guard_block_version(identity.block, block, identity.version) as current:
            if not current:
                return None
            _, values = block.snapshot(("mesh", "workpiece_frame_id"))
            if values["workpiece_frame_id"] == identity.frame and values["mesh"] is not None:
                return values
        return None

    def claim(self, identity, number):
        record = self._active.get(number)
        if record is None or record.stopping or record.notice.identity != identity:
            return None
        if self._current.get((identity.session, identity.block)) != record.notice:
            return None
        values = self.mesh_values(identity)
        if values is None:
            self._discard(identity.session, identity.block)
            return None
        record.claimed = True
        notice = record.notice
        return ModelUpdated(identity.block, notice.source, identity.version, values["mesh"],
                            notice.restoring_pose, identity.frame, notice.source_path, identity, number)

    def settle(self, identity, number, *, completed, reason=None):
        record = self._active.get(number)
        if record is None:
            return True  # Duplicate terminal report, received after the entry was removed.
        if record.notice.identity != identity or (completed and not record.claimed):
            return False
        self._active.pop(number)
        key = identity.session, identity.block
        if not record.stopping and self._current.get(key) == record.notice:
            self._current[key] = replace(record.notice, state="displayed" if completed else "paused", reason=reason)
        return True

    def retry(self, identity, previous, admit):
        notice = self._current.get((identity.session, identity.block))
        if notice is None or notice.identity != identity:
            return None
        if notice.state != "paused" or notice.reservation_id != previous:
            return notice
        values = self.mesh_values(identity)
        if values is None:
            self._discard(identity.session, identity.block)
            return None
        size, reason = admit(values["mesh"])
        replacement = self._assign(notice) if size else replace(notice, reason=reason)
        self.install(replacement, size)
        return replacement
