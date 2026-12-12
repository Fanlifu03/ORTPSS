# 功能一：STL 文件导入

> 历史版本：本文基于 2026-09-07 代码摘录，当前入口已改为工作台命令链，参见 [src/main.py.md](../../src/main.py.md) 与当前命令入口 `src/interaction/gui/command_gateway.py`。

> 范围：本文件夹只描述 **STL 文件导入** 功能——该功能使用了哪些代码、这些代码之间如何运转。
> 代码基线：以下代码片段均逐字摘自 `src/`（2026-09-07），标注 `...` 处为省略的无关代码。

## 1. 功能概述

用户在菜单点击「导入 STL」→ 在文件对话框选择 `.stl` 文件 → 系统解析 STL（trimesh）并写入动态内存，再渲染到 3D 视口。

**数据流一句话**（线程归属见 §5）：

```text
菜单动作 act_import_stl (GUI)
  → MainWindow._on_import_stl
  → FileImportDialog（选路径）
  → FileHandler.open_file
  → InputInteractor.handle_file_open（打包信号）
  → ThrottleCoalescer（合并，50ms 定时下发）
  → SignalAcquisition.receive → ModuleInteraction.dispatch（按 kind 分发）
  → file_open 处理器（main.py：STL 转交服务调度器）
  → ServiceScheduler.send_signal → ServiceManager.receive_signal（stl_import）
  → ServiceScheduler.send_signal → ServiceManager.receive_signal（stl_import）
  → ServiceManager._handle_stl_import（任务化分配）
      → ExternalDynamicMemoryManager.receive_task（登记任务 + 同步建块）
      → DynamicMemoryManager.allocate（核心层 stl_<文件名> 块：每个导入文件独立块，多模型共存）
  → StlImportModule.run（one_shot_compute/：调度解析作业）
  → ComputationModule.run_oneshot（one_shot_compute/：ortpss-svc 线程池异步执行）
      → trimesh.load 解析 + 顶点协方差 PCA（主轴 / 方差 / 质心）→ 处理结果直写动态内存（经许可，版本号自增）
      → DisplayModule.display_async 异步从内存读回（经读取模块，独立读取任务）
  → ResultScheduler.on_result → OutputInteractor.output → Display.show
  → Qt 信号（跨线程）→ MainWindow._on_display_gui
  → ViewportWidget.add_mesh + render（OpenGL 视口）
```

## 2. 使用的代码

| # | 文件 | 层 | 在本功能中的角色 |
| --- | --- | --- | --- |
| 1 | `src/interaction/gui/main_window.ui` | GUI | 定义「导入 STL」菜单动作 `act_import_stl` |
| 2 | `src/interaction/gui/main_window.py` | GUI | 动作入口 `_on_import_stl`、跨线程渲染桥 `_on_display_gui` |
| 3 | `src/interaction/gui/file_import_dialog.py` | GUI | 文件选择对话框（STL 过滤器） |
| 4 | `src/interaction/input/file_handler.py` | 输入 | 文件打开信号统一入口 |
| 5 | `src/interaction/input/input_interactor.py` | 输入 | 信号打包与高 / 低频分流 |
| 6 | `src/interaction/input/throttle_coalescer.py` | 输入 | 高频事件合并与定时下发（独立线程） |
| 7 | `src/business/scheduler/signal_acquisition.py` | 业务 | 业务层输入入口 |
| 8 | `src/business/scheduler/module_interaction.py` | 业务 | 信号分发中心（kind → handler） |
| 9 | `src/main.py` | 入口 | 组件接线 + 注册 `file_open` 处理器（STL 转交服务层） |
| 10 | `src/business/scheduler/service_scheduler.py` | 业务 | 业务层 → 服务层桥（`send_signal`） |
| 11 | `src/service/service_manager.py` | 服务 | `receive_signal` 接收 `stl_import` 任务：经外部动态内存管理器任务化分配，再委托 STL 导入模块 |
| 12 | `src/service/execution/one_shot_compute/stl_import_module.py` | 服务 | STL 导入模块（一次性计算）：trimesh 解析 + 顶点协方差 PCA（主轴 / 方差 / 质心）+ 处理结果直写动态内存（经许可）+ 异步读回（组合显示 / 计算模块） |
| 13 | `src/service/memory_access/memory_read_module.py` | 服务 | 经线程处理器读取动态内存（含许可校验；显示取数与 GUI 监控链路使用） |
| 14 | `src/service/memory_access/display_module.py` | 服务 | `display_async`：经读取模块异步从内存取数并回传成果调度器（提交即返回，不阻塞作业） |
| 15 | `src/service/execution/one_shot_compute/computation_module.py` | 服务 | 一次性计算：在线程处理器上异步执行导入任务（`run_oneshot`） |
| 16 | `src/core/dynamic_memory/` | 核心 | 动态内存管理器 / 内存块（`stl_<文件名>` 块存储 mesh：每个导入文件独立块，多模型共存） |
| 17 | `src/business/scheduler/result_scheduler.py` | 业务 | 接收服务层返回的 mesh，输出到交互层 |
| 18 | `src/interaction/output/output_interactor.py` | 输出 | 成果分发出口 |
| 19 | `src/interaction/output/display.py` | 输出 | 显示信号（渲染回调） |
| 20 | `src/interaction/gui/viewport_widget.py` | GUI | pyvistaqt 实时视口（add_mesh / render） |
| 21 | `src/logging_service/logging_service.py` | 层外 | 横切日志（file_open / signal_in / service_send / progress …） |
| 22 | `src/core/external_dynamic_memory_manager/external_dynamic_memory_manager.py` | 核心 | 任务化分配：`receive_task` 登记任务并同步建块（服务管理器下发） |

## 3. 代码之间如何运转（按执行顺序）

### 第 1 步：组件接线（应用启动时，main.py + main_window.py）

代码之间能运转的关键：**启动时每个组件被注入「交给谁」**，接线集中在两处。

```python
# src/main.py build_app_context（节选）
throttle = ThrottleCoalescer(
    interval=0.05, sink=biz.acquisition.receive, log_service=log_svc
)
throttle.start()  # 启动定时下发线程（文件 / 视口信号经节流后进入业务层）
interactor = InputInteractor(
    throttle_coalescer=throttle, sink=biz.acquisition.receive, log_service=log_svc
)
file_handler = FileHandler(input_interactor=interactor, log_service=log_svc)
...
display = Display(log_service=log_svc)
output = OutputInteractor(display=display, file_writer=file_writer, log_service=log_svc)
biz.set_output_interactor(output)

# 文件打开 / 导入：统一 file_open 链路，按 file_type 分发（STL 经服务层）
biz.register_handler(
    "file_open",
    lambda sig: _on_file_open(sig, biz, log_svc),
)
```

```python
# src/interaction/gui/main_window.py __init__（节选）
# 4. 成果显示绑定（跨线程 -> GUI 线程）
if display is not None:
    display.set_sink(self._display_signal.emit)
self._display_signal.connect(self._on_display_gui)

# 5. 文件导入对话框（GUI 层专门负责导入文件窗口，支持多种文件类型）
self._file_dialog = FileImportDialog(self)

# 6. 连接动作信号
def _connect_actions(self) -> None:
    """将 .ui 中的动作连接到交互层逻辑。"""
    self._act_import_stl.triggered.connect(self._on_import_stl)
```

接线关系一览：

- `FileHandler._interactor = InputInteractor`（文件 → 信号入口）
- `InputInteractor._throttle = ThrottleCoalescer`（信号 → 节流器）
- `ThrottleCoalescer._sink = BusinessScheduler.acquisition.receive`（节流器 → 业务层）
- 业务层内部：`acquisition → interaction.dispatch → handlers["file_open"]`（即 main.py 的 lambda）
- `ModuleInteraction._service_scheduler = ServiceScheduler`（未注册 kind / 显式转交 → 服务调度器）
- `ServiceScheduler._svc = ServiceManager`（业务层 → 服务层）
- 服务层内部：`ServiceManager → external.receive_task → DynamicMemoryManager`（任务化分配）；`stl_import → ThreadProcessor`（异步执行 + 直写核心层，经许可）；`display._result_callback = ResultScheduler.on_result`（回传业务层）；`computation → ThreadProcessor`（异步执行）
- `ServiceManager.start()` 时：`MemoryManager.receive_schedule`（调度授权）+ `ThreadProcessor.request_permit`（内存读写许可）
- `Display._sink = MainWindow._display_signal.emit`（任意线程 → GUI 线程）

### 第 2 步：用户点击「导入 STL」→ 文件对话框（GUI 线程）

```python
# src/interaction/gui/main_window.py
def _on_import_stl(self) -> None:
    """导入 STL 模型文件（经交互层 FileHandler 进入业务层）。"""
    path = self._file_dialog.get_open_path(kind="stl", title="导入 STL 模型")
    if not path:
        return
    ok = self._fh.open_file(path, file_type="stl") if self._fh is not None else False
    self.statusBar().showMessage(
        f"导入 STL: {path}（{'成功' if ok else '失败'}）",
        4000,
    )
```

```python
# src/interaction/gui/file_import_dialog.py
FILE_FILTERS: dict[str, str] = {
    "stl": "STL 模型 (*.stl);;所有文件 (*)",
    "urdf": "URDF 机器人 (*.urdf *.xml);;所有文件 (*)",
    ...
}

class FileImportDialog:
    def get_open_path(
        self,
        kind: str = "all",
        title: str | None = None,
        directory: str = "",
        file_filter: str | None = None,
    ) -> str | None:
        """弹出导入文件窗口（单选），返回所选路径；取消返回 None。"""
        filt = file_filter or FILE_FILTERS.get(kind, FILE_FILTERS["all"])
        path, _ = QFileDialog.getOpenFileName(
            self._parent,
            title or f"导入文件（{kind}）",
            directory,
            filt,
        )
        return path if path else None
```

数据：用户选出一个 `str` 路径（取消 → `None` → 提前返回，链路到此结束）。

### 第 3 步：FileHandler → InputInteractor：信号入口与打包（GUI 线程）

```python
# src/interaction/input/file_handler.py
def open_file(
    self, path: str, file_type: str = "project", **payload: Any
) -> bool:
    """文件打开 / 导入信号（统一入口）。

    file_type 区分文件类型（stl / urdf / csv / project 等），
    业务层按类型分发处理。
    """
    with self._lock:
        interactor = self._interactor
    if interactor is None:
        return False
    ok = interactor.handle_file_open(path, file_type=file_type, **payload)
    if self._log_service is not None:
        self._log_service(
            {"event": "file_open", "path": path, "file_type": file_type, "ok": ok}
        )
    return ok
```

```python
# src/interaction/input/input_interactor.py
def handle_file_open(
    self, path: str, file_type: str = "project", **payload: Any
) -> bool:
    """文件打开 / 导入事件（经高频节流器合并后进入业务层）。"""
    signal = {
        "task_id": f"open_{path}",
        "kind": "file_open",
        "path": path,
        "file_type": file_type,
        **payload,
    }
    return self.emit_high_frequency(signal)

def emit_high_frequency(self, signal: dict) -> bool:
    """高频事件送入节流器。"""
    return self._throttle.push(signal)
```

数据：这里「文件路径」被转换为**标准信号 dict**：
`{"task_id": "open_<path>", "kind": "file_open", "path": <path>, "file_type": "stl"}`。

### 第 4 步：ThrottleCoalescer：合并与定时下发（切入 ortpss-throttle 线程）

```python
# src/interaction/input/throttle_coalescer.py
def push(self, signal: dict) -> bool:
    """高频事件进入：同 kind 合并为最新状态。"""
    kind = signal.get("kind")
    if kind is None:
        return False
    with self._lock:
        self._pending[kind] = dict(signal)
    return True

def flush(self) -> int:
    """立即下发全部待合并低频信号，返回下发数量。"""
    with self._lock:
        pending, self._pending = self._pending, {}
        sink = self._sink
    count = 0
    if sink is not None:
        for signal in pending.values():
            sink(signal)
            count += 1
    if self._log_service is not None:
        self._log_service({"event": "throttle_flush", "count": count, "ok": True})
    return count

def _loop(self) -> None:
    """定时循环：按节流周期下发低频信号。"""
    while not self._stop_event.wait(self._interval):
        self.flush()
```

机制说明：

- `push` 只把信号放进 `pending`（同 kind 覆盖为最新），**不执行任何业务逻辑**；
- 独立守护线程 `ortpss-throttle`（第 1 步 `throttle.start()` 启动）在 `_loop` 中每 50ms 醒一次执行 `flush()`，逐个调用 `sink(signal)`；
- `sink` 就是 `biz.acquisition.receive`（第 1 步绑定）——**这是交互层进入业务层的唯一出口**。

> 注：`flush()` 空转（`count=0`，无待下发信号）也会上报 `throttle_flush` 日志；日志服务 `LoggingService` 的**噪音抑制**默认静默这类空转日志（仅 `count>0` 时输出），避免 50ms 一次的刷屏。

### 第 5 步：业务层 receive → dispatch → 命中注册处理器

```python
# src/business/scheduler/signal_acquisition.py
def receive(self, signal: dict) -> bool:
    """接收交互层低频信号，分发到模块交互。

    signal 约定：{"task_id": ..., "kind": ..., 其它参数...}
    """
    with self._lock:
        interaction = self._interaction
    if interaction is None:
        return False
    ok = interaction.dispatch(signal)
    if self._log_service is not None:
        self._log_service(
            {"event": "signal_in", "kind": signal.get("kind"), "ok": ok}
        )
    return ok
```

```python
# src/business/scheduler/module_interaction.py
def dispatch(self, signal: dict) -> bool:
    """分发低频信号。

    优先交给功能模块处理器；未注册的信号转发到服务调度器。
    signal 约定：{"task_id": ..., "kind": ..., 其它参数...}
    """
    task_id = signal.get("task_id")
    kind = signal.get("kind")
    if task_id is None or kind is None:
        return False
    with self._lock:
        handler = self._handlers.get(kind)
    if handler is not None:
        return bool(handler(signal))
    # 未由模块处理 -> 转发到服务调度器
    params = {k: v for k, v in signal.items() if k not in ("task_id", "kind")}
    return self.forward(task_id, kind, **params)
```

`kind="file_open"` 命中第 1 步注册的处理器（`main.py` 的 lambda），**不走** `forward` 分支（未注册 kind 才会转发服务调度器）。

### 第 6 步：file_open 处理器：STL 转交服务层（main.py，仍在 ortpss-throttle 线程）

```python
# src/main.py
def _on_file_open(sig: dict, biz: Any, log_svc: Any) -> bool:
    """文件打开 / 导入：STL 经服务层写入动态内存并显示；其它类型仅记录。"""
    path = sig.get("path")
    file_type = sig.get("file_type", "project")
    if file_type == "stl":
        task_id = sig.get("task_id") or f"open_{path}"
        return biz.service_scheduler.send_signal(task_id, "stl_import", path=path)
    log_svc.info("project_open", path=path, file_type=file_type)
    return True
```

数据：`str` 路径随 `stl_import` 任务经 `ServiceScheduler.send_signal` 下发（`task_id` 仍为 `open_<path>`）。至此交互层 → 业务层的旅程结束，控制权移交**服务层**。

### 第 7 步：服务层：任务化分配 + 委托解析（ServiceManager → 外部动态内存管理器 → StlImportModule）

```python
# src/service/service_manager.py
def _handle_stl_import(
    self, task_id: str, path: str, block_name: str | None = None
) -> None:
    """导入 STL：分配（任务化）+ 调度解析作业（执行模块）。

    块分配由服务管理器经外部动态内存管理器任务化下发
    （receive_task：登记任务 + 同步建块，分配完成有状态可查）；
    每个导入文件使用独立块（按文件名推导），支持多模型共存；
    解析 / 写入 / 显示回传由 STL 导入模块在计算模块
    （线程处理器）上异步执行，处理结果直接落地动态内存（经许可）。
    """
    block = block_name or block_name_for(path)
    ext = self._memory_manager.external if self._memory_manager is not None else None
    if ext is None or not ext.receive_task(task_id, block):
        self._report_error(
            task_id, RuntimeError(f"allocate failed: {block}")
        )
        return
    self._stl_import.run(
        self._requester,
        task_id,
        path,
        block_name=block,
        on_progress=self._report_progress,
        on_error=self._report_error,
    )
```

块名由 `block_name_for(path)` 按文件名推导（`stl_<净化后的文件名>`，如 `mm.stl` → `stl_mm`）：**每个导入文件一个独立动态内存块**——多个模型在内存与 3D 视口中并存，互不覆盖（先选择再显示：选中决定高亮与后续 pca / 编辑的目标块）。

```python
# src/service/execution/one_shot_compute/stl_import_module.py
def block_name_for(path: str) -> str:
    """由模型文件路径推导动态内存块名（每个导入文件一个独立块）。"""
    stem = os.path.splitext(os.path.basename(path))[0]
    sanitized = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "_", stem) or "model"
    return f"stl_{sanitized}"


class StlImportModule:
    def run(
        self, requester, task_id, path, block_name="stl_models",
        on_progress=None, on_error=None,
    ) -> None:
        """导入 STL：在一次性计算中异步解析、直写、显示回传。"""
        ...
        computation.run_oneshot(
            requester, task_id, self._import_job, requester, path, block_name,
            on_progress=on_progress, on_error=on_error,
        )
```

`ServiceManager.receive_signal` 先校验调度授权（`allow_send`，第 1 步启动时 `receive_schedule`），再按 `kind="stl_import"` 命中 `_handle_stl_import`，做两件事：

1. **任务化分配**：`ext.receive_task(task_id, block_name)` —— 外部动态内存管理器**登记任务**（状态 `allocating`）并**同步建块**（经动态内存管理器，分配完成后状态转 `allocated`）；分配不走资源管理器 / 写入模块，由服务管理器直接下发（与 `allocate` 信号同通道），块就位后作业才排队；
2. **调度解析作业**：`StlImportModule.run` 把 `_import_job` 作为**一次性计算**提交到**线程处理器**（`ortpss-svc` 线程池）异步执行，进度回传（0.0 → 1.0）。

### 第 8 步：导入作业：trimesh 解析 + PCA 计算 + 处理结果直写动态内存（一次性计算，ortpss-svc 线程）

```python
# src/service/execution/one_shot_compute/stl_import_module.py
def _import_job(self, requester: str, path: str, block_name: str) -> Any:
    """在服务层线程中：trimesh 解析 + PCA 计算 -> 直写动态内存 -> 异步读回显示。"""
    import trimesh

    from .pca_lib import compute_pca

    mesh = trimesh.load(path)  # trimesh.Trimesh（顶点 + 面片）
    if isinstance(mesh, trimesh.Scene):
        geoms = list(mesh.geometry.values())
        mesh = trimesh.util.concatenate(geoms) if len(geoms) > 1 else geoms[0]
    pca = compute_pca(mesh)  # 共享 PCA 计算（pca_lib，库函数实现）
    # 处理结果落地：写入前校验许可（第二道闸门），经线程处理器直写
    with self._lock:
        tp, dyn_mgr, display = self._tp, self._dyn_mgr, self._display
    if tp is None or not tp.has_permit(requester):
        raise PermissionError(f"no permit for requester: {requester!r}")
    block = dyn_mgr.get_block(block_name)
    if block is None:
        raise KeyError(f"dynamic memory block not found: {block_name!r}")
    mesh.metadata["source"] = os.path.basename(path)  # 模型身份（视口拾取 <-> 面板联动）
    block.set("source", os.path.basename(path))  # 源文件名（资源监控面板显示）
    block.set("pca", pca)  # 主轴 / 方差 / 质心（面板 PCA 列 + 位姿计算基础）
    block.set("mesh", mesh)
    # 显示取数：经显示模块异步从内存读回（独立读取任务，不阻塞本作业）
    if display is not None:
        display.display_async(requester, block_name, "mesh")
    return mesh
```

```python
# src/service/execution/one_shot_compute/pca_lib.py（共享模块，导入与位姿重算共用）
def compute_pca(mesh: Any) -> dict | None:
    """顶点协方差 PCA：特征分解得主轴方向、各轴方差与质心。"""
    try:
        import numpy as np

        vertices = np.asarray(mesh.vertices, dtype=np.float64)
        if vertices.shape[0] < 3:
            return None
        center = vertices.mean(axis=0)
        values, vectors = np.linalg.eigh(np.cov((vertices - center).T))
        order = np.argsort(values)[::-1]  # eigh 升序 -> 主成分在前
        return {
            "center": center.tolist(),
            "axes": vectors[:, order].T.tolist(),
            "values": values[order].tolist(),
        }
    except Exception:  # noqa: BLE001 — 退化网格 / 数值异常
        return None
```

数据：`str` 路径 → `trimesh.Trimesh` 网格（顶点 + 面片）——**链路中数据形态在这里第一次变化**；随后**处理结果直接落地**：作业本身已在线程处理器 worker 上，写入前校验许可（`has_permit`）后 `block.set` 写入核心层 `stl_<文件名>` 块（按导入文件独立）——`source`（源文件名，供资源监控面板显示）、`pca`（主轴 / 方差 / 质心）与 `mesh`（网格，携带 `metadata["source"]` 模型身份与 `metadata["block"]` 所属块供视口-面板联动），**每次写入版本号自增**——不回投线程池（避免线程池内工人等待工人）。

### 第 9 步：显示取数回传（DisplayModule.display_async → 内存读取模块 → ResultScheduler → OutputInteractor → Display）

```python
# src/service/memory_access/display_module.py
def display_async(
    self,
    requester: str,
    block_name: str,
    path: str,
    callback: Callable[[Any], None] | None = None,
    default: Any = None,
) -> Any:
    """异步取数：经读取模块异步取数后回传成果调度器。

    读取任务提交到线程处理器后立即返回（不阻塞调用方），
    回调在读取 worker 上执行——执行模块的作业可安全调用
    （不会造成线程池内工人等待工人）。
    """
    with self._lock:
        read = self._read
    if read is None:
        return default

    def _on_data(value: Any) -> None:
        if callback is not None:
            callback(value)
        self._dispatch(value)

    return read.read_async(requester, block_name, path, callback=_on_data, default=default)
```

```python
# src/service/memory_access/memory_read_module.py read_async（节选）
        if dyn_mgr is not None and not dyn_mgr.has_permit(requester):
            raise PermissionError(f"no permit for requester: {requester!r}")

        def _task() -> Any:
            block = dyn_mgr.get_block(block_name) if dyn_mgr is not None else None
            if block is None:
                return default
            value = block.get(path, default)
            if callback is not None:
                callback(value)
            return value

        return tp.submit(_task)
```

```python
# src/business/scheduler/result_scheduler.py
def on_result(self, data: Any) -> None:
    """接收服务层显示模块返回的数据，输出到交互层。"""
    self.output(data)
```

```python
# src/interaction/output/output_interactor.py
def output(self, content: Any, path: str | None = None) -> bool:
    """接收成果内容，分发到显示与文件。"""
    ok = False
    with self._lock:
        display = self._display
        file_writer = self._file_writer
        auto_file = self._auto_file
    if display is not None:
        display.show(content)
        ok = True
    ...
    return ok
```

```python
# src/interaction/output/display.py
def show(self, content: Any) -> bool:
    """展示成果内容。"""
    with self._lock:
        self._shown_count += 1
        sink = self._sink
    if sink is not None:
        sink(content)
    if self._log_service is not None:
        self._log_service({"event": "display_show", "ok": True})
    return True
```

`DisplayModule.display_async` 把读取任务**提交**到线程处理器（提交即返回，不阻塞导入作业）；池内 worker 执行读取任务（经许可校验，从 `stl_<文件名>` 块**真正读回** mesh）后在回调里 `_dispatch` 回传 `ResultScheduler.on_result` → `OutputInteractor.output` → `Display.show`。这里走的是**成果回传通路**（`ResultScheduler` → `OutputInteractor.output`），而非旧直通路径的 `output_to_display` 直调。

### 第 10 步：跨线程桥：Qt 信号 → GUI 线程渲染

```python
# src/interaction/gui/main_window.py
# 成果显示信号（跨线程安全：显示回调可能来自线程处理器）
_display_signal = Signal(object)

# __init__ 中的绑定（见第 1 步）：
#   display.set_sink(self._display_signal.emit)
#   self._display_signal.connect(self._on_display_gui)

def _on_display_gui(self, content: Any) -> None:
    """GUI 线程内处理成果显示：网格渲染到视口，否则状态栏提示。"""
    try:
        import pyvista as pv

        if isinstance(content, pv.DataSet) and self._viewport.plotter is not None:
            # reset_camera=True：自动重置相机，确保模型进入视野
            self._viewport.add_mesh(content, name="result", reset_camera=True)
            self._viewport.render()
            self.statusBar().showMessage("已渲染成果到 3D 视口", 3000)
            return
    except Exception as exc:  # noqa: BLE001
        self._log_exception("渲染成果失败", exc)
    self.statusBar().showMessage(f"成果: {content}", 3000)
```

关键点：`Display.show` 发生在 `ortpss-svc` 服务线程（显示取数回传阶段），但 `sink` 是一个 **Qt 信号的 emit**——Qt 信号跨线程安全，`connect` 的槽 `_on_display_gui` 由 Qt 事件循环调度，**保证回到 GUI 线程执行**。这是本功能唯一的跨线程移交机制。

### 第 11 步：视口渲染（ViewportWidget → pyvistaqt）

```python
# src/interaction/gui/viewport_widget.py
def add_mesh(self, mesh: Any, **kwargs: Any) -> Any | None:
    """向场景添加网格。"""
    with self._lock:
        plotter = self._interactor
    if plotter is None:
        return None
    return plotter.add_mesh(mesh, **kwargs)

def render(self) -> None:
    """触发实时渲染（刷新视口）。"""
    with self._lock:
        plotter = self._interactor
    if plotter is None:
        return
    try:
        plotter.render()
    except Exception:  # noqa: BLE001
        pass
```

`self._interactor` 是 `__init__` 中创建的 `pyvistaqt.QtInteractor`（OpenGL 实时视口）。`add_mesh + render` 完成模型上屏的最后一步。

## 4. 各阶段数据形态

| 阶段 | 位置 | 数据形态 |
| --- | --- | --- |
| 选文件 | `FileImportDialog` | `str` 路径 |
| 信号打包 | `InputInteractor.handle_file_open` | `{"task_id": "open_<path>", "kind": "file_open", "path": ..., "file_type": "stl"}` |
| 节流暂存 | `ThrottleCoalescer.pending` | 同一 dict（同 kind 覆盖为最新） |
| 业务分发 | `ModuleInteraction.dispatch` | 同一 dict（按 `kind` 查 handler） |
| 服务任务 | `ServiceScheduler.send_signal` | `(task_id, kind="stl_import", path=...)` |
| 任务化分配 | `ExternalDynamicMemoryManager.receive_task` | 任务登记（`allocating` → `allocated`）+ 同步建块 |
| 解析 STL | `_import_job`（StlImportModule） | `trimesh.Trimesh`（顶点 + 面片） |
| 内存存储 | `DynamicMemoryManager` `stl_<文件名>` 块（每个导入文件独立） | `block.set("source", 文件名)` + `block.set("pca", {...})` + `block.set("mesh", mesh)`（作业直写，经许可；版本号自增） |
| PCA 结果 | `stl_<文件名>` 块 `pca` 标签 → 资源监控面板 PCA 列 | 块内 `{"center": 质心, "axes": [主轴方向]（方差降序）, "values": [各轴方差]}`（退化网格为 `None`）；面板 PCA 列多行显示全部参数（主轴方向 + 方差 + 质心） |
| 显示回传 | `DisplayModule.display_async` | 经读取模块从内存异步读回 mesh（独立读取任务，许可校验） |
| 成果输出 | `ResultScheduler → OutputInteractor → Display` | 同一 mesh 对象 |
| 视口渲染 | `ViewportWidget` | OpenGL 场景对象 |

## 5. 线程与时序

| 步骤 | 线程 |
| --- | --- |
| 第 2–3 步（菜单、对话框、信号打包） | GUI 线程 |
| 第 4 步（节流定时下发） | `ortpss-throttle`（守护线程，50ms 周期） |
| 第 5–7 步（业务分发、转交服务层、任务化分配） | `ortpss-throttle`（同一调用链；`receive_task` 同步建块，微秒级） |
| 第 8 步（STL 解析、直写内存） | `ortpss-svc`（服务层线程池，`ThreadProcessor`；解析 / 直写在作业 worker） |
| 第 9 步（显示取数回传） | `ortpss-svc`（**独立读取任务**：`display_async` 提交后由另一 worker 执行，作业不阻塞） |
| 第 10–11 步（渲染） | GUI 线程（经 Qt 信号回到） |

注意：`trimesh.load` 解析 STL 发生在**服务层线程池**（`ortpss-svc`）而非节流线程 / GUI 线程——大文件只占用线程池线程，不会阻塞节流下发与界面。

## 6. 失败路径

| 失败点 | 代码行为 |
| --- | --- |
| 用户取消对话框 | `get_open_path` 返回 `None` → `_on_import_stl` 提前 `return` |
| 动态内存块分配失败（外部管理器未注入 / 建块失败） | `_handle_stl_import` 报 `allocate failed: <block_name>` → `_report_error` 回传 |
| `trimesh.load` 异常（文件不存在 / 损坏 / trimesh 未安装） | 计算模块经 `on_error` 回传 → 服务调度器 → `ModuleInteraction.report_error`（日志 `error`） |
| 内存读写异常（许可缺失 / 线程池未运行） | 同上，经 `on_error` 回传 |
| 渲染异常（`add_mesh` / `render` 抛出） | 日志「渲染成果失败」→ 状态栏回退 `成果: <content>` |
| pyvistaqt 不可用（视口禁用） | `ViewportWidget.plotter is None` → `_on_display_gui` 走状态栏文本 |

## 7. 链路细节说明

1. **`open_file` 的返回值表示「信号被受理」，不代表导入成功**：`handle_file_open → emit_high_frequency → throttle.push` 恒返回 `True`（信号入队即成功）；真正的导入结果在服务层的进度 / 错误回传（`progress` / `error` 日志）中。状态栏的「成功 / 失败」提示反映的是信号受理状态。
2. **节流合并语义**：50ms 内连续导入两个 STL（同为 `kind="file_open"`），前者信号被后者覆盖，**只导入最后一个**。
3. **信号 dict 是层间契约**：`task_id / kind / path / file_type` 字段名是交互层与业务层之间的隐式约定（无类型系统约束，改字段名需两端同步）。
4. **`file_open` 已注册 handler，但处理器内主动转交服务层**：`ModuleInteraction.dispatch` 命中注册处理器后本可直接返回；STL 分支**显式**调用 `ServiceScheduler.send_signal("stl_import", ...)` 进入服务层（需要服务层执行解析 + 写核心层内存），与 `dispatch` 的 `forward` 分支（未注册 kind 的通用通路）是两条不同的「进服务层」途径。
5. **服务层的两道闸门**：`ServiceManager.start()` 时先 `MemoryManager.receive_schedule`（调度授权）再 `ThreadProcessor.request_permit`（内存读写许可）；`receive_signal` 前校验 `allow_send`，读写内存前校验 `has_permit`。两者缺一，任务会被拒绝或抛 `PermissionError`。
6. **多模型共存与覆盖语义**：每个导入文件按 `block_name_for(path)` 推导独立块名（`stl_<文件名>`），多模型在内存与 3D 视口**并存**、互不覆盖；**同一文件重复导入**时任务化分配同名块（旧块被替换），mesh 重新写入、版本号自增——**同文件最新导入覆盖旧模型**，异文件不受影响。3D 视口按块命名 actor（`model_<block>`）实现同样的共存 / 原地替换语义。
7. **块分配任务化，由服务管理器直接下发**：`ServiceManager._handle_stl_import` 经 `ExternalDynamicMemoryManager.receive_task` 登记任务并同步建块（与 `allocate` 分配信号同通道，分配状态可查）；资源管理器不参与分配。
8. **直写 + 异步取数，均不阻塞作业**：`_import_job` 已在线程处理器 worker 上，写入前校验许可（`has_permit`）后直接 `block.set` 落地（不回投线程池）；显示取数经 `display_async` **提交独立读取任务**（读取模块 → 线程处理器，读回后回调回传）——既避免线程池内工人等待工人（旧路径经写入 / 读取模块各回投一次并阻塞等待），又保证显示值是**真正从动态内存读出**的（经许可校验的完整读取链路）。