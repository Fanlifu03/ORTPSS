# ORTPSS 交互层 (Interaction) 架构解释

## 1. 文件作用

| 文件 | 说明 |
| --- | --- |
| `interaction_architecture.pu` | 交互层细化架构图（PlantUML 源文件），描述交互层组件结构与信号关系 |
| `interaction_architecture.md` | 本文件，解释交互层架构的设计意图、组件职责与边界契约 |

交互层是四层架构的最上层，**直接与用户交互**（GUI），负责用户输入接收与成果输出显示。交互层代码统一位于 `src/interaction/` 目录下。

---

## 2. 交互层在总体架构中的定位

```
用户 (GUI) --> 交互层 (Interaction) --> 业务层 (Business) --> 服务层 (Service) --> 核心区 (Core)
```

- **下游**：将低频信号传给业务层（获取输入信号），接收业务层（成果调度器）的输出内容。
- **职责**：接收用户输入（按钮 / 文件 / 视口交互），节流后送入业务层；将成果通过显示与文件输出。
- **UI 基础**：基于 PySide6（Qt）与 pyvistaqt（3D 视口）。

---

## 3. 组件结构

```
交互层 (Interaction)
├── 输入 (Input)
│   ├── 按钮 (Button)
│   ├── 文件 (File)
│   ├── 视口交互 (ViewportInteraction)
│   ├── 输入交互器 (InputInteractor)
│   └── 高频节流器 (ThrottleCoalescer)
├── 输出 (Output)
│   ├── 输出交互器 (OutputInteractor)
│   ├── 显示 (Display)
│   └── 文件 (FileWriter)
└── GUI (PySide6 + pyvistaqt)
    ├── 主窗口 (MainWindow，.ui 定义经 QUiLoader 加载)
    ├── 文件导入对话框 (FileImportDialog)
    ├── 3D 视口 (ViewportWidget)
    └── 资源监控面板 (ResourceMonitorPanel，按钮切换显示)
```

### 3.1 输入 (Input)

| 组件 | 职责 |
| --- | --- |
| 按钮 | 捕获按钮点击信号 |
| 文件 | 捕获文件打开 / 保存信号 |
| 视口交互 | 捕获 3D 视口鼠标事件（pyvistaqt） |
| 输入交互器 | 汇总各类输入信号，统一处理 |
| 高频节流器 | 高频事件节流合并为低频信号 |

### 3.2 输出 (Output)

| 组件 | 职责 |
| --- | --- |
| 输出交互器 | 接收成果内容，分发到显示与文件 |
| 显示 | 3D 视口 / 界面显示成果 |
| 文件 | 成果写入文件（工程文件持久化） |

### 3.3 GUI (PySide6 + pyvistaqt)

| 组件 | 职责 |
| --- | --- |
| 主窗口 | 界面装配（.ui 经 QUiLoader 加载）、动作信号、跨线程渲染桥（Qt 信号回 GUI 线程）、承载资源监控面板停靠位（工具栏按钮勾选显示 / 隐藏）、快照回传转发 |
| 文件导入对话框 | 文件选择（STL / URDF 等过滤器） |
| 3D 视口 | pyvistaqt 实时 OpenGL 渲染（add_mesh / render） |
| 资源监控面板 | 右侧停靠（默认隐藏，按钮切换），周期发起快照请求；接收主窗口转发的快照渲染三列表格（文件名 / 状态 / PCA 全参数） |

---

## 4. 交互层内部关系

| 信号 | 方向 | 说明 |
| --- | --- | --- |
| 按钮信号 | 按钮 → 输入交互器 | 点击事件 |
| 文件信号 | 文件 → 输入交互器 | 文件事件 |
| 视口鼠标事件 | 视口交互 → 输入交互器 | 3D 视口事件 |
| 高频事件 | 输入交互器 → 高频节流器 | 待节流 |
| 显示信号 | 输出交互器 → 显示 | 渲染显示 |
| 文件信号 | 输出交互器 → 文件 | 写入文件 |
| 菜单动作 | 主窗口 → 文件（FileHandler） | 导入文件入口（对话框选路径） |
| 资源监控请求 | 资源监控面板 → 输入交互器 | 周期发起（resource_monitor 信号，经节流） |
| Qt 显示信号 | 显示 → 主窗口 | 跨线程回 GUI 线程（唯一跨线程移交） |
| 渲染 | 主窗口 → 3D 视口 | add_mesh + render |

---

## 5. 边界契约

### 5.1 下游（业务层）

| 信号 | 方向 | 说明 |
| --- | --- | --- |
| 低频信号 | 高频节流器 → 获取输入信号 | 输入进入业务层 |
| 输出内容 | 成果调度器 → 输出交互器 | 成果从业务层返回 |

### 5.2 层外（日志服务）

| 信号 | 方向 | 说明 |
| --- | --- | --- |
| 日志事件 | 输入交互器 → 日志服务 | 横切关注点 |
| 日志事件 | 输出交互器 → 日志服务 | 横切关注点 |

---

## 6. 与总体架构的对应关系

| 总体架构组件 | 交互层组件 | 说明 |
| --- | --- | --- |
| 输入（按钮 / 文件 / 视口交互 / 输入交互器 / 高频节流器） | 保持一致 | 输入链路完整 |
| 输出（输出交互器 / 显示 / 文件） | 保持一致 | 输出链路完整 |
| 日志服务（层外） | 日志服务 | 输入 / 输出交互器发送日志事件 |

---

## 7. 代码文件结构（已实现）

```
src/interaction/
├── interaction_architecture.pu        # 交互层架构图
├── interaction_architecture.md        # 本解释文档
├── input/                             # 输入
│   ├── __init__.py
│   ├── button.py                      # 按钮（可绑定业务信号 kind / payload）
│   ├── file_handler.py                # 文件（打开 / 保存信号）
│   ├── viewport_interaction.py        # 视口交互（高频事件，可选绑定 pyvistaqt）
│   ├── input_interactor.py            # 输入交互器（统一处理，低频直通 / 高频节流）
│   └── throttle_coalescer.py          # 高频节流器（同 kind 合并最新状态，定时下发）
└── output/                            # 输出
    ├── __init__.py
    ├── output_interactor.py           # 输出交互器（分发到显示与文件）
    ├── display.py                     # 显示（渲染回调，可选绑定 pyvistaqt 视口）
    └── file_writer.py                 # 文件（JSON 持久化读写）
└── gui/                               # GUI（PySide6 + pyvistaqt）
    ├── __init__.py
    ├── main_window.ui / main_window.py    # 主窗口（.ui 定义，QUiLoader 加载）
    ├── file_import_dialog.py          # 文件导入对话框
    ├── viewport_widget.py             # 3D 视口（pyvistaqt 实时渲染）
    └── resource_monitor_panel.ui / .py   # 资源监控面板（按钮切换显示，快照经业务层请求）
```

> 说明：代码结构遵循核心区 / 服务层 / 业务层惯例（模块直接位于层目录下）。输入链路：按钮 / 文件 / 视口 → 输入交互器 →（低频直通 / 高频节流）→ 业务层获取输入信号；输出链路：业务层成果调度器 → 输出交互器 → 显示 / 文件。Qt / pyvistaqt 采用惰性导入与回调绑定，无 GUI 环境亦可运行。**资源监控面板**位于 `gui/`（主窗口工具栏按钮切换显示，默认隐藏）：周期经输入交互器发起 resource_monitor 请求（交互层 → 业务层 → 服务层快照），快照沿成果通路（显示模块 → 成果调度器 → 输出交互器）回传，主窗口转发面板渲染。
