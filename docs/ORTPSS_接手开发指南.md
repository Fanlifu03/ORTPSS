# ORTPSS 接手开发指南

> 面向第一次接触本项目的开发者。整理日期：2026-10-09。代码位置：`D:\ORTPSS\ORTPSS-main`。
>
> 本文依据当前本地源码、环境定义以及已有架构模型整理；旧设计文档作为辅助。功能状态来自静态阅读，本次没有启动 GUI、运行测试或测量性能。文中的“已接通”表示能在源码中追踪到完整接线，不代表已经完成运行验收。新功能示例明确标为建议方案。

## 1. 先知道这个软件目前是什么

ORTPSS 的目标是机器人仿真与规划系统。当前最完整的应用链路集中在几何模型处理：导入 STL 网格，在 3D 视口显示，查看模型数据，利用 PCA 主轴进行可视化和位姿编辑。

它已经具有分层调度、后台线程、共享数据存储、成果回传和日志基础。周期仿真和通信模块也有实现，但默认仿真步进不执行具体动力学计算，默认通信发送只记录日志。环境中安装了机器人学和碰撞检测相关库，并不意味着机器人运动学、碰撞检测或轨迹规划已经形成可使用的完整功能。

第一次接手，建议先把“导入一个模型，移动它，观察内存与界面变化”这条流程理解透，再进入仿真、规划等扩展工作。

### 1.1 当前功能状态

| 功能 | 当前状态 | 应如何理解 |
| --- | --- | --- |
| STL 导入 | GUI 链路已接通 | 文件菜单选择 STL，后台解析、计算 PCA、存入内存、回传显示 |
| 多模型显示与选中 | GUI 链路已接通 | 视口显示多个模型；点击模型和面板选行可以联动，身份命名存在限制 |
| 资源监控 | GUI 链路已接通 | 视图菜单打开面板，周期请求动态内存快照 |
| PCA 三维球 | GUI 链路已接通 | 显示选中模型的中心与三条几何主轴 |
| 数值位姿编辑与拖拽 | GUI 链路已接通 | 编辑会话中预览；确认或松手后后台修改网格并重算 PCA |
| 通用计算、内存分配/读/写 | 底层接口已有 | 可从业务/服务接口调用，通常没有独立 GUI 操作入口 |
| 周期仿真 | 执行框架已有 | 接收步进函数和时间间隔；默认函数仅配合时间推进，不做具体仿真计算 |
| 网络/硬件通信 | 执行框架已有 | 可注入发送逻辑与接收回调；没有默认设备协议或连接流程 |
| 配置下发 | 底层接口已有 | 保存配置字典；没有完整 GUI，参数生效还需要各执行模块消费 |
| 工程保存与加载 | 未形成闭环 | 保存处理器只记日志，JSON 文件读写类存在但未完成工程数据链路 |
| 历史记录、撤销/重做 | 类已实现，未接通 | 历史管理器未装配，现有网格写入不会自动形成可撤销历史 |
| 通用按钮类、日志面板 | 类已实现，未装配 | 当前菜单直接连接主窗口方法；GUI 未创建日志面板 |
| 长任务取消 | 接口已有，执行未闭合 | 服务层置取消标志，但现有执行作业没有消费该标志 |
| 删除模型/释放资源 | 核心接口已有 | `deallocate()` 存在，当前没有完整界面删除和服务信号链 |

主要依据：[src/main.py:103](D:/ORTPSS/ORTPSS-main/src/main.py:103)、[src/service/service_manager.py:268](D:/ORTPSS/ORTPSS-main/src/service/service_manager.py:268)、[src/service/execution/simulation_step.py](D:/ORTPSS/ORTPSS-main/src/service/execution/simulation_step.py)、[src/service/execution/network_hardware_comm.py](D:/ORTPSS/ORTPSS-main/src/service/execution/network_hardware_comm.py)。

## 2. 先认清几个词

| 术语 | 在本软件中的含义 | 例子 |
| --- | --- | --- |
| 组件/模块 | 负责一类工作的 Python 对象 | 文件处理器、STL 导入模块 |
| 信号/命令 | 层间传递的普通 Python 字典 | `kind="stl_import"` 携带文件路径 |
| Qt 信号 | Qt 的跨对象通知机制；这里承担 GUI 线程桥接 | `MainWindow._display_signal` |
| task_id | 一次请求或任务的跟踪标识 | `mtransform_<时间编号>` |
| kind | 命令类别，决定调用哪一个处理函数 | `resource_monitor`、`model_transform` |
| 内存块/block | 程序中存放任务数据的容器，底层保存 Python 对象 | `stl_arm` 块保存 mesh 和 pca |
| 标签/path | 内存块中访问数据的键路径；可以使用点分层级 | `mesh`、`pca`、`trajectory.points` |
| mesh | 网格：顶点和面片组成的几何模型 | 导入结果是 `trimesh.Trimesh` |
| PCA | 主成分分析；当前用于估计网格的几何中心和主轴 | `center`、`axes`、`values` |
| actor | 视口中实际显示的渲染对象 | `model_stl_arm` |
| callback/sink | 预先登记的函数，结果到达时调用 | `sink=biz.acquisition.receive` |
| Future | 已提交后台任务的结果句柄 | 线程池 `submit()` 的返回值 |
| 调度授权/内存许可 | 程序内部访问规则 | `allow_send()`、`has_permit()` |

“层间信号”与“Qt 信号”是两种机制。字典沿普通函数调用传递，通常仍在调用者线程执行；Qt 渲染桥把显示操作送回 GUI 线程。

内存块中的“内存”是应用数据存储抽象，不是在 Python 中自行实现操作系统内存管理。“外部动态内存管理器”的“外部”指从动态内存子系统外发起任务分配，不代表网络服务、外部进程或磁盘数据库。

## 3. 项目地图与启动方式

### 3.1 三个目录分别做什么

| 目录 | 用途 |
| --- | --- |
| `D:\ORTPSS\ORTPSS-main` | 应用源码、原有设计文档、环境定义和测试脚本 |
| `D:\ORTPSS\orrtpss-work` | 架构梳理的模型与代码事实清单，属于辅助材料 |
| `D:\ORTPSS\orrtpss-architecture` | 美化后的 SVG 和交互架构网页，属于辅助材料 |

应用从 `ORTPSS-main\src\main.py` 启动，不依赖架构网页。交互图中的 41 个组件是建模范围，源码还包括 PCA 函数库、仿真定时器和动态内存管理器内部子组件。

### 3.2 源码目录

```text
ORTPSS-main/
├─ src/main.py                       启动与组件装配
├─ src/interaction/                  界面、输入、输出
│  ├─ gui/                           Qt 窗口、面板、3D 视口、.ui 文件
│  ├─ input/                         输入命令打包、文件入口、节流
│  └─ output/                        输出分发、显示桥、JSON 文件工具
├─ src/business/                     信号分发、配置、成果调度
├─ src/service/                      服务总入口
│  ├─ execution/                     后台线程、计算、仿真、通信
│  │  └─ one_shot_compute/           STL、位姿变换、PCA 公共函数
│  └─ memory_access/                 内存读取、写入、快照、显示取数
├─ src/core/                         数据容器、分配、许可与历史机制
├─ src/logging_service/              通用日志
├─ conda/robot_sim_env.yml            环境定义
├─ tests/test_smoke_stl_import.py     无 GUI 的导入冒烟脚本
├─ FunctionDescription/              四个已有功能的详细设计说明
└─ OverallArchitecture/              原始总体设计
```

### 3.3 启动命令

下面是供你手动执行的命令。本次整理没有创建环境或启动应用。

```powershell
Set-Location 'D:\ORTPSS\ORTPSS-main'
# 首次使用且环境不存在时执行：
conda env create -f conda/robot_sim_env.yml
# 已有环境时从这里开始：
conda activate robot_sim
python src/main.py
```

环境定义指定 Python 3.11。NumPy/SciPy 用于数值运算，trimesh 处理网格，PySide6 构建界面，PyVista/pyvistaqt 渲染 3D。Pinocchio、hpp-fcl、URDF 解析库等是扩展基础，实际功能接线仍需查看源码。完整依赖以 [conda/robot_sim_env.yml](D:/ORTPSS/ORTPSS-main/conda/robot_sim_env.yml) 为准。

启动前会补充当前解释器的 DLL 搜索目录，并用子进程检查 NumPy 线性代数库。启动异常会尝试写入仓库根目录的 `crash.log`，也会尝试弹出错误对话框。若不能启动，先确认所用 Python 是 `robot_sim` 环境，再阅读 `crash.log`。依据：[src/main.py:35](D:/ORTPSS/ORTPSS-main/src/main.py:35)、[src/main.py:181](D:/ORTPSS/ORTPSS-main/src/main.py:181)。

## 4. 四层架构怎么理解

![ORTPSS 架构总览](D:/ORTPSS/orrtpss-architecture/orrtpss.svg)

[打开可搜索、可点击的架构图](D:/ORTPSS/orrtpss-architecture/orrtpss.html)。图中连线概括通路，全部 69 条建模关系保存在交互页面中。

| 层 | 负责回答的问题 | 当前代表组件 | 新人应注意 |
| --- | --- | --- | --- |
| 交互层 | 用户要做什么？怎样展示结果？ | MainWindow、InputInteractor、ViewportWidget | 界面与输入输出适配都属于这一层 |
| 业务层 | 请求如何分发？功能步骤怎样组织？ | BusinessScheduler、ModuleInteraction、ResultScheduler | 当前很多工作是转发与接线，领域流程仍较薄 |
| 服务层 | 具体操作如何执行？放在哪个线程？ | ServiceManager、StlImportModule、ThreadProcessor | 算法、后台任务和内存访问主要发生在这里 |
| 核心层 | 数据放在哪里？怎样授权、分配、读取？ | MemoryManager、DynamicMemoryManager、DynamicMemoryBlock | 当前核心主要是数据与访问机制 |
| 横切日志 | 执行过程中发生了什么？ | LoggingService | 贯穿各层，不能当成排在核心层之后的第五道步骤 |

### 4.1 三条主通路

```text
请求下发：
界面 → InputInteractor → SignalAcquisition → ModuleInteraction
     → ServiceScheduler → ServiceManager → 执行/访问模块 → 数据

成果回传：
DisplayModule → ResultScheduler → OutputInteractor → Display
              → Qt 信号 → MainWindow → 视口/面板

进度与错误：
执行模块 → ServiceManager → ServiceScheduler → ModuleInteraction
         → FunctionConfigUI（目前主要保存状态，尚无完整可视化界面）
```

“信号单向传递”可以理解为请求按分层向下分发；成果、进度和错误需要向上返回。回调连接形成反向通知是当前实现的一部分。请求层次与源码依赖也不完全相同：例如业务装配代码会取得服务层的显示模块，注册成果回调。

### 4.2 三个容易混淆的显示组件

| 组件 | 职责 |
| --- | --- |
| 服务层 `DisplayModule` | 从内存取得待展示数据，或把计算结果送入成果通路 |
| 交互输出层 `Display` | 把收到的内容交给绑定的 sink；当前 sink 是 Qt 信号发射函数 |
| GUI `ViewportWidget` | 操作渲染对象、相机、拾取、高亮和三维球 |

服务层拿到数据，不等于界面已经画出来；最终绘制发生在 GUI 线程。依据：[src/service/memory_access/display_module.py](D:/ORTPSS/ORTPSS-main/src/service/memory_access/display_module.py)、[src/interaction/output/display.py](D:/ORTPSS/ORTPSS-main/src/interaction/output/display.py)、[src/interaction/gui/main_window.py:373](D:/ORTPSS/ORTPSS-main/src/interaction/gui/main_window.py:373)。

## 5. 启动时，组件怎样接起来

`main()` 创建 Qt 应用并检查数值环境，然后调用 `build_app_context()`。后者返回一个 `SimpleNamespace`，可以理解为本次应用运行所需组件引用的集合。

| 顺序 | 装配工作 | 为什么需要 |
| --- | --- | --- |
| 1 | 创建 LoggingService | 给上层组件注入统一日志入口 |
| 2 | 创建 MemoryManager、静态/动态管理器、ExternalDynamicMemoryManager | 先准备数据和访问机制 |
| 3 | 创建 ServiceManager 并 `start()` | 创建执行模块，申请授权和许可，启动线程池 |
| 4 | 创建 BusinessScheduler | 装配信号获取、分发、服务桥、成果桥与配置状态 |
| 5 | 创建并启动 ThrottleCoalescer | 准备 50 ms 合并下发通道 |
| 6 | 创建 InputInteractor、FileHandler、ViewportInteraction | 准备用户输入适配 |
| 7 | 创建 FileWriter、Display、OutputInteractor | 准备成果输出 |
| 8 | 注册业务 handler | file_open 转换为 STL 服务请求；file_save/viewport 当前主要记日志 |
| 9 | 创建 MainWindow | 加载 .ui、嵌入视口、建立面板、连接菜单和 Qt 显示信号 |

退出正常事件循环后，代码依次停止服务和节流器。异常分支主要负责诊断，尚没有覆盖全部部分启动状态的统一清理机制。

最值得阅读的文件是 [src/main.py:103](D:/ORTPSS/ORTPSS-main/src/main.py:103)。业务内部接线集中在 [src/business/business_scheduler.py:38](D:/ORTPSS/ORTPSS-main/src/business/business_scheduler.py:38)，界面接线集中在 [src/interaction/gui/main_window.py:61](D:/ORTPSS/ORTPSS-main/src/interaction/gui/main_window.py:61)。

## 6. 功能一：导入 STL，并显示模型

### 6.1 用户看到什么

在“文件”菜单选择导入 STL；选择文件后，后台解析模型，最终在视口出现网格。不同命名模型可同时存在，渲染后的模型成为当前选中对象。

状态栏刚显示的“导入成功”来自 `open_file()` 的返回值，表示输入请求被接收，并不能证明解析、PCA 或绘制已经完成。看到最终渲染、检查内存或查看错误回传，才能判断后续步骤。

### 6.2 完整执行链

| 步骤 | 发生什么 | 入口 |
| --- | --- | --- |
| 1 | 主窗口打开文件选择对话框 | `MainWindow._on_import_stl()` |
| 2 | FileHandler 调用输入交互器 | `open_file()` → `handle_file_open()` |
| 3 | 生成 file_open 字典，送入节流器 | 含 task_id、path、file_type |
| 4 | 节流器下发到业务层 | `flush()` → `biz.acquisition.receive()` |
| 5 | 业务分发命中 main.py 注册的 file_open handler | `_on_file_open()` |
| 6 | STL 分支转换为 stl_import 服务请求 | `send_signal(task_id, "stl_import", path=...)` |
| 7 | 服务管理器先分配模型块 | `_handle_stl_import()` → `external.receive_task()` |
| 8 | 导入模块把作业提交后台 | `run()` → `run_oneshot()` → 线程池 |
| 9 | trimesh 解析，PCA 函数计算中心、主轴和方差 | `_import_job()` |
| 10 | 检查许可，写入 source、pca、mesh | 动态内存块 `set()` |
| 11 | 异步读回 mesh，送入成果通路 | `display_async()` |
| 12 | GUI 转换为 PolyData，创建/替换 actor 并绘制 | `_on_display_gui()` |

关键代码：[src/interaction/gui/main_window.py:353](D:/ORTPSS/ORTPSS-main/src/interaction/gui/main_window.py:353)、[src/main.py:86](D:/ORTPSS/ORTPSS-main/src/main.py:86)、[src/service/service_manager.py:303](D:/ORTPSS/ORTPSS-main/src/service/service_manager.py:303)、[src/service/execution/one_shot_compute/stl_import_module.py:139](D:/ORTPSS/ORTPSS-main/src/service/execution/one_shot_compute/stl_import_module.py:139)。

### 6.3 模型身份与已知限制

文件 `arm.stl` 默认得到块名 `stl_arm`。`block_name_for()` 取文件名去扩展名后进行字符清理，并没有使用完整路径。同目录或不同目录的同名文件会得到相同块名；清理后重名也可能发生。视口联动还使用包含扩展名的文件名 `source`。

因此，当前“多模型共存”以命名不冲突为前提。不要把文件名身份当作稳定的全局唯一 ID。新功能涉及批量模型时，应先明确唯一模型 ID 与块名策略。

此外，file_open 和 file_save 都被送入按 kind 合并的节流器。同一轮 flush 前两个 file_open 会覆盖，只留下最后一个。批量导入实现应调整为逐条排队或低频直通。

依据：[src/service/execution/one_shot_compute/stl_import_module.py:31](D:/ORTPSS/ORTPSS-main/src/service/execution/one_shot_compute/stl_import_module.py:31)、[src/interaction/input/input_interactor.py:75](D:/ORTPSS/ORTPSS-main/src/interaction/input/input_interactor.py:75)、[src/interaction/input/throttle_coalescer.py:71](D:/ORTPSS/ORTPSS-main/src/interaction/input/throttle_coalescer.py:71)。

## 7. 功能二：资源监控与选中联动

资源监控面板位于主窗口右侧，默认隐藏，由视图菜单打开。它展示文件名、状态和 PCA 参数，刷新间隔可以调整。这里监控的是应用的动态内存块及其内容，不是操作系统的 CPU/RAM 性能仪表。

```text
面板 QTimer
→ MainWindow._request_resource_snapshot()
→ InputInteractor.handle_resource_monitor()
→ 节流器 → 业务默认转发 → ServiceManager
→ ResourceManager.snapshot()
→ DisplayModule.dispatch_result(rows)
→ 成果通路 → GUI → 面板 update_snapshot(rows)
```

快照中的每一行大致是：

```python
{
    "block": "stl_arm",
    "version": 3,
    "closed": False,
    "items": [("source", "arm.stl"), ("pca", {...}), ("mesh", mesh)]
}
```

块名、版本和关闭状态直接从核心数据结构读取；标签值经 Monitor、MemoryReadModule 和线程池读取。快照不是跨所有标签的一次原子读取，读取过程中数据可能继续变化。它也会等待标签读取完成，模型和标签增多时需要关注刷新成本。

选中联动发生在 GUI：视口拾取回调与面板选行回调都通知 MainWindow，后者更新选择、包围盒和 PCA 请求。实际模型拾取由 ViewportWidget 实现；通用 ViewportInteraction 的鼠标方法当前没有挂接成完整输入链。

主要代码：[src/interaction/gui/resource_monitor_panel.py](D:/ORTPSS/ORTPSS-main/src/interaction/gui/resource_monitor_panel.py)、[src/interaction/gui/main_window.py:182](D:/ORTPSS/ORTPSS-main/src/interaction/gui/main_window.py:182)、[src/service/memory_access/resource_manager/resource_manager.py:115](D:/ORTPSS/ORTPSS-main/src/service/memory_access/resource_manager/resource_manager.py:115)。

## 8. 功能三：成果显示

显示是多个功能共用的能力。导入和位姿更新后，服务模块通常调用 `display_async(requester, block_name, "mesh")`；单独请求 PCA 时，调用同一接口读取 `"pca"`。资源快照已经是计算好的数据，直接调用 `dispatch_result(rows)`。

| 输出内容 | GUI 如何识别 | 最终行为 |
| --- | --- | --- |
| 含 axes、center 的字典 | PCA 数据分支 | 更新 PCA 缓存、编辑对话框和三维球 |
| 非空、首项含 block 的字典列表 | 资源快照分支 | 更新资源监控面板 |
| trimesh.Trimesh | 网格类型分支 | 转成 PyVista PolyData 后渲染 |
| PyVista DataSet | 网格类型分支 | 直接交给视口渲染 |
| 其他内容 | 通用兜底分支 | 状态栏显示文本 |

现有识别依赖对象类型和字段形状，尚没有统一带 task_id、model_id 和结果类型的消息封装。新功能如果返回任意列表或字典，不能假定 GUI 会自动知道怎样显示；应增加明确的结果类型与显示分支。

另一个边界是空快照：当前 GUI 分支要求列表非空，因此空列表不会进入面板更新分支。若以后实现删除全部模型，应处理面板清空。

读取回调可能在后台 worker 执行，最终通过 `Display.set_sink(MainWindow._display_signal.emit)` 回到 GUI。后台任务可以产生数据，Qt 控件和视口 actor 的修改应在 GUI 线程完成。

依据：[src/service/memory_access/display_module.py:62](D:/ORTPSS/ORTPSS-main/src/service/memory_access/display_module.py:62)、[src/interaction/gui/main_window.py:99](D:/ORTPSS/ORTPSS-main/src/interaction/gui/main_window.py:99)、[src/interaction/gui/main_window.py:373](D:/ORTPSS/ORTPSS-main/src/interaction/gui/main_window.py:373)。

## 9. 功能四：PCA 三维球与位姿编辑

### 9.1 PCA 表示什么

当前 `compute_pca()` 根据网格顶点计算均值中心与协方差，进行特征分解，再按方差从大到小排序。输出为：

```python
{
    "center": [cx, cy, cz],
    "axes": [[a1x, a1y, a1z], [a2x, a2y, a2z], [a3x, a3y, a3z]],
    "values": [v1, v2, v3]
}
```

中心是顶点位置的平均值，并未按质量分布计算物理质心。三条主轴描述网格顶点的几何分布，也不自动等同于机器人关节轴。顶点不足或数值失败时可能返回 None。对称形状的主轴方向可能存在不唯一性，不能把每次重算的 PCA 主轴直接当成连续稳定的机器人姿态定义。

计算公共代码：[src/service/execution/one_shot_compute/pca_lib.py:17](D:/ORTPSS/ORTPSS-main/src/service/execution/one_shot_compute/pca_lib.py:17)。

### 9.2 怎样操作

1. 先导入并选中模型。
2. 在视图菜单勾选“三维球（PCA）”。
3. 打开“编辑 PCA”，进入位姿编辑会话。
4. 可以通过非模态对话框输入数值，也可以拖动视口中的手柄。
5. 箭头表示沿主轴平移，圆环表示绕主轴旋转，中心球表示平面平移。
6. 拖动时先在视口预览；松手后通过 model_transform 命令正式更新数据。
7. Esc 在拖拽中取消本次预览；编辑会话中已提交的数据修改没有因此自动撤销。

### 9.3 修改落在哪里

```text
数值对话框/拖拽手柄
→ MainWindow 生成变换请求
→ InputInteractor.handle_model_transform()（低频直通）
→ 业务转发 → ServiceManager → ModelTransformModule
→ 后台读取 mesh → apply_transform(T) → 重算 PCA
→ 写入 pca、mesh → display_async() → GUI 重渲染
```

服务层接收 16 个元素的行主序 4×4 矩阵，检查形状和有限数值。当前实现把变换直接应用到网格顶点，随后重算 PCA；没有建立一套独立于网格的完整场景位姿历史。

数值对话框通过 `pca_to_transform()` 根据当前/目标 PCA 推导矩阵。注意 `values` 是方差，函数中的几何轴缩放由 `sqrt(目标方差/当前方差)` 推导；对话框内部会先改变方差。修改缩放功能前应阅读这两个函数，避免把方差倍率与几何长度倍率混用。

依据：[src/interaction/gui/pca_edit_dialog.py:115](D:/ORTPSS/ORTPSS-main/src/interaction/gui/pca_edit_dialog.py:115)、[src/service/execution/one_shot_compute/pca_lib.py:45](D:/ORTPSS/ORTPSS-main/src/service/execution/one_shot_compute/pca_lib.py:45)、[src/service/execution/one_shot_compute/model_transform_module.py:115](D:/ORTPSS/ORTPSS-main/src/service/execution/one_shot_compute/model_transform_module.py:115)。

## 10. 数据、授权与线程

### 10.1 三种核心数据管理对象

| 对象 | 当前职责 | 主链路状态 |
| --- | --- | --- |
| StaticMemoryManager | 静态共享数据块、访问同意 | 已装配，当前主要 GUI 功能没有使用静态读写 |
| DynamicMemoryManager | 动态块注册、分配/释放、许可、静态访问与变更通知 | STL、PCA、位姿与监控主链路在使用 |
| ExternalDynamicMemoryManager | 接收分配任务，调用动态管理器建块，登记分配状态 | 导入前分配模型块时使用；建块调用本身是同步的 |

MemoryManager 是这些管理器的组合入口，也维护服务调度授权。

### 10.2 动态块的版本不等于撤销历史

DynamicMemoryBlock 对 `set()`、`get()` 等操作加锁，写入使版本号自增，`close()` 后不能正常读写。STL 作业依次写入 source、pca、mesh，所以一个导入过程可以增加多个版本。

版本只表示写入次数，不保存每次旧数据，不自动支持回滚，也不是“一个业务操作对应一个版本”。`get()` 返回对象引用，并不会自动复制网格。

当前位姿作业在取得 mesh 引用后于块锁外修改它，再分别写入 PCA 和 mesh。因此，单次 get/set 有锁，仍不足以保证整次模型更新的一致性。对同一模型新增并行操作时，需明确按模型串行、复制后提交或事务更新策略。

### 10.3 两道许可检查

服务 `start()` 时先注册调度授权，再申请动态内存许可。接收服务命令前检查 `scheduled`，执行模块读写前检查 `has_permit()`。当前主要请求者是固定的 `service_manager`，这属于程序内部访问规则，不是用户身份鉴权或按模型隔离的安全系统。

### 10.4 线程分工

| 线程/机制 | 做什么 | 注意 |
| --- | --- | --- |
| Qt GUI 线程 | 菜单、面板、视口、渲染回调 | 避免在这里做耗时计算或等待后台 Future |
| ortpss-throttle | 每 50 ms 下发合并输入 | 下游普通回调仍在本线程运行，慢快照会拖延后续下发 |
| ortpss-svc 线程池 | 解析、位姿计算、读写、通信等 | main.py 装配时设置 max_workers=4，任务共享执行资源 |
| ortpss-sim-timer | 周期提交仿真步进 | 调度间隔不等于完成时间；当前没有一步完成后再发下一步的统一门控 |

CPU 计算、读写和通信共用池，新增重任务前应评估相互影响。线程池有 4 个 worker 不等于能保证固定仿真周期或实时硬件控制。后台任务中等待同一池的另一个任务，还可能造成资源饥饿；当前导入/位姿显示路径采用异步回传来避免这样的等待。

依据：[src/core/dynamic_memory/block/dynamic_memory_block.py](D:/ORTPSS/ORTPSS-main/src/core/dynamic_memory/block/dynamic_memory_block.py)、[src/service/execution/thread_processor.py](D:/ORTPSS/ORTPSS-main/src/service/execution/thread_processor.py)、[src/service/execution/simulation_step.py:117](D:/ORTPSS/ORTPSS-main/src/service/execution/simulation_step.py:117)。

## 11. 调度接口、任务状态与日志

### 11.1 信号字典到服务参数

```python
# 示意：交互层生成普通字典
signal = {
    "task_id": "transform_001",
    "kind": "model_transform",
    "block_name": "stl_arm",
    "matrix": [...],  # 必须是 16 个有限数值
}
# 业务默认转发会提取 task_id、kind，将其他字段传给服务处理函数
```

`ModuleInteraction` 先查注册 handler：命中则调用专用函数；没有命中则把参数转发给 ServiceScheduler。`file_open` 有专用 handler，因为它需要根据文件类型转换服务命令；`model_transform`、`resource_monitor` 等通常走默认转发。

`receive_signal()` 返回 True 主要表示处理函数已调用或异步任务已提交，并不统一表示计算完成；部分处理函数还会通过错误回调报告失败。因此新功能应把“请求接收”和“任务完成”明确区分。

### 11.2 当前任务管理的边界

ServiceManager 保存 task_id 对应的 kind、params、status、progress 等字段，能通过 `task_status()` 查看。异步计算结束时进度可到 1.0，但 `_report_progress()` 不统一设 status 为 done。不同处理函数的完成状态更新方式并不一致。

取消接口会加入取消标志、把状态设为 cancelling；本次对当前 src 的检索未找到执行模块调用 `is_cancelled()`，所以不能把这个接口当成已经实现了任务中断。任务表也没有统一完成回收策略，周期快照使用新 task_id 时会持续产生记录。

依据：[src/service/service_manager.py:213](D:/ORTPSS/ORTPSS-main/src/service/service_manager.py:213)、[src/service/service_manager.py:249](D:/ORTPSS/ORTPSS-main/src/service/service_manager.py:249)、[src/service/service_manager.py:474](D:/ORTPSS/ORTPSS-main/src/service/service_manager.py:474)。

### 11.3 从哪里看日志

普通启动 `build_app_context()` 使用 INFO 级别并启用控制台，默认未传入日志文件路径。运行期日志文件需要通过现有 `log_file` 参数或 `LoggingService.set_file()` 设置。启动异常的 `crash.log` 是另一条诊断机制。

日志服务支持规范化记录、级别过滤、控制台/文件输出、额外 sink、事件订阅、统计和噪音规则。GUI 日志面板虽然有类和 .ui，但当前主窗口没有创建它。

“没有看到面板”不能说明没有日志；优先查看启动终端。需要排查新功能时记录 task_id、对象 ID、开始、完成和失败，方便跨层关联。

## 12. 新功能怎样嵌入

下面以“轨迹规划”为接入示例。它是建议方案，不是当前仓库已有功能。

### 12.1 最小接入流程

| 步骤 | 需要做的工作 | 放在哪 |
| --- | --- | --- |
| 1 | 定义输入、输出、错误、对象身份与完成条件 | 先写清用例契约 |
| 2 | 增加面板/菜单，收集目标位姿和参数 | 交互 GUI |
| 3 | 新增 handle_trajectory_plan，生成唯一 task_id | InputInteractor；离散请求走低频直通 |
| 4 | 如需前置检查和多个步骤，注册业务 handler | BusinessScheduler/ModuleInteraction；组织复杂流程 |
| 5 | 在服务分发表加 trajectory_plan | ServiceManager._handlers() 与对应薄处理函数 |
| 6 | 新增 TrajectoryPlanningModule，执行算法 | service/execution；复用计算模块或线程处理器 |
| 7 | 从稳定输入快照计算，结果写入现有动态块 | 复用存储机制；确定模型串行或一致提交策略 |
| 8 | 经 dispatch_result 返回明确类型的结果 | 成果回传链 |
| 9 | GUI 增加结果分支，绘制轨迹和状态 | MainWindow/ViewportWidget；只在 GUI 线程修改视图 |
| 10 | 补完成、失败、取消、清理和日志 | 任务生命周期贯穿执行流程 |

如果命令参数已经适合服务处理函数，简单功能可以复用默认转发。存在“读取场景→检查约束→运行算法→保存结果”等流程时，应增加业务用例处理器。新增数据类型通常可以复用动态块；出现新的生命周期或访问规则时再扩展核心层。

### 12.2 推荐的功能边界

算法函数尽量只接收明确输入并返回明确结果；执行模块负责线程、进度、取消与提交；业务处理器负责前提和步骤；界面负责展示。建议逐步用 dataclass 等明确结构描述命令和结果，并给结果带上 task_id 与 model_id，减少依赖任意字典字段判断。

首次扩展不宜直接复制现有缺陷：文件命令的 kind 覆盖、共享 mesh 的原地并发修改、只置标志的取消、没有终态和清理的任务表，都应按新用例补齐。

### 12.3 功能完成检查表

- 用户入口可到达，并明确区分“已提交”和“已完成”。
- 无效参数或缺少模型时有明确错误。
- 结果返回对应任务和对象，不会更新错误模型。
- 计算不阻塞 GUI，完成/失败路径均能回传。
- 同一模型的并发修改有明确策略。
- 长任务若提供取消入口，执行算法确实检查取消。
- 退出、失败、删除对象时有任务和数据清理策略。
- 功能文档写清实际接线、使用方式和限制；按用例验收。

## 13. 接手后的阅读与排查路线

### 13.1 推荐阅读顺序

1. 阅读第 1～4 节，认清现状、名词和分层。
2. 打开 `src/main.py`，逐个对照 build_app_context 的对象和接线。
3. 阅读 MainWindow 的 `_on_import_stl()`，一路追到 `_import_job()`。
4. 阅读 `_on_display_gui()`，理解 mesh 如何回到界面。
5. 阅读 InputInteractor 与 ModuleInteraction，理解高频/低频和默认转发。
6. 阅读 DynamicMemoryBlock，理解标签、共享对象和版本。
7. 追踪 PCA 编辑，从对话框/拖拽到 ModelTransformModule。
8. 需要新功能时，再深入业务 handler、任务管理、仿真或通信模块。

首次手动体验可按“启动→导入命名不同的模型→打开资源监控→切换选中→打开 PCA→拖拽/数值编辑→观察结果”顺序。先关注每步是否有实际完成反馈，再研究细节。

### 13.2 遇到问题先找哪里

| 现象 | 优先检查 |
| --- | --- |
| 程序启动即失败 | Conda 解释器、BLAS 自检、crash.log |
| 菜单没有触发新功能 | .ui 中 QAction 名称、MainWindow 的连接代码 |
| 请求发出后没有执行 | InputInteractor 的 kind、节流覆盖、业务注册 handler、服务分发表 |
| 导入显示“成功”但没有模型 | 后台解析错误、内存块是否有 mesh、异步显示回调、GUI 转换异常 |
| 多个同名模型互相替换 | block_name_for、source 与 actor 命名策略 |
| 面板数据更新慢 | 快照标签读取耗时、共享线程池占用、节流线程阻塞 |
| 位姿/三维球更新不一致 | 选中对象、PCA 缓存、共享 mesh 修改与分步写入 |
| 点击取消任务仍继续 | 执行算法是否消费取消标志 |
| 新结果只出现在状态栏 | _on_display_gui 尚未识别该结果类型 |

### 13.3 现有测试能说明什么

仓库包含 [tests/test_smoke_stl_import.py](D:/ORTPSS/ORTPSS-main/tests/test_smoke_stl_import.py)，它绕过 GUI 和交互节流，直接经业务服务调度器发送导入请求，等待动态块出现 mesh。它可以帮助理解服务导入通路，但不能覆盖 GUI、批量输入、位姿并发或任务取消。

脚本固定读取仓库内 `model/mm.stl`；本次检查该路径不存在。运行前需准备该样例或修改脚本路径。脚本主要通过 `main()` 直接执行，不能仅凭“兼容 pytest”的注释就认定 pytest 已执行完整冒烟流程。本文未运行该脚本，也没有据此给出通过结论。

## 14. 如何使用旧文档

原有 FunctionDescription 的四个专题可用于阅读详细流程：[FunctionDescription/01_STL_Import/01_STL_Import.md](D:/ORTPSS/ORTPSS-main/FunctionDescription/01_STL_Import/01_STL_Import.md)、[FunctionDescription/02_ResourceManager/02_ResourceManager.md](D:/ORTPSS/ORTPSS-main/FunctionDescription/02_ResourceManager/02_ResourceManager.md)、[FunctionDescription/03_Display/03_Display.md](D:/ORTPSS/ORTPSS-main/FunctionDescription/03_Display/03_Display.md)、[FunctionDescription/04_PCABall/04_PCABall.md](D:/ORTPSS/ORTPSS-main/FunctionDescription/04_PCABall/04_PCABall.md)。

但应以当前装配和调用代码判断实际状态：旧显示文档中同步 display 的描述与当前 `_handle_display()` 的异步调用不一致；一些核心设计文档仍描述“待实现”的旧目录；通用视口鼠标链、历史记录和工程持久化的设计不等于当前已接通。

今后每次增加功能，至少同步更新：用户入口、信号 kind 和参数、执行模块、数据结构、结果显示分支、实际状态与限制。架构辅助模型也需要维护，否则交互图仍会反映旧组件和旧调用。

## 15. 关键文件速查

| 我想看/改什么 | 文件 |
| --- | --- |
| 启动、依赖装配、业务注册 | [src/main.py](D:/ORTPSS/ORTPSS-main/src/main.py) |
| 菜单、选择、成果分发 | [src/interaction/gui/main_window.py](D:/ORTPSS/ORTPSS-main/src/interaction/gui/main_window.py) |
| 修改窗口和控件布局 | [src/interaction/gui/main_window.ui](D:/ORTPSS/ORTPSS-main/src/interaction/gui/main_window.ui) |
| 视口、拾取、三维球与拖拽 | [src/interaction/gui/viewport_widget.py](D:/ORTPSS/ORTPSS-main/src/interaction/gui/viewport_widget.py) |
| 用户请求的字典打包 | [src/interaction/input/input_interactor.py](D:/ORTPSS/ORTPSS-main/src/interaction/input/input_interactor.py) |
| 高频覆盖与定时下发 | [src/interaction/input/throttle_coalescer.py](D:/ORTPSS/ORTPSS-main/src/interaction/input/throttle_coalescer.py) |
| 业务信号注册和默认转发 | [src/business/scheduler/module_interaction.py](D:/ORTPSS/ORTPSS-main/src/business/scheduler/module_interaction.py) |
| 服务 kind 分发表和任务记录 | [src/service/service_manager.py](D:/ORTPSS/ORTPSS-main/src/service/service_manager.py) |
| 后台执行器 | [src/service/execution/thread_processor.py](D:/ORTPSS/ORTPSS-main/src/service/execution/thread_processor.py) |
| STL 解析与块命名 | [src/service/execution/one_shot_compute/stl_import_module.py](D:/ORTPSS/ORTPSS-main/src/service/execution/one_shot_compute/stl_import_module.py) |
| PCA 计算与变换推导 | [src/service/execution/one_shot_compute/pca_lib.py](D:/ORTPSS/ORTPSS-main/src/service/execution/one_shot_compute/pca_lib.py) |
| 模型位姿正式落地 | [src/service/execution/one_shot_compute/model_transform_module.py](D:/ORTPSS/ORTPSS-main/src/service/execution/one_shot_compute/model_transform_module.py) |
| 显示取数与结果回传 | [src/service/memory_access/display_module.py](D:/ORTPSS/ORTPSS-main/src/service/memory_access/display_module.py) |
| 动态块 get/set 和版本 | [src/core/dynamic_memory/block/dynamic_memory_block.py](D:/ORTPSS/ORTPSS-main/src/core/dynamic_memory/block/dynamic_memory_block.py) |
| 分配、释放与访问许可 | [src/core/dynamic_memory/manager/dynamic_memory_manager.py](D:/ORTPSS/ORTPSS-main/src/core/dynamic_memory/manager/dynamic_memory_manager.py) |
| 日志、订阅与过滤 | [src/logging_service/logging_service.py](D:/ORTPSS/ORTPSS-main/src/logging_service/logging_service.py) |

<!-- GENERATED_APPENDIX -->

## 附录 A. 架构图中的 41 个组件

本清单按已有模型列出全部组件及代码入口，状态说明见正文。它不包含每一个内部辅助类。模型中原始行号用于导航，代码变化后需要更新。

### 交互层

| 组件 | 职责与当前状态 | 代码入口 |
| --- | --- | --- |
| 主窗口 MainWindow | PySide6 QMainWindow；QUiLoader 加载 .ui；_display_signal 跨线程渲染桥；视口容器/资源停靠/PCA 菜单 | [main_window.py:55](D:/ORTPSS/ORTPSS-main/src/interaction/gui/main_window.py:55) |
| 文件导入对话框 FileImportDialog | 封装 QFileDialog；STL/URDF/CSV/工程过滤器；单选/多选 | [file_import_dialog.py:30](D:/ORTPSS/ORTPSS-main/src/interaction/gui/file_import_dialog.py:30) |
| 3D 视口 ViewportWidget | pyvistaqt QtInteractor 实时 OpenGL 渲染；模型注册表；mesh 拾取；包围盒高亮；三维球拖拽手柄（_GizmoStyle） | [viewport_widget.py:108](D:/ORTPSS/ORTPSS-main/src/interaction/gui/viewport_widget.py:108) |
| 资源监控面板 ResourceMonitorPanel | 右侧停靠面板；QTimer 周期快照请求；三列表格渲染；视口-面板选中联动 | [resource_monitor_panel.py:40](D:/ORTPSS/ORTPSS-main/src/interaction/gui/resource_monitor_panel.py:40) |
| PCA 编辑对话框 PcaEditDialog | 非模态数值编辑（质心/主轴/缩放）；pca_to_transform 推导 4x4；与三维球拖拽二合一 | [pca_edit_dialog.py:43](D:/ORTPSS/ORTPSS-main/src/interaction/gui/pca_edit_dialog.py:43) |
| 日志面板 LogPanel | 已实现但未装配：main.py 未实例化/挂接，add_sink 接线代码就绪（log_panel.py:49-50）；链路断开 | [log_panel.py:25](D:/ORTPSS/ORTPSS-main/src/interaction/gui/log_panel.py:25) |
| 输入交互器 InputInteractor | 汇总按钮/文件/视口输入；低频直通业务层、高频送节流器；sink=biz.acquisition.receive | [input_interactor.py:26](D:/ORTPSS/ORTPSS-main/src/interaction/input/input_interactor.py:26) |
| 高频节流器 ThrottleCoalescer | 高频同 kind 合并为最新状态；50ms 周期定时下发（ortpss-throttle 守护线程） | [throttle_coalescer.py:19](D:/ORTPSS/ORTPSS-main/src/interaction/input/throttle_coalescer.py:19) |
| 文件 FileHandler | 文件打开/保存统一入口，转发输入交互器；记 file_open/file_save 日志 | [file_handler.py:15](D:/ORTPSS/ORTPSS-main/src/interaction/input/file_handler.py:15) |
| 按钮 Button | 已实现但未装配：main.py/GUI 均未实例化；GUI 菜单动作直连 MainWindow（main_window.py:345-347） | [button.py:17](D:/ORTPSS/ORTPSS-main/src/interaction/input/button.py:17) |
| 视口交互 ViewportInteraction | 捕获视口鼠标/键盘；鼠标链路未接线——bind_plotter 仅 trackball + add_key_event('q')；真实拾取由 ViewportWidget 承担 | [viewport_interaction.py:17](D:/ORTPSS/ORTPSS-main/src/interaction/input/viewport_interaction.py:17) |
| 输出交互器 OutputInteractor | 接收成果内容分发到显示/文件；auto_file=False 文件分发未启用（main.py:144-146） | [output_interactor.py:18](D:/ORTPSS/ORTPSS-main/src/interaction/output/output_interactor.py:18) |
| 显示 Display | 成果展示；sink=MainWindow._display_signal.emit（跨线程 Qt 信号）；bind_plotter 未使用 | [display.py:17](D:/ORTPSS/ORTPSS-main/src/interaction/output/display.py:17) |
| 文件 FileWriter | 成果 JSON 序列化写入/读取；工程持久化信号链未接通（无保存信号进入业务层） | [file_writer.py:25](D:/ORTPSS/ORTPSS-main/src/interaction/output/file_writer.py:25) |

### 业务层

| 组件 | 职责与当前状态 | 代码入口 |
| --- | --- | --- |
| 业务调度器 BusinessScheduler | 业务层组合根/门面：构造时装配子组件并对接服务层（business_scheduler.py:48-75）；运行期入口 receive_input/on_result 未被直接调用 | [business_scheduler.py:35](D:/ORTPSS/ORTPSS-main/src/business/business_scheduler.py:35) |
| 获取输入信号 SignalAcquisition | 业务层输入入口：接收交互层低频信号，分发到模块交互；receive_low_frequency 别名 | [signal_acquisition.py:18](D:/ORTPSS/ORTPSS-main/src/business/scheduler/signal_acquisition.py:18) |
| 模块交互 ModuleInteraction | 信号分发中心：命中注册 handler，未注册 kind 转发服务调度器；进度/错误回传功能设置UI | [module_interaction.py:23](D:/ORTPSS/ORTPSS-main/src/business/scheduler/module_interaction.py:23) |
| 服务调度器 ServiceScheduler | 业务层→服务层桥：send_signal/send_cancel/push_config；接收进度/错误回传 | [service_scheduler.py:20](D:/ORTPSS/ORTPSS-main/src/business/scheduler/service_scheduler.py:20) |
| 成果调度器 ResultScheduler | 成果通路回传出口：接收服务层显示模块数据，输出到交互层输出交互器 | [result_scheduler.py:14](D:/ORTPSS/ORTPSS-main/src/business/scheduler/result_scheduler.py:14) |
| 功能设置 FunctionConfig | 业务功能配置持有/修改；经模块交互传递信号/取消信号/配置下发 | [function_config.py:19](D:/ORTPSS/ORTPSS-main/src/business/modules/function_config.py:19) |
| 功能设置UI FunctionConfigUI | 展示激活/进度/失败错误；界面操作修改配置；纯状态容器（dict 快照）无真实 GUI | [function_config_ui.py:18](D:/ORTPSS/ORTPSS-main/src/business/modules/function_config_ui.py:18) |

### 服务层

| 组件 | 职责与当前状态 | 代码入口 |
| --- | --- | --- |
| 服务管理器 ServiceManager | 服务层总入口：13 种 kind 分发表，调度授权+内存许可双闸门，进度/错误回传 | [service_manager.py:40](D:/ORTPSS/ORTPSS-main/src/service/service_manager.py:40) |
| 线程处理器 ThreadProcessor | ThreadPoolExecutor（ortpss-svc 前缀）；submit + 许可代理（申请/校验/回收） | [thread_processor.py:20](D:/ORTPSS/ORTPSS-main/src/service/execution/thread_processor.py:20) |
| 内存读取模块 MemoryReadModule | 经线程处理器异步读取动态内存块（读取前校验许可） | [memory_read_module.py:18](D:/ORTPSS/ORTPSS-main/src/service/memory_access/memory_read_module.py:18) |
| 内存写入模块 MemoryWriteModule | 经线程处理器异步写入动态内存块（运行链路无调用者） | [memory_write_module.py:23](D:/ORTPSS/ORTPSS-main/src/service/memory_access/memory_write_module.py:23) |
| 显示模块 DisplayModule | display/display_async 取数 + dispatch_result 推送非读取类成果 | [display_module.py:18](D:/ORTPSS/ORTPSS-main/src/service/memory_access/display_module.py:18) |
| 资源管理器 ResourceManager（门面） | 动态内存监控门面：snapshot 块元数据直读核心层 + 标签值经监控器读取 | [resource_manager.py:46](D:/ORTPSS/ORTPSS-main/src/service/memory_access/resource_manager/resource_manager.py:46) |
| 监控器 Monitor | 标签值经内存读取模块读取（log_event=False 静默防刷屏） | [monitor.py:18](D:/ORTPSS/ORTPSS-main/src/service/memory_access/resource_manager/monitor.py:18) |
| 计算模块 ComputationModule | 一次性计算：run_oneshot 异步执行，进度 0.0→1.0，异常回传 | [computation_module.py:19](D:/ORTPSS/ORTPSS-main/src/service/execution/one_shot_compute/computation_module.py:19) |
| STL 导入模块 StlImportModule | trimesh 解析 + PCA 直写动态内存；共享纯函数库 pca_lib（compute_pca/pca_to_transform） | [stl_import_module.py:39](D:/ORTPSS/ORTPSS-main/src/service/execution/one_shot_compute/stl_import_module.py:39) |
| 模型位姿模块 ModelTransformModule | 单任务读-变-写：apply_transform + 重算 PCA + display_async 重渲染 | [model_transform_module.py:23](D:/ORTPSS/ORTPSS-main/src/service/execution/one_shot_compute/model_transform_module.py:23) |
| 周期仿真步进 SimulationStep | 周期仿真执行单元；定时触发源 SimulationTimer（ortpss-sim-timer 线程）→ _on_tick；支持手动步进 | [simulation_step.py:22](D:/ORTPSS/ORTPSS-main/src/service/execution/simulation_step.py:22) |
| 网络/硬件通信模块 NetworkHardwareComm | 异步收发外部数据：发送/接收均经线程处理器（默认发送仅记日志） | [network_hardware_comm.py:18](D:/ORTPSS/ORTPSS-main/src/service/execution/network_hardware_comm.py:18) |

### 核心层

| 组件 | 职责与当前状态 | 代码入口 |
| --- | --- | --- |
| 内存管理器 MemoryManager | 核心区对外总入口：receive_schedule/allow_send 调度授权；协调静态/动态/外部动态三子管理器 | [memory_manager.py:17](D:/ORTPSS/ORTPSS-main/src/core/memory_manager/memory_manager.py:17) |
| 静态内存管理器 StaticMemoryManager | 静态块访问同意（直授）+ 读写；运行链路无 read_data/write_data 调用者 | [static_memory_manager.py:21](D:/ORTPSS/ORTPSS-main/src/core/static_memory/manager/static_memory_manager.py:21) |
| 静态内存块 StaticMemoryBlock | 系统级全局共享数据单元：树状标签结构（无版本号/关闭语义） | [static_memory_block.py:58](D:/ORTPSS/ORTPSS-main/src/core/static_memory/block/static_memory_block.py:58) |
| 动态内存管理器 DynamicMemoryManager | 组合子组件：Allocator/Deallocator/PermitManager/StaticAccess/ChangeRecorder/NotifySignal | [dynamic_memory_manager.py:24](D:/ORTPSS/ORTPSS-main/src/core/dynamic_memory/manager/dynamic_memory_manager.py:24) |
| 动态内存块 DynamicMemoryBlock | 任务数据存储单元：树状标签结构，每次写入版本号自增，close 后不可读写 | [dynamic_memory_block.py:51](D:/ORTPSS/ORTPSS-main/src/core/dynamic_memory/block/dynamic_memory_block.py:51) |
| 历史管理器 HistoryManager | 修改日志 + 撤销/重做栈（已实现但未装配：ChangeRecorder 未注入，链路空转） | [history_manager.py:28](D:/ORTPSS/ORTPSS-main/src/core/dynamic_memory/history/history_manager.py:28) |
| 外部动态内存管理器 ExternalDynamicMemoryManager | 任务化分配：receive_task 登记 + 同步建块 + 收分配完成通知（_on_allocated） | [external_dynamic_memory_manager.py:16](D:/ORTPSS/ORTPSS-main/src/core/external_dynamic_memory_manager/external_dynamic_memory_manager.py:16) |

### 层外横切日志

| 组件 | 职责与当前状态 | 代码入口 |
| --- | --- | --- |
| 日志服务 LoggingService | 层外横切：规范化+级别推断，控制台/文件输出，噪音抑制（throttle_flush），订阅统计 | [logging_service.py:116](D:/ORTPSS/ORTPSS-main/src/logging_service/logging_service.py:116) |

## 附录 B. 服务层 13 种命令

这些是 ServiceManager 的现有 kind，不等同于 13 项已完成的用户功能。参数以当前处理函数签名为准。

| kind | 主要参数 | 行为与限制 |
| --- | --- | --- |
| `compute` | fn、args、kwargs | 提交一次性计算；返回值尚未统一送入成果显示 |
| `stl_import` | path、可选 block_name | 分配块、异步解析与显示 |
| `simulation_start` | 可选 interval、step_fn | 启动定时提交；默认步进没有具体仿真计算 |
| `simulation_stop` | 无额外参数 | 停止周期触发 |
| `simulation_step` | 无额外参数 | 同步执行一次步进 |
| `comm_send` | data | 发送调用会等待异步任务结果；实际发送函数需注入 |
| `allocate` | block_name | 登记分配任务并建块 |
| `read` | block_name、path、可选 default/callback | 异步读取；没有自动采用显示通路 |
| `write` | block_name、path、value | 写入；当前处理函数调用同步包装 |
| `display` | block_name、path、可选 default | 异步读回并送入成果显示 |
| `resource_monitor` | 无额外参数 | 生成快照并回传；快照过程中等待标签读取 |
| `model_transform` | block_name、matrix | 矩阵为 16 个有限数值；异步变换、PCA 重算与显示 |
| `config_apply` | config | 保存配置副本；各模块是否消费需单独接线 |

## 附录 C. 文档来源与维护

- 主要事实源：当前 `src/` Python 代码、Qt .ui 文件、Conda 环境定义和冒烟脚本。
- 辅助事实清单：[facts.md](D:/ORTPSS/orrtpss-work/recon/facts.md)。
- 辅助架构模型：[orrtpss.model.json](D:/ORTPSS/orrtpss-work/models/orrtpss.model.json)。
- 架构图：[交互网页](D:/ORTPSS/orrtpss-architecture/orrtpss.html)、[SVG](D:/ORTPSS/orrtpss-architecture/orrtpss.svg)。
- 本文包含当前实现说明、静态阅读发现和扩展建议；扩展建议不代表已修改应用。
- 维护时优先复查 main.py 的装配、服务分发表和 GUI 结果分发，然后更新本文的功能状态及组件清单。

