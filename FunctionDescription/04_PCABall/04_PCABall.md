# 功能四：三位球（PCA 可视化与模型位姿调整）— 设计

> 范围：本文件夹描述**三位球**功能——把模型的 PCA 结果绘制成 3D 可视化标志物（质心球 + 三主轴箭头），并支持在 3D 视口中对模型进行**平移和旋转**（变换经分层链路写回动态内存）。
> 状态：**📐 设计完成，待实现**。本文档为实现方案（现有代码逐字摘录 + 计划新增代码说明）；实现完成后，代码片段将替换为 `src/` 逐字摘录并与实现同步。

## 1. 功能概述

三位球 = **PCA 的图形化呈现 + 模型位姿交互手柄**，分两个阶段实现：

- **阶段一（PCA 可视化）**：选中模型后，在 3D 视口中于模型**质心**处绘制三根**主轴箭头**（方向 = `pca.axes`，长度 ∝ 各轴方差）与一个**基准球**（质心标志）；球与箭头随模型一起渲染，直观展示模型的主方向与分布。
- **阶段二（位姿调整）**：选中模型后切换为 **Actor 交互样式**（pyvista `enable_trackball_actor_style`）——鼠标拖拽直接**平移 / 旋转**模型 actor；点击「应用位姿」按钮，actor 的累积变换矩阵经**交互层 → 业务层 → 服务层**信号链下发，服务层对内存中的 mesh 执行 `apply_transform` 直写（许可校验、版本自增）并自动重渲染，PCA 随之重算、三位球刷新。

**设计原则**：呈现（三位球绘制、拖拽预览）留在交互层 GUI；**位姿的落地走分层链路**（内存是唯一事实来源）——与视口-面板联动（功能二 §7）同构，并复用功能一的三条既有管道（任务化分配、直写、成果回传）。

**数据流一句话**（两条链路，线程归属见 §7）：

```text
可视化链路（V）：
  勾选「三位球」/ 选中模型变化 → 主窗口经业务层发 display 信号（block, path="pca"）
  → ServiceManager._handle_display → DisplayModule.display_async（非阻塞提交读取，许可校验）
  → 读取任务从内存读出 pca → 成果通路回传 pca dict → Qt 信号 → 主窗口识别 → 绘制三位球
  （pv.Sphere 质心球 + pv.Arrow 主轴×3，GUI 线程，actor 名 pca_ball）

位姿链路（T）：
  拖拽 actor（VTK TrackballActor 样式，变换累积在 actor 上，仅预览）
  → 「应用位姿」按钮 → InputInteractor.handle_model_transform（model_transform 信号，4x4 矩阵）
  → ThrottleCoalescer → 业务层转发 → ServiceScheduler
  → ServiceManager._handle_model_transform（resource/model_transform）
  → ModelTransformModule.run（one_shot_compute/，线程处理器异步）：
      读 mesh（经读取模块，许可）→ mesh.apply_transform(T) → 直写动态内存（版本自增）
      → 重算 PCA 落块 → display_async 自动重渲染（三位球随新 pca 刷新）
```

## 2. 实现方案（两阶段）

### 2.1 阶段一：PCA 可视化（三位球绘制）

| 项 | 方案 |
| --- | --- |
| 数据来源 | `stl_models` 块的 `pca` 标签（功能一已落块）：`{"center", "axes"（方差降序）, "values"}`；绘制时经业务层 `display` 信号**异步从内存读取**（`display_async` → 读取模块 → 线程处理器，许可校验；非阻塞，结果沿成果通路回传）——与 mesh 显示同构，不用快照缓存（避免滞后） |
| 质心球 | `pv.Sphere(radius=r0, center=center)`，半透明（`opacity=0.4`），作为球心标志 |
| 三主轴箭头 | `pv.Arrow(start=center, direction=axes[i], scale=len_i)` ×3；`len_i = k·sqrt(values[i])`，`k` 归一化使最长轴 ≈ 模型包围盒对角线 × 0.4；RGB 三色区分第一/二/三主轴 |
| actor 命名 | 统一 `pca_ball`（`add_mesh(name="pca_ball")` 同名替换，随选中模型自动刷新，不留残影） |
| 显隐控制 | 视图菜单新增可勾选项「三位球」（默认关）；面板也可加按钮（后续） |
| 触发时机 | ① 勾选开启时对当前选中模型绘制；② 已开启时，选中模型变化 / 重渲染完成（新 pca）自动重绘 |

### 2.2 阶段二：模型位姿调整（拖拽 + 应用写回）

| 项 | 方案 |
| --- | --- |
| 拖拽交互 | 选中模型时调用 pyvista `enable_trackball_actor_style()`——左键拖 = 旋转 actor，中键拖 = 平移 actor（仅预览，变换累积在 actor 的 position/orientation 上）；取消选中恢复相机交互样式（`enable_trackball_style()`） |
| 变换获取 | `ViewportWidget.get_actor_transform()`：从 actor 读取 `GetUserMatrix()`（或 position+orientation 合成）→ 4x4 齐次矩阵 |
| 位姿落地 | 「应用位姿」按钮（面板或视图菜单）→ `InputInteractor.handle_model_transform(matrix)` → `model_transform` 信号（低频直通，离散动作不经节流）→ 服务层 `_handle_model_transform` → `ModelTransformModule.run`（one_shot_compute/ 新模块，与 StlImportModule 同构）：**单任务读-变-写**——一个线程池任务内 `block.get('mesh')` → `mesh.apply_transform(T)` → 重算 PCA（**复用 `_compute_pca`**，提取为共享函数，不重复实现）→ `block.set`（许可、版本自增）→ `display_async` 重渲染；不经内存读取 / 写入模块两趟往返（与导入作业直写模式一致，避免全量顶点双拷贝） |
| 重渲染后 | actor 重建（变换清零，位姿已固化进顶点）；三位球依据新 `pca` 标签重绘 |
| 变换坐标语义 | actor 累积变换为**世界系**；落地前换算为模型局部 4x4（左乘 `add_mesh` 时的初始位姿逆矩阵），`trimesh.apply_transform` 按模型系生效 |
| 拖拽预览联动 | 拖拽期间 actor 离开 pca 数据位置——三位球 / 包围盒**随 actor 增量同步移动**（同一增量施加到 overlay actor），或拖拽期间临时隐藏、应用落地后按新 pca 重绘（实现时二选一，防 overlay 与模型分离） |
| 交互样式恢复 | 重渲染重建 actor 后恢复 mesh 拾取；若仍处于选中态，恢复 Actor 交互样式 |
| 重绘触发 | mesh 重渲染完成（`_on_display_gui`）后，若三位球已开启，主窗口**自动补发 pca display 请求**（重读新 pca → 重绘） |
| 撤销预留 | 「重置位姿」= 应用单位矩阵（同一链路），为后续撤销/重做（历史管理器）留接口 |

## 3. 使用的现有代码（实现时复用，逐字摘自 `src/`）

| # | 文件 | 层 | 在本功能中的角色 |
| --- | --- | --- | --- |
| 1 | `src/service/execution/one_shot_compute/stl_import_module.py` | 服务 | PCA 计算落块（`_compute_pca`，含质心/主轴/方差）与显示回传模式（`display_async`）——本功能的数据来源与链路模板 |
| 2 | `src/service/memory_access/display_module.py` | 服务 | `display_async` / `dispatch_result`：取数与成果回传 |
| 3 | `src/service/memory_access/memory_read_module.py` | 服务 | 读取任务提交线程处理器（许可校验） |
| 4 | `src/service/memory_access/memory_write_module.py` | 服务 | 位姿落地后的 mesh 直写（经许可，版本自增）——阶段二写回复用 |
| 5 | `src/service/execution/one_shot_compute/computation_module.py` | 服务 | `run_oneshot`：位姿变换作业异步执行（与导入同模板） |
| 6 | `src/service/execution/thread_processor.py` | 服务 | `ortpss-svc` 线程池 |
| 7 | `src/service/service_manager.py` | 服务 | 信号分发模板（`_handlers` + `_handle_*`）；本功能新增 `model_transform` 处理器 |
| 8 | `src/business/scheduler/module_interaction.py` | 业务 | 未注册 kind 转发服务调度器（`model_transform` 走此通路，与 resource_monitor 同） |
| 9 | `src/interaction/input/input_interactor.py` | 交互 | 信号打包模板（`handle_resource_monitor` 同构）——新增 `handle_display`（读 pca）与 `handle_model_transform`（应用位姿） |
| 10 | `src/interaction/input/throttle_coalescer.py` | 交互 | 高频节流（应用位姿为离散动作，亦可低频直通——实现时定） |
| 11 | `src/business/scheduler/result_scheduler.py` / `src/interaction/output/*` | 业务/交互 | 成果回传通路（重渲染 mesh 到视口） |
| 12 | `src/interaction/gui/viewport_widget.py` | 交互 | 视口组件：`add_mesh`（三位球绘制落点）、拾取联动基础——新增 Actor 交互样式切换与变换读取 |
| 13 | `src/interaction/gui/resource_monitor_panel.py` | 交互 | 选中联动（功能二 §7）提供"当前选中模型"身份；可加「应用位姿」按钮 |
| 14 | `src/core/dynamic_memory/block/dynamic_memory_block.py` | 核心 | `pca` / `mesh` 标签读写、版本自增 |

## 4. 计划新增代码

| 文件（计划） | 层 | 职责 |
| --- | --- | --- |
| `src/service/execution/one_shot_compute/model_transform_module.py` | 服务 | `ModelTransformModule`：`run(requester, task_id, block_name, matrix)`——读 mesh → `apply_transform(T)` → 直写 → 重算 PCA 落块 → `display_async` 重渲染（与 StlImportModule 同构） |
| `ServiceManager._handle_model_transform`（service_manager.py 增补） | 服务 | `model_transform` 信号处理器：校验授权 → 委托 ModelTransformModule |
| `InputInteractor.handle_display(block, path)`（增补） | 交互 | 打包 `display` 信号（信号类型已有，仅新增打包方法）；三位球绘制前读取 pca |
| `ViewportWidget.enable_actor_interaction_style()` / `restore_camera_style()`（增补） | 交互 | Actor 交互样式切换（拖拽平移/旋转 actor） |
| `ViewportWidget.get_actor_transform()`（增补） | 交互 | 读取当前 actor 的 4x4 变换矩阵 |
| 主窗口：`_draw_pca_ball(pca)` / `_remove_pca_ball()` / 「应用位姿」按钮（增补） | 交互 | 三位球绘制/移除、位姿应用入口 |
| 视图菜单：`act_pca_ball`（可勾选）+ `act_apply_pose`（.ui 增补） | GUI | 三位球显隐、位姿应用入口 |

## 5. 代码之间如何运转（设计：按执行顺序）

### 第 0 步：前置（已完成）

- 导入作业已把 `pca`（质心/主轴/方差）与 `mesh`（含 `metadata["source"]`）落块（功能一第 8 步）；
- 视口-面板选中联动已就绪（功能二 §7）：主窗口始终知道"当前选中模型"与其 PCA 缓存。

### 链路 V：绘制三位球（阶段一）

1. 用户勾选视图菜单「三位球」（或切换选中模型）；
2. 主窗口经输入交互器发 **`display` 信号**（`block="stl_models", path="pca"`）→ 业务层转发 → `ServiceManager._handle_display` → `DisplayModule.display_async`（**非阻塞**提交读取任务，许可校验）；
3. 读取任务（`ortpss-svc` worker）执行 `block.get("pca")` **从动态内存读出 pca**，经成果通路（`_dispatch` → 成果调度器 → 显示 → Qt 信号）回到主窗口；
4. 主窗口识别 pca dict → 绘制三位球（`pv.Sphere` 质心球 + `pv.Arrow`×3 主轴（长度 ∝ √方差），`add_mesh(name="pca_ball")`）；
5. 模型重渲染 / 选中切换 → 重发 display 信号 → 重绘（同名替换）；每次绘制都是**一次独立的内存读取**——与 mesh 显示同构，不用快照缓存（避免滞后）。

### 链路 T：位姿调整与落地（阶段二）

1. 选中模型 → 视口切换 Actor 交互样式（拖拽 = 平移/旋转预览）；
2. 拖拽满意后点「应用位姿」→ 主窗口读 actor 4x4 矩阵 → `InputInteractor.handle_model_transform(matrix)` → 节流 → 业务层转发 → `ServiceManager._handle_model_transform`；
3. 服务层委托 `ModelTransformModule.run`（一次性计算，`ortpss-svc` 异步）：**单任务读-变-写**——池内 worker 执行 `block.get('mesh')`（许可）→ `mesh.apply_transform(T)` → 重算 PCA（复用 `_compute_pca`）→ `block.set`（版本自增）→ `display_async` 重渲染；不经读取 / 写入模块两趟往返；
4. 新 mesh 携带固化后的位姿回到视口（actor 变换清零），三位球依据新 `pca` 重绘；进度/错误沿既有回传管道（`on_progress` / `on_error`）。

### 数据形态（设计）

| 阶段 | 数据 |
| --- | --- |
| PCA 输入 | `pca` 标签：`{"center": [3], "axes": [3][3], "values": [3]}`（方差降序） |
| 三位球 actor | 质心球（半径 r0）+ 3 箭头（`len_i = k·sqrt(v_i)`），名 `pca_ball` |
| 位姿信号 | `{"task_id", "kind": "model_transform", "block": "stl_models", "matrix": [16]}`（行主序 4x4） |
| 位姿落地 | `mesh.apply_transform(T)` → 顶点固化；`pca` 重算（主轴随位姿旋转） |

### 线程与时序（设计）

| 步骤 | 线程 |
| --- | --- |
| 三位球绘制 / 拖拽预览 / 应用按钮 | GUI 线程 |
| `model_transform` 信号下发 | GUI 线程 → `ortpss-throttle`（业务分发） |
| pca 读取任务（display_async） | `ortpss-svc`（线程处理器，许可校验）；GUI 线程**非阻塞** |
| 位姿变换作业（读 / 变换 / 直写 / 重算 PCA） | `ortpss-svc`（线程处理器，许可校验） |
| 重渲染与三位球重绘 | GUI 线程（Qt 信号 / 快照推送） |

### 失败路径（设计）

| 失败点 | 行为 |
| --- | --- |
| `pca` 缺失（退化网格） | 三位球不绘制，状态栏提示「PCA 未计算」 |
| 未选中模型 | 「应用位姿」/「三位球」入口禁用 |
| matrix 非法（非 4x4 / 含 NaN） | 服务层校验 → `_report_error` 回传 |
| 读 / 写许可缺失或线程池停止 | 既有失败路径（`PermissionError` / `RuntimeError` → `on_error`） |
| 拖拽后未应用即取消选中 | actor 变换丢弃（预览不落地），恢复相机样式 |

## 6. 设计要点与待定问题

1. **呈现与落地分离**：拖拽只改 actor（交互层预览）；「应用位姿」才经分层链路写内存——与功能二的联动边界一致。
2. **PCA 是位姿的天然手柄**：主轴箭头即旋转/平移的参考系，后续可扩展"主轴对齐"（一键把第一主轴转到世界 X）——同一 `model_transform` 链路，矩阵由 PCA 计算生成。
3. **已定**：① 应用位姿为离散动作 → **低频直通**（不经节流，与按钮事件同模式）；② pca 读取 → **`display_async` 非阻塞**（同步读会阻塞 GUI / 节流线程，线程池忙时更会长时间挂起——与「不阻塞干道」理念冲突）。**待定**：① 拖拽粒度（自由拖 vs 吸附网格步长）；② 拖拽预览时 overlay 跟随移动 vs 临时隐藏；③ 多模型并存时三位球按选中模型绘制（当前导入覆盖语义下单模型，天然满足）。
4. **可选优化**：平移 + 旋转为刚体变换——方差不变，落地后 PCA 可解析更新（新 axes = R·旧 axes，新 center = T·旧 center）而无需重算特征分解；当前选择重算（实现简单、数值可靠），优化留待性能需要时。
4. **与历史管理器的关系**：位姿落地的版本自增即为撤销/重做的基础（总体架构改进项 #6），本功能不重复实现。
