# ORTPSS 组件 SRP 复核

## 范围与口径

本复核按 F 盘《ORTPSS_架构组件差异对比》附录 A 的 41 项及附录 B 的 13 项名册，对照当前 D 盘源码职责记录。F 盘仅作历史差异参考，不作为当前缺陷清单。SRP 按独立变化原因判断：一个主要变化原因记为“符合”；数据、契约、适配、门面及复合委托均补充类型说明，不因委托本身自动判为多职责；承担多个独立变化原因记为“多”。

名册 54 项中，Button、ViewportInteraction 已于上一轮删除，FileHandler 于本轮删除；其余 51 项保留。FileHandler 的文件信号能力已由 InputInteractor 持有，GUI STL 导入由 CommandGateway/import.workpiece 承接。ChangeRecorder 不在名册内，本轮另行删除；其原职责仅代理 HistoryManager.record，位姿历史现由 PoseHistoryStore 与 HistoryManager 承担。FileWriter 保留成果文件/JSON读写，Monitor 保留按标签值监控，MemoryWriteModule 保留 ServiceManager 写服务调用，ResourceManager 的弃用 snapshot 兼容接口因独有 items schema 保留。

## 逐项审查

| 序号 | 组件 | 结论 | 依据 |
| --- | --- | --- | --- |
| 1 | MainWindow | 多 | _assemble_workbench 装配和 Qt 桥，另由 _set_selection/_on_edit_pca 管理选中与位姿编辑，_on_display_gui 管理结果版本。 |
| 2 | FileImportDialog | 符合（适配） | get_open_paths 封装 Qt 多选和过滤条件。 |
| 3 | ViewportWidget | 多 | render/_render_frame 负责渲染，add_mesh/_resolve_model_identity 管理模型，_gizmo_move 管理位姿手势数学。 |
| 4 | ResourceMonitorPanel | 符合 | update_snapshot 与 request_snapshot 管理资源面板展示与刷新。 |
| 5 | PcaEditDialog | 符合 | update_pca/target_pca/transform 服务于一次 PCA 位姿编辑。 |
| 6 | LogPanel | 符合 | _receive_log、_apply_filter、detach 管理日志查看窗口。 |
| 7 | InputInteractor | 符合 | emit_low_frequency/emit_high_frequency 分发输入，handle_file_open/save 负责文件信号编码。 |
| 8 | ThrottleCoalescer | 符合 | push/flush 合并并调度高频输入。 |
| 9 | FileHandler | 已删（本轮） | InputInteractor 保有文件信号方法，GUI 导入由 CommandGateway/import.workpiece 接手。 |
| 10 | Button | 已删（上一轮） | QAction 与 ActionRegistry 承担 GUI 按钮。 |
| 11 | ViewportInteraction | 已删（上一轮） | QtInteractor 初始化相机样式，ViewportWidget 承担拾取与编辑。 |
| 12 | OutputInteractor | 符合 | output/output_to_file 把成果路由到输出端。 |
| 13 | Display | 符合 | set_sink/show 对接显示回调。 |
| 14 | FileWriter | 符合 | write/read 负责成果文件 JSON 持久化，OutputInteractor.output_to_file 可调用。 |
| 15 | BusinessScheduler | 符合（门面） | receive_input/register_handler/on_result 装配并委托业务调度。 |
| 16 | SignalAcquisition | 符合 | receive 接收业务输入并送分发。 |
| 17 | ModuleInteraction | 符合 | register_handler/dispatch/forward 负责业务消息路由与转交。 |
| 18 | ServiceScheduler | 符合 | send_signal/send_cancel/on_progress 提供业务到服务桥。 |
| 19 | ResultScheduler | 符合 | on_result 把业务成果送输出层。 |
| 20 | FunctionConfig | 符合（门面） | get_config/apply 拥有配置应用；send/cancel 仅委托命令。 |
| 21 | FunctionConfigUI | 符合（状态适配） | snapshot/modify_config/show_progress 提供功能配置交互状态。 |
| 22 | ServiceManager | 多 | receive_signal/_finish_short_task 管任务准入和状态，_handle_resource_monitor 另组装领域资源行与位姿历史标记，另有配置应用和专用任务接线。 |
| 23 | ThreadProcessor | 符合 | start/stop/submit/submit_control 管执行池；许可操作委托核心。 |
| 24 | MemoryReadModule | 符合 | read/read_async 管许可后的动态内存读取。 |
| 25 | MemoryWriteModule | 符合 | write/write_async 管许可后的动态内存写入，ServiceManager._handle_write 仍使用。 |
| 26 | DisplayModule | 符合 | display/display_async/dispatch_result 把内存读取结果交给显示回调。 |
| 27 | ResourceManager | 符合 | diagnostics 和兼容 snapshot 提供动态资源诊断视图。 |
| 28 | Monitor | 符合（适配） | monitor 封装单标签读取的超时、回调与日志。 |
| 29 | ComputationModule | 符合 | run_oneshot 管一次性计算任务执行。 |
| 30 | StlImportModule | 符合 | run/_import_job 完成 STL 解析、PCA 和导入结果提交这一用例。 |
| 31 | ModelTransformModule | 符合 | run/_transform_job 管位姿变换事务及其撤销和重做。 |
| 32 | SimulationStep | 符合 | start/stop/step_once 管仿真步进。 |
| 33 | NetworkHardwareComm | 符合（注入后使用） | send_async/send 对接网络或硬件发送函数。 |
| 34 | MemoryManager | 符合（门面） | receive_schedule/allow_send 管对外内存调度许可。 |
| 35 | StaticMemoryManager | 符合 | 管理静态块及其访问许可。 |
| 36 | StaticMemoryBlock | 符合 | 管理静态块内标签树。 |
| 37 | DynamicMemoryManager | 符合（复合） | allocate/deallocate 与许可子件协调动态块生命周期和访问。 |
| 38 | DynamicMemoryBlock | 符合 | set_many/set_if_version/snapshot 围绕版本一致的块存取。 |
| 39 | HistoryManager | 符合 | record/undo/redo 管通用变更记录与撤销重做栈。 |
| 40 | ExternalDynamicMemoryManager | 符合 | receive_task/_on_allocated 管外部内存分配请求和结果。 |
| 41 | LoggingService | 符合 | 记录、格式化与分发日志。 |
| 42 | ActionRegistry | 符合 | ACTION_SPECS 与 ActionRegistry 维护工作台动作注册和 Qt 复用。 |
| 43 | CommandGateway | 符合 | create/send 将 UI 命令转换成低频输入信封。 |
| 44 | WorkbenchController | 多 | submit/handle_result 管请求与结果，dispatch/select/_show_scene 还维护本地动作、选中状态及预览。 |
| 45 | WorkbenchState | 符合（数据） | 集中保存工作台的选择、实体、代次和图层状态。 |
| 46 | ViewportAdapter | 符合（适配） | load_scene/_picked 在预览实体和视口对象之间映射。 |
| 47 | WorkbenchPanels | 符合（复合） | 组装工程树、属性、图层、路径点、任务五块面板。 |
| 48 | UiShell | 符合（接线） | register_ui_handlers 同源注册能力声明与未接入回复。 |
| 49 | UiOperations | 多（模块级） | workbench_operations 实现取消、资源释放、位姿和导入的独立输入校验与提交策略，单个 handler 各有单一用例。 |
| 50 | UiPreview | 符合 | PreviewSceneHandler 提供预览样例和空场景。 |
| 51 | UiMessages | 符合（契约） | 定义 UI 命令、回复、任务事件与校验。 |
| 52 | ModelMessages | 符合（契约） | ModelUpdated/PcaUpdated 定义模型结果。 |
| 53 | RuntimeCpu | 符合（工具） | available_cpu_count 计算进程可用 CPU。 |
| 54 | PoseHistoryStore | 符合 | record_prepared/commit_history_move 管按块和版本隔离的位姿历史。 |

## 汇总

54 项名册中，3 项已删除、51 项保留；按当前 SRP 复核结论，46 项符合（含数据、适配、契约、工具、门面及复合委托等标注类型），5 项承担多个独立变化原因：MainWindow、ViewportWidget、ServiceManager、WorkbenchController、UiOperations。另有名册外 ChangeRecorder 本轮删除，职责由现有历史组件承接。

本表是职责边界复核，不把历史差异报告中的旧状态直接视作当前缺陷。历史报告所列草稿占位、本地动作直送、兼容快照等仍有部分状态；原子写、短任务回收与身份、拖拽命令、typed 契约、分池、Display.bind_plotter/拾取等事项已调整，应以当前源码及既有验证为准。D 盘当前全量测试记录为 61 passed。


## 名册外子组件与工具补充（不计入 54 项）

以下组件/工具不纳入上述 54 项名册，按各自职责边界补充：

| 组件/工具 | SRP 复核 |
| --- | --- |
| Allocator | 符合：allocate 负责块构造。 |
| Deallocator | 符合：deallocate 负责关闭块。 |
| PermitManager | 符合：request/grant/revoke 管理访问许可。 |
| StaticAccess | 符合：read/write 执行获许可的静态访问。 |
| NotifySignal | 符合：notify 发送分配通知。 |
| SimulationTimer | 符合：start/_loop 负责定时触发。 |
| pca_lib.compute_pca | 符合（算法工具）：估计几何主轴。 |
| pca_lib.pca_to_transform | 符合（算法工具）：计算两套基之间的变换。 |
| ProjectTreePanel | 符合：负责工程树视图。 |
| PropertiesPanel | 符合：负责属性视图。 |
| LayerPanel | 符合：负责图层视图。 |
| PathPointPanel | 符合：负责路径点视图。 |
| TaskPanel | 符合：负责任务视图。 |
| ChangeRecorder | 已删：名册外组件，原代理职责由 HistoryManager/PoseHistoryStore 承接。 |

验证边界补充：D 盘全量测试 61 项通过，普通与预览离屏对象装配通过；实机渲染与交互未验证。
