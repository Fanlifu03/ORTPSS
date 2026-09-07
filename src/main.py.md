# `src/main.py` 解释

> ORTPSS 应用入口（GUI）。本文档逐段解释 `src/main.py` 的作用、装配流程与运行方式。

## 1. 文件定位

`main.py` 是 ORTPSS 的**程序入口**，负责：

- 设置模块搜索路径（支持 `python src/main.py` 直接运行）
- **装配四层架构 + 层外日志服务**（依赖注入，见 `build_app_context()`）
- 启动 PySide6 主窗口（`MainWindow`），带**启动错误诊断**（避免静默退出）
- 应用退出时优雅停止服务层线程

四层架构一览：

```mermaid
flowchart TB
    subgraph 核心区 Core
        MM[MemoryManager]
        SM[StaticMemoryManager]
        DM[DynamicMemoryManager]
        EM[ExternalDynamicMemoryManager]
    end
    subgraph 服务层 Service
        SVC[ServiceManager]
    end
    subgraph 业务层 Business
        BIZ[BusinessScheduler]
    end
    subgraph 交互层 Interaction
        II[InputInteractor]
        TH[ThrottleCoalescer]
        FH[FileHandler]
        VP[ViewportInteraction]
        OUT[OutputInteractor]
        DISP[Display]
        FW[FileWriter]
    end
    LOG[LoggingService 层外日志] -.注入全部四层.-> MM & SVC & BIZ & II & OUT
    MM --> SVC --> BIZ --> II & OUT
```

## 2. 文件头文档字符串

```python
"""ORTPSS 应用入口（GUI）。 ... """
```

描述了：

- 各层包含的组件清单（核心区 / 服务层 / 业务层 / 交互层 / 层外日志 / GUI）
- 运行方式：`python src/main.py`（3D 视口实时渲染）
- 可选演示场景：`set ORTPSS_DEMO_SCENE=1` 后运行

## 3. 环境准备与模块搜索路径

```python
import os
import sys
from types import SimpleNamespace

# 将 src/ 加入模块搜索路径（支持 python src/main.py 直接运行）
_SRC_DIR = os.path.dirname(os.path.abspath(__file__))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)
```

- `_SRC_DIR` = `src/` 目录的绝对路径
- 把 `src/` 插入 `sys.path`，使后续 `from core.xxx import ...` 等相对包导入可解析
- `SimpleNamespace` 用于把装配好的组件打包成一个轻量上下文对象（`ctx.xxx` 属性访问）

> 由于这些导入发生在 `sys.path` 修改**之后**，属于"非文件顶部导入"（E402 场景），历史上用 `# noqa: E402` 标注；当前 linter 未启用该规则，故注释已移除。

## 4. 模块级导入

```python
from business.business_scheduler import BusinessScheduler
from core.dynamic_memory.manager.dynamic_memory_manager import DynamicMemoryManager
from core.external_dynamic_memory_manager.external_dynamic_memory_manager import (
    ExternalDynamicMemoryManager,
)
from core.memory_manager.memory_manager import MemoryManager
from core.static_memory.manager.static_memory_manager import StaticMemoryManager
from interaction.input.file_handler import FileHandler
from interaction.input.input_interactor import InputInteractor
from interaction.input.throttle_coalescer import ThrottleCoalescer
from interaction.input.viewport_interaction import ViewportInteraction
from interaction.output.display import Display
from interaction.output.file_writer import FileWriter
from interaction.output.output_interactor import OutputInteractor
from logging_service import INFO, LoggingService
from service.service_manager import ServiceManager
```

按字母序导入四层组件：

| 层 | 导入的类 | 职责 |
| ---- | ---- | ---- |
| 核心区 | `MemoryManager` / `StaticMemoryManager` / `DynamicMemoryManager` / `ExternalDynamicMemoryManager` | 静态 / 动态 / 外部动态内存管理 |
| 服务层 | `ServiceManager` | 调度授权 + 线程处理器 |
| 业务层 | `BusinessScheduler` | 信号分发 + 成果输出 |
| 交互层 | `InputInteractor` / `ThrottleCoalescer` / `FileHandler` / `ViewportInteraction` / `OutputInteractor` / `Display` / `FileWriter` | 输入 / 输出链路 |
| 层外 | `LoggingService`, `INFO` | 全局日志服务与日志级别 |

## 5. `build_app_context()`：装配应用上下文

核心函数，**依赖注入**地组装四层架构，返回 `SimpleNamespace` 上下文。装配顺序：

### 5.1 层外日志服务（先建，供各层注入）

```python
log_svc = LoggingService(level=INFO, console=True, file_path=log_file)
```

一份日志看全局，随后注入到核心 / 服务 / 业务 / 交互各层。

### 5.2 核心区（内存管理器）

```python
mm = MemoryManager(log_service=log_svc)
smgr = StaticMemoryManager()
dmgr = DynamicMemoryManager(static_memory_manager=smgr)
ext = ExternalDynamicMemoryManager(dynamic_memory_manager=dmgr)
mm.set_static_memory_manager(smgr)
mm.set_dynamic_memory_manager(dmgr)
mm.set_external_dynamic_memory_manager(ext)
```

`MemoryManager` 作为总入口，通过 `set_*` 挂接静态 / 动态 / 外部动态三个子管理器。

### 5.3 服务层

```python
svc = ServiceManager(memory_manager=mm, log_service=log_svc, max_workers=4)
svc.start()
```

服务管理器启动线程池（`max_workers=4`），负责调度授权与执行。

### 5.4 业务层

```python
biz = BusinessScheduler(
    service_manager=svc,
    log_service=log_svc,
    default_config={"sim_interval": 0.05, "mode": "auto"},
)
```

默认仿真间隔 `0.05s`、自动模式。

### 5.5 交互层（输入 / 输出链路）

```python
throttle = ThrottleCoalescer(interval=0.05, sink=biz.acquisition.receive, log_service=log_svc)
interactor = InputInteractor(throttle_coalescer=throttle, sink=biz.acquisition.receive, log_service=log_svc)
file_handler = FileHandler(input_interactor=interactor, log_service=log_svc)
viewport = ViewportInteraction(input_interactor=interactor, log_service=log_svc)
file_writer = FileWriter(log_service=log_svc)
display = Display(log_service=log_svc)
output = OutputInteractor(display=display, file_writer=file_writer, log_service=log_svc)
biz.set_output_interactor(output)
```

- 输入链路：`FileHandler` / `ViewportInteraction` → `InputInteractor` → `ThrottleCoalescer`（高频节流）→ 业务层 `biz.acquisition.receive`
- 输出链路：业务层 → `OutputInteractor` → `Display` / `FileWriter`
- 最后把输出交互器回挂到业务层（`set_output_interactor`），打通闭环

### 5.6 注册业务模块处理器（演示）

```python
biz.register_handler("viewport", lambda sig: log_svc.info("viewport_event", ...))
biz.register_handler("file_open", lambda sig: log_svc.info("project_open", path=sig.get("path")))
biz.register_handler("file_save", lambda sig: log_svc.info("project_save", path=sig.get("path")))
```

演示用途：视口 / 文件事件记入日志。

### 5.7 返回上下文

```python
return SimpleNamespace(
    log_svc=log_svc, mm=mm, svc=svc, biz=biz,
    interactor=interactor, throttle=throttle, file_handler=file_handler,
    viewport=viewport, output=output, display=display, file_writer=file_writer,
)
```

## 6. `main()`：GUI 启动与错误诊断

```python
def main() -> int:
    app = None
    try:
        from PySide6.QtWidgets import QApplication, QMessageBox
        from interaction.gui.main_window import MainWindow

        app = QApplication(sys.argv)
        app.setApplicationName("ORTPSS")
        ctx = build_app_context()
        window = MainWindow(log_service=..., business=..., ...)
        window.show()
        code = app.exec()
        ctx.svc.stop()
        return code
    except Exception as e:
        ...
```

流程：

```mermaid
sequenceDiagram
    participant Main as main()
    participant Qt as QApplication
    participant Ctx as build_app_context()
    participant W as MainWindow
    participant SVC as ServiceManager

    Main->>Qt: 创建 QApplication
    Main->>Ctx: 装配四层 + 日志
    Ctx-->>Main: ctx
    Main->>W: 构造主窗口（注入各组件）
    Main->>W: show()
    W-->>Main: app.exec() 事件循环
    Note over W: 用户操作（按钮/文件/视口）
    Main->>SVC: 退出后 svc.stop() 优雅停止
```

要点：

- **懒加载**：`PySide6` / `MainWindow` 在函数内导入（`# noqa: PLC0415` 场景，import 错误也会落入 `except` 被诊断）
- **错误诊断三级**：
  1. `print(detail, file=sys.stderr)` — 输出到终端
  2. 写 `crash.log` 到仓库根目录 — 便于无终端场景定位
  3. `QMessageBox.critical` 弹窗 — 若 GUI 可用
- 崩溃详情含完整 `traceback`（`traceback.format_exc()`）
- 正常退出时 `ctx.svc.stop()` 停止服务层线程，避免残留线程

## 7. 入口调用

```python
if __name__ == "__main__":
    sys.exit(main())
```

以脚本方式运行（`python src/main.py`）时进入 `main()`，以进程退出码返回。

## 8. 运行方式

```bash
# 常规启动（3D 视口实时渲染，pyvistaqt QtInteractor）
python src/main.py

# 可选演示场景（球体 / 箭头 / 地面）
set ORTPSS_DEMO_SCENE=1
python src/main.py
```

> 说明：3D 视口为实时 OpenGL 渲染，需在有显示器的环境运行。离屏渲染支持已移除。

## 9. 与其他模块的关系

| 模块 | 关系 |
| ---- | ---- |
| `interaction/gui/main_window.py` | `main()` 创建的主窗口，接收 `ctx` 中各组件 |
| `interaction/gui/viewport_widget.py` | 3D 视口（实时渲染），由 `MainWindow` 注入到 `.ui` 容器 |
| `interaction/gui/resource_monitor_panel.py` | 资源监控面板（右侧停靠，程序运行时直接显示）；`main()` 注入快照提供器 `_make_resource_snapshot`（块元数据取自核心层，标签值经资源管理器监控器 → 内存读取模块 → 线程处理器静默读取） |
| `logging_service.py` | 层外日志服务，注入四层 |
| 四层架构文档 | `core/core_architecture.md` / `service/service_architecture.md` / `business/business_architecture.md` / `interaction/interaction_architecture.md` |

## 10. 常见问题

- **启动即退出、无任何输出**：查看仓库根目录 `crash.log`（若已生成），或检查是否为无显示器环境（实时视口需要 OpenGL 显示环境）。
- **想复用四层做无 GUI 冒烟**：直接调用 `build_app_context()` 即可得到完整装配的上下文，无需启动 GUI。
