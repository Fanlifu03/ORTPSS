# ORTPSS

机器人仿真与规划项目（ORTPSS）：基于分层架构的机器人仿真与规划系统，提供总体架构设计与 Conda 仿真环境配置。

## 目录结构

```
ORTPSS/
├── .gitignore                    # Git 忽略规则
├── LICENSE                       # GPL-3.0 许可证全文
├── README.md                     # 项目说明
├── OverallArchitecture/          # 总体架构设计
│   ├── OverallArchitecture.pu    # 总体架构图（PlantUML 源文件）
│   └── OverallArchitecture.md    # 总体架构说明
├── FunctionDescription/          # 功能描述（各功能中数据的运行流程，每功能一个子文件夹）
│   ├── FunctionDescription.md    # 总览与功能文件夹索引
│   └── 01_STL_Import/            # 功能一：STL 文件导入
│       ├── 01_STL_Import.md      # 使用的代码 + 代码之间如何运转
│       └── 01_STL_Import.pu      # STL 导入数据流图（PlantUML 源文件）
├── src/                          # 源码（按层组织）
│   ├── main.py                   # 应用入口（GUI 装配四层 + 日志服务）
│   ├── core/                     # 核心区（内存管理）
│   │   ├── core_architecture.pu  # 核心区架构图
│   │   ├── core_architecture.md  # 核心区架构解释
│   │   ├── memory_manager/       # 内存管理器（总入口）
│   │   ├── static_memory/        # 静态内存
│   │   ├── dynamic_memory/       # 动态内存（块 / 历史 / 管理器）
│   │   └── external_dynamic_memory_manager/  # 外部动态内存管理器
│   ├── service/                  # 服务层
│   │   ├── service_architecture.pu / .md
│   │   ├── service_manager.py    # 服务管理器（总入口）
│   │   ├── memory_access/        # 内存读取 / 写入 / 资源 / 显示模块
│   │   └── execution/            # 线程处理器 / 一次性计算(one_shot_compute) / 仿真 / 通信模块
│   ├── business/                 # 业务层
│   │   ├── business_architecture.pu / .md
│   │   ├── business_scheduler.py # 业务调度器（总入口）
│   │   ├── scheduler/            # 获取输入信号 / 模块交互 / 服务调度 / 成果调度
│   │   └── modules/              # 功能设置 / 功能设置UI
│   ├── interaction/              # 交互层
│   │   ├── interaction_architecture.pu / .md
│   │   ├── input/                # 按钮 / 文件 / 视口交互 / 输入交互器 / 高频节流器
│   │   ├── output/               # 输出交互器 / 显示 / 文件
│   │   └── gui/                  # GUI（主窗口 .ui / 3D 视口 / 资源监控面板，视图菜单勾选显示）
│   └── logging_service/          # 层外日志服务（横切）
├── tests/
│   └── test_smoke_stl_import.py  # 冒烟测试（STL 导入链路；可直接运行，亦兼容 pytest）
└── conda/
    └── robot_sim_env.yml         # 机器人仿真 Conda 环境定义
```

## 总体架构

系统采用**四层架构 + 层外横切服务**设计，信号在层间**单向传递**，各层职责清晰、不越层。

### 分层结构

| 层 | 职责 | 主要组件 |
| --- | --- | --- |
| 交互层 (Interaction) | 用户输入与输出 | 输入（按钮 / 文件 / 视口交互 / 输入交互器 / 高频节流器）、输出（输出交互器 / 显示 / 文件） |
| 业务层 (Business) | 业务调度与成果输出 | 业务调度器（获取输入信号 / 模块交互 / 服务调度器）、成果调度器、功能业务模块（功能设置 / 功能设置 UI） |
| 服务层 (Service) | 服务调度与执行 | 服务管理器、内存访问模块（内存读取 / 内存写入 / 资源管理器 / 显示模块）、执行模块（计算模块 / 网络/硬件通信模块）、线程处理器 |
| 核心层 (Core) | 内存管理 | 内存管理器（静态内存 / 动态内存 / 外部动态内存管理器） |
| 层外（横切） | 日志 | 日志服务 |

### 关键链路

- **输入链路**：按钮 / 文件 / 视口交互 → 输入交互器 → 高频节流器 → 业务调度器
- **调度链路**：业务调度器（服务调度器）→ 服务管理器 → 内存访问模块 / 执行模块
- **内存访问链路**：内存读取 / 写入模块 → 线程处理器 → 动态内存块（异步，经许可）；块分配由服务管理器经外部动态内存管理器任务化下发；资源管理器提供监控快照（面板请求经交互层 → 业务层 resource_monitor 信号下发，快照沿成果通路回传）；显示模块从读取模块取数 → 成果调度器
- **执行链路**：执行模块（一次性计算 / 周期仿真步进 / 网络/硬件通信）→ 线程处理器 → 动态内存块（经许可）
- **输出链路**：成果调度器 → 输出交互器 → 显示 / 文件
- **日志链路**：各层管理器 → 层外日志服务（横切关注点）

架构图源文件：`OverallArchitecture/OverallArchitecture.pu`（PlantUML 格式，可用 PlantUML 插件渲染预览）。

## 运行 GUI

四层架构 + 层外日志服务已实现，通过 PySide6 + pyvistaqt 提供图形界面。

### 启动

```bash
conda activate robot_sim
python src/main.py
```

使用固定样例检查 GUI 工作台时，从仓库目录运行 `python src/main.py --ui-preview`。预览菜单可在样例和空场景间切换。首批进度、验证环境和测试见[首批验收记录](docs/gui-qa/首批验收.md)。

主窗口提供：
- **文件菜单**：导入 STL 模型（对话框选择后经交互层 → 业务层 → 服务层写入动态内存并渲染；每个导入文件独立内存块，**多模型在视口中并存**，同文件重导入原地替换）
- **视图菜单**：「资源监控」「三维球（PCA）」可勾选项（显示 / 隐藏资源监控面板、绘制 / 隐藏 PCA 主轴三维球）；「编辑 PCA」属于三维球功能——三维球开启时才可用，打开**位姿编辑会话**（数值对话框 + 三维球拖拽手柄二合一）
- **3D 视口**：pyvistaqt 渲染，鼠标旋转 / 缩放 / 平移交互，鼠标事件经高频节流进入业务层；**常显原点标志**（XYZ 轴线 + 原点球，随场景尺度自适应重绘）
- **资源监控面板**：右侧停靠，实时显示动态内存块（文件名 / 状态 / PCA 全参数：主轴方向、各轴方差、质心），刷新间隔可调；由视图菜单勾选显示，快照请求经交互层 → 业务层（resource_monitor 信号）→ 服务层资源管理器，沿成果通路回传面板
- **视口-面板联动（先选择再显示）**：多模型并存时由「选中」决定操作归属——3D 视口左键点选模型 ↔ 资源监控面板选中对应行（双向等效，模型身份为源文件名）；选中时显示该模型包围盒线框（模型不变色），三维球 / 编辑 PCA 随选中模型切换
- **三维球（PCA 可视化 + 编辑）**：视图菜单勾选后，在 3D 视口绘制选中模型的 PCA 三重轴（3 主轴箭头 + 3 旋转圆环 + 中心球，RGB 区分主次轴）；「编辑 PCA」打开**位姿编辑会话**——**非模态**数值对话框与**三重轴拖拽手柄**二合一（SW/SE 语义）：**拖箭头沿主轴平移、拖圆环绕主轴旋转、拖中心球平面平移**，手柄悬停高亮、拖拽中状态栏实时读数、Esc 取消；实时预览，松手经服务层落地并重算 PCA，对话框预填值实时刷新；拖拽仅在编辑会话内生效，会话外视角操作零影响——与资源监控面板互相独立
- **状态栏**：操作结果与渲染提示

界面由 Qt Designer 的 `src/interaction/gui/main_window.ui` 文件定义（菜单 / 视口容器 / 状态栏），运行时经 QUiLoader 加载，可用 Qt Designer 直接编辑。

### 3D 视口（默认启用，pyvistaqt 实时渲染）

3D 视口使用 **pyvistaqt QtInteractor 实时 OpenGL 渲染**（非离屏截图），默认启用，原生支持鼠标旋转 / 缩放 / 平移交互；**原点标志常显**（三色 XYZ 轴线 + 原点球，随场景包围盒自适应缩放，模型导入 / 位姿变化后自动重绘）：

```bash
python src/main.py
```

## 环境配置

本项目使用 Conda 管理依赖，环境定义文件位于 `conda/robot_sim_env.yml`。

### 创建环境

在仓库根目录执行：

```bash
conda env create -f conda/robot_sim_env.yml
```

### 激活环境

```bash
conda activate robot_sim
```

> **说明**：推荐先激活环境再运行。程序启动时会自动把当前解释器所在 conda 环境的 `Library\bin` 加入 DLL 搜索路径（自愈），因此经 `python src/main.py` 直接启动也能正常运行；VSCode 调试请使用仓库提供的 `.vscode/launch.json`（指定 robot_sim 解释器，F5 即可）。若 numpy 的 BLAS/LAPACK 仍不可用（如环境损坏），启动自检会给出明确提示并写入 `crash.log`，不会导入时静默退出。

### 更新环境

当环境定义文件发生变化时，可通过以下命令同步：

```bash
conda env update -f conda/robot_sim_env.yml
```

### 删除环境

```bash
conda env remove -n robot_sim
```

## 环境依赖说明

| 类别 | 包 | 用途 |
| ---- | --- | ---- |
| 运行时 | `python=3.11` | Python 解释器版本 |
| 数值计算 | `numpy`, `scipy` | 矩阵运算与科学计算 |
| 机器人学 | `pinocchio` | 刚体动力学与运动学计算 |
| 几何处理 | `trimesh`, `hpp-fcl` | 网格处理与碰撞检测 |
| 可视化 | `pyvista`, `pyvistaqt` | 3D 渲染与 Qt 界面集成 |
| GUI | `pyside6` | Qt6 图形界面框架 |
| 模型解析 | `urdf-parser-py` | URDF 机器人模型解析 |
| 图算法 | `networkx` | 图结构与路径规划相关算法 |

## 使用说明

> 项目仍处于初始化阶段，具体功能代码与使用方式将在后续提交中补充。

## 许可证

本项目以 **GPL-3.0** 协议开源发布，许可证全文见 [LICENSE](LICENSE)。

Copyright (C) 2026 樊力福 (Fanlifu03)

依据 GPL-3.0，任何人可自由使用、修改、再分发本软件，但基于本项目的衍生作品须同样以 GPL-3.0 开源并保留版权声明。学术引用条目将在相关论文发表后于本节补充。
