# ORTPSS 部署机性能测试执行手册

目标机器为 i5-12600KF 与 RTX 4060 Ti 16 GB。先确认普通启动自动启用多核和硬件渲染，再测量真实 STL 导入吞吐及可见 3D 视口的帧时间。命令从部署机的 ORTPSS 源码目录执行，测试数据在临时目录生成。

## 1. 准备和记录环境

使用本机 Windows 桌面会话。远程会话的实际 OpenGL 渲染器可能不同，需要单独记录。测试时保持显示分辨率、DPI、刷新率、电源模式和后台负载一致。每组按顺序执行。

~~~powershell
# 使用部署时已配置的 Python 环境。
conda activate robot_sim
$Repo = (Get-Location).Path
$Python = (Get-Command python).Source
$Results = Join-Path $env:TEMP ("ortpss-perf-" + (Get-Date -Format 'yyyyMMdd-HHmmss'))
New-Item -ItemType Directory -Path $Results | Out-Null
Get-CimInstance Win32_Processor | Select-Object Name, NumberOfCores, NumberOfLogicalProcessors |
    Out-File (Join-Path $Results 'environment.txt')
Get-CimInstance Win32_VideoController |
    Select-Object Name, DriverVersion, CurrentHorizontalResolution, CurrentVerticalResolution, CurrentRefreshRate |
    Out-File (Join-Path $Results 'environment.txt') -Append
Get-ChildItem Env: | Where-Object Name -Match '^(OMP_|OPENBLAS_|MKL_|BLIS_|VTK_|QT_|PYVISTA_)' |
    Out-File (Join-Path $Results 'environment.txt') -Append
& $Python -c "import sys, numpy, trimesh, pyvista, pyvistaqt, PySide6, vtk; print(sys.version); print('NumPy', numpy.__version__, 'trimesh', trimesh.__version__, 'PyVista', pyvista.__version__, 'PyVistaQt', pyvistaqt.__version__, 'Qt', PySide6.__version__, 'VTK', vtk.vtkVersion.GetVTKVersion())" |
    Out-File (Join-Path $Results 'environment.txt') -Append
if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {
    nvidia-smi --query-gpu=name,driver_version,memory.total --format=csv |
        Out-File (Join-Path $Results 'environment.txt') -Append
}
Get-FileHash -Algorithm SHA256 src/main.py, src/service/execution/thread_processor.py, src/interaction/gui/viewport_widget.py |
    Out-File (Join-Path $Results 'environment.txt') -Append
~~~

另记 Windows 版本、电源模式、会话类型和缩放比例。i5-12600KF 的硬件规格为 10 核、16 逻辑处理器，测试脚本另行记录进程实际可用的逻辑 CPU 数。[Intel 规格](https://www.intel.com/content/www/us/en/products/sku/134590/intel-core-i512600kf-processor-20m-cache-up-to-4-90-ghz/specifications.html)

## 2. 核验普通启动

~~~powershell
& $Python src/main.py 2>&1 | Tee-Object (Join-Path $Results 'startup.log')
~~~

窗口出现后，先在底部「日志」确认出现 `runtime_parallelism` 和 `render_backend`，再关闭应用并保留完整日志。部署机原启动日志在 `app_started` 后约 134 ms 退出，早于旧版 300 ms 的日志定时器。独立 GUI 回归日志记录了实际 RTX 4060 Ti 渲染器。新版在首个可见 VTK 帧完成后报告渲染器，请在部署机复测短会话和正常关闭。

部署预演中出现过一次 BLAS/LAPACK 启动失败，正式测量未复现。新版启动自检失败时会记录解释器、子进程退出码及可用的 stderr。若复现，请回传 `crash.log`、启动日志和该次启动方式。

- 全部逻辑处理器对进程可用时，预期为 `logical_cpus=16 service_workers=16`。
- 当前 VTK 构建支持时，预期为 `vtk_backend='STDThread'`，`vtk_threads` 与可用 CPU 数一致。若不同，记录构建和环境变量。
- 本地 NVIDIA 驱动建立 OpenGL 上下文后，`renderer` 应包含 `NVIDIA GeForce RTX 4060 Ti`。若显示软件渲染器，记录本地或远程会话、驱动和环境变量，单独标记该轮数据。

## 3. CPU 对照测试

将下方代码保存为结果目录中的 `cpu_stl.py`。各组启动独立进程。自动组保留部署环境，固定 worker 的对照组统一为每个 BLAS 库配置 1 线程，用于隔离该组参数下的 worker 数量影响；该设置只是对照条件，不预设为普遍最优。每批 16 个 STL，每个 81,920 面。每组先预热一批，再记录五批。

~~~python
import argparse
import json
import os
from pathlib import Path
from queue import Queue
from statistics import median
import sys
from tempfile import TemporaryDirectory
from time import perf_counter, process_time

parser = argparse.ArgumentParser()
parser.add_argument("--repo", type=Path, required=True)
parser.add_argument("--workers", type=int)
parser.add_argument("--blas", type=int)
parser.add_argument("--models", type=int, default=16)
parser.add_argument("--out", type=Path, required=True)
args = parser.parse_args()
sys.path.insert(0, str(args.repo / "src"))
from main import _configure_native_threads, available_cpu_count, build_app_context

cpus = available_cpu_count()
workers = args.workers or cpus
_configure_native_threads(cpus, workers, args.blas)
import trimesh
from core.contracts.ui_messages import TaskEvent

samples = []
with TemporaryDirectory(prefix="ortpss-stl-") as folder:
    mesh = trimesh.creation.icosphere(subdivisions=6)
    blob = mesh.export(file_type="stl")
    paths = []
    for index in range(args.models):
        path = Path(folder) / f"perf_mesh_{index:02}.stl"
        path.write_bytes(blob)
        paths.append(path)
    context = build_app_context(max_workers=workers)
    context.log_svc.set_console(False)
    results = Queue()

    def collect(event):
        if isinstance(event, TaskEvent) and event.status in ("succeeded", "failed", "cancelled"):
            results.put(event)

    context.display.set_sink(collect)
    try:
        for attempt in range(6):
            task_ids = [f"perf-{attempt}-{index}" for index in range(len(paths))]
            start_wall, start_cpu = perf_counter(), process_time()
            for path, task_id in zip(paths, task_ids):
                assert context.file_handler.open_file(str(path), file_type="stl", task_id=task_id), path
            pending = set(task_ids)
            while pending:
                event = results.get(timeout=90)
                assert event.status == "succeeded", event
                pending.remove(event.task_id)
            elapsed = perf_counter() - start_wall
            if attempt:
                samples.append({
                    "seconds": round(elapsed, 4),
                    "models_per_s": round(len(paths) / elapsed, 3),
                    "cpu_seconds_per_wall_second": round((process_time() - start_cpu) / elapsed, 3),
                })
    finally:
        context.throttle.stop()
        context.svc.stop()
        context.log_svc.close()

output = {
    "available_logical_cpus": cpus, "service_workers": workers,
    "models_per_batch": args.models, "faces_per_model": len(mesh.faces),
    "native_thread_env": {name: os.environ.get(name) for name in (
        "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "BLIS_NUM_THREADS", "OMP_NUM_THREADS",
    )},
    "samples": samples,
    "median_seconds": median(row["seconds"] for row in samples),
}
args.out.write_text(json.dumps(output, indent=2), encoding="utf-8")
print(json.dumps(output, indent=2))
~~~

~~~powershell
$CpuScript = Join-Path $Results 'cpu_stl.py'
& $Python $CpuScript --repo $Repo --out (Join-Path $Results 'cpu-auto.json')
if ($LASTEXITCODE -ne 0) { throw "CPU 自动组失败" }
foreach ($Workers in 4, 8, 10, 16) {
    & $Python $CpuScript --repo $Repo --workers $Workers --blas 1 --out (Join-Path $Results ("cpu-" + $Workers + ".json"))
    if ($LASTEXITCODE -ne 0) { throw "CPU 对照组失败，workers=$Workers" }
}
& $Python $CpuScript --repo $Repo --models 1 --out (Join-Path $Results 'cpu-single.json')
~~~

计时覆盖 STL 入队、解析、PCA、写入及任务终态。单文件延迟和批量吞吐分别比较。`cpu_seconds_per_wall_second` 为进程累计 CPU 时间除以经过时间，约 6 表示平均消耗约 6 个逻辑 CPU 的等效时间。保留全部原始样本。若较少 worker 的批量耗时更短，记录差距及五批波动。

### 可选：交错轮次复测

若需确认自动 16-worker 与显式 8/16-worker 结果的稳定性，可在同一机器、同一电源模式和相近后台负载下交错运行，例如每轮依次执行 auto、8、16、16、8、auto；各组仍独立进程、同样预热一批并记录五批，且保持相同数据规模和 BLAS 条件。报告每轮中位数及批内波动，不把先后顺序或温度变化当成 worker 效应。部署机本轮数据为 auto16 中位 0.3264 s、4-worker 0.4058 s、显式 16-worker 0.3070 s、8-worker 0.3243 s、10-worker 0.3404 s；每组 5 批、每批 16 件，所有组 BLAS=1。auto16 相对 4-worker 耗时低 19.57%、吞吐高 24.33%。这只描述本机本轮样本；保留自动 16-worker 默认，不从本轮推断 P/E 核原因或 BLAS 最优配置。

## 4. 可见 OpenGL 视口测试

将下方代码保存为 `gpu_viewport.py`。测试创建可见窗口，每帧转动相机并等待 VTK 渲染完成。窗口保持可见且大小固定。默认样例约 10 万面，另有约 100 万面组。

~~~python
import argparse
import json
from pathlib import Path
from statistics import median
import sys
from time import perf_counter

parser = argparse.ArgumentParser()
parser.add_argument("--repo", type=Path, required=True)
parser.add_argument("--resolution", type=int, default=228)
parser.add_argument("--width", type=int, default=1280)
parser.add_argument("--height", type=int, default=720)
parser.add_argument("--out", type=Path, required=True)
args = parser.parse_args()
sys.path.insert(0, str(args.repo / "src"))
from main import _configure_native_threads, _vtk_cpu_backend, available_cpu_count

cpus = available_cpu_count()
_configure_native_threads(cpus, cpus, None)
backend = _vtk_cpu_backend()
import pyvista as pv
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from interaction.gui.viewport_widget import ViewportWidget

app = QApplication([])
view = ViewportWidget()
view.resize(args.width, args.height)
view.show()
try:
    QTest.qWait(800)
    assert view.plotter is not None
    window = view.plotter.render_window
    assert app.platformName() == "windows" and not window.GetOffScreenRendering()
    capabilities = window.ReportCapabilities() or ""
    renderer = next((line.partition(":")[2].strip() for line in capabilities.splitlines()
                     if "OpenGL renderer string" in line), "unknown")
    completed = [0]
    window.AddObserver("EndEvent", lambda *_: completed.__setitem__(0, completed[0] + 1))
    QTest.qWait(1200)
    idle_frames = completed[0]
    mesh = pv.Sphere(theta_resolution=args.resolution, phi_resolution=args.resolution)
    view.add_mesh(mesh, source="perf", name="perf", reset_camera=True)
    QTest.qWait(600)
    camera = view.plotter.camera
    intervals = []
    for frame in range(210):
        camera.Azimuth(1.5)
        start = perf_counter()
        previous = completed[0]
        view.render()
        while completed[0] == previous:
            app.processEvents()
            if perf_counter() - start > 3:
                raise RuntimeError("渲染帧超时")
        if frame >= 30:
            intervals.append((perf_counter() - start) * 1000)
    ordered = sorted(intervals)
    result = {
        **backend, "renderer": renderer, "triangles": mesh.n_cells,
        "logical_window": [view.width(), view.height()],
        "vtk_pixel_size": list(window.GetSize()),
        "device_pixel_ratio": view.devicePixelRatioF(),
        "idle_frames_in_1_2s": idle_frames, "frame_count": len(intervals),
        "mean_fps": 1000 * len(intervals) / sum(intervals),
        "median_frame_ms": median(intervals),
        "p95_frame_ms": ordered[(95 * len(ordered) + 99) // 100 - 1],
        "frame_ms": intervals,
    }
    args.out.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in result.items() if k != "frame_ms"}, indent=2))
finally:
    view.close()
~~~

~~~powershell
$GpuScript = Join-Path $Results 'gpu_viewport.py'
& $Python $GpuScript --repo $Repo --resolution 228 --out (Join-Path $Results 'gpu-100k.json')
& $Python $GpuScript --repo $Repo --resolution 710 --out (Join-Path $Results 'gpu-1m.json')
~~~

重点记录 10 万面平均 FPS、P95 帧时间和实际渲染器。工作包的参考目标为 30 FPS。任务管理器可辅助观察 Python 进程的 GPU「3D」引擎与专用显存。脚本测量从请求绘制、处理 Qt 事件到 VTK EndEvent 的端到端帧完成时间。部署机本轮 RTX 4060 Ti 在 1280×720、100% DPI 下，10 万面为 120.50 FPS（P95 8.823 ms），100 万面为 120.42 FPS（P95 8.755 ms）。两组均达到 30 FPS，帧率与约 119 Hz 的显示刷新节拍接近。可选压力测试可单独提高窗口分辨率，高 DPI、4K 或生产 STL 的结果另存。

## 5. 功能回归和反馈

1. 正常打开 ORTPSS，从「导入 → 导入 STL」一次选择至少 6 个文件名互不冲突的 STL。逐项确认有独立任务与完成记录，工程树和视口出现对应模型。
2. 旋转、缩放和平移相机。选中一个模型并显示 PCA 三维球，执行位姿修改、Ctrl+Z 和 Ctrl+Y。
3. 在诊断页释放选中模型并确认只移除目标。关闭窗口，检查进程能退出。样例模式另验启动、对象选中、图层显隐与空场景切换。
4. 保存测试输出。

~~~powershell
& $Python -m pytest tests -q 2>&1 | Tee-Object (Join-Path $Results 'pytest.log')
~~~

部署环境缺少 pytest 时，记录完整测试套件未执行，并用 `python tests/test_smoke_stl_import.py` 跑 STL 冒烟测试，另存输出。

回传 `environment.txt`、`startup.log`、CPU/GPU JSON 和 `pytest.log`，并填写下方摘要。失败项附日志和输入规模，使用「未执行」或「失败」标记。

~~~text
版本 / 文件哈希：
Windows 版本、驱动、会话类型、电源模式：
实际逻辑 CPU / 服务 worker / BLAS / VTK SMP：
实际 OpenGL renderer / DPI / VTK 像素尺寸：
CPU 批量中位耗时（自动 / 4 / 8 / 10 / 16）：
CPU 单文件中位耗时：
GPU 10 万面（平均 FPS / P95 ms / 空闲帧）：
GPU 100 万面（平均 FPS / P95 ms / 空闲帧）：
功能回归、测试数量及失败项：
运行中观察到的 CPU、GPU 3D 和显存情况：
原始结果目录：
~~~

