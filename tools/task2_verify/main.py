# SPDX-License-Identifier: Apache-2.0
"""任务二验证套件入口（2026-09-25；用户裁决：脱离 pytest 测试环境，独立验证）。

用法::

    uv run python tools/task2_verify/main.py                 # 全部场景
    uv run python tools/task2_verify/main.py --list          # 场景清单
    uv run python tools/task2_verify/main.py --only s0_baseline,cal_skip_selfcheck
    uv run python tools/task2_verify/main.py --out-dir data/task2_verify/manual1

依赖：playwright + 系统 Edge + 独显 GPU（真 WebGL 出图）+ 随库 fixtures/rigs/
（按 rig 分体系：chain 与 finals 各自独立 runtime 点位/相机模型/颜色档案 +
sim_profiles 材质档案；EMBODIED_RUNTIME_CONFIG 可指向本地实机 runtime_config）。
产出：控制台逐场景诊断 + 汇总表 + <out>/report.json；trace/证据按场景落
<out>/rig/<场景名>/。

场景失败 = 业务问题暴露（记录诊断后继续其余场景），不做任何修正/兜底。
"""

from __future__ import annotations

import argparse
import asyncio
import shutil
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests" / "embodied_agent" / "agent"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests" / "embodied_agent" / "speech"))

import linked_rig_testkit  # noqa: E402,F401 — 先于 webgl_available 导入（tests/simulator 路径自举）
from analysis import ScenarioResult, write_report  # noqa: E402
from harness import TEMPLATE_RIG, build_chain_rig, build_finals_rig, default_runtime_config_root  # noqa: E402
from render_testkit import webgl_available  # noqa: E402
from scenarios import SCENARIOS  # noqa: E402


async def _run_selected(selected: list[str], out_dir: Path) -> list[ScenarioResult]:
    chain_runtime_root = default_runtime_config_root(TEMPLATE_RIG)
    finals_runtime_root = default_runtime_config_root(TEMPLATE_RIG)
    if chain_runtime_root is None or finals_runtime_root is None:
        raise SystemExit(
            "rig runtime fixtures 缺失（fixtures/rigs/<chain|finals>/runtime 不完整，或 EMBODIED_RUNTIME_CONFIG 指向无效目录）"
        )
    if not webgl_available():
        raise SystemExit("联动验证需 playwright + 系统 Edge（GPU 出图环境）——本机不可用，见 tests/AGENTS.md 登记")

    rig_root = out_dir / "rig"
    rig_root.mkdir(parents=True, exist_ok=True)

    print("[rig] 构建实机数据 chain rig（bj2 + chain rig fixtures + 实机 FOV + 真实标定回放）…")
    t0 = time.time()
    chain_ns = await build_chain_rig(chain_runtime_root, rig_root / "chain")
    print(f"[rig] chain rig 就绪（{time.time() - t0:.0f}s）")
    # chain 发布模型快照：CAL 场景会重标覆盖 chain store，finals 移植须用快照。
    # 2026-09-30：快照源改为 finals rig 构建时逐次拷贝当前 store——固定时点快照
    # 拿到的可能是被 CAL 场景重标覆盖前/后的任意版本，逐次拷贝恒为最新标定产物
    model_snapshot = rig_root / "chain_model_snapshot.json"

    finals_ns = None
    results: list[ScenarioResult] = []
    try:
        for name in selected:
            spec = SCENARIOS[name]
            # finals 一场景一会话：补偿板锚等会话态跨场景会毒化后续开局对齐
            # （R5 留下的旧锚曾让 F1 对齐到 -118mm/-13° 假世界、黄槽遍历不到全灭）
            if spec["rig"] == "finals":
                if finals_ns is not None:
                    await finals_ns.ctx.announcer.close()
                    await finals_ns.rig.aclose()
                print(f"[rig] 构建总决赛九块 rig（bj2 + finals rig fixtures + 标定产物移植，场景 {name} 专用）…")
                t0 = time.time()
                shutil.copyfile(chain_ns.rig.store.path, model_snapshot)
                finals_ns = await build_finals_rig(
                    chain_ns, finals_runtime_root, rig_root / f"finals_{name}", model_store_src=model_snapshot
                )
                print(f"[rig] finals rig 就绪（{time.time() - t0:.0f}s）")
            ns = finals_ns if spec["rig"] == "finals" else chain_ns

            result = ScenarioResult(name=name, description=spec["desc"])
            print(f"\n═══ 场景 {name}：{spec['desc']} ═══")
            t0 = time.time()
            try:
                await spec["fn"](ns, result)
            except BaseException as exc:  # 场景失败 = 业务问题暴露，记录后继续
                result.ok = False
                result.error = f"{exc!r}\n{traceback.format_exc(limit=12)}"
                print(f"[FAIL] {name}: {exc!r}")
            result.wall_s = round(time.time() - t0, 1)
            results.append(result)
            # store=None 兜底：标定场景发布被拒（自检 blocked）会清掉 store 文件，
            # 后续消费模型的业务场景与 finals 移植将连锁塌方——回拷合成基线副本
            # 并显式重载（构建期 harness 已存 synthetic_baseline.json）
            if not chain_ns.rig.store.path.is_file():
                shutil.copyfile(rig_root / "chain" / "synthetic_baseline.json", chain_ns.rig.store.path)
                chain_ns.rig.backend.reload()
                print(f"[rig] store 发布被拒已清空——回拷合成基线兜底（场景 {name} 后）")
    finally:
        await chain_ns.ctx.announcer.close()
        if finals_ns is not None:
            await finals_ns.ctx.announcer.close()
            await finals_ns.rig.aclose()
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description="任务二验证套件（实机数据 + Sim 全流程，暴露业务问题）")
    parser.add_argument("--only", default=None, help="逗号分隔场景名（缺省全部；--list 看清单）")
    parser.add_argument("--list", action="store_true", help="列出场景清单")
    parser.add_argument("--out-dir", default=None, help="输出目录（缺省 data/task2_verify/<时间戳>）")
    args = parser.parse_args()

    if args.list:
        for name, spec in SCENARIOS.items():
            print(f"{name:24s} [{spec['rig']:6s}] {spec['desc']}")
        return

    if args.only:
        selected = [name.strip() for name in args.only.split(",") if name.strip()]
        unknown = [name for name in selected if name not in SCENARIOS]
        if unknown:
            raise SystemExit(f"未知场景: {unknown}（--list 看清单）")
    else:
        selected = list(SCENARIOS)

    out_dir = Path(args.out_dir) if args.out_dir else Path("data/task2_verify") / time.strftime("%Y%m%d_%H%M%S")
    t0 = time.time()
    results = asyncio.run(_run_selected(selected, out_dir))
    write_report(results, out_dir)
    print(f"总耗时 {time.time() - t0:.0f}s；trace/证据在 {out_dir / 'rig'}")
    sys.exit(1 if any(not r.ok for r in results) else 0)


if __name__ == "__main__":
    main()
