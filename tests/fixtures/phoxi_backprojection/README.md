# PhoXi 原始畸变图像的 2D → 3D 反投影测试集

与相机原始点云直接比较时，导入 `bule0/scan_camera.stl`，再加载 `bule0/scan_camera_scene.json`。标注图为 `bule0/raw_scan_points.png`，参考坐标在 `bule0/scan_camera_truth.json`。图像边缘用例使用 `bule0/field_camera_scene.json` 和 `bule0/field_camera.stl`。这些网格的工件坐标系与采集相机坐标系重合，XYZ 单位为 mm，Z 为朝相机前方的轴向深度。

此前生成的 `scan.stl`、`rim.stl`、`field.stl` 使用桌面坐标系，软件在这些网格上返回的 Z 是沿桌面法向量度的高度。例如，`bule0` 的 R0 实测相机 Z 为 2010.030 mm，对应桌面 Z 为 107.123 mm。软件原先返回的桌面 Z 为 107.065 mm，用该场景的 `T_camera_from_workpiece` 变换后，相机 Z 为 2010.089 mm。

31 个带 `_camera` 的场景与 31 个桌面场景对应。转换关系为 `p_camera = R @ p_table + t`。相机版 STL 的全部顶点和参考 XYZ 都经过该刚体坐标变换，其中实测参考 XYZ 直接采用原点云数值。相机版的 `T_camera_from_workpiece` 为单位矩阵，因为两个坐标系重合。两版都保留原始带畸变的像素、相机内参和非零畸变系数。

同一场景的 STL 和 JSON 应配套加载。相机版的 `xyz_mm` 可以逐项与 `measured_camera_xyz_mm` 比较。`index.json` 中，`camera_frame_cases` 列出相机版，`cases` 列出桌面版。

## 数据

| 相机坐标系场景 | 对应桌面坐标系场景 | 每版数量 | 标注和用途 |
| --- | --- | ---: | --- |
| `scan_camera_scene.json` | `scan_scene.json` | 15 | 每帧 4 个盒口实测点 R、4 个盒底实测点 F，以及 1 个网格范围外的 miss。配套 STL 由同次扫描的有组织点云生成。 |
| `bule0/field_camera_scene.json` | `bule0/field_scene.json` | 1 | 同一实拍视野内的 6 个实测点 S0–S5，覆盖主点附近和视野两侧，另有 1 个 miss。STL 含该帧被观测到并满足连续性条件的表面。 |
| `rim_camera_scene.json` | `scene.json` | 15 | 辅助几何对照。P0–P3 为拟合矩形角点，M0–M3 对应历史二维查询标记。参照面是扩展至原边长 1.05 倍的盒口拟合平面。 |

每帧来自原始 2064 × 1544、16 位灰度 PNG。场景引用的 RGB16 PNG 直接在原始像素位置叠加标记。标注以外的像素在三个通道上逐个等于原始灰度值。全程保留原有镜头畸变、分辨率和左上像素中心约定。绘图中心取最近整数像素，场景和参考文件保存实际坐标精度。

`raw_scan_points.png` 中，橙红 P 标出盒口四角作为位置参照，青色 R 标出盒口实测点，绿色 F 标出盒底实测点，紫色 miss 标出网格外点。`raw_field_points.png` 用黄色 S 标出视野实测点。`raw_corners.png` 用橙红 P 和青色 M 标出拟合角点和查询标记。图片上的编号与场景中的标注 ID 对应，例如 R2 对应 `rim_near_P2`，M2 对应 `marker_P2`。

## 相机与参考值

每个场景的 `camera` 均携带原相机 K、`T_camera_from_workpiece`、`distortion_model = brown_conrady` 及完整的 `distortion_coefficients`。系数按 OpenCV 五参数顺序 k1、k2、p1、p2、k3 排列。这组参数由已有像素与有组织点云的对应关系反解。场景文件中的 `pixel` 和轮廓 `pixels` 一律使用原始畸变图像坐标。

- **实测参考。** 每版包含 R、F、S 共 126 个命中参考点。其原始整数像素直接索引同帧有组织点云，`measured_camera_xyz_mm` 保存该处的原始 XYZ，`xyz_mm` 是它在该版工件系中的坐标。相机版的这两个字段数值相同。这些点位于采样网格单元内部，未用作 STL 顶点。局部网格以 4 像素为步长，整幅视野网格以 8 像素为步长。每个单元的原始深度全部有效且相机 Z 极差不超过 8 mm 时，才用四角构建两片三角形。因此 126 个参考点可用于检验与采集点云的一致性，独立实物绝对精度需要外部量具。
- **畸变敏感点。** `bule0/field_truth.json` 中的 S0 取自原始像素 (147, 781)。对同一实测 XYZ，按标定投影和强制 D=0 投影的落点相差约 30.37 px。S1 和 S5 的差值分别约 15.00 和 14.43 px。2026-11-23 的 ORTPSS 验证中，S0 使用原畸变参数的三维误差为 0.263 mm，在内存副本中将系数设为零后的误差为 29.698 mm。
- **盒口几何对照。** P 的 XYZ 取自原拟合矩形，原图像素由带畸变的正向投影取得。M 的像素取自原查询记录，其参考 XYZ 来自带畸变相机射线与独立拟合平面的交点。轮廓按原图上的 P 点顺序连接，相邻顶点在原始像素域线性插值。畸变会使一条图像直线对应的平面曲线略微弯曲。
- **未命中。** 每个实测场景中的原始像素 (100, 100) 位于图内、采样网格覆盖范围外，预期返回 miss 和空 XYZ。场景预期结果为 partial。
- **溯源。** `index.json` 记录源图、原始点云、拟合结果与标定文件的 SHA-256。帧名沿用采集文件的 `bule` 拼写。未纳入的 `bule1_t2` 在归档角点处出现深度缺失或与同名点云大幅不符，原因见索引。

## 软件测试入口

每组的 `*_scene.json` 用于加载，`*_truth.json` 用于比对。图形界面中先选择同目录配套的 STL（初始版本 1），再选择相应的场景 JSON。在 ORTPSS 根目录可运行

```powershell
python -m pytest -q tests/fixtures/phoxi_backprojection/test_phoxi_backprojection.py
```

验收直接传入原生带畸变的场景。判据包括命中状态、实测点到返回点的三维距离、带畸变正投影与输入像素的一致性，以及盒口参照面的法向和闭合轮廓。输入被拒时，验收按失败记录。

## 2026-11-23 验证结果

31 个场景测试全部通过，投影、请求和界面相关回归测试另有 30 项通过，共 61 项。126 个实测参考点全部命中，三维误差中位数 0.051 mm、RMS 0.156 mm、最大值 0.690 mm，最大值位于 `bule2_t2/scan_scene.json` 的 `floor_near_P1`。120 个盒口几何对照点全部命中，15 条轮廓均为 `valid_closed`，16 个预期网格外点均返回 `miss` 和空 XYZ。

31 个场景通过对话框加载、原始像素与畸变参数传递、计算请求和 XYZ 表格显示核对。`bule0/field_scene.json`、`bule1_t1/scan_scene.json`、`bule2_t2/scene.json` 还通过工作台的 STL 导入、命令提交、后台计算及坐标显示流程。界面流程采用 Qt 离屏自动化，Windows 原生窗口的人工视觉检查尚未执行。

逐点参考坐标、软件返回坐标、误差、零畸变对照结果、测试名称和本次代码及夹具的 SHA-256 保存在 [verification_results.json](verification_results.json)。上述实测误差衡量软件与同次采集点云的一致性。

## 2026-11-24 相机坐标系验证

相机版和桌面版共 62 个场景测试通过。相机版 126 个实测参考点的三维误差中位数为 0.051 mm，最大为 0.690 mm，返回的相机 Z 范围为 1907.108–2155.035 mm。每个相机版结果与桌面版结果经原外参转换后的最大差异为 0.000062 mm，差异包含二进制 STL 的 float32 顶点舍入影响。

31 个相机版场景通过了对话框加载、原始畸变参数传递和坐标表格核对。`bule0/scan_camera_scene.json` 还通过了工作台的模型导入、后台计算和坐标表格核对，R0 显示为 `(-202.779, -50.626, 2010.089) mm`。这次 Qt 离屏运行中 VTK 报告 OpenGL 初始化错误，三维视口的视觉效果尚未验收。逐点原始参考、两版返回坐标和变换后的比较保存在 [camera_frame_verification.json](camera_frame_verification.json)。

