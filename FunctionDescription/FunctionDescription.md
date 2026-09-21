# ORTPSS 功能描述

## 作用

本文件夹**按功能分文件夹**描述 ORTPSS 各功能中数据的运行链路：每个功能使用哪些代码、这些代码之间如何运转（代码片段逐字摘自 `src/`，与实现一一对应）。

## 组织约定

- 每个功能一个子文件夹，命名 `NN_功能名`（NN 为两位序号）
- 每个功能文件夹包含：
  - `NN_功能名.md` — 功能说明：使用的代码 + 代码之间如何运转（按执行顺序，含线程归属与失败路径）
  - `NN_功能名.pu` — 该功能的数据流图（PlantUML 源文件，可用 PlantUML 插件渲染预览）
- 代码基线：`src/` 当前版本；修改链路代码时请同步更新对应功能文件夹

## 功能文件夹索引

| 文件夹 | 功能 | 状态 |
| --- | --- | --- |
| [`01_STL_Import/`](01_STL_Import/01_STL_Import.md) | STL 文件导入（菜单 → 对话框 → 交互层 → 节流 → 业务层 → 任务化分配 → 解析 + PCA → 3D 视口渲染） | ✅ 已写 |
| [`02_ResourceManager/`](02_ResourceManager/02_ResourceManager.md) | 资源管理器（动态内存监控：面板在交互层（视图菜单勾选显示），快照请求经交互层 → 业务层 → 服务层，沿成果通路回传） | ✅ 已写 |
| [`03_Display/`](03_Display/03_Display.md) | 显示功能（成果取数回传渲染：display_async 独立读取 → 成果调度器 → 输出交互器 → Qt 信号 → 3D 视口） | ✅ 已写 |
| [`04_PCABall/`](04_PCABall/04_PCABall.md) | 三位球（PCA 可视化 + 编辑改位姿：质心球 + 三主轴箭头；编辑 PCA 值经 model_transform 信号改变模型位姿） | ✅ 已实现 |
| （待建） | 文件保存（file_save） | ⏳ 待写 |
| （待建） | 视口鼠标交互（viewport） | ⏳ 待写 |
| （待建） | 一次性计算（compute） | ⏳ 待写 |
| （待建） | 周期仿真（simulation_start / stop / step） | ⏳ 待写 |
| （待建） | 内存分配 / 释放（allocate / release） | ⏳ 待写 |
| （待建） | 内存读取 / 写入（read / write） | ⏳ 待写 |
| （待建） | 网络 / 硬件通信（comm_send） | ⏳ 待写 |
| （待建） | 配置下发（config_apply） | ⏳ 待写 |
| （待建） | 撤销 / 重做（history） | ⏳ 待写 |
| （待建） | 日志输出（横切） | ⏳ 待写 |

## 阅读建议

1. 先读 [`01_STL_Import/01_STL_Import.md`](01_STL_Import/01_STL_Import.md)：它是按「组件接线 → 逐步执行」组织的完整样例，后续功能均按同样方式展开
2. 用 `01_STL_Import/01_STL_Import.pu` 纵览 STL 导入的数据流
3. 各层组件的职责与装配关系另见 `src/*/…architecture.md`；总体分层见 `../OverallArchitecture/OverallArchitecture.md`
