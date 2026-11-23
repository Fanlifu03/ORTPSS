# ORTPSS 功能回归测试

在项目根目录使用 Python 3.11 的 ORTPSS 应用环境。测试还需要 `pytest`，图层用例依赖 PyVista 和 VTK。

```powershell
conda activate robot_sim
python -m pip install pytest
python -m pytest tests -q
```

## 全精度 STL 视口交互

普通工作台显示导入的完整 STL 网格。发布验收期间默认用「工程资源」列表选模。在 Windows 桌面会话中可临时开启松手时的 prop 拾取，并在原生 Qt/QVTK 窗口复测高 DPI、遮挡和事件分发。

```powershell
$env:QT_QPA_PLATFORM = 'windows'
$env:QT_SCALE_FACTOR = '1.5'
python -m pytest tests/gui/test_viewport_interaction.py -q
$env:ORTPSS_RELEASE_PROP_PICKING = '1'
python src/main.py
```

## 启动独立样例预览

运行 `python src/main.py --ui-preview` 打开隔离的样例场景预览。程序自动读取 [ORTPSS-PREVIEW-001.json](data/fixed_id/ORTPSS-PREVIEW-001.json)，在独立窗口显示基材、涂层和路径三层。

预览窗口中的「预览 → 设置测试数据目录…」可选择另一目录，保存目录并立刻读取同名文件。可将上面的 JSON 复制到自备目录后修改样例。「载入样例场景」会重新读取磁盘，适合检查修改后的文件。文件缺失或格式错误时，状态栏显示文件路径和原因，仍可重选目录。预览读取的是场景 JSON，下面两份 STL 用于真实导入链路的 pytest 回归。

## 从指定目录读取固定 ID 的 STL

完整测试默认使用 [tests/data/fixed_id](data/fixed_id) 中的 `ORTPSS-001.stl` 和 `ORTPSS-002.stl`。自备目录时，将两份可正常导入的 STL 放到同一级目录，使用这两个文件名。测试按固定 ID 读取并验证导入任务、网格和 PCA，目录里可以同时存放其他文件。

```powershell
# 本次运行使用指定目录。带空格的路径使用引号。
python -m pytest tests -q --fixed-id-dir 'D:\测试数据\工件 A'

# 当前 PowerShell 会话持续使用指定目录。
$env:ORTPSS_FIXED_ID_DIR = 'D:\测试数据\工件 A'
python -m pytest tests -q
Remove-Item Env:ORTPSS_FIXED_ID_DIR

# 从项目根目录使用相对路径，只复测路径配置和导入。
python -m pytest tests/test_suite_data.py tests/gui/test_functional_workflows.py -q --fixed-id-dir '.\tests\data\fixed_id'
```

目录选择顺序为 `--fixed-id-dir`、`ORTPSS_FIXED_ID_DIR`、项目自带样例。相对路径以启动 pytest 的目录为基准。目录无效或固定 ID 文件缺失时，相关测试会报告对应路径及所需文件名。

## 覆盖范围

| 功能 | 验证内容 |
| --- | --- |
| STL 导入、重导入和资源 | 多选入口、取消文件选择、两个固定 ID 的真实导入、同名不同目录、重导入替换、并行解析、动态内存、PCA、监控快照和模型释放 |
| 模型位姿 | 平移/旋转提交、撤销重做、模型间隔离、版本冲突、取消、历史上限、简化网格与完整网格一致性 |
| 分图层显示 | 基材、涂层及其缺陷和修复区域、孔洞轮廓、路径块的独立显隐和透明度，图层恢复及场景清空。普通视口另测模型、选择包围盒、独立 PCA 渲染层及七个手柄 |
| 任务与日志 | 排队和运行中取消、终态、忙资源拒绝、日志筛选与解除订阅 |
| 服务能力 | 单次计算、配置下发、仿真调度的手动步进与周期启停、通信回调、JSON 读写 |
| 缺陷贴面 | 独立点位真值、曲面轮廓加密、最近正向命中、轮廓缺口、版本竞争、取消和叠加替换 |
| 预览与未接入的入口 | 固定场景、只读路径点表、切空与恢复、过期回复、普通和预览模式的能力清单。未接入的业务命令返回 `not_connected`，并且无服务调度或文件写入 |

单独复测分图层行为：

```powershell
python -m pytest tests/gui/test_display_layers.py -q
```

图层断言使用 Qt 控件与 VTK 对象状态。检查实际屏幕渲染、普通/预览窗口、相机、PCA 叠层及窗口关闭时，在 Windows 桌面会话运行项目已有的[原生 GUI 回归脚本](../docs/interaction_tests/perf-results/ortpss-perf-20261112-round3/regression/gui_regression.py)。以下命令把结果保存到新的临时目录。

```powershell
$env:ORTPSS_REPO = (Get-Location).Path
$runDir = Join-Path $env:TEMP ('ortpss-gui-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $runDir | Out-Null
Copy-Item 'docs/interaction_tests/perf-results/ortpss-perf-20261112-round3/regression/gui_regression.py' $runDir
python (Join-Path $runDir 'gui_regression.py')
```

原生脚本使用自己生成的六份 STL，输出 `gui_regression.json`、日志和截图，并使用应用的窗口布局设置。实际鼠标拖动 PCA 的轴箭头、旋转环和中心球，Esc 回滚拖动，删除确认框的取消/确认，以及不同 DPI 下的布局，仍需桌面人工检查。性能有独立的[部署机测试手册](../docs/interaction_tests/GPT/ORTPSS_部署机性能测试执行手册.md)。

## 缺陷点与轮廓线贴面

在普通模式下从「导入 → 导入 STL」打开 `tests/fixtures/surface_projection` 里的 `plane.stl` 或 `cylinder.stl`。在工程资源中选择该工件，再从「导入 → 缺陷贴面」载入对应的合成样例。也可以从「导入 → 导入缺陷数据」直接选择 `scene.json` 或 `cylinder_scene.json`。

照片像素以原图左上像素中心为原点，表格行序决定轮廓顶点顺序。轮廓通过标注 ID 和环 ID 分组，环角色填 `outer` 或 `inner`，闭合填 `true` 或 `false`。相机使用针孔模型。`distortion_model` 为 `none` 表示图像已校正或无畸变，为 `brown_conrady` 表示标注来自原始畸变像素。`K` 和 `T_camera_from_workpiece` 可编辑为 JSON 矩阵。工作台用清单中的 STL 路径和网格版本校验场景绑定。内置样例使用首次导入的版本 1。若已变换或覆盖导入，可释放模型后重新导入对应的原始 STL，或载入为当前网格准备的场景与外参。

Brown–Conrady 系数使用 OpenCV 顺序。4 项为 `k1, k2, p1, p2`，5 项再加 `k3`，8 项再加分母径向项 `k4, k5, k6`。在场景的 `camera` 对象中填写畸变相关字段。

```json
{
  "model": "pinhole",
  "distortion_model": "brown_conrady",
  "distortion_coefficients": [0.12, -0.03, 0.004, -0.002, 0.01]
}
```

系数应来自与该图像尺寸、`K` 和图像/标注坐标系相匹配的实际标定。系数必须是有限数值的扁平数组。旧键 `distortion` 可代替 `distortion_coefficients`，两键同时提供时必须一致。模型切换或系数编辑会使先前结果失效。有界畸变反解失败时，命中会显示明确的畸变反解错误。当前支持标准 Brown–Conrady 模型的 4、5、8 项形式。其他镜头模型需另行明确支持。公式和顺序见 [OpenCV calib3d 文档](https://docs.opencv.org/4.x/d9/d0c/group__calib3d.html)。

点「计算贴面」后，红点显示命中点，金线显示有效轮廓段。对话框列出匹配状态及失败原因。关闭对话框可以继续观察三维结果。编辑标注或相机、切换工件、修改位姿、重导入和释放都会清除当前结果。任务可在任务面板取消。计算使用完整网格，结果中的 `face_id` 属于该网格版本。关闭工作台后需要重新载入并计算。

右侧「图层」按「缺陷点」与「轮廓线」分组显示命中/有效计数和每条标注状态；点选子项可打开已有编辑对话框定位到该标注。点击三维标记只同步选中图层项，并在编辑对话框本来可见时同步定位，不会弹出编辑窗口。

`scene.json` 与 `cylinder_scene.json` 是算法输入。`truth.json` 与 `cylinder_truth.json` 独立记录解析或正向投影真值。可用 `python tests/fixtures/surface_projection/generate_synthetic.py` 重建样例。定向回归命令如下。

```powershell
python -m pytest tests/test_surface_projection.py tests/test_service_operations.py tests/gui/test_defect_projection.py tests/gui/test_workbench_capabilities.py -q
```

## 当前构建的限制

- 测试目录支持换址。软件中的机器人轨迹编辑尚未接入。插入、修改、删除路径点和事件、路径偏移、延长及删除路径块只能验证 `not_connected`。样例路径点表为只读，草稿撤销、重做和放弃入口被禁用。
- 工程持久化、厚度与补喷数据导入、修复判定与规划、库管理、导出和账号处于入口阶段。缺陷贴面首版使用合成数据和已知相机，只输出点、有效轮廓线及诊断。
- 仿真与通信有调度和可注入回调，实际机器人动力学、外部网络及硬件需要产品实现与联机环境。
