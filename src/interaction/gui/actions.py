"""Stable action catalog and QAction reuse helpers for the workbench."""
from dataclasses import dataclass
from typing import Any

from PySide6.QtGui import QAction, QKeySequence

from core.contracts.ui_messages import (
    DEFECT_IMPORT_ACTION, DEFECT_PROJECT_ACTION, POSE_HISTORY_ACTIONS, POSE_REDO_ACTION, POSE_UNDO_ACTION,
)


@dataclass(frozen=True)
class ActionSpec:
    action_id: str
    text: str
    route: str = "business"  # business, legacy, or local
    menu: str | None = "工程"  # None keeps the command off the GUI.


_ROWS = [
    ("工程", "project.new", "新建项目…", "business"),
    ("工程", "project.open", "打开项目…", "business"),
    ("工程", "project.save", "保存项目", "business"),
    ("工程", "project.save_as", "项目另存为…", "business"),
    ("工程", "project.close", "关闭项目", "local"),
    ("工程", "app.exit", "退出", "local"),
    ("编辑", "history.undo", "撤销", "local"),
    ("编辑", "history.redo", "重做", "local"),
    ("编辑", POSE_UNDO_ACTION, "撤销选中模型位姿", "business"),
    ("编辑", POSE_REDO_ACTION, "重做选中模型位姿", "business"),
    ("导入", "import.workpiece", "导入 STL…", "business"),
    ("导入", "import.thickness", "导入厚度数据…", "business"),
    (None, DEFECT_IMPORT_ACTION, "导入缺陷数据…", "business"),
    ("导入", DEFECT_PROJECT_ACTION, "缺陷贴面…", "business"),
    ("导入", "import.respray_image", "导入补喷图像…", "business"),
    ("判定", "region.evaluate_micropore", "微孔判定…", "business"),
    ("判定", "region.evaluate_thickness", "超厚判定…", "business"),
    ("判定", "region.evaluate_defect", "表观缺陷判定…", "business"),
    ("判定", "region.evaluate_respray", "补喷判定…", "business"),
    ("判定", "region.accept", "接受修复…", "business"),
    ("判定", "region.ignore", "忽略区域…", "business"),
    ("判定", "region.partition", "区域分区…", "business"),
    ("规划", "plan.micropore", "微孔修复规划…", "business"),
    ("规划", "plan.over_thickness", "超厚修整规划…", "business"),
    ("规划", "plan.surface_defect", "表观缺陷修复规划…", "business"),
    ("规划", "plan.respray", "补喷规划…", "business"),
    ("路径", "path.point.insert", "插入路径点…", "business"),
    ("路径", "path.point.update", "编辑路径点…", "business"),
    ("路径", "path.point.delete", "删除路径点…", "business"),
    ("路径", "path.event.insert", "插入事件…", "business"),
    ("路径", "path.event.update", "编辑事件…", "business"),
    ("路径", "path.event.delete", "删除事件…", "business"),
    ("路径", "path.offset", "路径偏移…", "business"),
    ("路径", "path.extend", "延长路径…", "business"),
    ("路径", "path.block.delete", "删除路径块…", "business"),
    ("路径", "edit.undo", "撤销草稿", "local"),
    ("路径", "edit.redo", "重做草稿", "local"),
    ("路径", "edit.discard_draft", "放弃草稿…", "local"),
    ("视图", "view.fit", "适配视图", "local"),
    ("视图", "view.reset_camera", "重置相机", "local"),
    ("视图", "view.locate_selection", "定位选中项", "local"),
    ("视图", "view.project_tree", "工程资源", "local"),
    ("视图", "view.layers", "图层", "local"),
    ("视图", "view.properties", "属性", "local"),
    ("视图", "view.path_table", "路径点表", "local"),
    ("视图", "view.tasks", "任务", "local"),
    ("视图", "view.thickness", "膜厚测量", "local"),
    ("视图", "thickness.generate", "生成膜厚云图…", "business"),
    ("视图", "view.logs", "日志", "local"),
    ("视图", "view.reset_layout", "恢复默认布局", "local"),
    ("视图", "view.resource_monitor", "资源监控", "local"),
    ("视图", "resource.remove", "移除模型（可撤销）", "local"),
    ("视图", "resource.release", "删除模型 / 释放资源…", "business"),
    ("三维球", "view.pca_ball", "显示三维球", "local"),
    ("三维球", "view.edit_pca", "编辑 PCA", "local"),
    ("库管理", "library.quality", "质量标准库…", "business"),
    ("库管理", "library.process", "工艺知识库…", "business"),
    ("导出", "export.settings", "导出设置…", "business"),
    ("导出", "export.preview", "导出预览…", "business"),
    ("导出", "export.execute", "执行导出", "business"),
    ("任务", "task.details", "任务详情…", "local"),
    ("任务", "task.cancel", "取消任务", "business"),
    ("任务", "task.rerun", "重跑已取消的贴面任务", "local"),
    ("帮助", "help.about", "关于 ORTPSS", "local"),
    ("帮助", "help.workflow", "工作流程说明", "local"),
    ("帮助", "settings.preferences", "显示偏好…", "local"),
    ("帮助", "account.login", "登录…", "business"),
    ("帮助", "account.session", "会话信息…", "business"),
    ("预览", "preview.sample", "载入样例场景", "local"),
    ("预览", "preview.empty", "切换空场景", "local"),
    ("预览", "preview.data_directory", "设置测试数据目录…", "local"),
    ("预览", "preview.close", "关闭预览", "local"),
]
ACTION_SPECS = tuple(ActionSpec(action_id, text, route, menu) for menu, action_id, text, route in _ROWS)
OLD_NAMES = {
    "import.workpiece": "act_import_stl",
    "view.resource_monitor": "act_resource_monitor",
    "view.pca_ball": "act_pca_ball",
    "view.edit_pca": "act_edit_pca",
}
MENU_OBJECT_NAMES = {
    "工程": "menuProject", "编辑": "menuEdit", "导入": "menuImport", "判定": "menuRegion",
    "规划": "menuPlanning", "路径": "menuPath", "视图": "menuView",
    "库管理": "menuLibrary", "导出": "menuExport", "任务": "menuTask",
    "帮助": "menuHelp", "三维球": "menuPcaBall", "预览": "menuPreview",
}
_SHORTCUTS = {
    "project.new": "Ctrl+N",
    "project.open": "Ctrl+O",
    "project.save": "Ctrl+S",
    "project.save_as": "Ctrl+Shift+S",
    "app.exit": "Ctrl+Q",
    "view.fit": "Ctrl+0",
    "view.reset_camera": "Ctrl+Shift+0",
}


class ActionRegistry:
    def __init__(self, window: Any, existing_actions: dict[str, QAction] | None = None, *, include_preview: bool = True):
        self.actions: dict[str, QAction] = {}
        self.specs = tuple(
            spec for spec in ACTION_SPECS
            if spec.menu is not None and (include_preview or spec.menu != "预览")
        )
        existing_actions = existing_actions or {}
        for spec in self.specs:
            action = existing_actions.get(spec.action_id)
            if action is None and spec.action_id in OLD_NAMES:
                action = window.findChild(QAction, OLD_NAMES[spec.action_id])
            if action is None:
                action = QAction(spec.text, window)
                action.setObjectName(spec.action_id)
            action.setText(spec.text)
            action.setData(spec.action_id)
            if shortcut := _SHORTCUTS.get(spec.action_id):
                action.setShortcut(QKeySequence(shortcut))
            action.setStatusTip("打开对应界面；业务执行能力尚未接入" if spec.route == "business" else spec.text)
            if spec.action_id in POSE_HISTORY_ACTIONS:
                action.setStatusTip(f"{spec.text}（本次会话，每个模型最多 32 步）")
            if spec.action_id in {"edit.undo", "edit.redo", "edit.discard_draft"}:
                action.setEnabled(False)
                action.setStatusTip("草稿编辑尚未实现")
            self.actions[spec.action_id] = action

    def add_to_menus(self, menus: dict[str, Any]):
        for spec in self.specs:
            menu = menus.get(spec.menu)
            if menu is not None and self.actions[spec.action_id] not in menu.actions():
                menu.addAction(self.actions[spec.action_id])

    def add_to_toolbar(self, toolbar: Any, action_ids=None):
        ids = action_ids or ("project.new", "project.open", "project.save", "import.workpiece", "view.fit", "view.layers", "view.properties")
        for action_id in ids:
            toolbar.addAction(self.actions[action_id])


def build_action_registry(window, existing_actions=None, *, include_preview: bool = True):
    return ActionRegistry(window, existing_actions, include_preview=include_preview)

