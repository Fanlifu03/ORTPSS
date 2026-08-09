# ORTPSS

机器人仿真与规划项目（ORTPSS）：基于分层架构的机器人仿真与规划系统，提供总体架构设计与 Conda 仿真环境配置。

## 目录结构

```
ORTPSS/
├── .gitignore                    # Git 忽略规则
├── README.md                     # 项目说明
├── OverallArchitecture/          # 总体架构设计
│   ├── OverallArchitecture.pu    # 总体架构图（PlantUML 源文件）
│   └── OverallArchitecture.md    # 总体架构说明
├── src/                          # 源码（按层组织）
│   ├── core/                     # 核心区（内存管理）
│   │   ├── core_architecture.pu  # 核心区架构图
│   │   └── core_architecture.md  # 核心区架构解释
│   ├── service/                  # 服务层
│   │   ├── service_architecture.pu
│   │   └── service_architecture.md
│   ├── business/                 # 业务层
│   │   ├── business_architecture.pu
│   │   └── business_architecture.md
│   └── interaction/              # 交互层
│       ├── interaction_architecture.pu
│       └── interaction_architecture.md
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
- **内存访问链路**：内存读取 / 写入模块 → 线程处理器 → 动态内存块（异步，经许可）；资源管理器调用读取 / 写入模块；显示模块从读取模块取数 → 成果调度器
- **执行链路**：执行模块（一次性计算 / 周期仿真步进 / 网络/硬件通信）→ 线程处理器 → 动态内存块（经许可）
- **输出链路**：成果调度器 → 输出交互器 → 显示 / 文件
- **日志链路**：各层管理器 → 层外日志服务（横切关注点）

架构图源文件：`OverallArchitecture/OverallArchitecture.pu`（PlantUML 格式，可用 PlantUML 插件渲染预览）。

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

暂未指定。
