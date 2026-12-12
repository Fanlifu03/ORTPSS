"""冒烟测试：验证 STL 经服务层写入动态内存的新链路（无 GUI）。

运行（需先激活 conda 环境，PCA 计算依赖 BLAS/LAPACK DLL）：
    conda activate robot_sim
    python tests/test_smoke_stl_import.py     # 直接运行
    python -m pytest tests/ -s                # 或经 pytest 收集
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SRC = os.path.join(_REPO_ROOT, "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from main import build_app_context
from service.execution.one_shot_compute.stl_import_module import block_name_for

def main() -> int:
    import trimesh

    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "smoke-box.stl"
        trimesh.creation.box(extents=[2, 3, 1]).export(path)
        return _verify_stl_import(str(path))


def _verify_stl_import(stl: str) -> int:
    ctx = build_app_context()
    try:
        return _verify_stl_result(ctx, stl)
    finally:
        ctx.throttle.stop()
        ctx.svc.stop()
        ctx.log_svc.close()


def _verify_stl_result(ctx, stl: str) -> int:
    # 模拟业务层 file_open 处理器：经服务调度器下发 STL 任务
    # 块名按文件名推导（每个导入文件独立块，多模型共存）
    expect_block = block_name_for(stl)
    task_id = f"open_{stl}"
    ok = ctx.biz.service_scheduler.send_signal(task_id, "stl_import", path=stl)
    print(f"[1] send_signal -> {ok}（期望块名: {expect_block}）")

    # 等待异步任务完成（解析 + 写入 + 显示回传）
    deadline = time.time() + 15.0
    block = None
    while time.time() < deadline:
        block = ctx.mm.dynamic_memory.get_block(expect_block)
        if block is not None and block.contains("mesh"):
            break
        time.sleep(0.1)
    else:
        print(f"[FAIL] 15s 内未在动态内存中看到 {expect_block}.mesh")
        print("       blocks:", ctx.mm.dynamic_memory.block_names())
        return 1

    mesh = block.get("mesh")
    print(f"[2] 动态内存块: {block!r}")
    print(f"[3] mesh 已写入内存: type={type(mesh).__name__}")
    if mesh is not None:
        print(f"    vertices={len(mesh.vertices)}, faces={len(mesh.faces)}")
        print(
            f"    metadata: source={mesh.metadata.get('source')}, "
            f"block={mesh.metadata.get('block')}"
        )
    print(f"[4] 块版本号 version={block.version}（每次写入自增）")

    status = ctx.svc.task_status(task_id)
    print(f"[5] 服务层任务状态: status={status and status.get('status')}, "
          f"progress={status and status.get('progress')}")

    print("OK: STL 已通过 服务层 -> 核心层动态内存 完成导入")
    return 0


def test_smoke_stl_import() -> None:
    """pytest 入口：复用 main() 的完整链路验证（断言通过即导入链路无回归）。"""
    assert main() == 0


if __name__ == "__main__":
    sys.exit(main())
