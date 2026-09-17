# -*- coding: utf-8 -*-
"""一次性文档同步脚本（分层面板改造，跑完即删）。"""
import io


def sub(path, pairs):
    s = io.open(path, encoding="utf-8").read()
    for old, new in pairs:
        assert old in s, "NOT FOUND in %s: %r" % (path, old[:60])
        s = s.replace(old, new)
    io.open(path, "w", encoding="utf-8").write(s)
    print("updated:", path)


# ---------- README ----------
sub(
    r"E:\ORTPSS\README.md",
    [
        (
            "│   │   └── gui/                  # GUI（主窗口 .ui / 3D 视口；资源监控面板由服务层资源管理器自包含创建）",
            "│   │   └── gui/                  # GUI（主窗口 .ui / 3D 视口 / 资源监控面板，按钮切换显示）",
        ),
        (
            "- **内存访问链路**：内存读取 / 写入模块 → 线程处理器 → 动态内存块（异步，经许可）；块分配由服务管理器经外部动态内存管理器任务化下发；资源管理器为自包含监控功能（监控器 + 面板，只向下读取、不与上层交流）；显示模块从读取模块取数 → 成果调度器",
            "- **内存访问链路**：内存读取 / 写入模块 → 线程处理器 → 动态内存块（异步，经许可）；块分配由服务管理器经外部动态内存管理器任务化下发；资源管理器提供监控快照（面板请求经交互层 → 业务层 resource_monitor 信号下发，快照沿成果通路回传）；显示模块从读取模块取数 → 成果调度器",
        ),
        (
            "- **资源监控面板**：右侧停靠，实时显示动态内存块（文件名 / 状态 / PCA 全参数：主轴方向、各轴方差、质心），刷新间隔可调，程序运行时直接显示；面板由服务层资源管理器自包含创建（`resource_manager/` 文件夹，只向下读取、不与上层交流），装配层嵌入主窗口",
            "- **工具栏按钮「资源监控」**：勾选显示 / 隐藏资源监控面板（默认隐藏）\n- **资源监控面板**：右侧停靠，实时显示动态内存块（文件名 / 状态 / PCA 全参数：主轴方向、各轴方差、质心），刷新间隔可调；快照请求经交互层 → 业务层（resource_monitor 信号）→ 服务层资源管理器，沿成果通路回传面板",
        ),
        (
            "界面由 Qt Designer 的 `src/interaction/gui/main_window.ui` 文件定义（菜单 / 视口容器 / 状态栏），运行时经 QUiLoader 加载，可用 Qt Designer 直接编辑。",
            "界面由 Qt Designer 的 `src/interaction/gui/main_window.ui` 文件定义（菜单 / 工具栏 / 视口容器 / 状态栏），运行时经 QUiLoader 加载，可用 Qt Designer 直接编辑。",
        ),
    ],
)

# ---------- interaction_architecture.md ----------
sub(
    r"E:\ORTPSS\src\interaction\interaction_architecture.md",
    [
        (
            "└── GUI (PySide6 + pyvistaqt)\n    ├── 主窗口 (MainWindow，.ui 定义经 QUiLoader 加载)\n    ├── 文件导入对话框 (FileImportDialog)\n    └── 3D 视口 (ViewportWidget)\n```",
            "└── GUI (PySide6 + pyvistaqt)\n    ├── 主窗口 (MainWindow，.ui 定义经 QUiLoader 加载)\n    ├── 文件导入对话框 (FileImportDialog)\n    ├── 3D 视口 (ViewportWidget)\n    └── 资源监控面板 (ResourceMonitorPanel，按钮切换显示)\n```",
        ),
        (
            "| 主窗口 | 界面装配（.ui 经 QUiLoader 加载）、动作信号、跨线程渲染桥（Qt 信号回 GUI 线程）、承载资源监控面板停靠位（面板由服务层资源管理器自包含创建，装配层注入） |",
            "| 主窗口 | 界面装配（.ui 经 QUiLoader 加载）、动作信号、跨线程渲染桥（Qt 信号回 GUI 线程）、承载资源监控面板停靠位（工具栏按钮勾选显示 / 隐藏）、快照回传转发 |",
        ),
        (
            "| 3D 视口 | pyvistaqt 实时 OpenGL 渲染（add_mesh / render） |",
            "| 3D 视口 | pyvistaqt 实时 OpenGL 渲染（add_mesh / render） |\n| 资源监控面板 | 右侧停靠（默认隐藏，按钮切换），周期发起快照请求；接收主窗口转发的快照渲染三列表格（文件名 / 状态 / PCA 全参数） |",
        ),
        (
            "| 菜单动作 | 主窗口 → 文件（FileHandler） | 导入文件入口（对话框选路径） |",
            "| 菜单动作 | 主窗口 → 文件（FileHandler） | 导入文件入口（对话框选路径） |\n| 资源监控请求 | 资源监控面板 → 输入交互器 | 周期发起（resource_monitor 信号，经节流） |",
        ),
        (
            "    └── resource_monitor_panel.ui / .py   # （已移至服务层 resource_manager/，自包含监控 UI）",
            "    └── resource_monitor_panel.ui / .py   # 资源监控面板（按钮切换显示，快照经业务层请求）",
        ),
        (
            "Qt / pyvistaqt 采用惰性导入与回调绑定，无 GUI 环境亦可运行。**资源监控面板**已移至服务层 `resource_manager/` 文件夹（自包含监控功能，不与上层交流）：主窗口仅提供停靠位，面板由资源管理器 `create_panel` 创建、装配层注入嵌入。",
            "Qt / pyvistaqt 采用惰性导入与回调绑定，无 GUI 环境亦可运行。**资源监控面板**位于 `gui/`（主窗口工具栏按钮切换显示，默认隐藏）：周期经输入交互器发起 resource_monitor 请求（交互层 → 业务层 → 服务层快照），快照沿成果通路（显示模块 → 成果调度器 → 输出交互器）回传，主窗口转发面板渲染。",
        ),
    ],
)

# ---------- interaction_architecture.pu ----------
sub(
    r"E:\ORTPSS\src\interaction\interaction_architecture.pu",
    [
        (
            '        component "3D 视口\\nViewportWidget" as GUI_Viewport\n    }\n}',
            '        component "3D 视口\\nViewportWidget" as GUI_Viewport\n        component "资源监控面板\\nResourceMonitorPanel\\n(按钮切换显示)" as GUI_Panel\n    }\n}',
        ),
        (
            "GUI_Window --> pres_file : 菜单动作（经 FileImportDialog 选路径）\npres_disp --> GUI_Window : Qt 信号（跨线程回 GUI 线程）\nGUI_Window --> GUI_Viewport : add_mesh + render",
            "GUI_Window --> pres_file : 菜单动作（经 FileImportDialog 选路径）\npres_disp --> GUI_Window : Qt 信号（跨线程回 GUI 线程）\nGUI_Window --> GUI_Viewport : add_mesh + render\nGUI_Panel --> App_Input : resource_monitor 请求（周期，经节流）\npres_disp ..> GUI_Panel : 快照回传（主窗口转发 update_snapshot）",
        ),
    ],
)

# ---------- service_architecture.md ----------
sub(
    r"E:\ORTPSS\src\service\service_architecture.md",
    [
        (
            "| 资源管理器 | 自包含监控功能（门面 + 监控器 + 监控面板，`resource_manager/` 文件夹）：只向下读取，不与上层交流（不接收业务层信号、不回传成果调度器） |",
            "| 资源管理器 | 动态内存监控（门面 + 监控器，`resource_manager/` 文件夹）：`resource_monitor` 信号触发生成快照，沿成果通路回传；监控 UI 在交互层（按钮切换显示） |",
        ),
        (
            "信号类型包括 `compute` / `stl_import` / `simulation_start` / `simulation_stop` / `simulation_step` / `comm_send` / `allocate` / `read` / `write` / `display`。",
            "信号类型包括 `compute` / `stl_import` / `simulation_start` / `simulation_stop` / `simulation_step` / `comm_send` / `allocate` / `read` / `write` / `display` / `resource_monitor`。",
        ),
        (
            "**资源管理器**（`resource_manager/` 文件夹）为**自包含监控功能**（门面 + 监控器 + 监控面板）：只向下读取（块元数据直读核心层，标签值经监控器 → 读取模块 → 线程处理器），不与上层交流；块分配不经资源管理器，块释放无服务层信号入口（核心层 `deallocate` 提供）。",
            "**资源管理器**（`resource_manager/` 文件夹：门面 + 监控器）提供动态内存监控：`resource_monitor` 信号触发生成快照（块元数据直读核心层，标签值经监控器 → 读取模块 → 线程处理器），经显示模块沿成果通路回传 GUI 面板（交互层，按钮切换显示）；块分配不经资源管理器，块释放无服务层信号入口（核心层 `deallocate` 提供）。",
        ),
    ],
)

# ---------- service_architecture.pu ----------
sub(
    r"E:\ORTPSS\src\service\service_architecture.pu",
    [
        (
            '        package "资源管理器\\nResourceManager\\n(resource_manager/，自包含监控)" as Res_Manager #E8F0FE {\n            component "门面\\nResourceManager" as Svc_Res\n            component "监控器\\nMonitor" as Svc_Res_Mon\n            component "资源监控面板\\nResourceMonitorPanel" as Svc_Res_Panel #FCE4D6\n        }',
            '        package "资源管理器\\nResourceManager\\n(resource_manager/)" as Res_Manager #E8F0FE {\n            component "门面\\nResourceManager" as Svc_Res\n            component "监控器\\nMonitor" as Svc_Res_Mon\n        }',
        ),
        (
            "' --- 内存访问模块内部 ---\nSvc_Res_Mon --> Svc_Read : 监控（调用读取）\nSvc_Res_Panel ..> Svc_Res : 周期轮询（snapshot）\nSvc_Display --> Svc_Read : 获取数据",
            "' --- 内存访问模块内部 ---\nSvc_Res_Mon --> Svc_Read : 监控（调用读取）\nSvc_Display --> Svc_Read : 获取数据",
        ),
        (
            "Core_Compute --> Svc_StlImport : 调度（stl_import）",
            "Core_Compute --> Svc_StlImport : 调度（stl_import）\nCore_Compute --> Svc_Res : 调度（resource_monitor 快照）",
        ),
    ],
)

# ---------- resource_manager_design.md ----------
sub(
    r"E:\ORTPSS\src\service\memory_access\resource_manager\resource_manager_design.md",
    [
        (
            "| `resource_manager.py` | 资源管理器（门面）：monitor / snapshot / create_panel |\n| `monitor.py` | 监控器：经内存读取模块读取块内数据 |\n| `resource_monitor_panel.py` / `.ui` | 资源监控面板：自包含 UI（周期轮询快照，表格展示文件名 / 状态；选中行输出模型 PCA） |",
            "| `resource_manager.py` | 资源管理器（门面）：monitor / snapshot |\n| `monitor.py` | 监控器：经内存读取模块读取块内数据 |",
        ),
        (
            "资源管理器是服务层内存访问模块的子组件，**自包含的动态内存监控功能**：\n监控器 + 监控面板同处 `resource_manager/` 文件夹，整个功能**不与上层交流**\n（不接收业务层信号、不回传成果调度器），只向下读取（核心层）。",
            "资源管理器是服务层内存访问模块的子组件，提供**动态内存监控**：\n`resource_monitor` 信号（交互层面板周期发起，经业务层）触发生成快照，\n快照沿成果通路（显示模块 → 成果调度器 → 输出交互器 → Qt 信号）回传面板。\n监控 UI 不在本包：资源监控面板位于交互层 `interaction/gui/`（按钮切换显示）。",
        ),
        (
            "| 门面 (ResourceManager) | `resource_manager.py` | `monitor`（监控读取）/ `snapshot`（快照）/ `create_panel`（UI 工厂） | — |\n| 监控器 (Monitor) | `monitor.py` | 经读取模块读取块内标签值（支持静默） | 内存读取模块 |\n| 监控面板 (ResourceMonitorPanel) | `resource_monitor_panel.py/.ui` | QTimer 周期轮询快照，表格展示（文件名 / 状态 / PCA 全参数） | 门面 `snapshot` |",
            "| 门面 (ResourceManager) | `resource_manager.py` | `monitor`（监控读取）/ `snapshot`（快照） | 服务管理器（信号触发） |\n| 监控器 (Monitor) | `monitor.py` | 经读取模块读取块内标签值（支持静默） | 内存读取模块 |",
        ),
        (
            "门面 create_panel ──绑定 snapshot──▶ 资源监控面板（QTimer 周期轮询）\n门面 snapshot ──块元数据直读──▶ 核心层动态内存管理器（block_names / get_block / keys）\n门面 snapshot ──monitor(静默)──▶ 监控器 ──read──▶ 内存读取模块 ──▶ 线程处理器（许可校验）──▶ 动态内存块\n装配层（main.py）──嵌入主窗口停靠位 + start()──▶ 面板（仅装配，数据不经上层）",
            "面板（交互层，按钮切换显示）──QTimer 周期──▶ 输入交互器 ──resource_monitor 信号──▶ 业务层 ──▶ 服务管理器\n服务管理器 ──snapshot()──▶ 门面 ──块元数据直读──▶ 核心层动态内存管理器（block_names / get_block / keys）\n门面 snapshot ──monitor(静默)──▶ 监控器 ──read──▶ 内存读取模块 ──▶ 线程处理器（许可校验）──▶ 动态内存块\n门面快照 ──显示模块 dispatch_result──▶ 成果调度器 ──▶ 输出交互器 ──▶ 显示 ──Qt 信号──▶ 主窗口 ──转发──▶ 面板",
        ),
        (
            "- **只向下读取，不与上层交流**：监控链路不接收业务层信号、不经成果调度器回传；面板经装配层嵌入主窗口（仅布局装配，数据路径完全在包内）。",
            "- **分层闭环**：面板（交互层）周期请求 → 业务层 resource_monitor 信号 → 服务层快照 → 成果通路回传面板——为后续资源管理功能（如面板触发的块操作）保留完整管道。",
        ),
        (
            "- **UI 惰性加载**：`create_panel` 在无 PySide6 环境时返回 `None`（服务层不硬依赖 Qt）；包 `__init__` 不导入面板模块。",
            "- **UI 在交互层**：面板位于 `interaction/gui/`，服务层不依赖 Qt；快照数据契约 `list[dict]`（block / version / closed / items）不变。",
        ),
    ],
)

# ---------- main.py.md ----------
sub(
    r"E:\ORTPSS\src\main.py.md",
    [
        (
            "    Main->>Ctx: 装配四层 + 日志\n    Ctx-->>Main: ctx\n    Main->>Ctx: svc.resource.create_panel()（面板自包含创建）\n    Main->>W: 构造主窗口（注入各组件 + resource_panel）\n    Main->>W: show() + resource_panel.start()",
            "    Main->>Ctx: 装配四层 + 日志\n    Ctx-->>Main: ctx\n    Main->>W: 构造主窗口（注入各组件；面板由窗口内部构造，按钮切换显示）",
        ),
        (
            "| `service/memory_access/resource_manager/` | 资源监控面板（自包含监控功能：门面 + 监控器 + 面板，只向下读取、不与上层交流）；`main()` 经 `svc.resource.create_panel()` 创建并注入主窗口停靠位、`start()` 启动轮询 |",
            "| `service/memory_access/resource_manager/` | 资源管理器（门面 + 监控器）：`resource_monitor` 信号触发生成快照；监控面板在交互层 `interaction/gui/`（主窗口按钮切换显示），快照沿成果通路回传 |",
        ),
    ],
)

# ---------- FunctionDescription.md ----------
sub(
    r"E:\ORTPSS\FunctionDescription\FunctionDescription.md",
    [
        (
            "| [`02_ResourceManager/`](02_ResourceManager/02_ResourceManager.md) | 资源管理器（自包含动态内存监控：门面 + 监控器 + 监控面板同文件夹，只向下读取、不与上层交流） | ✅ 已写 |",
            "| [`02_ResourceManager/`](02_ResourceManager/02_ResourceManager.md) | 资源管理器（动态内存监控：面板在交互层按钮切换显示，快照请求经交互层 → 业务层 → 服务层，沿成果通路回传） | ✅ 已写 |",
        ),
    ],
)

print("ALL DOCS UPDATED")
