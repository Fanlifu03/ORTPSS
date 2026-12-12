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
│   │   ├── input/                # 输入交互器 / 高频节流器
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
| 交互层 (Interaction) | 用户输入与输出 | 输入（输入交互器 / 高频节流器）、输出（输出交互器 / 显示 / 文件） |
| 业务层 (Business) | 业务调度与成果输出 | 业务调度器（获取输入信号 / 模块交互 / 服务调度器）、成果调度器、功能业务模块（功能设置 / 功能设置 UI） |
| 服务层 (Service) | 服务调度与执行 | 服务管理器、内存访问模块（内存读取 / 内存写入 / 资源管理器 / 显示模块）、执行模块（计算模块 / 网络/硬件通信模块）、线程处理器 |
| 核心层 (Core) | 内存管理 | 内存管理器（静态内存 / 动态内存 / 外部动态内存管理器） |
| 层外（横切） | 日志 | 日志服务 |

### 关键链路

- **输入链路**：GUI 动作经 CommandGateway → 输入交互器低频直通业务层；文件及资源监控请求按入口选择是否经高频节流器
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

正常启动会按操作系统分配给进程的逻辑 CPU 数自动配置服务池。选择多个 STL 时，不同模型的解析和 PCA 可以并行执行。日志中的 `runtime_parallelism` 显示线程配置，`render_backend` 显示实际 OpenGL 渲染器。`--workers` 和 `--blas-threads` 可用于指定线程预算做对照测试。

含至少 200 万三角面的模型默认尝试使用简化视口，完整网格仍用于 PCA 和位姿计算。需要核对原始三角面细节时，在启动前设置 `ORTPSS_FULL_RES_VIEWPORT=1`。单文件导入和视口交互的上限可按[大体积 STL 部署机性能测试手册](docs/interaction_tests/GPT/ORTPSS_大体积STL部署机性能测试手册.md)验证。

部署机的多核吞吐和 GPU 帧时间按[性能测试执行手册](docs/ORTPSS_部署机性能测试执行手册.md)采集。

主窗口提供：
- **导入菜单**：支持单选或多选 STL。独立模型可并行导入，经服务层写入动态内存后显示在视口。同文件重导入原地替换。
- **视图菜单**：「资源监控」「三维球（PCA）」可勾选项（显示 / 隐藏资源监控面板、绘制 / 隐藏 PCA 主轴三维球）；「编辑 PCA」属于三维球功能——三维球开启时才可用，打开**位姿编辑会话**（数值对话框 + 三维球拖拽手柄二合一）
- **3D 视口**：pyvistaqt 渲染，鼠标旋转 / 缩放 / 平移交互；左下角常显带 X/Y/Z 标签的方向标记
- **诊断 · 资源监控**：从「视图 → 资源监控」打开底部页签。表格显示文件、块 ID、状态与版本，可按文件名或块 ID 筛选。选中后可查看标签和 PCA，或确认删除模型并释放动态内存。
- **任务与日志**：任务页显示 STL 导入、位姿变换和一次性计算的服务状态。选中排队或运行中的可取消任务可发送取消请求。日志页支持按级别文字、任务 ID 或关键字筛选，也可清空面板。
- **模型位姿撤销与重做**：普通模式下选中模型，通过「编辑」菜单、`Ctrl+Z`、`Ctrl+Y` 或 `Ctrl+Shift+Z` 操作。本次会话每个模型保留最近 32 步可逆的已提交位姿变换。编辑输入框时按键由该控件处理。
- **视口-面板联动（先选择再显示）**：多模型并存时由「选中」决定操作归属——3D 视口左键点选模型 ↔ 资源监控面板选中对应行（双向等效，模型身份为源文件名）；选中时显示该模型包围盒线框（模型不变色），三维球 / 编辑 PCA 随选中模型切换
- **三维球（PCA 可视化 + 编辑）**：视图菜单勾选后，在 3D 视口左下角、方向标记旁绘制选中模型的 PCA 三重轴（3 主轴箭头 + 3 旋转圆环 + 中心球，RGB 区分主次轴）；控件以模型质心为位姿变换枢轴；「编辑 PCA」打开**位姿编辑会话**——**非模态**数值对话框与**三重轴拖拽手柄**二合一（SW/SE 语义）：**拖箭头沿主轴平移、拖圆环绕主轴旋转、拖中心球平面平移**，手柄悬停高亮、拖拽中状态栏实时读数、Esc 取消；实时预览，松手经服务层落地并重算 PCA，对话框预填值实时刷新；拖拽仅在编辑会话内生效，会话外视角操作零影响——与资源监控面板互相独立
- **状态栏**：操作结果与渲染提示

界面由 Qt Designer 的 `src/interaction/gui/main_window.ui` 文件定义（菜单 / 视口容器 / 状态栏），运行时经 QUiLoader 加载，可用 Qt Designer 直接编辑。

### 3D 视口（默认启用，pyvistaqt 实时渲染）

3D 视口使用 **pyvistaqt QtInteractor 实时 OpenGL 渲染**（非离屏截图），默认启用，原生支持鼠标旋转 / 缩放 / 平移交互；左下角常显带 X/Y/Z 标签的方向标记。启用 PCA 三维球时，完整 PCA 拖拽控件（主轴箭头、旋转圆环和中心球）也显示在左下角方向标记旁，拖拽仍以模型质心为枢轴：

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

### 服务任务与资源刷新

服务层任务表只保留活动任务和最近 256 条完成记录；`task_count()` 表示这两类记录的总数。读、显示与写入任务通过 Future 记录真实完成状态，失败会进入服务错误回调。位姿等长任务在受理时发布 queued，在完成、失败或取消时只发布一个终态。忙资源拒绝不会产生失败任务事件。

任务事件沿用 UI 请求的 `request_id`、`project_id`、`ui_generation` 和 `input_version`。资源快照的 `revision` 在任务受理、任务进度/完成和资源变更时递增；每行提供 `busy`、`can_undo`、`can_redo` 与块 `version`，供 GUI 丢弃旧快照并刷新动作状态。计算任务使用计算线程池，读取、写入和释放使用独立控制线程池，避免长计算阻塞短控制请求。

运行服务层回归测试：

```powershell
python -m pip install pytest==9.2.0 numpy==2.4.6 trimesh==5.2.0 PySide6-Essentials==6.8.3
python -m pytest tests/test_task_lifecycle.py tests/test_parallel_runtime.py
python -m pytest tests
```

上述版本是在 Python 3.11 Windows 隔离环境中验证的测试依赖。完整应用仍使用环境依赖表中的 PySide6、PyVista、PyVistaQt、NumPy、SciPy 与 trimesh。不要从仓库根目录直接运行无参数 `pytest`：历史性能结果目录包含 vendored `colorama/tests`，会与环境中同名包测试冲突；`python -m pytest tests` 是项目测试套件入口。冲突探查报告记录的是修复前的静态基线；上述任务生命周期、上下文和资源快照契约描述修复后的实现。

### 本轮 GUI 验收边界

本轮离屏验证覆盖两份同名 STL 导入、模型选择、位姿变换、撤销、资源释放与窗口关闭的业务链路。当前机器的离屏 OpenGL 环境缺少可用的 pixel format / GLEW 初始化，因此没有验证视口真实像素输出；此验收结果不代表真实 OpenGL 渲染已通过。

## 许可证

本项目以 **GPL-3.0** 协议开源发布，许可证全文见 [LICENSE](LICENSE)。

Copyright (C) 2026 樊力福 (Fanlifu03)

依据 GPL-3.0，任何人可自由使用、修改、再分发本软件，但基于本项目的衍生作品须同样以 GPL-3.0 开源并保留版权声明。学术引用条目将在相关论文发表后于本节补充。
