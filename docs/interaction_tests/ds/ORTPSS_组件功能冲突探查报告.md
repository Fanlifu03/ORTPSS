# ORTPSS 组件功能冲突探查报告

日期：2026-11-10
基线：`E:\\ORTPSS\\ORTPSS-main` 当前源码（含 2026-11-10 新增的位姿撤销/重做、CPU/线程预算、渲染合并、多选导入、PCA 协方差计算调整）
方式：静态阅读源码与契约（未启动 GUI、未运行测试；当前环境无法执行 shell 命令），所有结论给出 `文件:行号`，可复核
范围：当前 52 个组件模块（沿用上一轮“组件”口径：上一轮 51 个 + 新增 `core/runtime\_cpu.py`）、63 个 GUI 动作（上一轮 61 + 位姿撤销/重做 2 个）

> 判读提醒：上一轮产出的 \[接口暴露清单](../../ORTPSS-main/docs/ORTPSS\_GUI接口暴露清单.md)、\[新版接手指南](../../ORTPSS-main/docs/ORTPSS\_接手开发指南\_2026-11-09.md)、\[架构组件差异对比](ORTPSS\_架构组件差异对比.md) 均基于“61 动作 / 51 组件”的旧基线；本次新增位姿历史相关组件职责与动作后，这三份文档中的计数、动作表和“HistoryManager 未装配”等表述已经过时。\*\*本报告以当前代码为准。\*\*

\---

## 0\. 结论

**存在功能冲突，且不是个别瑕疵，而是“新 GUI 命令层”与“旧直连/嗅探路径”长期并存造成的系统性双实现。** 共整理出 17 项：

|级别|数量|性质|是否已造成可见错误|
|-|-|-|-|
|高|3|用户可见的语义冲突、双真相、数据一致性风险|有 2 项可直接触发；1 项为条件性数据风险|
|中|8|双实现/双状态/时序竞争，通常被上层兜底掩盖|潜在，压力或特定操作序列下可见|
|低|6|遗留重复接口、未装配/未退役代码、策略不一致|否（但会增加误用与维护成本）|

**最值得先处理的三件事**：

1. **撤销/重做有两套入口、两套历史**：`model.pose.undo/redo`（真实可用）与 `edit.undo/redo`（仅提示“当前没有可操作的界面草稿”）；历史数据一套在服务层 `ModelTransformModule.\_PoseHistory`，另一套核心层 `HistoryManager/ChangeRecorder` 仍未接线。
2. **“这个动作能不能用”有三套定义**：能力快照（`Capability`）、GUI 点击分支（`\_show\_entry\_status` 不发命令）、直接走网关（会真正进入业务并回 `not\_connected`；legacy 动作甚至会转发到服务层报 `unknown signal kind`）。
3. **同一块有多种写入路径、原子性不一致**：STL 导入分 3 次 `block.set`（读方可看到中间态），位姿变换用 `set\_if\_version`（CAS），`MemoryWriteModule` 又是单键 `set`；而位姿历史只记录“位姿变换”这一条路径的变更，其它写入会让历史静默失效。

### 冲突总表

|ID|冲突|级别|涉及组件|一句话影响|现有测试覆盖|
|-|-|-|-|-|-|
|H1|撤销/重做双入口 + 双历史实现|高|ActionRegistry、WorkbenchController、ModelTransformModule、HistoryManager/ChangeRecorder|两个“撤销”菜单项语义不同；核心历史组件名义与实际分叉|位姿历史有测试；`edit.undo` 无测试|
|H2|动作可用性三套定义（capability / GUI 点击 / 网关提交）|高|UiShell、WorkbenchController、ModuleInteraction、ServiceManager|同一 action 三种行为；legacy 经网关提交污染服务层错误通道|能力快照有测试；GUI 点击路径无测试|
|H3|写入路径三种、原子性不同 + 位姿历史静默失效|高|StlImportModule、ModelTransformModule、MemoryWriteModule、DynamicMemoryBlock、History|读取方可见 source/pca/mesh 中间态；外部写使撤销按钮与实际能力不一致|外部版本变更仅有“失败”用例；无中间态读取用例|
|M1|资源快照双接口、双行结构|中|ResourceManager、ServiceManager、ResourceMonitorPanel|`snapshot()` 与 `diagnostics()` 字段不兼容；旧接口仍可被误用|快照链路有测试；`snapshot()` 无调用|
|M2|选中/当前块/忙碌判定多真相|中|MainWindow、WorkbenchController、ViewportWidget、ResourceMonitorPanel、ServiceManager|位姿/释放目标可能来自不同状态源；GUI 判忙与服务判忙不一致|GUI 状态无自动化覆盖|
|M3|任务表双真相 + 短任务无回收 + TaskEvent 身份恒填|中|ServiceManager、WorkbenchController、TaskPanel|面板看不到短任务；服务任务表随 display 请求增长；过期过滤形同虚设|取消/释放有测试；任务表回收无测试|
|M4|同类位姿操作两条命令/反馈路径|中|MainWindow、InputInteractor、UiOperations、WorkbenchController|拖拽失败可能只进任务面板；忙拒绝时 failed 事件与 rejected 回复双重提示|位姿链路有测试；反馈路径无 GUI 测试|
|M5|成果识别双管线（类型化 vs 旧嗅探）|中|WorkbenchController、MainWindow、ModelTransformModule|新消息忘记类型化会被旧规则误判；`model\_pose\_restore` 又添一种 dict 特例|类型化消息有测试；嗅探分支无覆盖|
|M6|单线程池混跑长任务与短读 + CPU 预算/环境变量冲突|中|ThreadProcessor、ServiceManager、main.py|长任务占满 worker 时 display/read/release 排队；`--blas-threads` 会覆盖用户 MKL/OMP 配置|CPU 预算有测试；饥饿无测试|
|M7|单一回调槽位被多消费者争用|中|ViewportAdapter、MainWindow、ViewportWidget、Display|预览模式覆盖主窗拾取回调；`bind\_plotter` 可覆盖 Qt 跨线程显示桥|无覆盖|
|M8|预览模式 legacy：能力理由码与实际回复理由码不一致|中|UiShell、Capability、CommandReply|前端按 `reason\_code` 分支会得到错误原因|测试按 `not\_connected` 断言，未覆盖 `preview\_disabled` 声称|
|L1|Button 类与 QAction 两套按钮抽象|低|Button、ActionRegistry|`Button` 全仓未装配，属历史遗留|—|
|L2|ViewportInteraction 鼠标链与 ViewportWidget 拾取双入口|低|ViewportInteraction、ViewportWidget|目前只挂 `q` 键；若补鼠标会重复处理|—|
|L3|FileImportDialog 单选取数接口已无调用方|低|FileImportDialog、MainWindow|`get\_open\_path()` 成为死接口，主窗已改多选|—|
|L4|`Display.bind\_plotter` 与保留的兼容接口|低|Display、ViewportWidget|误调用会把渲染放到非 GUI 线程（Qt 崩溃风险）|—|
|L5|crash.log 与 LoggingService/日志面板双诊断通道|低|main.py、LoggingService、LogPanel|启动异常不进入日志面板，排查需看两处|—|
|L6|破坏性操作确认策略不一致|低|WorkbenchController、UiOperations|释放有二次确认，位姿撤销/取消任务无确认|—|

\---

## 1\. 分级口径

|级别|判定标准|
|-|-|
|高|① 同一功能存在两个用户入口且行为/语义不同；② 同一事实存在两个“权威来源”，可能给出矛盾结论；③ 同一数据存在多写入路径且原子性不同，可被读取方观察到不一致|
|中|双实现/双状态/时序竞争，当前被上层兜底或串行化掩盖，特定序列或负载下暴露|
|低|遗留未装配代码、死接口、策略不一致、诊断通道重复；不会立即导致错误，但增加误用与维护成本|

**不计为冲突**（见第 5 节）：能力声明 + 服务层 busy 的双层校验；菜单与面板按钮复用同一个 `QAction`；预览模式与普通模式的有意差异；三套过期过滤（generation / pca\_request / revision）作用于不同对象。

\---

## 2\. 高严重度冲突

### H1 撤销/重做：双入口 + 双历史实现

**现象**

* 菜单里同时存在两个“撤销/重做”：

  * 新「编辑」菜单：`model.pose.undo` / `model.pose.redo`（“撤销/重做选中模型位姿”，`Ctrl+Z` / `Ctrl+Y` 或 `Ctrl+Shift+Z`）——**真实可用**。
  * 旧「路径」菜单：`edit.undo` / `edit.redo`（“撤销/重做草稿”）——点击只显示“当前没有可操作的界面草稿”。
* 历史能力也有两套：

  * 服务层 `ModelTransformModule.\_pose\_history`（`WeakKeyDictionary`，每块一个 `HistoryManager(32)`，只记录位姿步骤，仅本次会话）；
  * 核心层 `HistoryManager` + `ChangeRecorder`（设计上记录动态块全部修改），但 `DynamicMemoryManager.\_recorder = ChangeRecorder()` 从未注入 history，`DynamicMemoryManager.record\_change()` 无人调用；位姿模块只是直接 new 了 `HistoryManager` 实例，绕过了核心层统一记录。

**证据**

|位置|事实|
|-|-|
|[actions.py:25-26](../../ORTPSS-main/src/interaction/gui/actions.py#L25-L26)|`model.pose.undo/redo` 为 business 路由，新「编辑」菜单|
|[actions.py:51-53](../../ORTPSS-main/src/interaction/gui/actions.py#L51-L53)|`edit.undo/redo/discard\_draft` 仍为 local 路由，旧「路径」菜单|
|[actions.py:104](../../ORTPSS-main/src/interaction/gui/actions.py#L104)、[:123-124](../../ORTPSS-main/src/interaction/gui/actions.py#L123-L124)|`Ctrl+Z` 绑定位姿撤销；重做绑 `Ctrl+Y` + `Ctrl+Shift+Z`|
|[workbench\_controller.py:322-325](../../ORTPSS-main/src/interaction/gui/workbench_controller.py#L322-L325)|位姿撤销走 `submit(action\_id, {"block": block})`|
|[workbench\_controller.py:374-375](../../ORTPSS-main/src/interaction/gui/workbench_controller.py#L374-L375)|`edit.\*` 只提示“当前没有可操作的界面草稿”|
|[model\_transform\_module.py:55](../../ORTPSS-main/src/service/execution/one_shot_compute/model_transform_module.py#L55)、[:234](../../ORTPSS-main/src/service/execution/one_shot_compute/model_transform_module.py#L234)|服务层自建 per-block `\_PoseHistory`，独立 `HistoryManager(\_POSE\_HISTORY\_LIMIT=32)`|
|[dynamic\_memory\_manager.py:34](../../ORTPSS-main/src/core/dynamic_memory/manager/dynamic_memory_manager.py#L34)|`ChangeRecorder()` 未注入 history|
|[history\_manager.py:28](../../ORTPSS-main/src/core/dynamic_memory/history/history_manager.py#L28)|通用 `HistoryManager` 支持记录/undo/redo/查询，但查询接口无人使用|

**影响**

1. 用户/脚本文档里说“撤销”时无法确定指哪一个；位置在「路径」菜单的撤销是无效入口。
2. 核心层“历史管理器”组件名义上负责动态内存修改历史，实际只有服务层位姿模块用它做局部记录；STL 重导入、`write` 等修改不可撤销，且会使位姿历史失效。
3. 将来实现“界面草稿撤销”时，必然出现两套历史栈合并问题。

**现有缓解**：位姿撤销按钮的 tooltip 写明“本次会话，每个模型最多 32 步”；测试覆盖了位姿历史循环、外部版本失效、取消保留历史（[test\_live\_operations.py:171](../../ORTPSS-main/tests/gui/test_live_operations.py#L171)、[:226](../../ORTPSS-main/tests/gui/test_live_operations.py#L226)、[:250](../../ORTPSS-main/tests/gui/test_live_operations.py#L250)）。

**建议**

* 统一命名与入口：要么删除 `edit.undo/redo`，要么明确改成“界面草稿撤销”并给出真实实现；
* 把位姿步骤写入核心 `ChangeRecorder/HistoryManager`（由 `DynamicMemoryManager` 统一记录），服务层只查询，不再自建历史；
* 若短期不合并，至少在动作表/能力表/菜单中显式标注两套历史的作用域。

\---

### H2 动作可用性：能力快照、GUI 点击、网关提交三套定义

**现象**

同一个 `action\_id` 在不同入口下行为不同：

|入口|34 个空壳 business 动作|4 个 legacy 动作|
|-|-|-|
|能力快照 `workbench.capabilities`|`available=False / not\_connected`|普通模式 `available=True`（但不注册业务 handler）|
|GUI 点击|不发命令，直接弹“尚未接入”对话框|真实执行（STL/资源监控/三维球/编辑 PCA）|
|直接 `CommandGateway.send` / 测试|进入业务 handler，返回 `CommandReply(not\_connected)`|无 handler → `ModuleInteraction` 转发服务层 → `unknown signal kind` 错误，且**不产生 CommandReply**|

**证据**

|位置|事实|
|-|-|
|[ui\_shell.py:73-85](../../ORTPSS-main/src/business/modules/ui_shell.py#L73-L85)|只有 `connected\_handlers` 里的动作注册真实 handler；legacy 普通模式只声明 `available=True`，不注册 handler|
|[workbench\_controller.py:321-377](../../ORTPSS-main/src/interaction/gui/workbench_controller.py#L321-L377)|`dispatch` 对未特化动作直接 `\_show\_entry\_status`，**不调用 submit**|
|[module\_interaction.py:67-97](../../ORTPSS-main/src/business/scheduler/module_interaction.py#L67-L97)|未命中 handler 的信号被转发到 `ServiceScheduler`；`kind=="cancel"` 特判|
|[service\_manager.py:252-257](../../ORTPSS-main/src/service/service_manager.py#L252-L257)|未知 kind → `\_report\_error(ValueError)` 并返回 False（走错误回调，不是 CommandReply）|
|[test\_workbench\_boundary.py:31-43](../../ORTPSS-main/tests/gui/test_workbench_boundary.py#L31-L43)|测试直接 `gateway.send` 未接入动作，断言收到 `not\_connected` 回复、服务层未被调用|

**影响**

1. 能力表不能作为“该动作是否可执行”的唯一依据；GUI 点击与程序化提交的语义分叉。
2. legacy 动作若被脚本/测试经网关调用，会在服务层产生 `unknown signal kind` 错误记录（污染错误回调），且调用方收不到任何回复，容易误判为“命令丢失”。
3. 后续把空壳动作接上真实 handler 时，`dispatch` 的 else 分支仍在，用户仍只会看到弹窗——接入方必须同时改 dispatch 或改统一路由。

**建议**

* 统一规则：非 local 动作一律 `submit()`，由业务 handler/capability 决定回复；`dispatch` 只保留 local 分支。
* 对 legacy 动作在业务层显式注册“不可通过命令提交”的拒绝 handler；或在 `register\_ui\_handlers` 中区分“GUI 直连动作”和“命令动作”。
* 文档/菜单状态使用服务端能力快照作为唯一可用性来源，GUI 不再自行决定是否提交。

\---

### H3 写入路径三种、原子性不同，位姿历史静默失效

**现象**

同一动态内存块至少有三条写入路径，版本/锁/原子性语义不同：

|路径|写法|原子性|历史记录|
|-|-|-|-|
|STL 导入|`block.set("source")`、`set("pca")`、`set("mesh")` 分 3 次|**非原子**：每次单独加锁、版本 +1；读方可看到 3 个中间状态|不记录|
|位姿变换|`block.set\_if\_version(version, {"pca","mesh"})`|在块锁内校验版本后连续写两键（相对原子）|记录（可逆矩阵）|
|内存写模块|`block.set(path, value)`（`MemoryWriteModule.write`）|单键原子|不记录|

**证据**

|位置|事实|
|-|-|
|[stl\_import\_module.py:180-182](../../ORTPSS-main/src/service/execution/one_shot_compute/stl_import_module.py#L180-L182)|导入作业依次写 source / pca / mesh|
|[model\_transform\_module.py:220](../../ORTPSS-main/src/service/execution/one_shot_compute/model_transform_module.py#L220)|位姿变换用 `set\_if\_version` 双键写入|
|[dynamic\_memory\_block.py:112-128](../../ORTPSS-main/src/core/dynamic_memory/block/dynamic_memory_block.py#L112-L128)|`set` 单键 + 版本自增；`set\_if\_version` 版本不匹配返回 None|
|[memory\_write\_module.py:67-77](../../ORTPSS-main/src/service/memory_access/memory_write_module.py#L67-L77)|写入模块单键 `block.set`|
|[resource\_manager.py:166-183](../../ORTPSS-main/src/service/memory_access/resource_manager/resource_manager.py#L166-L183)|诊断快照逐字段读取（version/tags/source/pca），**可能在 STL 三次写入之间读取**，得到 source 新、pca/mesh 旧的行|
|[model\_transform\_module.py:57-63](../../ORTPSS-main/src/service/execution/one_shot_compute/model_transform_module.py#L57-L63)、[:186-195](../../ORTPSS-main/src/service/execution/one_shot_compute/model_transform_module.py#L186-L195)|历史按块版本绑定，版本不匹配即丢弃历史并报“位姿历史已失效或为空”|
|[test\_live\_operations.py:226-247](../../ORTPSS-main/tests/gui/test_live_operations.py#L226-L247)|仅覆盖“外部 `block.set` 后 undo 失败”，未覆盖读取方看到中间态|

**影响**

1. 资源监控面板/读取请求可能在 STL 写入过程中读到字段不一致的行（`version` 已递增、但 `mesh` 还是旧值或不存在）。
2. 任何非位姿写入（重导入同块、`write` kind、未来新模块）都会静默作废位姿历史；GUI 缓存是否刷新取决于是否收到新的任务事件。
3. 三种写入路径对许可、异常、版本的处理各不相同，新模块容易选错路径。

**建议**

* 引入统一“事务写”接口（基于 `set\_if\_version` 的多键批量写），STL 导入与内存写模块全部改走该接口；
* 由块在写入时发出“版本变更/标签变更”事件，历史模块与 GUI 订阅，而非各自轮询版本；
* 明确“哪些写入可撤销”：要么全部进历史，要么文档声明只有位姿可撤销，并在 UI 上区分。

\---

## 3\. 中严重度冲突

### M1 资源快照双接口、双行结构

|接口|结构|读取方式|使用方|
|-|-|-|-|
|`snapshot()`|`{block, version, closed, items: \[(path, value)]}`|逐标签经 Monitor → MemoryRead（同步等待，timeout=1s）|**当前无调用方**|
|`diagnostics()`|`{block, version, closed, source, pca, has\_model, tags}`|直读块字段，不读 mesh、不等线程池|GUI 资源面板（经 `ServiceManager` 附加 `busy`）|

证据：[resource\_manager.py:116-157](../../ORTPSS-main/src/service/memory_access/resource_manager/resource_manager.py#L116-L157)、[:159-183](../../ORTPSS-main/src/service/memory_access/resource_manager/resource_manager.py#L159-L183)、[service\_manager.py:590-597](../../ORTPSS-main/src/service/service_manager.py#L590-L597)。

**影响**：同一“资源快照”概念两个 schema；`snapshot().items` 里含 mesh 等运行期对象，若被直接塞进 `ResourceSnapshot`，`\_validate\_plain` 会抛 `ValueError`（[ui\_messages.py:102-107](../../ORTPSS-main/src/core/contracts/ui_messages.py#L102-L107)）。当前靠“没人调用 snapshot”避免事故，属于定时炸弹式死接口。

**建议**：删除 `snapshot()`，或改名 `legacy\_snapshot()` 并标注不可用于 GUI；统一以 `diagnostics()` 为唯一行结构。

\---

### M2 选中/当前块/忙碌判定多真相

当前“选中的模型/块”分散在至少 5 处：

|持有者|字段|用途|
|-|-|-|
|MainWindow|`\_current\_block`|位姿变换目标块、PCA 请求、释放清理判断|
|WorkbenchController|`state.selected\_id`（`live:<block>`）|位姿撤销可用性、释放目标、树/属性同步|
|ViewportWidget|`\_selected\_source` / `\_selected\_block`|包围盒高亮、拾取身份|
|ResourceMonitorPanel|`\_selected\_id`|释放按钮触发目标|
|ProjectTreePanel / QTreeWidget|当前项|选中展示|

“忙碌”也有两套判据：

* 服务层 `\_block\_busy`：`\_releasing` 集合 + `\_tasks` 中同块活动任务（[service\_manager.py:329-333](../../ORTPSS-main/src/service/service_manager.py#L329-L333)）；
* GUI `\_block\_has\_active\_task`：GUI 从 `TaskEvent` 维护的 `\_active\_block\_tasks` + pending 中的 release 命令（[workbench\_controller.py:252-256](../../ORTPSS-main/src/interaction/gui/workbench_controller.py#L252-L256)）。

**影响**：主窗与控制器之间靠 `\_set\_selection` 单一入口同步，当前正常路径一致；但任何新入口（脚本调用、面板直选、未来新面板）只更新其中一处，就会出现“按钮可用但提交到错误块”或“按钮灰但服务允许”。GUI 判忙缺少 `\_releasing` 与“非 GUI 提交的任务”，服务判忙缺少 GUI 尚未提交的 pending，两者天然可能不一致。

**建议**：以 `WorkbenchController.state` 作为唯一真相，视图组件只读；提供 `select\_block(block)` 唯一写入口；忙碌状态改由服务层查询/推送。

\---

### M3 任务表双真相 + 短任务无回收 + TaskEvent 身份恒填

|真相源|内容|生命周期|
|-|-|-|
|服务层 `\_tasks`|所有 kind 的任务（含 display/read/write/allocate 等短任务）|只增不删|
|GUI `\_live\_tasks`|仅从 `TaskEvent` 来的长任务（stl\_import/model\_transform/pose）|保留到会话结束|

证据：[service\_manager.py:267-279](../../ORTPSS-main/src/service/service_manager.py#L267-L279)（短任务也登记）、[:311-323](../../ORTPSS-main/src/service/service_manager.py#L311-L323)（TaskEvent 仅长任务产生，`request\_id=task\_id / ui\_generation=0 / project\_id=None`）、[workbench\_controller.py:152-197](../../ORTPSS-main/src/interaction/gui/workbench_controller.py#L152-L197)。

**影响**：

* 任务面板看不到 `display`（PCA 读取）、`read`、`write`、`allocate` 等任务，而服务层任务表里它们持续累积；每次 PCA 请求都会新增一条记录，长时间运行后 `task\_count` 只增不减。
* `TaskEvent.ui\_generation/project\_id` 恒为 0/None，控制器却按它们过滤（[workbench\_controller.py:153-157](../../ORTPSS-main/src/interaction/gui/workbench_controller.py#L153-L157)），过滤在普通模式下永远通过，无法隔离多工程/多代次。
* 取消/详情按 `task\_id`，命令待回复按 `request\_id`，两套 ID 仅在长任务里恰好相等，边界依赖脆弱。

**建议**：短任务不进入任务表（或单独统计并回收）；`TaskEvent` 携带真实 `request\_id/project\_id/generation`；GUI 与服务端任务生命周期对齐。

\---

### M4 同类位姿操作两条命令/反馈路径

|操作|下行|回复/反馈|
|-|-|-|
|拖拽/数值编辑|`MainWindow.\_apply\_model\_transform` → `InputInteractor.handle\_model\_transform`（**绕过 CommandGateway**）|无 CommandReply；失败只出现在 `TaskEvent(failed)`，而控制器只对 `model.pose.\*` 显示终态消息（[workbench\_controller.py:180-186](../../ORTPSS-main/src/interaction/gui/workbench_controller.py#L180-L186)），拖拽失败可能只剩状态栏“位姿应用中…”|
|撤销/重做|`WorkbenchController.submit("model.pose.\*")` → 网关 → `UiOperations.pose\_history`|`CommandReply(accepted/rejected)` + `TaskEvent`；忙时两路都会发消息（failed 事件 + rejected 回复），出现双重提示|

另外，位姿撤销/重做在“块忙”时会被服务层拒绝，此时会同时产生 **`TaskEvent(failed)`** 与 **`CommandReply(rejected)`** 两条消息：控制器先按 `TaskEvent` 显示“位姿历史操作失败”，随后按回复显示“无法提交模型位姿历史操作。”（[workbench\_controller.py:180-186](../../ORTPSS-main/src/interaction/gui/workbench_controller.py#L180-L186)、[ui\_operations.py:48-60](../../ORTPSS-main/src/business/modules/ui_operations.py#L48-L60)），属于同一失败的双重提示。

**建议**：拖拽/数值编辑也统一走 `submit("model.transform")`（或补 `CommandReply` 包装）；忙拒绝只保留一条用户可见提示（或让控制器在收到对应 `TaskEvent` 时合并回复消息）。

\---

### M5 成果识别双管线（类型化 vs 旧嗅探）

`MainWindow.\_on\_display\_gui` 先交给 `WorkbenchController.handle\_result`（识别 `CommandReply/TaskEvent/ResourceSnapshot`），返回 False 再进入 `\_handle\_legacy\_result`（[main\_window.py:557-638](../../ORTPSS-main/src/interaction/gui/main_window.py#L557-L638)）。旧管线按“形状”识别：

* `message\_type == "model\_pca"` → PCA；
* `message\_type == "model\_pose\_restore"` → 先取 `mesh` 再渲染（新增特例）；
* 任意含 `axes` + `center` 的 dict → 当作 PCA；
* trimesh / pyvista 网格 → 渲染；
* 其它 → 状态栏文本。

**影响**：任何新成果只要忘记包成 typed message，就会被旧嗅探按字段猜；反过来，若 typed payload 恰好被控制器丢弃（如 request\_id 不匹配），旧嗅探也不会接手（控制器返回 True），消息静默消失。`model\_pose\_restore` 是第三个 dict 特例，说明特例还在增加。

**建议**：为 legacy 管线加白名单（只接受已知 3 种 shape），新消息一律 typed；逐步把 `model\_pca`/`model\_pose\_restore` 也升级为 dataclass。

\---

### M6 单线程池混跑长任务与短读 + CPU 预算/环境变量冲突

* `ThreadProcessor` 只有一个池，长任务（STL 导入、位姿/撤销，可能持续数秒）与短任务（display 取数、read、资源释放、许可）共用；`max\_workers` 现默认等于进程可用 CPU 数（[thread\_processor.py:34](../../ORTPSS-main/src/service/execution/thread_processor.py#L34)）。
* `main.py` 新增 `--workers` / `--blas-threads`，并在导入 NumPy/VTK 前写 `OPENBLAS\_NUM\_THREADS`、`MKL\_NUM\_THREADS`、`BLIS\_NUM\_THREADS`、`OMP\_NUM\_THREADS`、`VTK\_SMP\_MAX\_THREADS`（[main.py:248-274](../../ORTPSS-main/src/main.py#L248-L274)、[:286-288](../../ORTPSS-main/src/main.py#L286-L288)）；`--blas-threads` 会**强制覆盖**用户已有的 MKL/OMP 设置（仅在未指定时用 `setdefault`）。

**影响**：

* 多个长任务同时运行时，`display`/`read`/`resource\_release` 可能排在其后，PCA 刷新、释放确认延迟；资源监控面板的请求本身走节流线程但 `diagnostics` 不读线程池，所以快照不受影响，读取类仍受影响。
* 用户环境中的 BLAS 线程配置与 `--workers`/`--blas-threads` 叠加，CPU 预算可能超配或与本机预期不符；VTK SMP 后端被切到 STDThread，与 Qt 渲染线程的关系缺少验证。

**建议**：长短任务分池（或至少给释放/撤销/读取优先级）；预算配置优先读取用户显式环境变量并在日志中打印最终生效值；对 VTK 多线程后端做回归。

\---

### M7 单一回调槽位被多消费者争用

|槽位|写入点|争用|
|-|-|-|
|`ViewportWidget.set\_pick\_callback`|MainWindow 设置 `\_on\_model\_picked`；随后 `WorkbenchController` 构造 `ViewportAdapter` 时，**preview 模式**再设置为 `\_picked`（覆盖）|同一槽位只能有一个消费者；普通模式不覆盖，预览模式静默替换主窗回调|
|`Display.set\_sink`|MainWindow 设置 `\_forward\_display`；`Display.bind\_plotter` 也可设置渲染 sink（当前无调用）|若调用 `bind\_plotter` 会覆盖 Qt 跨线程桥，后台线程直接操作 plotter，存在 Qt 线程崩溃风险|

证据：[main\_window.py:134](../../ORTPSS-main/src/interaction/gui/main_window.py#L134)、[workbench\_controller.py:57-61](../../ORTPSS-main/src/interaction/gui/workbench_controller.py#L57-L61)、[viewport\_adapter.py:14-23](../../ORTPSS-main/src/interaction/gui/viewport_adapter.py#L14-L23)、[display.py:30-33](../../ORTPSS-main/src/interaction/output/display.py#L30-L33)、[:60-69](../../ORTPSS-main/src/interaction/output/display.py#L60-L69)。

**建议**：拾取改为多播/委托（adapter 可选择转发给原回调）；删除或禁用 `bind\_plotter`（或在文档中标为危险 API）。

\---

### M8 预览模式 legacy：能力理由码与实际回复理由码不一致

* 能力快照：legacy 动作在预览模式声明 `reason\_code="preview\_disabled"`、消息“该功能仅在普通模式可用。”（[ui\_shell.py:80-83](../../ORTPSS-main/src/business/modules/ui_shell.py#L80-L83)）。
* 实际回复：注册的 `UnavailableFeatureHandler` 统一返回 `status="not\_connected"`、`reason\_code="not\_connected"`（[ui\_shell.py:46-55](../../ORTPSS-main/src/business/modules/ui_shell.py#L46-L55)）。

**影响**：任何按 `reason\_code` 做分支的调用方（包括未来前端）会显示错误原因；现有测试按 `not\_connected` 断言（[test\_live\_operations.py:128-141](../../ORTPSS-main/tests/gui/test_live_operations.py#L128-L141)），等于把不一致固化。

**建议**：`UnavailableFeatureHandler` 支持传入 `status/reason\_code`，预览 legacy 用 `reason\_code="preview\_disabled"`；或统一能力声明改回 `not\_connected`。

\---

## 4\. 低严重度 / 遗留重复接口

|ID|对象|现状|风险/建议|
|-|-|-|-|
|L1|`Button` vs `QAction`|`Button` 类存在但全仓无实例化；GUI 全部走 `QAction`（[button.py](../../ORTPSS-main/src/interaction/input/button.py)）|两套按钮抽象；删除或明确保留为“未来非 Qt 入口”|
|L2|`ViewportInteraction` 鼠标方法 vs `ViewportWidget` 拾取|仅 `bind\_plotter` + `q` 键挂接；鼠标回调未接线|若补线会与 Widget 拾取重复；接前先定义唯一入口|
|L3|`FileImportDialog.get\_open\_path()`|主窗已改用 `get\_open\_paths()` 多选（[main\_window.py:537-546](../../ORTPSS-main/src/interaction/gui/main_window.py#L537-L546)），单选接口无调用|删除或标注 deprecated|
|L4|`Display.bind\_plotter()`、`ViewportWidget.highlight\_result/current\_source/add\_axes...` 等|保留接口，无当前调用方|与 M7 同源；建议统一清理|
|L5|`crash.log` vs `LoggingService`/日志面板|启动异常写 `crash.log`；运行日志走日志服务，异常细节不进面板|排查需看两处；建议启动异常也写入日志服务|
|L6|破坏性操作确认|释放资源有二次确认；位姿撤销/重做、取消任务无确认|撤销是高频操作可无确认，但应在文档/提示中明确可重复执行；保持策略一致即可|

补充一处**参数死引用**：`ViewportWidget.\_\_init\_\_` 新增 `log\_service` 参数，但 `MainWindow` 构造时未传入（[viewport\_widget.py:111-120](../../ORTPSS-main/src/interaction/gui/viewport_widget.py#L111-L120) vs [main\_window.py:92](../../ORTPSS-main/src/interaction/gui/main_window.py#L92)），渲染后端不可用时无法记录日志。归入 L 类。

\---

## 5\. 不是冲突、但容易被误判为冲突的设计

|设计|为什么合理|
|-|-|
|能力声明 + 服务层 `\_block\_busy`/许可的双层校验|防御性冗余：GUI 禁用是体验优化，服务层拒绝是正确性保证|
|菜单 `resource.release` 与资源面板释放按钮复用同一个 `QAction`|同一命令两入口，不是两套实现|
|预览模式与普通模式的差异（source=sample、legacy 禁用、资源面板不接请求）|明确的产品边界，且由测试固化|
|`generation` / `pca\_request` / `resource revision` 三套过期过滤|分别作用于场景、PCA 请求、资源快照，作用域不同；只是新增消息时要自己选一种，属认知成本|
|拖拽中直接 `plotter.render()`，其余改动走 `render()` 合并帧|拖拽需要逐事件反馈，其余需要合并；两种策略有明确边界（[viewport\_widget.py:795](../../ORTPSS-main/src/interaction/gui/viewport_widget.py#L795)、[:1074-1087](../../ORTPSS-main/src/interaction/gui/viewport_widget.py#L1074-L1087)）|
|STL `file\_open` 低频直通，其他文件类型仍走节流|为修复“同轮 flush 覆盖”而做的有意区分；不是两套导入实现|
|撤销历史 32 步上限 vs 核心 `HistoryManager` 可配置上限|两者是不同层级的限制，但应在合并历史时统一（见 H1）|

\---

## 6\. 根因归纳与修复优先级

### 6.1 根因

1. **演进式叠加未退役旧路径**：GUI 命令层建立后，旧的“主窗直连 + 旧成果嗅探 + 本地动作桩”仍在，导致同一功能多入口（H1/H2/M4/M5）。
2. **双真相**：GUI 为性能/响应缓存状态（选中、忙碌、历史可用性），服务层另有权威状态，缺少同步事件（M2/M3/M4）。
3. **写入 API 不统一**：块层同时暴露 `set`/`set\_if\_version`，各模块各选其一（H3）。
4. **单槽位 API 与多消费者**：`Display.set\_sink`、视口拾取回调都是单槽设计（M7）。
5. **身份体系两套**：`request\_id`（命令）与 `task\_id`（服务）、`source`（文件名）与 `block`（块名），在长任务里恰好对齐，掩盖了边界问题（M3）。

### 6.2 优先级建议

|优先级|动作|验收标准|
|-|-|-|
|P0|统一撤销入口与命名；删除或实现 `edit.undo/redo`；把位姿历史接入核心历史|菜单中只剩一个“撤销位姿”；`edit.\*` 要么删除要么有真实草稿撤销；`HistoryManager` 有真实调用方|
|P0|统一非 local 动作下发路径：`dispatch` 只处理 local，其余一律 `submit`；legacy 显式拒绝网关提交|脚本提交任意 action 都能得到唯一、确定的 `CommandReply`；服务层不再出现 `unknown signal kind`|
|P0|统一事务写接口（`set\_if\_version` 批量），STL 导入/写入模块改造；快照读取加版本一致性校验|资源快照不会出现 source/pca/mesh 混代；STL 导入完成前后的快照行版本一致|
|P1|删除 `ResourceManager.snapshot()` 或标记 legacy；统一快照 schema|只有 `diagnostics()` 一个快照入口|
|P1|服务层提供“块忙/历史可用”权威查询；GUI 缓存改为事件驱动刷新|按钮状态与服务拒绝原因一致；外部写后撤销按钮立即变灰|
|P1|任务生命周期对齐：短任务不登记/可回收；`TaskEvent` 带真实身份|长运行后 `task\_count` 不随 display 请求增长；任务事件可按工程/代次隔离|
|P1|拖拽/数值编辑也走命令层（或补回复），统一错误提示|拖拽失败在状态栏/任务面板均可见且只有一处主提示|
|P2|清理 Button/ViewportInteraction 鼠标链/单选对话框/bind\_plotter 等遗留接口|无未装配、无死接口|
|P2|线程池分池或优先级；预算配置打印最终生效值|长任务不再饿死释放/PCA 读取|

\---

## 7\. 复现与验证建议

> 本次未运行程序（环境 shell 不可用）。以下为静态推演的可复现路径，供后续实测。

|冲突|手工/脚本复现思路|建议补充的自动测试|
|-|-|-|
|H1|打开「编辑 → 撤销选中模型位姿」执行一次平移后撤销；再点「路径 → 撤销草稿」对比行为|断言两个 action 的语义/提示不同，或统一后断言只有一个撤销入口|
|H2|用 `CommandGateway` 直接发送 `export.execute` 与 `import.workpiece`，观察前者的 `not\_connected` 回复与后者的服务层错误/无回复|参数化所有 `ACTION\_SPECS`：GUI 点击语义与网关提交语义一致|
|H3|导入较大 STL 的同时周期拉资源快照，检查是否出现 `source` 已更新而 `pca/mesh` 为旧值的行；导入后立即 undo|快照行内版本一致性断言；STL 导入后 history\_flags 为 False|
|M1|直接调用 `ResourceManager.snapshot()` 并与 `diagnostics()` 对比|若保留 snapshot，断言两 schema 差异已文档化|
|M2|选中块 A 后从资源面板选中块 B，立即点撤销/释放，检查提交的 block|GUI 级测试：唯一选中写入口；按钮目标 == 服务收到的 block|
|M3|反复点击三维球/切换选中触发 PCA `display` 请求，检查 `svc.task\_count()` 增长；检查任务面板|短任务不进入任务表；任务数有界|
|M4|拖拽产生非法矩阵/在块忙时撤销，观察状态栏、任务面板、弹窗提示|同类操作反馈一致；忙拒绝只有一条主提示|
|M5|构造含 `axes/center` 的 `CommandReply.payload` 或未知 dict，验证被哪条管线处理|legacy 白名单测试；未知 dict 只显示状态栏文本|
|M8|预览模式直接提交 `import.workpiece`，对比 capability 的 reason\_code 与回复的 reason\_code|断言两者一致（或明确文档化例外）|

现有测试能覆盖的部分：位姿撤销/重做与历史失效（[test\_live\_operations.py:171-300](../../ORTPSS-main/tests/gui/test_live_operations.py#L171-L300)）、能力快照与动作目录（[test\_workbench\_boundary.py](../../ORTPSS-main/tests/gui/test_workbench_boundary.py)）、CPU 预算与批量导入 ID（[test\_parallel\_runtime.py](../../ORTPSS-main/tests/test_parallel_runtime.py)）。**GUI 点击路径、选中同步、任务回收、legacy 嗅探分支均无自动化覆盖**，这也是上述冲突未被测试暴露的原因。

\---

## 附录 A. 本次基线变化（影响冲突判读）

|变化|位置|对冲突分析的影响|
|-|-|-|
|位姿撤销/重做（新动作、新历史）|`ui\_messages.py`、`actions.py`、`ui\_operations.py`、`workbench\_controller.py`、`main\_window.py`、`model\_transform\_module.py`、`history\_manager.py`、`dynamic\_memory\_block.py`、`service\_manager.py`|引入 H1/M4；使旧文档“HistoryManager 未装配”失效；动作数 61→63、菜单 12→13|
|CPU/线程预算与 CLI 参数|新增 `core/runtime\_cpu.py`；`thread\_processor.py`、`main.py`|引入 M6；模块总数 51→52|
|渲染合并（`auto\_update=False` + 0ms 单次定时器）|`viewport\_widget.py`、`viewport\_adapter.py`|新增“两套渲染触发”边界（第 5 节），本身不是冲突|
|STL 多选导入 + 唯一 task\_id|`main\_window.py`、`input\_interactor.py`|缓解旧“批量导入覆盖”冲突；但多文件同块 busy 仍可能部分失败|
|PCA 协方差显式计算|`pca\_lib.py`|数值路径变化，与冲突无关，但影响历史/PCA 断言|
|新测试|`tests/test\_parallel\_runtime.py`、`tests/gui/test\_live\_operations.py` 扩展|覆盖位姿历史与 CPU 预算，未覆盖 GUI 入口与状态同步|

**过期文档**：`ORTPSS\_GUI接口暴露清单.md`（61 动作/51 组件）、`ORTPSS\_接手开发指南\_2026-11-09.md`（附录 A 51 组件、HistoryManager 未装配）、`ORTPSS\_架构组件差异对比.md`（51 组件、无位姿历史）需按本次基线修订。

\---

## 附录 B. 证据索引

|主题|关键文件:行号|
|-|-|
|动作目录 / 撤销双入口|`src/interaction/gui/actions.py:25-26,51-53,104,123-124`；`src/interaction/gui/main\_window.ui:84,87`|
|控制器命令/结果/历史缓存|`src/interaction/gui/workbench\_controller.py:51-56,96-101,103-150,152-197,217-225,239-267,280-299,321-377`|
|主窗选中/反馈/嗅探/导入|`src/interaction/gui/main\_window.py:134,151,219,317-330,365-388,480-488,537-546,557-638`|
|视口回调/渲染|`src/interaction/gui/viewport\_widget.py:111-120,151-153,300-328,363-368,795,816,1074-1087`；`src/interaction/gui/viewport\_adapter.py:14-23`|
|业务能力/路由|`src/business/modules/ui\_shell.py:34-55,58-100`；`src/business/scheduler/module\_interaction.py:67-97`；`src/business/modules/ui\_operations.py:10-66`|
|服务任务/历史/写入|`src/service/service\_manager.py:44-52,252-279,311-323,329-368,400-419,425-443,590-656`；`src/service/execution/one\_shot\_compute/model\_transform\_module.py:55-73,186-249`；`src/service/execution/one\_shot\_compute/stl\_import\_module.py:176-189`；`src/service/memory\_access/memory\_write\_module.py:51-89`|
|资源快照双接口|`src/service/memory\_access/resource\_manager/resource\_manager.py:116-183`|
|契约校验|`src/core/contracts/ui\_messages.py:12-14,102-107,130-147`|
|历史/块/管理器|`src/core/dynamic\_memory/history/history\_manager.py:28-166`；`src/core/dynamic\_memory/block/dynamic\_memory\_block.py:112-128`；`src/core/dynamic\_memory/manager/dynamic\_memory\_manager.py:34`；`src/core/dynamic\_memory/manager/change\_recorder/change\_recorder.py:14-20`|
|显示单槽位|`src/interaction/output/display.py:30-33,45-54,60-69`|
|线程/预算|`src/service/execution/thread\_processor.py:34`；`src/core/runtime\_cpu.py`；`src/main.py:248-288`|
|测试|`tests/gui/test\_live\_operations.py:128-300`；`tests/gui/test\_workbench\_boundary.py`；`tests/test\_parallel\_runtime.py`|

> 本文为静态分析结论；具体冲突是否在运行期出现，取决于操作序列、线程时序与负载。建议按第 7 节复现路径逐项实测后，再决定修复顺序。

