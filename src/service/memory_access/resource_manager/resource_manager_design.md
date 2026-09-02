# 资源管理器 (ResourceManager) 设计解释

## 1. 文件作用

| 文件 | 说明 |
| --- | --- |
| `resource_manager_design.pu` | 资源管理器设计图（PlantUML 源文件） |
| `resource_manager_design.md` | 本文件，资源管理器设计解释 |
| `resource_manager.py` | 资源管理器（门面）：组合三个子组件，对外接口不变 |
| `allocator.py` | 分配器：分配动态内存块 |
| `releaser.py` | 释放器：释放动态内存块 |
| `monitor.py` | 监控器：监控读取块内数据 |

## 2. 定位

资源管理器是服务层内存访问模块的子组件，统一管理动态内存资源的**分配、释放与监控**。原单文件职责较多，现按职责拆分为三个子组件文件，组合在 `resource_manager/` 文件夹的门面下。

## 3. 职责拆分

| 子组件 | 文件 | 职责 | 协作模块 |
| --- | --- | --- | --- |
| 分配器 (Allocator) | `allocator.py` | 分配动态内存块 | 内存写入模块（`allocate`） |
| 释放器 (Releaser) | `releaser.py` | 释放动态内存块 | 内存写入模块（`release`） |
| 监控器 (Monitor) | `monitor.py` | 监控读取块内数据（读后回调） | 内存读取模块（`read`） |
| 门面 (ResourceManager) | `resource_manager.py` | 组合三者，统一对外 | — |

## 4. 协作关系

```
STL 导入模块 ──分配内存块──▶ 资源管理器（门面）──委托──▶ 分配器 ──allocate──▶ 内存写入模块
服务管理器   ──release──────▶ 资源管理器（门面）──委托──▶ 释放器 ──release ──▶ 内存写入模块
（监控）     ──monitor──────▶ 资源管理器（门面）──委托──▶ 监控器 ──read ────▶ 内存读取模块
内存写入模块 / 内存读取模块 ──▶ 线程处理器 ──▶ 核心区动态内存
```

## 5. 关键点

- **对外接口不变**：门面的构造参数与 `allocate / release / monitor / set_read_module / set_write_module` 与拆分前一致，调用方（服务管理器、STL 导入模块）零改动。
- **门面经 `monitor_component` 属性暴露监控器**：避开与同名方法 `monitor()` 冲突。
- **分配 / 释放路径不校验内存许可**：许可是「读写块内数据」的门槛，不是「建块 / 删块」的门槛；分配 / 释放仅要求线程处理器在运行（校验在内存写入模块内）。
- **日志事件名保持不变**：`resource_allocate / resource_release / resource_monitor`（横切关注点）。
