# 功能四：三维球（PCA 可视化）— 设计与实现

> 范围：本文件夹描述**三维球**功能——把模型的 PCA 结果绘制成 3D 可视化标志物（质心球 + 三主轴箭头）。
> 状态：**✅ 已实现**（2026-09-21，PCA 可视化 + PCA 编辑改位姿）。`_compute_pca` 与 `pca_to_transform` 统一实现于共享模块 `pca_lib.py`（库函数 / 纯函数，功能一与功能四共用）。

## 1. 功能概述

三维球 = **PCA 的图形化呈现 + 位姿编辑会话（数值 + 拖拽二合一）**：

- **可视化**：选中模型后，在 3D 视口中于模型**质心**处绘制三根**主轴箭头**（方向 = `pca.axes`，三箭等长 = 模型包围盒对角线 × 0.4）与一个**基准球**（质心标志），直观展示模型的主方向与分布；
- **编辑改位姿（编辑会话：数值 + 拖拽二合一）**：视图菜单「编辑 PCA」打开**非模态**数值编辑对话框（质心 xyz / 主轴旋转 / 主轴缩放，预填当前值），同时激活三维球拖拽手柄。三维球按 **SW/SE 三重轴语义**交互：**拖主轴箭头** = 沿该主轴平移（约束到轴线，垂直拖动分量被忽略）、**拖旋转圆环** = 绕该主轴旋转（环面垂直于主轴，鼠标射线投到环面平面求真实转角）、**拖中心球** = 相机平行平面内自由平移。手柄**悬停高亮**（变黄），拖拽中状态栏**实时读数**（平移量 / 旋转角），**Esc 取消**本次拖拽（位姿还原、不落地）。松手与对话框确认共用同一条 `model_transform` 信号落地（服务层固化进顶点 + 重算 PCA + 重渲染），重渲染后**对话框预填值实时刷新**。拖拽手柄**仅在编辑会话内**生效（非会话期视角交互与原生完全一致）；关闭对话框 / Esc 退出会话。「编辑 PCA」属于三维球功能（仅三维球开启时可用），整个功能不依赖资源监控面板。

**数据流一句话**（线程归属见 §5）：

```text
勾选「三维球」/ 选中模型变化 → 主窗口经业务层发 display 信号（block, path="pca"）
  → ServiceManager._handle_display → DisplayModule.display_async（非阻塞提交读取，许可校验）
  → 读取任务从内存读出 pca → 成果通路回传 pca dict → Qt 信号 → 主窗口识别 → 绘制三维球
  （pv.Sphere 质心球 + pv.Arrow 主轴×3，GUI 线程，actor 名 pca_ball_*）
```

## 2. 实现方案

| 项 | 方案 |
| --- | --- |
| 数据来源 | `stl_<文件名>` 块（当前选中模型的独立块，功能一已落块）的 `pca` 标签：`{"center", "axes"（方差降序）, "values"}`；绘制时经业务层 `display` 信号**异步从内存读取**（`display_async` → 读取模块 → 线程处理器，许可校验；非阻塞，结果沿成果通路回传）——与 mesh 显示同构，不用快照缓存（避免滞后） |
| 质心球 | `pv.Sphere(radius=0.05×对角线, center=center)`，半透明（`opacity=0.5`），作为球心标志 |
| 三主轴箭头 | `pv.Arrow(start=center, direction=axes[i], scale=L)` ×3；**三箭等长**（`L` = 模型包围盒对角线 × 0.4，方向随 `pca.axes` 变化）；RGB 三色区分第一/二/三主轴 |
| actor 命名 | 质心球 `pca_ball_center` + 主轴 `pca_ball_axis1..3`（绘制前先移除旧组，随选中模型自动刷新） |
| 拖拽改位姿 | SW/SE 三重轴手柄（**仅编辑会话内生效**）：**箭头**=沿主轴平移（屏幕位移投到轴线）、**旋转环**（垂直于主轴的圆环网格）=绕主轴旋转（鼠标射线与环面平面求交得真实转角）、**中心球**=相机平行平面自由平移；命中测试走**屏幕空间**（箭头按线段、环按投影圆折线、球按投影半径，最近手柄胜出，无视遮挡）；拖拽预览同步施加到模型与球 actor（`SetUserMatrix`）并显式渲染，松手经 `model_transform` 信号落地；悬停高亮（变黄）、状态栏实时读数、Esc 取消还原 |
| 显隐控制 | 视图菜单可勾选项「三维球（PCA）」（默认关）；勾选开启时对当前选中模型绘制；模型重渲染 / 选中切换自动重绘 |

## 3. 使用的代码（已实现，逐字摘自 `src/`）

| # | 文件 | 层 | 在本功能中的角色 |
| --- | --- | --- | --- |
| 1 | `src/service/execution/one_shot_compute/stl_import_module.py` | 服务 | PCA 计算落块（经 `pca_lib.compute_pca`）与显示回传模式（`display_async`）——本功能的数据来源与链路模板 |
| 2 | `src/service/execution/one_shot_compute/pca_lib.py` | 服务 | PCA 共享计算：`compute_pca`（特征分解）+ `pca_to_transform`（由新旧 PCA 推导变换矩阵，纯函数） |
| 3 | `src/service/memory_access/display_module.py` | 服务 | `display_async`：非阻塞提交读取任务；`_dispatch` 沿成果通路回传 |
| 4 | `src/service/memory_access/memory_read_module.py` | 服务 | 读取任务提交线程处理器（许可校验） |
| 5 | `src/service/execution/thread_processor.py` | 服务 | `ortpss-svc` 线程池执行读取任务 |
| 6 | `src/core/dynamic_memory/block/dynamic_memory_block.py` | 核心 | `pca` 标签读取 |
| 7 | `src/service/service_manager.py` | 服务 | `_handle_display`：display 信号处理（非阻塞提交读取） |
| 8 | `src/business/scheduler/module_interaction.py` | 业务 | 未注册 kind 转发服务调度器 |
| 9 | `src/interaction/input/input_interactor.py` | 交互 | `handle_display`：打包 display 信号（低频直通） |
| 10 | `src/business/scheduler/result_scheduler.py` / `src/interaction/output/*` | 业务/交互 | 成果回传通路（pca dict 回到主窗口） |
| 11 | `src/interaction/gui/viewport_widget.py` | 交互 | `draw_pca_ball` / `remove_pca_ball`：三维球绘制与移除 |
| 12 | `src/interaction/gui/main_window.py` | 交互 | pca dict 识别、绘制触发、视图菜单接线、「编辑 PCA」入口 |
| 13 | `src/interaction/gui/pca_edit_dialog.py` | 交互 | PCA 编辑对话框：数值输入（质心 / 欧拉角 / 缩放）→ 调用 `pca_to_transform` 推导矩阵 |
| 14 | `src/service/execution/one_shot_compute/model_transform_module.py` | 服务 | `ModelTransformModule`：单任务读-变-写（读 mesh → apply_transform → 重算 PCA → 直写 → display_async 重渲染） |
| 15 | `src/interaction/input/input_interactor.py` | 交互 | `handle_model_transform`：打包 model_transform 信号（低频直通） |
| 16 | `src/service/service_manager.py` | 服务 | `_handle_model_transform`：矩阵校验并委托模型位姿模块 |

## 4. 代码之间如何运转（按执行顺序，已实现）

### 第 0 步：前置（已完成）

导入作业已把 `pca`（质心/主轴/方差）落块（功能一第 8 步）；视口-面板选中联动已就绪（功能二 §7）。

### 链路 V：绘制三维球

1. 用户勾选视图菜单「三维球（PCA）」（或切换选中模型）；
2. 主窗口经输入交互器发 **`display` 信号**（`block=<当前选中模型的块 stl_<文件名>>, path="pca"`，低频直通）→ 业务层转发 → `ServiceManager._handle_display` → `DisplayModule.display_async`（**非阻塞**提交读取任务，许可校验）；
3. 读取任务（`ortpss-svc` worker）执行 `block.get("pca")` **从动态内存读出 pca**，经成果通路（`_dispatch` → 成果调度器 → 显示 → Qt 信号）回到主窗口；
4. 主窗口识别 pca dict（含 `axes` / `center` 键）→ 绘制三维球：`pv.Sphere` 质心球 + `pv.Arrow`×3 主轴（**三箭等长** = 模型包围盒对角线 × 0.4），`add_mesh(name="pca_ball_*")`；
5. 模型重渲染 / 选中切换 → 重发 display 信号 → 重绘（同名替换）；每次绘制都是**一次独立的内存读取**——与 mesh 显示同构，不用快照缓存（避免滞后）。

### 链路 D：拖拽改位姿（已实现，编辑会话内）

1. 用户点击「编辑 PCA」打开非模态对话框 → 主窗口 `set_pose_edit_active(True)` **进入编辑会话**（关闭对话框 / Esc → `set_pose_edit_active(False)` 退出）；
2. 会话内按下三维球手柄（**三维球感知交互样式** `_GizmoStyle`——继承 pyvista `InteractorStyleTrackballCamera`、经 `iren.style` 官方入口安装，`_pose_edit_active` 门控 → 屏幕空间最近手柄命中 → 拖拽会话；**非会话不安装该样式，视角交互与原生完全一致**；会话内命中即吞掉按下事件——不调基类，相机不进入旋转；未命中交回基类，视角正常旋转）；
3. 拖拽预览（GUI 线程，move 由样式观察器全权接管分发）：**箭头** = 位移投到主轴（轴线约束），**圆环** = 鼠标射线与环面平面求交的真实转角（过质心，Rodrigues），**中心球** = 相机平行平面自由平移——合成 4x4 预览矩阵实时 `SetUserMatrix` 到模型与三维球 actor 并**显式 `render()`**，状态栏实时读数（`平移: 沿主轴 +12.3` / `旋转: 绕主轴 +23.4°`）；非拖拽移动则手动驱动基类 trackball（相机旋转，无双重处理——实测 style 上挂 MouseMove 观察器会压制 C++ 旋转，故 move 分发由观察器全权负责）；
4. 松手（`LeftButtonReleaseEvent`）：读模型 actor 累积矩阵（行主序 16 元素）→ 主窗口发 **`model_transform` 信号** → **复用链路 P 的落地管道**（单任务读-变-写：位姿固化进顶点 + 重算 PCA + display_async 重渲染）；
5. 重渲染后 actor 重建（预览矩阵随旧 actor 销毁，落地位姿即最终位姿）、三维球按新 pca 重绘、**编辑对话框预填值实时刷新**（`update_pca`：质心跟随新值、旋转 / 缩放相对新基线复位）——数值编辑与拖拽编辑始终作用于同一份最新位姿；
6. 未移动（仅点击）不落地；**Esc 取消本次拖拽**（位姿还原为拖拽前、不落地，Qt 应用级快捷键——VTK 按键事件在本环境不到达 style）；拖拽中退出会话 / 球被移除（勾选关闭 / 切换选中）即取消拖拽。

### 数据形态（已实现）

| 阶段 | 数据 |
| --- | --- |
| pca 输入 | `pca` 标签：`{"center": [3], "axes": [3][3], "values": [3]}`（方差降序） |
| 三维球 actor | 质心球（半径 0.05×对角线）+ 3 箭头（等长 0.4×对角线），名 `pca_ball_center` / `pca_ball_axis1..3` |

### 线程与时序（已实现）

| 步骤 | 线程 |
| --- | --- |
| 勾选 / 选中变化 / display 请求 | GUI 线程（低频直通） |
| pca 读取任务（display_async） | `ortpss-svc`（线程处理器，许可校验）；GUI 线程**非阻塞** |
| 三维球绘制 | GUI 线程（Qt 信号回传后） |
| 拖拽预览（平移 / 旋转） | GUI 线程（三维球感知交互样式分发，纯 actor 矩阵 + 显式 render，不动内存） |
| 拖拽落地（model_transform） | GUI 线程发信号 → `ortpss-svc` 单任务读-变-写（同链路 P） |

### 失败路径（已实现）

| 失败点 | 行为 |
| --- | --- |
| `pca` 缺失（退化网格） | `compute_pca` 返回 None → 面板 PCA 列显示 `—`；display 信号读取回传 None → 不绘制 |
| 未选中模型 | 勾选三维球时状态栏提示「请先导入模型」；「编辑 PCA」提示「PCA 未计算」 |
| 读取许可缺失 / 线程池停止 | 既有失败路径（`PermissionError` / `RuntimeError` → `on_error`） |
| 编辑目标非法（轴不正交 / σ 非正） | 对话框返回 None → 状态栏提示「目标值非法」 |
| 拖拽落地失败（许可 / 块缺失等） | 复用链路 P 失败路径（`on_error` → 状态栏 / 日志）；视口保留拖拽预览位姿，可重新拖拽重试 |
| 拖拽中勾选关闭 / 切换选中 | 拖拽会话取消，预览随 actor 重建消失 |

## 5. 设计要点

1. **显示走内存**：三维球数据每次绘制都从动态内存块读取（经读取模块 + 许可），不用快照缓存——与 mesh 显示同构。
2. **非阻塞**：`display_async` 提交即返回，不阻塞 GUI / 节流线程（同步读会挂死节流干道，已规避）。
3. **PCA 计算统一**：`pca_lib.compute_pca` 为唯一实现（库函数），导入落块与本功能共用。
4. **PCA 编辑改位姿（已实现）**：对话框内 `pca_to_transform` 由新旧 PCA 推导 T（纯函数，pca_lib）→ `model_transform` 信号（低频直通）→ 单任务读-变-写（许可、版本自增）→ 重算 PCA ≈ 目标 → display_async 重渲染 + 三维球重绘。「编辑 PCA」属于三维球功能，随勾选启用 / 置灰。
5. **与联动的关系**：三维球跟随「当前选中模型」（功能二 §7 的联动结果），随选中切换与重渲染自动重绘；「编辑 PCA」作用于当前选中行对应的块。
6. **拖拽改位姿（已实现，方案=编辑会话内的 SW/SE 三重轴）**：拖拽并入「编辑 PCA」——打开对话框即进入位姿编辑会话，数值编辑与拖拽编辑二合一、共用同一条落地管道，拖拽落地后对话框预填值实时刷新。交互手柄语义与 SolidWorks / Solid Edge 三重轴一致：**箭头=轴向平移、旋转环=绕轴旋转、中心球=平面平移**，悬停高亮、实时读数、Esc 取消。交互五原则：**会话门控**（拖拽仅 `_pose_edit_active` 时生效）、**预览不落内存**（拖拽只动 actor 矩阵 + 显式渲染，松手才发信号）、**落地复用既有管道**（`model_transform` 信号 → 单任务读-变-写，无新增信号类型）、**命中测试走屏幕空间**（最近手柄胜出、无视遮挡，质心球在封闭模型内部不被表面抢走）、**轴线/环面约束**（平移投影到轴线，旋转用射线-环面平面求交的真实空间角）。矩阵工具为纯函数（`_mat_translate` / `_mat_rotate_about` / `_make_ring`，viewport_widget 模块级，可独立测试）。
