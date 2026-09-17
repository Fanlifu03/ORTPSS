# 功能三：显示功能（成果取数回传渲染）

> 范围：本文件夹描述**显示功能**——服务层从动态内存取数、经业务层成果调度回传到交互层 3D 视口渲染的全链路。它使用了哪些代码、这些代码之间如何运转。
> 代码基线：以下代码片段均逐字摘自 `src/`（2026-09-10），标注 `...` 处为省略的无关代码。

## 1. 功能概述

显示功能是**成果回传通路**：模型数据写入动态内存后，从内存读回并一路传递到 3D 视口渲染。它有两条入口：

- **自动回传（主路径）**：STL 导入作业完成时，作业在末尾调用 `DisplayModule.display_async` 提交独立读取任务——读回 mesh 后自动沿成果链路回传渲染（与功能一第 9 步衔接）；
- **display 信号（辅助路径）**：业务层下发 `display` 信号，`ServiceManager._handle_display` → `DisplayModule.display` 同步取数回传。

**数据流一句话**（主路径，线程归属见 §5）：

```text
StlImportModule._import_job（导入作业 worker，末尾触发）
  → DisplayModule.display_async（提交读取任务，立即返回不阻塞作业）
  → MemoryReadModule.read_async（读取前校验许可）→ ThreadProcessor 提交
  → 读取任务（ortpss-svc worker）：DynamicMemoryBlock.get("mesh") 读回 mesh
  → 回调 _on_data → DisplayModule._dispatch
  → ResultScheduler.on_result → OutputInteractor.output
  → Display.show → sink（MainWindow._display_signal.emit，Qt 信号跨线程）
  → MainWindow._on_display_gui（GUI 线程：trimesh → pyvista PolyData 转换）
  → ViewportWidget.add_mesh(name="result") + render（OpenGL 上屏）
```

## 2. 使用的代码

| # | 文件 | 层 | 在本功能中的角色 |
| --- | --- | --- | --- |
| 1 | `src/service/execution/one_shot_compute/stl_import_module.py` | 服务 | 触发方：导入作业末尾提交 `display_async` |
| 2 | `src/service/memory_access/display_module.py` | 服务 | 取数入口：`display_async`（异步，主）/ `display`（同步，信号路径）；`_dispatch` 回传成果调度器 |
| 3 | `src/service/memory_access/memory_read_module.py` | 服务 | 读取任务提交线程处理器（读取前校验许可） |
| 4 | `src/service/execution/thread_processor.py` | 服务 | 线程处理器（`ortpss-svc` 池执行读取任务） |
| 5 | `src/core/dynamic_memory/block/dynamic_memory_block.py` | 核心 | 动态内存块：`get("mesh")` 读回网格 |
| 6 | `src/business/scheduler/result_scheduler.py` | 业务 | 成果调度器：`on_result` → 输出交互器 |
| 7 | `src/interaction/output/output_interactor.py` | 交互 | 输出交互器：分发到显示与文件 |
| 8 | `src/interaction/output/display.py` | 交互 | 显示：`show` → sink（Qt 信号 emit） |
| 9 | `src/interaction/gui/main_window.py` | GUI | 跨线程桥（`_display_signal`）+ `_on_display_gui`（trimesh → PolyData 转换、渲染） |
| 10 | `src/interaction/gui/viewport_widget.py` | GUI | 3D 视口：`add_mesh` + `render`（OpenGL 上屏） |
| 11 | `src/logging_service/logging_service.py` | 层外 | 横切日志（`display` / `output` / `result_output` / `display_show`） |

## 3. 代码之间如何运转（按执行顺序）

### 第 0 步：接线（应用启动时，main.py + business_scheduler.py + main_window.py）

显示功能能运转的关键：**三个回调把服务层、业务层、GUI 串成一条链**。

```python
# src/business/business_scheduler.py __init__（节选）
# 显示模块 -> 成果调度器（服务层成果回传业务层）
service_manager.display.set_result_callback(self._result.on_result)
```

```python
# src/business/business_scheduler.py set_output_interactor
self._result.set_output_interactor(output_interactor)
```

```python
# src/main.py build_app_context（节选）
biz.set_output_interactor(output)  # 业务层成果 -> 交互层输出交互器
```

```python
# src/interaction/gui/main_window.py __init__（节选）
# 4. 成果显示绑定（跨线程 -> GUI 线程）
if display is not None:
    display.set_sink(self._display_signal.emit)
self._display_signal.connect(self._on_display_gui)
```

接线关系一览：

- `DisplayModule._result_callback` = `ResultScheduler.on_result`（业务调度器构造时绑定）
- `ResultScheduler._output_interactor` = 交互层输出交互器（`biz.set_output_interactor`）
- `OutputInteractor._display` = 交互层 `Display`
- `Display._sink` = `MainWindow._display_signal.emit`（任意线程 → GUI 线程）

### 第 1 步：触发（StlImportModule._import_job 末尾，ortpss-svc 导入作业 worker）

```python
# src/service/execution/one_shot_compute/stl_import_module.py _import_job（节选）
    block.set("source", os.path.basename(path))  # 源文件名（资源监控面板显示）
    block.set("pca", pca)  # 主轴 / 方差 / 质心（面板 PCA 列 + 位姿计算基础）
    block.set("mesh", mesh)
    # 显示取数：经显示模块异步从内存读回（独立读取任务，不阻塞本作业）
    if display is not None:
        display.display_async(requester, block_name, "mesh")
    return mesh
```

数据：无入参传递——显示模块凭 `(requester, block_name, path="mesh")` 自行从内存取。

### 第 2 步：异步提交（DisplayModule.display_async，立即返回不阻塞作业）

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

### 第 3 步：读取任务提交与执行（MemoryReadModule.read_async → ThreadProcessor，ortpss-svc）

```python
# src/service/memory_access/memory_read_module.py read_async（节选）
        if tp is None or not tp.running:
            raise RuntimeError("thread processor is not running")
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

机制说明：**读取前校验许可**（`has_permit("service_manager")`，服务层启动时申请）；读取任务在池内 worker 上执行 `block.get("mesh")`——**值是真正从核心层动态内存读出的**；读回后在同 worker 上执行回调 `_on_data`（→ `_dispatch`）。

### 第 4 步：成果回传业务层（DisplayModule._dispatch → ResultScheduler.on_result）

```python
# src/service/memory_access/display_module.py
    def _dispatch(self, value: Any) -> None:
        """回传成果调度器。"""
        with self._lock:
            callback = self._result_callback
        if callback is not None:
            callback(value)
        if self._log_service is not None:
            self._log_service({"event": "display", "ok": True})
```

```python
# src/business/scheduler/result_scheduler.py
    def on_result(self, data: Any) -> None:
        """接收服务层显示模块返回的数据，输出到交互层。"""
        self.output(data)
```

```python
# src/business/scheduler/result_scheduler.py output（节选）
    def output(self, content: Any) -> bool:
        """向输出交互器输出内容。"""
        with self._lock:
            oi = self._output_interactor
        if oi is None:
            return False
        oi.output(content)
        if self._log_service is not None:
            self._log_service({"event": "result_output", "ok": True})
        return True
```

### 第 5 步：分发显示（OutputInteractor.output → Display.show）

```python
# src/interaction/output/output_interactor.py output（节选）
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
        if auto_file and file_writer is not None:
            ...
        if self._log_service is not None:
            self._log_service({"event": "output", "ok": ok})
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

机制说明：输出交互器**同时具备文件分发能力**（`auto_file=True` 时写文件），但当前装配 `auto_file=False`——显示功能只走显示分支。

### 第 6 步：跨线程移交（Display.show → Qt 信号 → GUI 线程）

```python
# src/interaction/gui/main_window.py
    # 成果显示信号（跨线程安全：显示回调可能来自线程处理器）
    _display_signal = Signal(object)

# __init__ 中的绑定（见第 0 步）：
#   display.set_sink(self._display_signal.emit)
#   self._display_signal.connect(self._on_display_gui)
```

关键点：`Display.show` 发生在 `ortpss-svc` 读取 worker 上，而 `sink` 是 **Qt 信号的 emit**——Qt 信号跨线程安全，连接的槽 `_on_display_gui` 由 Qt 事件循环调度，**保证回到 GUI 线程执行**。这是本功能唯一的跨线程移交机制。

### 第 7 步：GUI 线程渲染（MainWindow._on_display_gui → ViewportWidget）

```python
# src/interaction/gui/main_window.py
    def _on_display_gui(self, content: Any) -> None:
        """GUI 线程内处理成果显示：网格渲染到视口，否则状态栏提示。

        服务层以 trimesh 解析并存储 STL 模型，此处兼容两种网格：
        - pyvista DataSet：直接渲染；
        - trimesh.Trimesh：转换为 pyvista PolyData 后渲染。
        """
        try:
            import numpy as np
            import pyvista as pv

            if self._viewport.plotter is None:
                self.statusBar().showMessage(f"成果: {content}", 3000)
                return
            render_mesh = content
            if not isinstance(content, pv.DataSet):
                # trimesh 网格 -> pyvista PolyData（面片需带顶点数前缀）
                import trimesh

                if not isinstance(content, trimesh.Trimesh):
                    self.statusBar().showMessage(f"成果: {content}", 3000)
                    return
                faces = np.hstack(
                    [
                        np.full((len(content.faces), 1), 3, dtype=np.int64),
                        content.faces,
                    ]
                )
                render_mesh = pv.PolyData(content.vertices, faces.ravel())
            # reset_camera=True：自动重置相机，确保模型进入视野
            self._viewport.add_mesh(render_mesh, name="result", reset_camera=True)
            self._viewport.render()
            self.statusBar().showMessage("已渲染成果到 3D 视口", 3000)
            return
        except Exception as exc:  # noqa: BLE001
            self._log_exception("渲染成果失败", exc)
        self.statusBar().showMessage(f"成果: {content}", 3000)
```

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

数据：`trimesh.Trimesh` → `pv.PolyData`（面片数组加顶点数前缀，链路中**最后一次数据形态变化**）→ `add_mesh(name="result")`（**同名 actor 自动替换**，重复导入时旧模型被新模型顶替）→ `render` OpenGL 上屏。

## 4. 各阶段数据形态

| 阶段 | 位置 | 数据形态 |
| --- | --- | --- |
| 取数入参 | `display_async` | `(requester: str, block_name: str, path: str = "mesh")` |
| 内存读回 | `DynamicMemoryBlock.get` | `trimesh.Trimesh`（顶点 + 面片，与写入是同一对象） |
| 成果回传 | `_dispatch` → `on_result` → `output` | 同一 mesh 对象（引用传递，无拷贝） |
| 跨线程移交 | `Display.show` → Qt 信号 | 同一 mesh 对象（Qt `Signal(object)` 装箱） |
| 渲染前转换 | `_on_display_gui` | `trimesh.Trimesh` → `pv.PolyData`（面片加前缀） |
| 视口渲染 | `ViewportWidget.add_mesh` | OpenGL 场景 actor（`name="result"`） |

## 5. 线程与时序

| 步骤 | 线程 |
| --- | --- |
| 第 1–2 步（作业触发 / 异步提交） | `ortpss-svc`（导入作业 worker，提交后立即返回） |
| 第 3–5 步（读取任务执行 + 回调链到 Qt emit） | `ortpss-svc`（**独立读取任务 worker**，可能与导入 worker 不同） |
| 第 6 步（Qt 信号投递） | 跨线程（Qt 事件循环调度） |
| 第 7 步（转换 + 渲染） | GUI 线程 |

注意：`display_async` 提交即返回——导入作业与显示取数**互不等待**（消除线程池内工人等待工人）；display 信号路径（`DisplayModule.display`）为同步版本，调用线程阻塞到读回。

## 6. 失败路径

| 失败点 | 代码行为 |
| --- | --- |
| 读取模块未接线（`read is None`） | `display_async` 返回 `default`（None），不回传 |
| 线程处理器未运行 / 许可缺失 | `read_async` 抛 `RuntimeError` / `PermissionError`：导入路径由作业 future 捕获 → `on_error` 回传任务错误；display 信号路径沿 `receive_signal` 的 `try/except` → `_report_error` |
| 块不存在 / 标签未写入 | 读回 `default`（None）→ `_dispatch(None)` → 视口状态栏显示 `成果: None` |
| sink 未设置 | `Display.show` 仅计数不渲染（返回 True，静默无输出） |
| 非 mesh 内容（None / 其它对象） | `_on_display_gui` 状态栏文本回退 `成果: <content>` |
| 视口不可用（`plotter is None`） | 同上，状态栏文本回退 |
| 渲染异常（`add_mesh` / `render` 抛出） | `_log_exception` 记日志 + 状态栏回退，不崩溃 |

## 7. 链路细节说明

1. **两条入口，一个出口**：自动回传（`display_async`，主路径）与 display 信号（`display` 同步）都经 `_dispatch` → 成果调度器 → 输出交互器 → 显示；渲染出口唯一（`Display._sink` = Qt 信号）。
2. **唯一跨线程点**：`Display.show`（读取 worker）→ `_display_signal.emit` → `_on_display_gui`（GUI 线程）；Qt 信号是全系统回 GUI 线程的标准机制。
3. **值是真正从内存读出的**：读取任务经许可校验后在池内 worker 执行 `block.get`——显示数据不是写入时的引用透传，而是独立一次内存读取。
4. **`Display.bind_plotter` 当前未使用**：装配的 sink 是 Qt 信号而非 `bind_plotter` 的直渲染回调；trimesh → PolyData 转换在 GUI 槽 `_on_display_gui` 内完成（视口组件保持通用）。
5. **文件分发是"预留"**：`OutputInteractor` 具备 `auto_file` 自动写文件能力，当前装配 `auto_file=False`——显示功能只走显示分支（文件持久化属文件保存功能，另述）。
6. **成果回传通路 vs 直通路径**：`OutputInteractor.output_to_display`（绕过成果调度器的直调）仍保留于代码，但当前装配未使用——成果一律经 `ResultScheduler` 回传（业务层可见成果流）。
7. **同名 actor 替换**：重复导入时新模型自动顶替旧 actor，无需手动清除场景；actor 名与模型身份（`mesh.metadata["source"]`，导入作业写入）由主窗口经 `add_mesh(source=...)` 传入视口组件。
8. **视口-面板联动**：视口启用 mesh 拾取（首次 `add_mesh` 时启用一次，`left_clicking=True` 左键直接拾取），拾取到模型 → 主窗口回调 → 资源监控面板选中对应行（身份 = source 文件名）；反向面板选中 → 视口 `highlight_result` 橙色着色 + 包围盒线框高亮（详见功能二 §7）。
