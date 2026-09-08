# 功能二：资源管理器（自包含动态内存监控）

> 范围：本文件夹描述**资源管理器 (ResourceManager)** 的功能——它使用了哪些代码、这些代码之间如何运转。
> 代码基线：以下代码片段均逐字摘自 `src/`（2026-09-07），标注 `...` 处为省略的无关代码。

## 1. 功能概述

资源管理器是服务层内存访问模块的子组件（`src/service/memory_access/resource_manager/` 文件夹），一个**自包含的动态内存监控功能**：

- **只有一条监控链路**：GUI 资源监控面板周期轮询快照，展示全部动态内存块（名称 / 版本 / 状态 / 标签值预览）；
- **UI 在包内**：监控面板与门面、监控器同处 `resource_manager/` 文件夹（`create_panel` 惰性创建并绑定快照）；
- **不与上层交流**：不接收业务层信号、不回传成果调度器，只向下读取核心层；装配层（main.py）仅负责把面板嵌入主窗口并启动轮询。

> 块分配不属于资源管理器：由服务管理器经外部动态内存管理器任务化下发（`receive_task`，见功能一）。
> 块释放不经信号链与本模块：由核心层动态内存管理器 `deallocate` 提供。

**数据流一句话**（线程归属见 §5）：

```text
监控链路：ResourceMonitorPanel.refresh（GUI 线程 QTimer 周期）
  → ResourceManager.snapshot（门面）
      → 块元数据直读核心层（block_names / get_block / keys，RLock 保护）
      → Monitor.monitor（监控器，静默模式）
          → MemoryReadModule.read（同步包装）
              → ThreadProcessor（ortpss-svc，提交读取任务，许可校验）
                  → DynamicMemoryBlock.get（标签值）
  → 表格展示（文件名 / 状态；选中行输出该模型 PCA：主轴 / 方差 / 质心）
```

## 2. 使用的代码

| # | 文件 | 层 | 在本功能中的角色 |
| --- | --- | --- | --- |
| 1 | `src/service/memory_access/resource_manager/resource_manager.py` | 服务 | 门面：`monitor / snapshot / create_panel` + 标签路径遍历 `_iter_block_paths` |
| 2 | `src/service/memory_access/resource_manager/monitor.py` | 服务 | 监控器：经读取模块读取块内数据（静默模式支持） |
| 3 | `src/service/memory_access/resource_manager/resource_monitor_panel.py` / `.ui` | 服务（自包含 UI） | 资源监控面板：QUiLoader 加载界面、QTimer 周期轮询、表格展示 |
| 4 | `src/service/memory_access/memory_read_module.py` | 服务 | 读取模块：读取任务实际提交线程处理器（含许可校验） |
| 5 | `src/service/execution/thread_processor.py` | 服务 | 线程处理器（`ortpss-svc` 线程池） |
| 6 | `src/core/dynamic_memory/manager/dynamic_memory_manager.py` | 核心 | 块元数据：`block_names` / `get_block` |
| 7 | `src/core/dynamic_memory/block/dynamic_memory_block.py` | 核心 | 动态内存块：`version` / `closed` / `keys` / `get` |
| 8 | `src/service/service_manager.py` | 服务 | 装配：构造资源管理器（注入读取模块 / 动态内存管理器 / requester） |
| 9 | `src/main.py` | 入口 | 装配层：`svc.resource.create_panel()` 创建面板，嵌入主窗口停靠位并 `start()` |
| 10 | `src/interaction/gui/main_window.py` | GUI | 主窗口：接收注入的面板，挂为右侧停靠窗口 |

## 3. 代码之间如何运转（按执行顺序）

### 第 0 步：接线（应用启动时，service_manager.py + main.py）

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
# src/main.py main()（节选）
# 资源监控面板：资源管理器自包含创建（绑定快照），装配层嵌入主窗口
resource_panel = ctx.svc.resource.create_panel()
window = MainWindow(
    ...,
    resource_panel=resource_panel,
)
window.show()
if resource_panel is not None:
    resource_panel.start()
```

接线关系一览：

- `ResourceManager._monitor` → `MemoryReadModule`（标签值读取）
- `ResourceManager._dyn_mgr` → `DynamicMemoryManager`（块元数据直读）
- 面板数据源 → `ResourceManager.snapshot`（`create_panel` 内绑定，不经装配层）

### 第 1 步：面板创建与启动（ResourceManager.create_panel，装配时）

```python
# src/service/memory_access/resource_manager/resource_manager.py
    def create_panel(self) -> Any | None:
        """创建资源监控面板并绑定本管理器快照（无 Qt 环境返回 None）。"""
        try:
            from .resource_monitor_panel import ResourceMonitorPanel  # noqa: PLC0415
        except Exception:  # noqa: BLE001 — PySide6 不可用
            return None
        try:
            panel = ResourceMonitorPanel()
            panel.set_provider(self.snapshot)
            return panel
        except Exception:  # noqa: BLE001
            return None
```

机制说明：UI 惰性加载——服务层不硬依赖 PySide6，无 Qt 环境（如无头测试）返回 `None`，主窗口不挂停靠。

### 第 2 步：面板周期刷新（ResourceMonitorPanel.refresh，GUI 线程 QTimer）

```python
# src/service/memory_access/resource_manager/resource_monitor_panel.py
    def refresh(self) -> None:
        """读取快照并刷新表格（失败保留上次数据，状态栏提示）。"""
        provider = self._provider
        if provider is None:
            self._set_status("快照提供器未连接（等待装配层注入）", error=True)
            return
        try:
            rows = provider()
        except Exception as exc:  # noqa: BLE001
            self._set_status(f"快照读取失败: {exc}", error=True)
            return
        self._populate(rows)
```

机制说明：默认 500ms 周期（200–5000ms 可调）；面板被用户关闭（hideEvent）时自动暂停轮询，重新显示（showEvent）恢复；失败保留上次表格数据。

### 第 3 步：快照：块元数据 + 标签路径（ResourceManager.snapshot，GUI 线程）

```python
# src/service/memory_access/resource_manager/resource_manager.py
def _iter_block_paths(block: Any, max_depth: int = 4) -> list[str]:
    """深度优先列出动态内存块中有值的标签路径（限深，防大块拖慢轮询）。"""
    unset = object()  # 哨兵：区分「未设置值」与「值为 None」
    paths: list[str] = []
    stack: list[tuple[str, int]] = [("", 0)]
    while stack:
        prefix, depth = stack.pop()
        for key in block.keys(prefix):
            path = f"{prefix}.{key}" if prefix else key
            if block.get(path, unset) is not unset:
                paths.append(path)
            if depth < max_depth:
                stack.append((path, depth + 1))
    return paths
```

```python
# src/service/memory_access/resource_manager/resource_manager.py snapshot（节选）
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

数据：**两级取数**——块元数据（名称 / 版本 / 状态 / 标签树）直读核心层动态内存管理器（RLock 保护，同 `_smoke_stl_import.py` 惯例）；标签值走监控链路。快照返回 `list[dict]`（`block / version / closed / items`），是门面与面板的数据契约。

### 第 4 步：监控器静默读取（Monitor.monitor → MemoryReadModule.read_async）

```python
# src/service/memory_access/resource_manager/monitor.py
    def monitor(
        self,
        requester: str,
        block_name: str,
        path: str,
        callback: Callable[[Any], None] | None = None,
        default: Any = None,
        timeout: float | None = None,
        log_event: bool = True,
    ) -> Any:
        """监控读取：经内存读取模块读取指定路径数据并回调。

        log_event=False 时静默（不记 resource_monitor 日志），
        用于 UI 周期轮询等高频读取，避免日志刷屏。
        """
        with self._lock:
            read = self._read
        if read is None:
            return default
        value = read.read(requester, block_name, path, default, timeout=timeout)
        if callback is not None:
            callback(value)
        if log_event:
            self._log("resource_monitor", requester, True)
        return value
```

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

数据：标签值（如 `trimesh.Trimesh` 网格）经线程处理器从核心层块读出；**读取前校验许可**（`has_permit("service_manager")`，服务层启动时申请）。面板取块内 `source` 标签（导入作业写入的源文件名，缺省块名）与关闭状态，展示为「文件名 / 状态」两列；**选中行时输出该模型的 PCA**（`pca` 标签：主轴方向 / 各轴方差 / 质心，取自快照已读回的数据，不新增读取链路；无 PCA 显示「退化网格或未计算」）。

## 4. 各阶段数据形态

| 阶段 | 位置 | 数据形态 |
| --- | --- | --- |
| 块枚举 | `snapshot()` | `block_names() -> list[str]`，`get_block(name) -> DynamicMemoryBlock` |
| 标签路径 | `_iter_block_paths` | 点分路径 `str`（如 `"mesh"`，限深 4 层） |
| 标签值 | `Monitor.monitor` | 任意对象（如 `trimesh.Trimesh`） |
| 面板快照 | `snapshot()` → 面板 | `list[dict]`：`{"block", "version", "closed", "items": [(path, value)]}` |
| 表格行 | `面板._populate` | 每块一行：文件名（块内 `source` 标签，缺省块名）+ 状态（活动 / 已关闭） |

## 5. 线程与时序

| 步骤 | 线程 |
| --- | --- |
| 第 0–1 步（装配 / 面板创建） | main 线程（应用启动） |
| 第 2–3 步（QTimer 触发 / 块枚举） | GUI 线程（核心层元数据直读，RLock 保护） |
| 第 4 步（标签值读取任务） | `ortpss-svc`（线程处理器 `_task`）；GUI 线程同步等待（`timeout=1.0`） |

注意：读值收口在 `ortpss-svc` 线程池（许可校验）；资源管理器各组件自身对核心层只做**元数据只读**。

## 6. 失败路径

| 失败点 | 代码行为 |
| --- | --- |
| PySide6 不可用 | `create_panel` 返回 `None` → 主窗口不挂停靠（服务层不硬依赖 Qt） |
| 读取模块未接线（`read is None`） | `Monitor.monitor` 返回 `default`（面板显示 `—`） |
| 线程处理器未运行 / 许可缺失 | `read_async` 抛 `RuntimeError` / `PermissionError` → 快照内捕获 → `<读取失败: ...>` 预览 |
| 块在枚举间被释放 / 关闭 | `keys / get` 抛 `RuntimeError("... is closed")` → `_iter_block_paths` 外层捕获，跳过该块路径 |
| GUI 轮询整体异常 | 面板 `refresh` 捕获 → 保留上次表格，状态栏红字提示 |

## 7. 链路细节说明

1. **自包含、不与上层交流**：监控链路不接收业务层信号（服务管理器信号表中无监控入口）、不回传成果调度器；装配层只做布局装配（创建 / 嵌入 / 启动），数据路径完全在包内。
2. **分配 / 释放不在职责内**：分配走服务管理器 → 外部动态内存管理器任务通道（功能一第 7 步）；释放由核心层 `deallocate` 提供，无服务层信号入口（`release` kind 已移除，收到将按未知类型拒绝）。
3. **两级取数**：块元数据直读核心层（RLock 保护）；标签值经监控器 → 读取模块 → 线程处理器（许可校验、静默模式）。
4. **UI 惰性加载**：包 `__init__` 不导入面板模块；`create_panel` 失败返回 `None`，无 Qt 环境服务层照常工作。
5. **轮询自调节与选中保持**：面板不可见自动暂停（hideEvent），可见恢复（showEvent）；间隔 200–5000ms 可调；周期刷新重建表格时**按块名保持选中行**（PCA 输出不因刷新丢失）。
