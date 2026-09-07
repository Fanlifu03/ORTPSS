# 功能二：资源管理器（动态内存释放 / 监控）

> 范围：本文件夹描述**资源管理器 (ResourceManager)** 的功能——它使用了哪些代码、这些代码之间如何运转。
> 代码基线：以下代码片段均逐字摘自 `src/`（2026-09-07），标注 `...` 处为省略的无关代码。

## 1. 功能概述

资源管理器是服务层内存访问模块的子组件（`src/service/memory_access/resource_manager/` 文件夹），按职责拆分为**门面 + 释放器 / 监控器**两个子组件，管理动态内存资源的**释放与监控**。

> 块分配**不属于**资源管理器职责：由服务管理器经外部动态内存管理器任务化下发（`receive_task`，见功能一第 7 步与工具栏「分配内存」信号）。

它有两条被调用链路：

- **释放**：服务管理器收到业务层 `release` 信号后释放动态内存块；
- **监控**：GUI 资源监控面板周期读取各块的标签值（程序运行时直接显示）。

**数据流一句话**（两条链路，线程归属见 §5）：

```text
释放链路：ServiceManager._handle_release（release 信号）
  → ResourceManager.release（门面）→ Releaser.release（释放器）
  → MemoryWriteModule.release（同步包装）→ ThreadProcessor（ortpss-svc）
  → DynamicMemoryManager.deallocate → Deallocator.deallocate → block.close()

监控链路：ResourceMonitorPanel.refresh（GUI 线程 QTimer 周期）
  → 快照提供器（main.py：块枚举 + 标签路径遍历）
  → ResourceManager.monitor_component.monitor（门面）→ Monitor.monitor（监控器，静默模式）
  → MemoryReadModule.read（同步包装）→ ThreadProcessor（ortpss-svc）
  → DynamicMemoryBlock.get（标签值）
```

## 2. 使用的代码

| # | 文件 | 层 | 在本功能中的角色 |
| --- | --- | --- | --- |
| 1 | `src/service/memory_access/resource_manager/resource_manager.py` | 服务 | 门面：组合两个子组件，统一对外（`release / monitor`） |
| 2 | `src/service/memory_access/resource_manager/releaser.py` | 服务 | 释放器：释放动态内存块（经写入模块） |
| 3 | `src/service/memory_access/resource_manager/monitor.py` | 服务 | 监控器：监控读取块内数据（经读取模块，支持静默模式） |
| 4 | `src/service/memory_access/memory_write_module.py` | 服务 | 写入模块：释放任务实际提交线程处理器 |
| 5 | `src/service/memory_access/memory_read_module.py` | 服务 | 读取模块：监控读取任务实际提交线程处理器（含许可校验） |
| 6 | `src/service/service_manager.py` | 服务 | 调度入口：构造资源管理器；`release` 信号 → 资源管理器 |
| 7 | `src/service/execution/thread_processor.py` | 服务 | 线程处理器（`ortpss-svc` 线程池） |
| 8 | `src/core/dynamic_memory/manager/dynamic_memory_manager.py` | 核心 | 块生命周期：`deallocate` / `get_block` / `block_names` |
| 9 | `src/core/dynamic_memory/manager/deallocator/deallocator.py` | 核心 | 核心区释放器：调 `block.close()` 销毁 |
| 10 | `src/core/dynamic_memory/block/dynamic_memory_block.py` | 核心 | 动态内存块：`version` / `closed` / `keys` / `get` |
| 11 | `src/main.py` | 入口 | 装配：监控快照提供器（`_make_resource_snapshot` / `_iter_block_paths`） |
| 12 | `src/interaction/gui/resource_monitor_panel.py` | GUI | 监控展示：QTimer 周期轮询快照，表格显示 |

## 3. 代码之间如何运转（按执行顺序）

### 第 0 步：组件接线（应用启动时，service_manager.py）

资源管理器能运转的关键：**门面在构造时组合两个子组件，每个子组件拿到自己要调用的读写模块**。

```python
# src/service/service_manager.py __init__（节选）
self._resource = ResourceManager(
    memory_read_module=self._read,
    memory_write_module=self._write,
    log_service=log_service,
)
```

```python
# src/service/memory_access/resource_manager/resource_manager.py
class ResourceManager:
    """资源管理器（门面）：组合释放器 / 监控器，统一对外。"""

    def __init__(
        self,
        memory_read_module: Any | None = None,
        memory_write_module: Any | None = None,
        log_service: Callable[[dict], None] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._releaser = Releaser(
            memory_write_module=memory_write_module, log_service=log_service
        )
        self._monitor = Monitor(
            memory_read_module=memory_read_module, log_service=log_service
        )
```

接线关系一览：

- `ResourceManager._releaser` → `MemoryWriteModule`（释放）
- `ResourceManager._monitor` → `MemoryReadModule`（监控读取）
- `MemoryWriteModule / MemoryReadModule` → `ThreadProcessor` + `DynamicMemoryManager`（线程池执行 + 许可校验）

### 链路一：释放（业务层 release 信号发起）

#### 第 1 步：服务管理器受理（ServiceManager._handle_release）

```python
# src/service/service_manager.py
    def _handle_release(self, task_id: str, block_name: str) -> None:
        """释放动态内存块（内存访问模块 / 资源管理器）。"""
        ok = self._resource.release(self._requester, block_name)
        with self._lock:
            task = self._tasks.get(task_id)
            if task is not None:
                task["status"] = "done" if ok else "error"
                task["result"] = {"released": ok}
```

数据：`(task_id, block_name)` → `bool`（释放成功与否），登记到任务状态。

#### 第 2 步：门面委托释放器 → 写入模块（Releaser.release）

```python
# src/service/memory_access/resource_manager/releaser.py
    def release(
        self,
        requester: str,
        block_name: str,
        timeout: float | None = None,
    ) -> bool:
        """释放动态内存块（经写入模块）。"""
        with self._lock:
            write = self._write
        if write is None:
            return False
        ok = write.release(requester, block_name, timeout=timeout)
        self._log("resource_release", requester, ok)
        return ok
```

```python
# src/service/memory_access/memory_write_module.py（release_async，节选）
        def _task() -> bool:
            if dyn_mgr is None:
                return False
            ok = dyn_mgr.deallocate(block_name)
            if callback is not None:
                callback(ok)
            return ok

        return tp.submit(_task)
```

机制说明：`release` 是 `future.result(timeout)` 的同步包装——调用线程阻塞等释放完成。释放任务**只要求线程处理器在运行，不校验内存许可**（许可是「读写块内数据」的门槛，不是「删块」的门槛）。

#### 第 3 步：核心层删块（DynamicMemoryManager.deallocate，ortpss-svc 线程）

```python
# src/core/dynamic_memory/manager/dynamic_memory_manager.py
    def deallocate(self, name: str) -> bool:
        """释放动态内存块。"""
        with self._lock:
            block = self._blocks.pop(name, None)
            if block is None:
                return False
            self._deallocator.deallocate(block)
            return True
```

```python
# src/core/dynamic_memory/manager/deallocator/deallocator.py
    def deallocate(self, block: Any) -> None:
        """销毁动态内存块。

        块需提供 close() 清理接口；具体销毁逻辑由动态内存块实现。
        """
        with self._lock:
            close = getattr(block, "close", None)
            if callable(close):
                close()
```

数据：释放 = 从管理器块表移除 + `block.close()`（`closed=True`，此后不可再读写）。

### 链路二：监控（GUI 资源监控面板周期发起）

#### 第 4 步：装配层注入快照提供器（main.py，应用启动）

```python
# src/main.py main()（节选）
        # 资源监控面板：注入快照提供器并启动周期轮询（程序运行时直接显示）
        window.resource_panel.set_provider(_make_resource_snapshot(ctx.svc, ctx.mm))
        window.resource_panel.start()
```

#### 第 5 步：面板周期刷新（ResourceMonitorPanel.refresh，GUI 线程 QTimer）

```python
# src/interaction/gui/resource_monitor_panel.py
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

#### 第 6 步：快照提供器：枚举块 + 遍历标签路径（main.py，GUI 线程）

```python
# src/main.py _iter_block_paths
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
# src/main.py _make_resource_snapshot（snapshot 闭包，节选）
    def snapshot() -> list[dict]:
        rows: list[dict] = []
        dyn = mm.dynamic_memory
        if dyn is None:
            return rows
        for name in dyn.block_names():
            block = dyn.get_block(name)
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
            items = []
            for path in paths:
                try:
                    value = monitor.monitor(
                        requester, name, path, default=None, timeout=1.0,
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

机制说明：**块元数据**（名称 / 版本 / 状态 / 标签树）由装配层直读核心层（与 `_smoke_stl_import.py` 同惯例，核心层 RLock 保护）；**标签值**走服务层监控链路。提供器返回 `list[dict]`（`block / version / closed / items`），是装配层与 GUI 面板的数据契约。

#### 第 7 步：监控器静默读取（Monitor.monitor → MemoryReadModule.read_async）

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

数据：标签值（如 `trimesh.Trimesh` 网格）经线程处理器从核心层块读出；**读取前校验许可**（`has_permit("service_manager")`，服务层启动时申请）。`requester` 为 `service_manager`，面板显示前由 GUI 把任意值压成「类型 + 长度」短预览。

## 4. 各阶段数据形态

| 阶段 | 位置 | 数据形态 |
| --- | --- | --- |
| 释放入参 | `ServiceManager._handle_release` | `(task_id: str, block_name: str)` |
| 释放出参 | `Releaser.release` | `bool`（不存在的块 → `False`） |
| 块枚举 | `snapshot()` | `block_names() -> list[str]`，`get_block(name) -> DynamicMemoryBlock` |
| 标签路径 | `_iter_block_paths` | 点分路径 `str`（如 `"mesh"`，限深 4 层） |
| 标签值 | `Monitor.monitor` | 任意对象（如 `trimesh.Trimesh`） |
| 面板快照 | `snapshot()` → `ResourceMonitorPanel` | `list[dict]`：`{"block", "version", "closed", "items": [(path, value)]}` |
| 表格行 | `ResourceMonitorPanel._populate` | 每条标签路径一行，值为「类型 + 长度」预览 |

## 5. 线程与时序

| 链路 | 步骤 | 线程 |
| --- | --- | --- |
| 释放（release 信号） | 第 1–2 步（受理 / 门面 / 释放器） | 调用 `receive_signal` 的线程（业务层下发侧） |
| 释放（release 信号） | 第 3 步（删块） | `ortpss-svc`；调用线程同步等待 future |
| 监控（GUI 面板） | 第 5–6 步（QTimer 触发 / 块枚举） | GUI 线程（核心层元数据直读，RLock 保护） |
| 监控（GUI 面板） | 第 7 步（标签值读取） | `ortpss-svc`（线程处理器 `_task`）；GUI 线程等待（`timeout=1.0`） |

注意：两条链路的实际删块 / 读值都收口在 `ortpss-svc` 线程池——资源管理器各子组件自身**无任何核心层访问**，只做转发与日志。

## 6. 失败路径

| 失败点 | 代码行为 |
| --- | --- |
| 写入模块未接线（`write is None`） | `Releaser.release` 返回 `False` → 任务状态 `error` |
| 线程处理器未运行 | `release_async / read_async` 抛 `RuntimeError("thread processor is not running")`：释放异常沿调用链传到 `ServiceManager.receive_signal` 的 `try/except` → `_report_error` 回传业务层；监控路径由快照提供器捕获 → `<读取失败: ...>` 预览 |
| 释放不存在的块 | `DynamicMemoryManager.deallocate` 返回 `False` → 任务状态 `error` |
| 读取模块未接线（`read is None`） | `Monitor.monitor` 返回 `default`（面板显示 `—`） |
| 内存许可缺失 | `read_async` 抛 `PermissionError`（释放路径不校验许可）→ 监控路径由快照提供器捕获 |
| 块在枚举间被释放 / 关闭 | `keys / get` 抛 `RuntimeError("... is closed")` → `_iter_block_paths` 外层捕获，跳过该块路径 |
| GUI 轮询异常 | 面板 `refresh` 捕获 → 保留上次表格，状态栏红字提示 |

## 7. 链路细节说明

1. **门面对外接口**：`release / monitor / set_read_module / set_write_module` 及构造参数；经 `monitor_component` 属性暴露监控器（避开与同名方法 `monitor()` 冲突），经 `releaser` 属性暴露释放器。
2. **分配不归资源管理器**：块的创建由服务管理器经外部动态内存管理器任务化下发（`receive_task`：登记任务 + 同步建块），与 `allocate` 信号（工具栏）同一通道；资源管理器仅管释放与监控。
3. **释放不校验内存许可**：许可是「读写块内数据」的门槛，不是「删块」的门槛；释放仅要求线程处理器在运行。
4. **监控静默模式**：`monitor(..., log_event=False)` 不记 `resource_monitor` 日志，专供 GUI 周期轮询；正常调用（默认 `log_event=True`）仍记日志。
5. **释放的落地是 `block.close()`**：核心区释放器调用块的 `close()`（`closed=True`），此后 `set / get / keys` 均抛 `RuntimeError`；资源即回收。
6. **块枚举与值读取分属两层**：装配层（main.py）直读核心层元数据（`block_names / get_block / keys`，同 `_smoke_stl_import.py` 惯例），标签值经服务层监控链路（监控器 → 读取模块 → 线程处理器）——值读取受许可保护，枚举仅读元数据。
7. **释放任务直连核心区动态内存管理器**：外部动态内存管理器目前仅承载分配任务（`receive_task`），释放无任务通道——由写入模块经线程处理器直连 `dyn_mgr.deallocate`。
