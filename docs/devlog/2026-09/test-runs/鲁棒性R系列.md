ERROR:    Traceback (most recent call last):
  File "D:\code\Embodied-Intelligence\.venv\Lib\site-packages\starlette\routing.py", line 645, in lifespan
    await receive()
  File "D:\code\Embodied-Intelligence\.venv\Lib\site-packages\uvicorn\lifespan\on.py", line 137, in receive
    return await self.receive_queue.get()
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "D:\Python\Lib\asyncio\queues.py", line 186, in get
    await getter
asyncio.exceptions.CancelledError

[rig] 构建实机数据 chain rig（bj1 + runtime 重锚 + 实机 FOV + 真实标定回放）…
[rig] chain rig 就绪（33s）

═══ 场景 r1_triple_tray：鲁棒性：连续三步间托盘扰动（局部可见+5°/换向−8°/回正，入槽块随动）×±45° ═══

═══ 场景 r2_source_partial：鲁棒性：源区拍不全（红/绿出主位，子站位可见）+ 步间裁判搬块换位换角 ═══

═══ 场景 r3_decoy_partial：鲁棒性：同色诱饵×局部可见×托盘旋转叠加（S5×S3×S6）——诱饵不得误放 ═══

═══ 场景 r4_kitchen_sink：鲁棒性：大杂烩——三挪托盘+源区出帧+硬角度+中途搬块（合理强度上限） ═══

═══ 任务二验证汇总 ═══
[PASS] r1_triple_tray（30s）
       R1 seq1 挪动位：主位 4/6 槽（offset=(-0.06, 0.105), yaw=+5°）
       R1 seq3 挪动位：主位 4/6 槽（offset=(-0.08, -0.04), yaw=-8°）
       R1 seq5 挪动位：主位 6/6 槽（offset=(0.0, 0.0), yaw=+0°）
       R1: 完成 6/6，落点误差均值 0.592mm / 最大 1.827mm
[PASS] r2_source_partial（33s）
       R2 契约：主位外块 ['red', 'green']；各块可见站位 {'red': ['source_sub_1', 'source_sub_2'], 'orange': ['source_area_obs', 'source_sub_2'], 'yellow': ['source_area_obs'], 'green': ['source_sub_1', 'source_sub_2'], 'blue': ['source_area_obs', 'source_sub_2'], 'purple': ['source_area_obs']}
       R2: 完成 6/6，落点误差均值 0.316mm / 最大 0.743mm
[PASS] r3_decoy_partial（26s）
       R3 契约：主位 4/6 槽；诱饵可见站位 ['target_area_obs', 'target_sub_1']
       R3: 完成 5/5，落点误差均值 0.674mm / 最大 1.732mm
[PASS] r4_kitchen_sink（34s）
       R4 契约：主位外块 ['red', 'green']；硬角度 ['red:+44°', 'orange:-38°', 'yellow:+25°', 'green:-15°', 'blue:+8°', 'purple:-44°']
       R4 seq1 挪动位：主位 4/6 槽（offset=(-0.06, 0.105), yaw=+5°）
       R4 seq3 挪动位：主位 4/6 槽（offset=(-0.08, -0.04), yaw=-8°）
       R4 seq5 挪动位：主位 6/6 槽（offset=(0.0, 0.0), yaw=+0°）
       R4: 完成 6/6，落点误差均值 0.809mm / 最大 2.198mm
共 4 场景：4 过 / 0 败；报告 data\task2_verify\robust_r\report.json
总耗时 155s；trace/证据在 data\task2_verify\robust_r\rig

## 结论（2026-09-26）

命令：`uv run python tools/task2_verify/main.py --only r1_triple_tray,r2_source_partial,r3_decoy_partial,r4_kitchen_sink --out-dir data/task2_verify/robust_r`

**4/4 全过，无诚实中止、无错放、无 halt**：

| 场景 | 扰动通道 | 完成 | 误差均值/最大 mm |
| --- | --- | --- | --- |
| R1 三步间托盘扰动 | 局部可见+5° → 换向−8° → 回正（入槽块钢体随动）×±45° | 6/6 | 0.592 / 1.827 |
| R2 源区拍不全+搬块 | 红/绿出主位（子站位可见）+ 黄块抓取前被搬位换角 −35° | 6/6 | 0.316 / 0.743 |
| R3 诱饵×局部×旋转 | 紫诱饵贴挪偏+5° 托盘前缘（S5×S3×S6 叠加） | 5/5 | 0.674 / 1.732 |
| R4 大杂烩 | 三挪托盘 + 源区出帧 + 六块硬角度 + 蓝块中途搬位换角 | 6/6 | 0.809 / 2.198 |

- 源区搜索恢复（find_missing_block 遍历子站位）首次被场景覆盖：全 6 步误差 ≤0.75mm，全程在 0.8 人眼阈值内；
- 单步 >0.8 的都落在隐藏槽步（wide 位跨帧解算的位姿通道，#1943 跟进项，已知）；
- 首跑 4 败均为场景几何猜值出界被合理性契约拦截（seq3 换向位、+x 死区搬运位、诱饵方位、回正位 wide 死区）——用探针脚本（data/probe_r_geometry.py，本地）在真实 rig 几何上网格化选位后全过，见 `鲁棒性R系列-首跑.md`。
