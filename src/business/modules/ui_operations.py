"""Route connected workbench actions through the existing service scheduler."""

from dataclasses import replace

from core.contracts.model_messages import MODEL_DISPLAY_CONTROL
from core.contracts.thickness_messages import THICKNESS_GENERATE, THICKNESS_IMPORT
from core.contracts.ui_messages import (
    DEFECT_IMPORT_ACTION, DEFECT_PROJECT_ACTION, POSE_HISTORY_ACTIONS,
    POSE_PLAYBACK_ACTION, POSE_RECEIPT_ACK, POSE_RECEIPT_QUERY, POSE_SESSION_CLOSE,
    RESOURCE_RELEASE_ACTION, TASK_CANCEL_ACTION,
)

from .ui_shell import reply_to


def workbench_operations(biz):
    def publish(reply, status, message, **payload):
        biz.on_result(replace(reply, status=status, message=message, payload=payload))

    def pose_capture(payload, details):
        capture = _pose_capture(payload)
        if capture:
            capture["on_pose_status"] = details.update
        return capture

    def pose_reply(reply, accepted, message, details):
        messages = {
            "limit": "待对账的位姿操作已达上限，请稍后重试。",
            "conflict": "操作号已用于不同的位姿参数。",
            "closed": "位姿历史会话已关闭。",
            "retired": "位姿操作已确认。",
            "duplicate": "位姿操作已完成。",
            "pending": "位姿操作仍在执行。",
        }
        publish(reply, "accepted" if accepted else "rejected",
                messages.get(details.get("pose_receipt_status"), message), **details)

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

        def finished(released, message, revision, receipt_details=None):
            receipt_details = receipt_details or {}
            publish(
                reply, "succeeded" if released else "rejected", message,
                block=block, revision=revision,
                **receipt_details,
            )

        details = {}
        tracked = pose_capture(_payload(signal), details)
        if _payload(signal).get("retained") is True:
            tracked["retained"] = True

        accepted = biz.service_scheduler.send_signal(
            reply.request_id, "resource_release", block_name=block, on_result=finished,
            request_context=_request_context(signal, reply),
            **tracked,
        )
        if not accepted:
            pose_reply(reply, False, "资源释放请求提交失败。", details) if tracked else publish(
                reply, "rejected", "资源释放请求提交失败。")
        return accepted

    def pose_history(signal):
        reply = _reply_envelope(signal)
        if reply is None:
            return False
        block = _target(signal, "block")
        details = {}
        accepted = bool(block and biz.service_scheduler.send_signal(
            reply.request_id, reply.action_id, block_name=block,
            request_context=_request_context(signal, reply),
            **pose_capture(_payload(signal), details),
        ))
        pose_reply(
            reply, accepted,
            "已提交模型位姿历史操作。" if accepted else "无法提交模型位姿历史操作。",
            details,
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
                **pose_capture(payload, (details := {})),
                **({key: payload[key] for key in ("allow_loss", "expected_source_sha256") if key in payload}),
            )
            if payload.get("history_session"):
                pose_reply(reply, accepted, "已提交 STL 导入任务。" if accepted else "STL 导入任务提交失败。", details)
            else:
                publish(reply, "accepted" if accepted else "rejected",
                        "已提交 STL 导入任务。" if accepted else "STL 导入任务提交失败。")
            return bool(accepted)
        block = payload.get("block")
        matrix = payload.get("matrix")
        if not isinstance(block, str) or not block.strip() or not isinstance(matrix, list) or len(matrix) != 16:
            publish(reply, "rejected", "模型位姿参数无效。")
            return False
        details = {}
        accepted = biz.service_scheduler.send_signal(
            reply.request_id, "model_transform", block_name=block, matrix=matrix,
            request_context=_request_context(signal, reply),
            **pose_capture(payload, details),
        )
        pose_reply(reply, accepted, "已提交模型位姿变换。" if accepted else "模型位姿变换提交失败。", details)
        return bool(accepted)

    def play_pose(signal):
        reply = _reply_envelope(signal)
        if reply is None:
            return False
        payload = _payload(signal)
        block = _target(signal, "block")
        operation_id = _target(signal, "pose_operation_id")
        direction = payload.get("direction")
        details = {}
        capture = pose_capture(payload, details)
        accepted = bool(block and operation_id and direction in ("undo", "redo") and capture
                        and biz.service_scheduler.send_signal(
                            reply.request_id, POSE_PLAYBACK_ACTION, block_name=block,
                            history_playback={"pose_operation_id": operation_id, "direction": direction},
                            request_context=_request_context(signal, reply), **capture,
                        ))
        pose_reply(reply, accepted, "正在处理工作台位姿历史。" if accepted else "无法提交工作台位姿历史操作。", details)
        return accepted

    def pose_receipt(signal):
        reply = _reply_envelope(signal)
        if reply is None:
            return False
        payload = _payload(signal)
        accepted = biz.service_scheduler.send_signal(
            reply.request_id, reply.action_id, history_session=payload.get("history_session"),
            operation_number=payload.get("operation_number"),
            on_result=lambda details: publish(reply, "succeeded", "", **details),
        )
        if not accepted:
            publish(reply, "rejected", "历史回执服务不可用。")
        return bool(accepted)

    def model_display(signal):
        reply = _reply_envelope(signal)
        if reply is None:
            return False
        payload = _payload(signal)
        echo = {name: payload[name] for name in ("identity", "reservation_id") if name in payload}
        accepted = biz.service_scheduler.send_signal(
            reply.request_id, MODEL_DISPLAY_CONTROL, payload=payload,
            on_result=lambda details: publish(reply, "succeeded", "", **echo, **details),
        )
        if not accepted:
            publish(reply, "rejected", "", operation=payload.get("operation"), **echo)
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

    def thickness_action(signal):
        reply = _reply_envelope(signal)
        if reply is None:
            return False
        payload = _payload(signal)
        operation = payload.get("operation")
        session = _target(signal, "session")
        if reply.action_id == THICKNESS_IMPORT and operation in {"discard", "close"} and session:
            accepted = biz.service_scheduler.send_signal(
                reply.request_id, "thickness_control", session=session, token=payload.get("token"),
                close=operation == "close",
            )
            publish(reply, "succeeded" if accepted else "rejected", "")
            return bool(accepted)
        block = _target(signal, "block")
        frame = _target(signal, "workpiece_frame_id")
        revision = payload.get("mesh_revision")
        expected = {"preview", "confirm"} if reply.action_id == THICKNESS_IMPORT else {"generate", "inspect"}
        if not all((block, frame, session)) or type(revision) is not int or operation not in expected:
            publish(reply, "rejected", "请选择有效的工件并核对膜厚输入。")
            return False
        kind = "thickness_generate" if reply.action_id == THICKNESS_GENERATE else "thickness_import"
        accepted = biz.service_scheduler.send_signal(
            reply.request_id, kind, operation=operation, session=session, block_name=block,
            workpiece_frame_id=frame, mesh_revision=revision, payload=payload,
            request_context=_request_context(signal, reply),
        )
        publish(reply, "accepted" if accepted else "rejected", "" if accepted else "工件正在使用，请稍后重试。")
        return bool(accepted)

    return {
        TASK_CANCEL_ACTION: cancel,
        RESOURCE_RELEASE_ACTION: release,
        **dict.fromkeys(POSE_HISTORY_ACTIONS, pose_history),
        POSE_PLAYBACK_ACTION: play_pose,
        **dict.fromkeys((POSE_RECEIPT_QUERY, POSE_RECEIPT_ACK, POSE_SESSION_CLOSE), pose_receipt),
        MODEL_DISPLAY_CONTROL: model_display,
        "import.workpiece": model_action,
        "model.transform": model_action,
        DEFECT_IMPORT_ACTION: defect_action,
        DEFECT_PROJECT_ACTION: defect_action,
        THICKNESS_IMPORT: thickness_action,
        THICKNESS_GENERATE: thickness_action,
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


def _pose_capture(payload):
    if "history_session" not in payload:
        return {}
    return {
        "history_session": payload["history_session"],
        "operation_number": payload.get("operation_number"),
        "expected_version": payload.get("expected_version"),
        "expected_workpiece_frame_id": payload.get("workpiece_frame_id"),
    }


def _request_context(signal, reply):
    request = signal.get("request")
    return {"request_id": reply.request_id, "project_id": reply.project_id,
            "ui_generation": reply.ui_generation,
            "input_version": request.get("input_version") if isinstance(request, dict) else None}
