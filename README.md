# ORTPSS

机器人仿真与规划项目（ORTPSS）。当前仓库处于初始化阶段，提供基于 Conda 的仿真环境配置。

## 目录结构

```
ORTPSS/
├── .gitignore              # Git 忽略规则
├── README.md               # 项目说明
└── conda/
    └── robot_sim_env.yml   # 机器人仿真 Conda 环境定义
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
