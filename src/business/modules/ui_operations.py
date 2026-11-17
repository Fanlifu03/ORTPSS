"""Route connected workbench actions through the existing service scheduler."""

from dataclasses import replace

from core.contracts.ui_messages import (
    DEFECT_IMPORT_ACTION, DEFECT_PROJECT_ACTION, POSE_HISTORY_ACTIONS,
    RESOURCE_RELEASE_ACTION, TASK_CANCEL_ACTION,
)

from .ui_shell import reply_to


def workbench_operations(biz):
    def publish(reply, status, message, **payload):
        biz.on_result(replace(reply, status=status, message=message, payload=payload))

    def cancel(signal):
        reply = _reply_envelope(signal)
        if reply is None:
            return False
        task_id = _target(signal, "task_id")
        accepted = bool(task_id and biz.service_scheduler.send_cancel(task_id))
        publish(
            reply, "accepted" if accepted else "rejected",
            "已发送取消请求。" if accepted else "任务已结束或正在提交结果，无法取消。",
        )
        return accepted

    def release(signal):
        reply = _reply_envelope(signal)
        if reply is None:
            return False
        block = _target(signal, "block")
        if not block:
            publish(reply, "rejected", "请选择有效的动态内存块。")
            return False

        def finished(released, message, revision):
            publish(
                reply, "succeeded" if released else "rejected", message,
                block=block, revision=revision,
            )

        accepted = biz.service_scheduler.send_signal(
            reply.request_id, "resource_release", block_name=block, on_result=finished,
            request_context=_request_context(signal, reply),
        )
        if not accepted:
            publish(reply, "rejected", "资源释放请求提交失败。")
        return accepted

    def pose_history(signal):
        reply = _reply_envelope(signal)
        if reply is None:
            return False
        block = _target(signal, "block")
        accepted = bool(block and biz.service_scheduler.send_signal(
            reply.request_id, reply.action_id, block_name=block,
            request_context=_request_context(signal, reply),
        ))
        publish(
            reply, "accepted" if accepted else "rejected",
            "已提交模型位姿历史操作。" if accepted else "无法提交模型位姿历史操作。",
        )
        return accepted

    def model_action(signal):
        reply = _reply_envelope(signal)
        if reply is None:
            return False
        payload = _payload(signal)
        if reply.action_id == "import.workpiece":
            path = payload.get("path")
            if not isinstance(path, str) or not path.strip():
                publish(reply, "rejected", "请选择要导入的 STL 文件。")
                return False
            accepted = biz.service_scheduler.send_signal(
                reply.request_id, "stl_import", path=path,
                request_context=_request_context(signal, reply),
            )
            publish(reply, "accepted" if accepted else "rejected",
                    "已提交 STL 导入任务。" if accepted else "STL 导入任务提交失败。")
            return bool(accepted)
        block = payload.get("block")
        matrix = payload.get("matrix")
        if not isinstance(block, str) or not block.strip() or not isinstance(matrix, list) or len(matrix) != 16:
            publish(reply, "rejected", "模型位姿参数无效。")
            return False
        accepted = biz.service_scheduler.send_signal(
            reply.request_id, "model_transform", block_name=block, matrix=matrix,
            request_context=_request_context(signal, reply),
        )
        publish(reply, "accepted" if accepted else "rejected",
                "已提交模型位姿变换。" if accepted else "模型位姿变换提交失败。")
        return bool(accepted)

    def defect_action(signal):
        reply = _reply_envelope(signal)
        if reply is None:
            return False
        payload = _payload(signal)
        scene = payload.get("scene")
        if not isinstance(scene, dict) or type(scene.get("schema_version")) is not int or scene["schema_version"] != 1:
            publish(reply, "rejected", "请选择有效的版本 1 缺陷数据。")
            return False
        if reply.action_id == DEFECT_IMPORT_ACTION:
            from core.contracts.surface_projection import validate_scene

            try:
                validate_scene(scene)
            except (TypeError, ValueError) as error:
                publish(reply, "rejected", str(error))
                return False
            publish(reply, "succeeded", "已载入缺陷标注和虚拟相机。")
            return True
        block = _target(signal, "block")
        frame = _target(signal, "workpiece_frame_id")
        revision = payload.get("mesh_revision")
        if not block or not frame or type(revision) is not int or revision < 1:
            publish(reply, "rejected", "请为缺陷数据选择匹配的工件和网格版本。")
            return False
        context = _request_context(signal, reply)
        context["input_version"] = revision
        accepted = biz.service_scheduler.send_signal(
            reply.request_id, "surface_projection", block_name=block, mesh_revision=revision,
            workpiece_frame_id=frame, scene=scene, request_context=context,
        )
        publish(reply, "accepted" if accepted else "rejected",
                "已提交缺陷贴面任务。" if accepted else "工件正在使用，暂时无法提交贴面任务。")
        return bool(accepted)

    return {
        TASK_CANCEL_ACTION: cancel,
        RESOURCE_RELEASE_ACTION: release,
        **dict.fromkeys(POSE_HISTORY_ACTIONS, pose_history),
        "import.workpiece": model_action,
        "model.transform": model_action,
        DEFECT_IMPORT_ACTION: defect_action,
        DEFECT_PROJECT_ACTION: defect_action,
    }


def _reply_envelope(signal):
    try:
        return reply_to(signal, status="rejected", source="live")
    except (TypeError, ValueError):
        return None


def _target(signal, key):
    request = signal.get("request")
    payload = request.get("payload") if isinstance(request, dict) else None
    target = payload.get(key) if isinstance(payload, dict) else None
    return target if isinstance(target, str) and target.strip() else None


def _payload(signal):
    request = signal.get("request")
    payload = request.get("payload") if isinstance(request, dict) else None
    return payload if isinstance(payload, dict) else {}


def _request_context(signal, reply):
    request = signal.get("request")
    return {"request_id": reply.request_id, "project_id": reply.project_id,
            "ui_generation": reply.ui_generation,
            "input_version": request.get("input_version") if isinstance(request, dict) else None}
