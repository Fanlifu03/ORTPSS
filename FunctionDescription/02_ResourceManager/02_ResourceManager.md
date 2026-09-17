# 功能二：资源管理器（动态内存监控）

> 范围：本文件夹描述**资源管理器 (ResourceManager)** 的功能——它使用了哪些代码、这些代码之间如何运转。
> 代码基线：以下代码片段均逐字摘自 `src/`（2026-09-10），标注 `...` 处为省略的无关代码。

## 1. 功能概述

资源管理器是服务层内存访问模块的子组件（`src/service/memory_access/resource_manager/` 文件夹），提供**动态内存监控**：

- **监控 UI 在交互层**：资源监控面板位于 `src/interaction/gui/`，主窗口视图菜单「资源监控」勾选显示（默认隐藏）；
- **快照请求走分层链路**：面板周期发起请求 → 交互层输入交互器（节流）→ 业务层（resource_monitor 信号转发）→ 服务层资源管理器 `snapshot()`；
- **快照沿成果通路回传**：显示模块 `dispatch_result` → 成果调度器 → 输出交互器 → 显示（Qt 信号跨线程）→ 主窗口转发面板渲染。

> 块分配不属于资源管理器：由服务管理器经外部动态内存管理器任务化下发（`receive_task`，见功能一）。
> 块释放不经信号链：由核心层动态内存管理器 `deallocate` 提供。

**数据流一句话**（线程归属见 §5）：

```text
ResourceMonitorPanel（交互层，QTimer 周期，视图菜单勾选显示）
  → InputInteractor.handle_resource_monitor（交互层，resource_monitor 信号）
  → ThrottleCoalescer（节流合并）→ SignalAcquisition → ModuleInteraction.dispatch
  → 未注册 kind 转发 → ServiceScheduler.send_signal
  → ServiceManager._handle_resource_monitor（resource_monitor 信号）
  → ResourceManager.snapshot（门面）
      → 块元数据直读核心层（block_names / get_block / keys，RLock 保护）
      → Monitor.monitor（监控器，静默模式）
          → MemoryReadModule.read（同步包装）→ ThreadProcessor（ortpss-svc，许可校验）
              → DynamicMemoryBlock.get（标签值）
  → DisplayModule.dispatch_result（快照沿成果通路回传）
  → ResultScheduler.on_result → OutputInteractor.output → Display.show
  → Qt 信号（跨线程）→ MainWindow._on_display_gui → 面板 update_snapshot（三列表格）
```

## 2. 使用的代码

| # | 文件 | 层 | 在本功能中的角色 |
| --- | --- | --- | --- |
| 1 | `src/interaction/gui/resource_monitor_panel.py` / `.ui` | 交互 | 资源监控面板：QTimer 周期发起请求，接收快照渲染三列表格 |
| 2 | `src/interaction/gui/main_window.py` | 交互 | 主窗口：按钮切换停靠显示；快照回传转发面板 |
| 3 | `src/interaction/input/input_interactor.py` | 交互 | `handle_resource_monitor`：打包 resource_monitor 信号（经节流） |
| 4 | `src/interaction/input/throttle_coalescer.py` | 交互 | 高频节流（同 kind 合并，防请求堆积） |
| 5 | `src/business/scheduler/signal_acquisition.py` / `module_interaction.py` | 业务 | 信号接收与分发（未注册 kind 转发服务调度器） |
| 6 | `src/business/scheduler/service_scheduler.py` | 业务 | 业务层 → 服务层桥（`send_signal`） |
| 7 | `src/service/service_manager.py` | 服务 | `_handle_resource_monitor`：触发生成快照并回传 |
| 8 | `src/service/memory_access/resource_manager/resource_manager.py` | 服务 | 门面：`snapshot`（块元数据 + 标签路径遍历）与 `monitor` |
| 9 | `src/service/memory_access/resource_manager/monitor.py` | 服务 | 监控器：经读取模块读取标签值（静默模式） |
| 10 | `src/service/memory_access/memory_read_module.py` | 服务 | 读取任务提交线程处理器（含许可校验） |
| 11 | `src/service/memory_access/display_module.py` | 服务 | `dispatch_result`：快照沿成果通路回传 |
| 12 | `src/business/scheduler/result_scheduler.py` | 业务 | `on_result` → 输出交互器 |
| 13 | `src/interaction/output/output_interactor.py` / `display.py` | 交互 | `output` 分发显示；`show` → sink（Qt 信号） |
| 14 | `src/core/dynamic_memory/manager/dynamic_memory_manager.py` | 核心 | 块元数据：`block_names` / `get_block` |
| 15 | `src/core/dynamic_memory/block/dynamic_memory_block.py` | 核心 | 动态内存块：`version` / `closed` / `keys` / `get` |
| 16 | `src/logging_service/logging_service.py` | 层外 | 横切日志（`resource_allocate` 等链路事件） |

## 3. 代码之间如何运转（按执行顺序）

### 第 0 步：接线（应用启动时）

```python
# src/service/service_manager.py __init__（节选）
self._resource = ResourceManager(
    memory_read_module=self._read,
    dynamic_memory_manager=dyn_mgr,
    requester=self._requester,
    log_service=log_service,
)
```

```python
# src/interaction/gui/main_window.py __init__（节选）
# 7. 资源监控面板（交互层组件，主窗口视图菜单勾选显示；默认隐藏）
self._resource_panel = ResourceMonitorPanel()
self._resource_panel.set_request_callback(self._request_resource_snapshot)
self._resource_dock = QDockWidget("资源监控（动态内存）", self)
self._resource_dock.setWidget(self._resource_panel)
self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self._resource_dock)
self._resource_dock.hide()
self._act_resource_monitor = self.findChild(QAction, "act_resource_monitor")
if self._act_resource_monitor is not None:
    self._act_resource_monitor.toggled.connect(self._toggle_resource_panel)
    self._resource_dock.visibilityChanged.connect(self._sync_resource_action)
```

接线关系一览：

- 面板请求回调 → `MainWindow._request_resource_snapshot` → `InputInteractor.handle_resource_monitor`
- `InputInteractor._throttle` → 业务层 `acquisition.receive`（节流后进入业务层）
- `ResourceManager._monitor` → `MemoryReadModule`；`ResourceManager._dyn_mgr` → 核心层动态内存管理器
- 显示模块 `dispatch_result` → `ResultScheduler.on_result` → 输出交互器 → `Display.show` → Qt 信号 → 主窗口转发面板

### 第 1 步：视图菜单勾选显示（MainWindow，GUI 线程）

```python
# src/interaction/gui/main_window.py
    def _toggle_resource_panel(self, checked: bool) -> None:
        """按钮切换：显示 / 隐藏资源监控面板。"""
        self._resource_dock.setVisible(checked)

    def _sync_resource_action(self, visible: bool) -> None:
        """停靠可见性变化（如用户关闭停靠）同步按钮勾选态。"""
        if self._act_resource_monitor is not None:
            self._act_resource_monitor.setChecked(visible)
```

机制说明：面板默认隐藏；勾选视图菜单「资源监控」（可勾选项）后停靠显示，面板 `showEvent` 启动周期请求定时器；取消勾选 / 用户关闭停靠则隐藏并暂停请求。

### 第 2 步：周期发起请求（面板 → 输入交互器）

```python
# src/interaction/gui/resource_monitor_panel.py
    def set_request_callback(self, callback: Callable[[], bool] | None) -> None:
        """注入快照请求回调（交互层输入交互器入口，装配时接线）。"""
        self._request = callback

    def _send_request(self) -> None:
        """发起一次快照请求（QTimer 周期 / 立即刷新按钮共用）。"""
        if self._request is not None:
            self._request()
```

```python
# src/interaction/input/input_interactor.py
    def handle_resource_monitor(self, **payload: Any) -> bool:
        """资源监控快照请求（高频，经节流器合并）。"""
        signal = {
            "task_id": f"resmon_{time.monotonic_ns()}",
            "kind": "resource_monitor",
            **payload,
        }
        return self.emit_high_frequency(signal)
```

机制说明：请求是标准信号 dict（`task_id` / `kind`），经高频节流器合并后定时下发业务层——面板发得再快也只保留最新请求。

### 第 3 步：业务层转发（SignalAcquisition → ModuleInteraction → ServiceScheduler）

`kind="resource_monitor"` 未在业务层注册处理器 → `ModuleInteraction.dispatch` 走 **forward 分支**（未注册 kind 的通用通路）→ `ServiceScheduler.send_signal` → `ServiceManager.receive_signal`。

### 第 4 步：服务层生成快照（ServiceManager._handle_resource_monitor → ResourceManager.snapshot）

```python
# src/service/service_manager.py
    def _handle_resource_monitor(self, task_id: str) -> None:
        """资源监控快照（资源管理器）：快照沿成果通路回传 GUI 面板。"""
        rows = self._resource.snapshot()
        with self._lock:
            task = self._tasks.get(task_id)
            if task is not None:
                task["status"] = "done"
                task["result"] = {"blocks": len(rows)}
        self._display.dispatch_result(rows)
```

```python
# src/service/memory_access/resource_manager/resource_manager.py（节选）
    def snapshot(self) -> list[dict]:
        """生成动态内存快照：每块一行（block / version / closed / items）。"""
        rows: list[dict] = []
        with self._lock:
            dyn_mgr = self._dyn_mgr
        if dyn_mgr is None:
            return rows
        for name in dyn_mgr.block_names():
            block = dyn_mgr.get_block(name)
            if block is None:
                continue
            closed = block.closed
            version = block.version
            paths: list[str] = []
            if not closed:
                try:
                    paths = _iter_block_paths(block)
                except Exception:  # noqa: BLE001 — 块可能在枚举间被释放
                    paths = []
            items: list[tuple[str, Any]] = []
            for path in paths:
                try:
                    value = self._monitor.monitor(
                        self._requester,
                        name,
                        path,
                        default=None,
                        timeout=1.0,
                        log_event=False,
                    )
                except Exception as exc:  # noqa: BLE001 — 线程池停止 / 许可缺失
                    value = f"<读取失败: {exc}>"
                items.append((path, value))
            rows.append(
                {"block": name, "version": version, "closed": closed, "items": items}
            )
        return rows
```

机制说明：**两级取数**——块元数据（名称 / 版本 / 状态 / 标签树）直读核心层（RLock 保护）；标签值经监控器 → 读取模块 → 线程处理器（许可校验，静默模式 `log_event=False`）。

### 第 5 步：快照沿成果通路回传（DisplayModule.dispatch_result → 成果调度器 → 显示）

```python
# src/service/memory_access/display_module.py
    def dispatch_result(self, value: Any) -> None:
        """推送服务层计算类成果沿成果通路回传（非内存读取场景）。

        如资源监控快照：ServiceManager 生成快照后经本方法回传，
        _dispatch -> 成果调度器 -> 输出交互器 -> 显示。
        """
        self._dispatch(value)
```

回传链：`_dispatch` → `ResultScheduler.on_result` → `OutputInteractor.output` → `Display.show` → `sink`（`MainWindow._display_signal.emit`，Qt 信号跨线程）→ `_on_display_gui`。

### 第 6 步：主窗口转发面板渲染（GUI 线程）

```python
# src/interaction/gui/main_window.py _on_display_gui（节选）
        # 资源监控快照（resource_monitor 信号 -> 成果通路回传）转发面板
        if (
            isinstance(content, list)
            and content
            and isinstance(content[0], dict)
            and "block" in content[0]
        ):
            self._resource_panel.update_snapshot(content)
            self.statusBar().showMessage("资源监控快照已更新", 2000)
            return
```

```python
# src/interaction/gui/resource_monitor_panel.py
    def update_snapshot(self, rows: list[dict]) -> None:
        """接收服务层推送的快照并刷新表格（MainWindow 经 Qt 信号转发）。"""
        self._populate(rows)
```

数据：面板按快照渲染三列表格——文件名（块内 `source` 标签，缺省块名）、状态（活动 / 已关闭）、PCA 全参数（多行：主轴方向 / 各轴方差 / 质心；未计算显示 `—`）。

## 4. 各阶段数据形态

| 阶段 | 位置 | 数据形态 |
| --- | --- | --- |
| 请求信号 | `InputInteractor.handle_resource_monitor` | `{"task_id": "resmon_<ns>", "kind": "resource_monitor"}` |
| 块枚举 | `snapshot()` | `block_names() -> list[str]`，`get_block(name) -> DynamicMemoryBlock` |
| 标签路径 | `_iter_block_paths` | 点分路径 `str`（如 `"mesh"`，限深 4 层） |
| 标签值 | `Monitor.monitor` | 任意对象（如 `trimesh.Trimesh`） |
| 面板快照 | `snapshot()` → `dispatch_result` | `list[dict]`：`{"block", "version", "closed", "items": [(path, value)]}` |
| 表格行 | `面板._populate` | 每块一行：文件名 + 状态 + PCA 全参数（多行） |

## 5. 线程与时序

| 步骤 | 线程 |
| --- | --- |
| 第 1–2 步（按钮切换 / QTimer 触发请求） | GUI 线程 |
| 第 2–3 步（节流下发 / 业务转发） | `ortpss-throttle`（守护线程，50ms 周期） |
| 第 4 步（快照生成：元数据直读） | `ortpss-throttle`（调用线程；核心层 RLock 保护） |
| 第 4 步（标签值读取任务） | `ortpss-svc`（线程处理器 `_task`；调用线程同步等待，`timeout=1.0`） |
| 第 5 步（成果回传到 Qt emit） | `ortpss-throttle`（读取完成后同调用链） |
| 第 6 步（面板渲染） | GUI 线程（经 Qt 信号跨线程） |

## 6. 失败路径

| 失败点 | 代码行为 |
| --- | --- |
| 请求回调未接线 | `_send_request` 静默跳过（面板空转） |
| 读取模块未接线（`read is None`） | `Monitor.monitor` 返回 `default`（面板显示 `—`） |
| 线程处理器未运行 / 许可缺失 | `read_async` 抛 `RuntimeError` / `PermissionError` → 快照内捕获 → `<读取失败: ...>` 预览 |
| 块在枚举间被释放 / 关闭 | `keys / get` 抛 `RuntimeError("... is closed")` → `_iter_block_paths` 外层捕获，跳过该块路径 |
| 服务层未授权（`allow_send` 为假） | `receive_signal` 拒绝 → `send_signal` 返回 False（面板不更新，等待下轮） |
| 面板不可见 | 定时器暂停（hideEvent），不发起请求 |

## 7. 链路细节说明

1. **分层闭环**：面板（交互层）→ 输入交互器 → 业务层 → 服务层快照 → 成果通路（显示模块 → 成果调度器 → 输出交互器 → 显示）→ Qt 信号回面板——请求与数据都走标准信号链路，为后续资源管理功能（如面板触发的块操作）保留完整管道。
2. **请求经节流合并**：面板周期请求走高频节流器，同 kind 只保留最新——处理堆积时自动降频，不会越积越多。
3. **两级取数**：块元数据直读核心层（RLock 保护）；标签值经监控器 → 读取模块 → 线程处理器（许可校验、静默模式）。
4. **快照沿成果通路回传**：`dispatch_result` 复用成果调度链路（业务层可见快照流）；主窗口按内容形状识别快照（`list[dict]` 含 `block` 键）转发面板，与 mesh 渲染互不干扰。
5. **分配 / 释放不在职责内**：分配走服务管理器 → 外部动态内存管理器任务通道（功能一第 7 步）；释放由核心层 `deallocate` 提供，无服务层信号入口。
6. **视图菜单勾选显示**：面板默认隐藏，视图菜单「资源监控」可勾选项切换；停靠关闭（visibilityChanged）自动同步按钮勾选态；不可见时定时器暂停，不发请求。
7. **视口-面板联动**：导入作业为 mesh 写入 `metadata["source"]`（源文件名，随显示链路传递）；3D 视口启用 mesh 拾取（`enable_mesh_picking(left_clicking=True)`，左键直接点击拾取；`show=False` 关闭 pyvista 自带线框高亮），拾取到模型 → 主窗口回调 → 面板 `select_model_by_name` 选中对应行；反向：面板选中行变化 → 主窗口回调 → 视口 `highlight_result`（模型整体变橙色 + 包围盒线框，取消恢复原色并移除包围盒）高亮当前模型（身份比对：选中文件名 == 视口当前 source）。快照刷新重建表格时按文件名保持选中，联动状态不被刷掉。
