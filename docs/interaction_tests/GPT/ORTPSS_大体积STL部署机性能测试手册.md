# ORTPSS 大体积 STL 部署机性能测试手册

目标机为 i5-12600KF、RTX 4060 Ti 16 GB。分别测出单文件的**可导入上限、可流畅操作上限和可完成位姿编辑上限**。二进制 STL 的大小为 `84 + 50 × 三角面数` 字节，1 GB 约 2,000 万面，1 GiB 约 2,147 万面。此前约 100 万面的视口基准只相当于约 50 MB 的二进制 STL。ASCII STL 的文件大小和面数关系不同。报告同时给出文件字节数、面数和去重后的顶点数。

## 1. 准备和测试矩阵

1. 在部署机本地 Windows 桌面打开 PowerShell，激活实际使用的 Python 环境，进入源码目录。固定电源模式、显示分辨率、缩放、刷新率、GPU 驱动和后台负载。记录 RAM、页面文件、目标盘文件系统和可用空间、Python/NumPy/trimesh/PySide6/PyVista/VTK 版本。用 `Get-FileHash` 记录下列源码，两个配置必须使用同一份源码。

~~~powershell
conda activate robot_sim
$Repo = (Get-Location).Path
$Python = (Get-Command python).Source
$Results = Join-Path $Repo ('large-stl-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
New-Item -ItemType Directory -Path $Results | Out-Null
Get-FileHash src/main.py, src/core/contracts/model_messages.py, src/service/execution/one_shot_compute/binary_stl.py, src/service/execution/one_shot_compute/pca_lib.py, src/service/execution/one_shot_compute/stl_import_module.py, src/service/execution/one_shot_compute/model_transform_module.py, src/service/execution/one_shot_compute/viewport_preview.py, src/interaction/gui/main_window.py, src/interaction/gui/viewport_widget.py | Out-File (Join-Path $Results 'hashes.txt')
~~~

2. 先用用户实际出现卡顿的 STL 测一轮，记录 SHA-256 和二进制/ASCII 格式，模型留在部署机。再用下方生成器逐级测试 `0.25、0.50、0.75、1.00、1.25、1.50、2.00 GiB`。2 GiB 仍通过时每次增加 0.5 GiB。遇到首个失败档后，在相邻成功和失败档之间二分，收窄到 0.125 GiB。接近边界只保留正在测的生成件，预留空间供页面文件、日志和下一档。合成件是连续曲面，实际 STL 的顶点去重率和细节分布不同，分别报告两套结果。
3. 每个大小先跑**默认简化视图**，一次只导入一份文件。对用户实件、1 GiB 和边界邻近档，另测 `ORTPSS_FULL_RES_VIEWPORT=1`，以关闭、开启、开启、关闭简化视图的顺序交错，进程每次重新启动。全分辨率档首次触及资源或超时保护后停止该配置向上探测。靠近边界的有效测次每配置至少三次，报所有结果和中位数，失败照实保留。首次读取与文件缓存热态分别标记。可额外用旧构建测试同一文件，才可量化新解析和 PCA 路径相对旧实现的收益。
4. 保持生产默认 worker 和 BLAS 设置。若要验证单文件是否能从更多 worker 获益，只在安全档位同口径加跑 `--workers 4 --blas-threads 1` 与 `--workers 16 --blas-threads 1`。单文件只有一个导入作业，worker 数主要决定并行作业数。相机和三维球拖动的帧率由 GUI 线程、VTK/OpenGL 和 GPU 路径共同决定。

## 2. 流式生成可重复的二进制 STL

把代码存为 `$Results\make_stl.py`。生成在独立进程中完成，测试时生成器退出。程序分块写入，不在内存中构建全文件。`--gib` 支持小数。

~~~python
import argparse
import math
import struct
from pathlib import Path

import numpy as np

parser = argparse.ArgumentParser()
parser.add_argument("--gib", type=float, required=True)
parser.add_argument("--out", type=Path, required=True)
args = parser.parse_args()
faces = math.ceil((args.gib * (1 << 30) - 84) / 50)
if not 0 < faces <= 0xFFFFFFFF:
    parser.error("target size is outside the binary STL face count range")
width = math.ceil(math.sqrt((faces + 1) // 2))
dtype = np.dtype([("normal", "<f4", (3,)), ("vertices", "<f4", (3, 3)), ("attribute", "<u2")])
with args.out.open("xb") as stream:
    stream.write(b"ORTPSS corrugated surface".ljust(80, b"\0"))
    stream.write(struct.pack("<I", faces))
    for start in range(0, faces, 131_072):
        indices = np.arange(start, min(faces, start + 131_072), dtype=np.int64)
        x, y = (indices // 2) % width, (indices // 2) // width
        second = indices % 2 != 0
        data = np.zeros(len(indices), dtype=dtype)
        vertices = data["vertices"]
        for corner, (cx, cy) in enumerate(((x, y), (x + 1, y + second), (x + (~second), y + 1))):
            vx, vy = cx * (1000 / width), cy * (1000 / width)
            vertices[:, corner, 0] = vx
            vertices[:, corner, 1] = vy
            vertices[:, corner, 2] = 20 * np.sin(vx / 47) * np.cos(vy / 51)
        normals = np.cross(vertices[:, 1] - vertices[:, 0], vertices[:, 2] - vertices[:, 0])
        data["normal"] = normals / np.linalg.norm(normals, axis=1, keepdims=True)
        data.tofile(stream)
assert args.out.stat().st_size == 84 + 50 * faces
print(f"bytes={args.out.stat().st_size} faces={faces}")
~~~

~~~powershell
$STL = Join-Path $Results 'surface-1gib.stl'
& $Python (Join-Path $Results 'make_stl.py') --gib 1 --out $STL
if ($LASTEXITCODE -ne 0) { throw 'STL generation failed' }
Get-FileHash -LiteralPath $STL
~~~

## 3. 启动与采集

下方脚本启动真实工作台和服务上下文。F5 走与「导入 STL」相同的命令入口。F6/F7 分别开启 12 秒的相机和 PCA 测量窗口。VTK `EndEvent` 记录渲染完成时刻，帧间隔包含鼠标事件间隔和 Qt 处理时间。每个测量窗口持续移动鼠标，停止或失焦时标记该轮无效并重测。脚本保存原始帧时间、GUI 50 ms 心跳和命中 PCA 手柄后的松手时刻，部署测试时不要加载历史性能目录中的脚本。

将代码存为 `$Results\measure_gui.py`。

~~~python
import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter

parser = argparse.ArgumentParser()
parser.add_argument("--repo", type=Path, required=True)
parser.add_argument("--stl", type=Path, required=True)
parser.add_argument("--out", type=Path, required=True)
parser.add_argument("--workers", type=int)
parser.add_argument("--blas-threads", type=int)
args = parser.parse_args()
sys.path.insert(0, str(args.repo / "src"))
from main import _check_blas, _configure_native_threads, _vtk_cpu_backend, available_cpu_count, build_app_context

cpus = available_cpu_count()
workers = args.workers or int(os.environ.get("ORTPSS_WORKERS", cpus))
blas_threads = args.blas_threads or int(os.environ.get("ORTPSS_BLAS_THREADS", "0")) or None
_configure_native_threads(cpus, workers, blas_threads)
_check_blas()
backend = _vtk_cpu_backend()
from PySide6.QtCore import QEvent, QObject, QTimer, Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QApplication
from core.contracts.model_messages import ModelUpdated, PcaUpdated
from core.contracts.ui_messages import TaskEvent
from interaction.gui.main_window import MainWindow

app = QApplication([])
if app.platformName() != "windows":
    raise RuntimeError("run in the visible Windows desktop session")
ctx = build_app_context(max_workers=workers)
window = MainWindow(log_service=ctx.log_svc, business=ctx.biz, input_interactor=ctx.interactor,
                    output_interactor=ctx.output, display=ctx.display)
clock = perf_counter
phase = None
frames = []
heartbeats = []
last_tick = clock()
visible_version = None
first_frame_pending = None

def write(event, **fields):
    with args.out.open("a", encoding="utf-8") as stream:
        row = {"event": event, "at_s": clock(), "utc": datetime.now(timezone.utc).isoformat(), **fields}
        stream.write(json.dumps(row, ensure_ascii=False) + "\n")

def tick():
    global last_tick
    now = clock()
    if phase is not None:
        heartbeats.append((now - last_tick) * 1000)
    last_tick = now

def end_frame(_window, _event):
    global first_frame_pending, visible_version
    if phase in ("camera", "pca"):
        frames.append(clock())
    if first_frame_pending is not None:
        visible_version = first_frame_pending
        first_frame_pending = None
        write("model_first_vtk_frame", version=visible_version)
        if phase == "import":
            finish()

def result(message):
    global first_frame_pending
    if isinstance(message, ModelUpdated) and window._model_versions.get(message.block) == message.version:
        first_frame_pending = message.version
        write("actor_registered", block=message.block, version=message.version,
              full_faces=len(message.mesh.faces),
              preview_faces=message.viewport_mesh.n_cells if message.viewport_mesh is not None else None)
    if isinstance(message, TaskEvent) and message.status in ("succeeded", "failed", "cancelled"):
        write("task_terminal", status=message.status, task_id=message.task_id, details=message.diagnostics)
        if phase == "import" and message.status != "succeeded":
            finish()
    if isinstance(message, PcaUpdated):
        write("pca_updated", block=message.block, version=message.version, request=message.request)

class PoseReleaseProbe(QObject):
    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
            if window._viewport.is_dragging():
                write("pose_release", version=visible_version)
        return False

def finish():
    global phase
    if phase is None:
        return
    write("measurement", phase=phase, frames=len(frames),
          frame_ms=[(b - a) * 1000 for a, b in zip(frames, frames[1:])], heartbeat_ms=heartbeats)
    window.statusBar().showMessage(f"Captured {phase}", 3000)
    phase = None

def start(name):
    global phase, last_tick
    if phase is not None:
        return
    phase = name
    frames.clear()
    heartbeats.clear()
    last_tick = clock()
    write("phase_start", phase=name)
    if name == "import":
        window._controller.submit("import.workpiece", {"path": str(args.stl.resolve())})
    else:
        window.statusBar().showMessage(f"Measuring {name} for 12 s")
        QTimer.singleShot(12_000, finish)

try:
    if args.out.exists():
        raise FileExistsError(args.out)
    view = window._viewport
    render_window = view.plotter.render_window
    render_window.AddObserver("EndEvent", end_frame)
    release_probe = PoseReleaseProbe(view.plotter)
    view.plotter.installEventFilter(release_probe)
    window._display_signal.connect(result, Qt.ConnectionType.QueuedConnection)
    timer = QTimer(window)
    timer.setTimerType(Qt.TimerType.PreciseTimer)
    timer.timeout.connect(tick)
    timer.start(50)
    for key, callback in (("F5", lambda: start("import")), ("F6", lambda: start("camera")),
                          ("F7", lambda: start("pca"))):
        shortcut = QShortcut(QKeySequence(key), window)
        shortcut.setContext(Qt.ShortcutContext.ApplicationShortcut)
        shortcut.activated.connect(callback)
    write("config", pid=os.getpid(), bytes=args.stl.stat().st_size, workers=workers,
          full_resolution=os.environ.get("ORTPSS_FULL_RES_VIEWPORT") == "1", **backend)
    window.showMaximized()
    app.exec()
finally:
    ctx.display.set_sink(None)
    ctx.throttle.stop()
    ctx.svc.stop()
    ctx.log_svc.close()
~~~

首次在正常显示设置下打开小 STL，确认 F5 后生成 `actor_registered`、`model_first_vtk_frame` 和 `task_terminal`，以及应用日志中的 `render_backend` 为 RTX 4060 Ti。然后为每个正式测次另起进程并使用不同文件名。

~~~powershell
Remove-Item Env:ORTPSS_FULL_RES_VIEWPORT -ErrorAction SilentlyContinue
$env:PYTHONUNBUFFERED = '1'
& $Python (Join-Path $Results 'measure_gui.py') --repo $Repo --stl $STL --out (Join-Path $Results '1gib-preview-01.jsonl') 2>&1 | Tee-Object (Join-Path $Results '1gib-preview-01.log')
~~~

全分辨率组在新进程前设置 `$env:ORTPSS_FULL_RES_VIEWPORT = '1'`，改用独立的 JSONL 和日志名称。一个进程只跑一个文件的一次导入。`stl_import_geometry` 日志给出解析含焊接、PCA 和简化耗时。`model_first_vtk_frame` 表示 VTK 完成首帧，按同一时钟减去导入的 `phase_start`。任务完成、首次 VTK 帧完成、用户肉眼看到模型分别记录。若 `preview_faces` 为空，确认当前组的实际显示方式，并保留原始结果。若完整网格在 GPU 上传处失败，记录任务通过但视口失败。

## 4. 每个测次的操作与资源采样

1. 在第二个窗口根据 `config.pid` 监控目标 Python 进程，每秒记录工作集、私有字节、累计 CPU 秒、系统可用 RAM、系统提交量和提交上限。可用性能监视器收集 `Process`、`Memory`、`GPU Engine` 和 `GPU Process Memory` 计数器，GPU 实例按 PID 匹配。记录 `3D`、专用和共享 GPU 内存，另外用 `nvidia-smi` 记录整卡数据。采样开始于 F5 之前，结束于删除资源并等待 30 秒之后。空闲基线、导入峰值、交互峰值、位姿提交峰值和删除后读数分别汇总。
2. F5 导入，等待第一帧或失败。导入期间轻量切换日志或诊断页验证 GUI 输入响应，记录最长可见卡顿。记录 JSONL 心跳和 `stl_import_geometry` 阶段耗时。第一次可以等待最多 10 分钟；系统提交超过 90% 或可用 RAM 低于 2 GiB 且持续下降时停止向上加档，记录触发点。若应用已无响应，只结束本轮记录的测试 PID。
3. 模型显示稳定后，关闭三维球，按 F6 连续做左键相机绕转，重复 3 次。另测缩放和平移并分别记录。全程让窗口保持前台，镜头距离与视口像素保持一致。若 F6 采样窗口包含长时间停手或切焦，重测并标记原文件。
4. 选中同一模型，开启「视图 → 三维球（PCA）→ 显示三维球」，点击「编辑 PCA」。按 F7 后实际按住一个旋转圆环，连续来回转动，直到本轮采样结束再松手。记录是否命中环、模型是否跟手，以及原始帧数据。另做三次短拖动，每次等上一次任务结束，确保松手时的位姿相对按下发生变化。用 `pose_release` 到本次 `task_terminal`、新版本 `model_first_vtk_frame` 和 `pca_updated` 的时间差计算三段耗时。关闭位姿编辑对话框，将焦点移回视口后执行 `Ctrl+Z`、`Ctrl+Y`，核对视图、质心和模型版本，记录是否发生意外第二次变换。
5. 使用资源面板删除该模型并实际点击确认，确认工程树、视口和动态内存条目消失，源文件仍在。记录资源释放后 30 秒的工作集和显存，与空闲基线比较。另选一个安全档位测试导入期间取消，记录从点击取消到任务终态和已分配资源清理的时间。原生解析或计算可能直到提交前才观察到取消。

在第二个 PowerShell 中把 `$RunJson` 设置为当前测次的 JSONL 路径，然后运行下方采样命令。每行记录实际采样时间。GPU 计数器缺失时会留空，可在性能监视器中改用本地化名称采集。

~~~powershell
$Config = Get-Content -LiteralPath $RunJson -TotalCount 1 | ConvertFrom-Json
$TargetProcessId = [int]$Config.pid
$Csv = [IO.Path]::ChangeExtension($RunJson, '.resources.csv')
while ($Process = Get-Process -Id $TargetProcessId -ErrorAction SilentlyContinue) {
    $Memory = Get-CimInstance Win32_PerfFormattedData_PerfOS_Memory
    $Engine = Get-Counter "\GPU Engine(pid_${TargetProcessId}_*)\Utilization Percentage" -ErrorAction SilentlyContinue
    $Dedicated = Get-Counter "\GPU Process Memory(pid_${TargetProcessId}_*)\Dedicated Usage" -ErrorAction SilentlyContinue
    $Shared = Get-Counter "\GPU Process Memory(pid_${TargetProcessId}_*)\Shared Usage" -ErrorAction SilentlyContinue
    [pscustomobject]@{
        utc = [DateTime]::UtcNow.ToString('o')
        cpu_s = $Process.CPU
        working_set = $Process.WorkingSet64
        private_bytes = $Process.PrivateMemorySize64
        available_mib = $Memory.AvailableMBytes
        system_commit_bytes = $Memory.CommittedBytes
        system_commit_limit = $Memory.CommitLimit
        gpu_3d_pct = ($Engine.CounterSamples | Where-Object InstanceName -Match 'engtype_3D' | Measure-Object CookedValue -Sum).Sum
        gpu_dedicated_bytes = ($Dedicated.CounterSamples | Measure-Object CookedValue -Sum).Sum
        gpu_shared_bytes = ($Shared.CounterSamples | Measure-Object CookedValue -Sum).Sum
    } | Export-Csv -LiteralPath $Csv -Append -NoTypeInformation
    Start-Sleep -Milliseconds 1000
}
~~~

## 5. 判定与回传

对每次 12 秒采集，从 `frame_ms` 用最近秩计算 P95 和 P99，报告 `1000 × 间隔数 ÷ 间隔毫秒和`、最大帧间隔、超过 33.3/50/100 ms 的个数。心跳同样报告 P95 和最大间隔。分别填报相机和 PCA，平均值、长帧与肉眼感受一起看。连续移动窗口应有足够帧，零帧或丢失原始数据视为测试无效。

| 上限 | 判定 |
| --- | --- |
| 可导入 | 三次均在 10 分钟内完成，首帧可见，面数合理，GUI 可继续操作，未触及资源保护。 |
| 可流畅操作 | 相机和 PCA 连续移动均平均至少 30 FPS、P95 不超过 33.3 ms、超过 50 ms 的帧不多于 1%，且没有超过 100 ms 的有效帧。三次均满足。 |
| 可完成位姿编辑 | 真鼠标拖动可提交，松手到显示更新不超过 5 秒，撤销、重做和删除均成功。三次均满足。 |

上述时间是本次比较用的验收阈值。报告每项最后一个通过档和第一个失败档，写成区间。测到最大档仍通过时，报告「至少达到该档」及停止原因。分别列默认简化视图和全分辨率的上限；实件只报告实测结论。若失败来自解析、系统提交量、GPU 上传、GUI 事件间隔或位姿计算，按日志说明发生的阶段，证据不足时标为原因待定位。

回传环境和哈希、所有 JSONL、应用日志、资源采样 CSV、失败阶段截图及汇总表。每行记录 `文件名 / 格式 / 字节 / 面数 / 顶点数 / 视口像素 / 显示面数 / 配置 / 次序 / 解析-PCA-简化-首帧耗时 / RAM和显存峰值 / 相机和PCA帧间隔指标 / 松手提交耗时 / 撤销重做及释放结果`。生产 STL 留在部署机即可。
