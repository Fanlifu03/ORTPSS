"""Versioned model snapshots for the workbench import and removal history."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from sys import getsizeof
from threading import RLock


class ModelRetentionError(RuntimeError):
    def __init__(self, details):
        self.details = dict(details)
        super().__init__("模型历史空间不足，操作已取消，当前模型和历史已保留")


@dataclass(frozen=True)
class _Content:
    values: dict
    pose: dict
    sizes: dict

    @property
    def frame(self):
        return self.values["workpiece_frame_id"]


@dataclass(frozen=True)
class _Operation:
    block: object
    before: _Content | None
    after: _Content | None


class ModelContentHistory:
    DATA_PATHS = ("source", "pca", "mesh", "workpiece_frame_id")

    def __init__(self, manager, pose_history, *, max_items=64, max_bytes=512 * 1024 * 1024):
        self.manager = manager
        self.pose_history = pose_history
        self.max_items = max_items
        self.max_bytes = max_bytes
        self._lock = RLock()
        self._operations = {}

    @staticmethod
    def _empty_pose():
        return {"records": (), "cursor": 0, "branch": None, "logical_endpoint": None,
                "operations": {}, "snapshots": {}}

    @staticmethod
    def _payload_size(content):
        measured, remaining = 0, [content]
        seen = set()
        while remaining:
            value = remaining.pop()
            if value is None or id(value) in seen:
                continue
            seen.add(id(value))
            if isinstance(value, dict):
                measured += getsizeof(value)
                remaining.extend(value.values())
            elif isinstance(value, (list, tuple)):
                measured += getsizeof(value)
                remaining.extend(value)
            else:
                measured += max(getsizeof(value), getattr(value, "nbytes", 0))
        return measured

    def _content(self, values, pose):
        if values.get("mesh") is None:
            return None
        values = {**values, "pca": deepcopy(values["pca"])}
        sizes = {}
        mesh, pca = values["mesh"], values["pca"]
        meshes = [mesh]
        for before, after, _bytes in pose["snapshots"].values():
            meshes.extend((before[0], after[0]))
        for saved in meshes:
            if id(saved) not in sizes:
                # Include space for normal/index caches in addition to the canonical arrays.
                arrays = saved.vertices.nbytes + saved.faces.nbytes
                sizes[id(saved)] = 2 * arrays + getsizeof(saved)
        sizes[id(pca)] = self._payload_size(pca)
        sizes[id(pose)] = (
            self._payload_size(pose["records"]) + self._payload_size(pose["operations"])
            + self._payload_size(tuple((before[1], after[1]) for before, after, _ in pose["snapshots"].values()))
        )
        return _Content(values, pose, sizes)

    def _sizes(self):
        sizes = {}
        for record in self._operations.values():
            for content in (record.before, record.after):
                if content is not None:
                    sizes.update(content.sizes)
        return sizes

    def _preflight(self, block, version, before, after, *, allow_loss=False):
        sizes = self._sizes()
        used = sum(sizes.values())
        for content in (before, after):
            if content is not None:
                sizes.update(content.sizes)
        required = sum(sizes.values()) - used
        if len(self._operations) < self.max_items and used + required <= self.max_bytes:
            return True
        if allow_loss:
            return False
        frame = before.frame if before is not None else None
        affected = sum(record.block is block for record in self._operations.values())
        raise ModelRetentionError({
            "block": block.name, "expected_version": version, "workpiece_frame_id": frame,
            "needed_bytes": required, "retained_bytes": used, "limit_bytes": self.max_bytes,
            "limit_items": self.max_items, "affected_models": [block.name],
            "affected_pose_history": bool(before and before.pose["cursor"]),
            "affected_history_items": affected,
            "source_sha256": after.values["mesh"].metadata.get("source_sha256") if after else None,
        })

    @staticmethod
    def _frame(content):
        return content.frame if content is not None else None

    def _receipt(self, handle, block, version, frame, operation, *, present, reversible=True, **details):
        return {"committed": True, "effect": True, "reversible": reversible, "pose_operation_id": handle,
                "block": block.name, "version": version, "workpiece_frame_id": frame,
                "before_frame": self._frame(operation.before), "after_frame": self._frame(operation.after),
                "present": present, **details}

    def commit_import(self, operation_id, block, version, model_data, *, allow_loss=False,
                      expected_frame=None, expected_version=None, on_commit=None):
        with self._lock, self.manager.guard_lifecycle(), self.pose_history.commit_guard(block), \
                self.manager.guard_block_version(block.name, block, version) as current:
            if not current or (expected_version is not None and version != expected_version):
                raise ValueError("模型身份或版本已变化，导入未提交")
            _, values = block.snapshot(self.DATA_PATHS)
            frame = values.get("workpiece_frame_id")
            if (expected_frame is not None and expected_frame != frame) or (
                allow_loss and (expected_version is None or expected_frame is None or frame is None)
            ):
                raise ValueError("工件坐标系已变化，导入未提交")
            before = self._content(values, self.pose_history.capture_model_state(block, version, frame))
            after = self._content(model_data, self._empty_pose())
            if after is None:
                raise ValueError("导入缺少模型内容")
            retained = self._preflight(block, version, before, after, allow_loss=allow_loss)
            prepared = self.pose_history.prepare_menu(after.pose, version + 1)
            operation = _Operation(block, before, after)
            published = block.set_if_version(version, after.values)
            if published is None:
                raise ValueError("模型版本已变化，导入未提交")
            self.pose_history.install_menu(block, after.pose, published, prepared)
            invalidated = []
            if retained:
                self._operations[operation_id] = operation
            else:
                invalidated = self._drop_handles(block)
                self.pose_history.discard_frame_operations(block, {*invalidated, frame})
                if frame:
                    invalidated.append(frame)
            receipt = self._receipt(operation_id, block, published, after.frame, operation, present=True,
                                    reversible=retained, invalidated_frames=list(dict.fromkeys(invalidated)))
            if on_commit is not None:
                on_commit(receipt)
            return receipt

    def remove(self, operation_id, block_name, expected_version, frame_id, *, on_commit=None):
        with self._lock, self.manager.guard_lifecycle():
            block = self.manager.get_block(block_name)
            if block is None:
                raise ValueError("模型已不在工作台")
            with self.pose_history.commit_guard(block), block.guard_version(expected_version) as current:
                if not current:
                    raise ValueError("模型版本已变化，移除未提交")
                _, values = block.snapshot(self.DATA_PATHS)
                before = self._content(values, self.pose_history.capture_model_state(block, expected_version, frame_id))
                if before is None or before.frame != frame_id:
                    raise ValueError("工件坐标系已变化，移除未提交")
                self._preflight(block, expected_version, before, None)
                prepared = self.pose_history.prepare_menu(before.pose, expected_version + 1)
                published = block.set_if_version(expected_version, before.values)
                self.manager.detach_block(block_name, block)
                self.pose_history.install_menu(block, before.pose, published, prepared)
                operation = _Operation(block, before, None)
                self._operations[operation_id] = operation
                receipt = self._receipt(operation_id, block, published, before.frame, operation, present=False)
                if on_commit is not None:
                    on_commit(receipt)
                return receipt

    def play(self, handle, direction, block_name, expected_version, frame_id, *, on_commit=None):
        if direction not in ("undo", "redo"):
            raise ValueError("无效的模型历史方向")
        with self._lock, self.manager.guard_lifecycle():
            operation = self._operations.get(handle)
            if operation is None or operation.block.name != block_name:
                raise ValueError("模型恢复句柄已失效")
            block = operation.block
            expected, target = ((operation.after, operation.before) if direction == "undo"
                                else (operation.before, operation.after))
            active = self.manager.get_block(block_name)
            if active is not (block if expected is not None else None):
                raise ValueError("模型活动状态已变化，恢复未提交")
            with self.pose_history.commit_guard(block), block.guard_version(expected_version) as current:
                if not current:
                    raise ValueError("模型发布版本已变化，恢复未提交")
                other = expected or target
                _, values = block.snapshot(self.DATA_PATHS)
                if frame_id != other.frame or values["workpiece_frame_id"] != other.frame:
                    raise ValueError("工件坐标系已变化，恢复未提交")
                pose = self.pose_history.capture_branch(block, expected_version)
                if pose["logical_endpoint"] != other.pose["logical_endpoint"]:
                    raise ValueError("模型逻辑位姿已变化，恢复未提交")
                if (pose["branch"] is None and other.pose["branch"] is not None
                        and values["mesh"] is not other.values["mesh"]):
                    raise ValueError("当前模型内容已由其他操作写入")
                content = target or expected
                prepared = self.pose_history.prepare_menu(content.pose, expected_version + 1)
                published = block.set_if_version(expected_version, content.values)
                if target is None:
                    self.manager.detach_block(block_name, block)
                elif expected is None:
                    self.manager.attach_block(block_name, block)
                self.pose_history.install_menu(block, content.pose, published, prepared)
                receipt = self._receipt(handle, block, published, content.frame, operation,
                                        present=target is not None, restored_from_history=True)
                if on_commit is not None:
                    on_commit(receipt)
                return receipt

    def replay_source_status(self, handle, direction):
        with self._lock:
            operation = self._operations.get(handle)
            if operation is None:
                return None
            target = operation.before if direction == "undo" else operation.after
            if target is None:
                return None
            metadata = target.values["mesh"].metadata
            path, stamp = metadata.get("source_path"), metadata.get("source_file_stamp")
        if not path:
            return None
        try:
            current = Path(path).stat()
        except FileNotFoundError:
            return "missing"
        except OSError:
            return None
        # 仅以大小和修改时间判断源 STL 是否变化。同大小、同 mtime_ns 的字节变化
        # 不会触发“源 STL 已变化”提示；恢复的网格和 SHA-256 仍取自保留内容。
        if stamp is not None and tuple(stamp) != (current.st_size, current.st_mtime_ns):
            return "changed"
        return None

    def _drop_handles(self, block, *, session=None):
        frames = []
        for handle, operation in tuple(self._operations.items()):
            if operation.block is not block or (session is not None and not handle.startswith(f"model:{session}:")):
                continue
            self._operations.pop(handle)
            frames.extend(content.frame for content in (operation.before, operation.after) if content is not None)
        return frames

    def release(self, name, *, retained=False, expected_version=None, frame_id=None, on_commit=None):
        """Dispose of the exact active slot or retained instance and its snapshots."""
        with self._lock, self.manager.guard_lifecycle():
            active = self.manager.get_block(name)
            block = active
            if retained:
                block = next((op.block for op in self._operations.values()
                              if op.block.name == name and op.block is not active and not op.block.closed
                              and op.block.get("workpiece_frame_id") == frame_id), None)
            if block is None or block.closed:
                return None
            version = block.version
            with self.pose_history.commit_guard(block), block.guard_version(version) as current:
                frame = block.get("workpiece_frame_id")
                if (not current or (expected_version is not None and expected_version != version)
                        or (frame_id is not None and frame_id != frame)):
                    return None
                if active is block:
                    if not self.manager.deallocate(name):
                        return None
                else:
                    block.close()
                frames = self._drop_handles(block)
                if frame:
                    frames.append(frame)
                self.pose_history.invalidate(block)
                if on_commit is not None:
                    on_commit(frame, version, list(dict.fromkeys(frames)))
                return frame, version, list(dict.fromkeys(frames))

    def close_session(self, session):
        with self._lock, self.manager.guard_lifecycle():
            blocks = {op.block for handle, op in self._operations.items() if handle.startswith(f"model:{session}:")}
            for block in blocks:
                self._drop_handles(block, session=session)
                if (self.manager.get_block(block.name) is not block
                        and not any(op.block is block for op in self._operations.values())):
                    self.pose_history.invalidate(block)
                    block.close()

    def retained_info(self, block_name=None):
        with self._lock, self.manager.guard_lifecycle():
            blocks = {op.block for op in self._operations.values()}
            rows = []
            for block in blocks:
                if block.closed or (block_name is not None and block_name != block.name):
                    continue
                if self.manager.get_block(block.name) is not block:
                    version, values = block.snapshot(("source", "workpiece_frame_id", "pca"))
                    rows.append({"block": block.name, "version": version, **values,
                                 "retained": True, "present": False})
            return {"retained_items": len(self._operations), "retained_bytes": sum(self._sizes().values()),
                    "limit_items": self.max_items, "limit_bytes": self.max_bytes, "items": rows}

    def diagnostics(self):
        return self.retained_info()
