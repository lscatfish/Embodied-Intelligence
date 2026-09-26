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
[rig] chain rig 就绪（34s）

═══ 场景 r1_triple_tray：鲁棒性：连续三步间托盘扰动（局部可见+5°/换向−8°/回正，入槽块随动）×±45° ═══
[FAIL] r1_triple_tray: AssertionError("R1 挪动(seq3)：wide 位仅 5/6（['red', 'orange', 'yellow', 'blue', 'purple']）——超出合理范围（物理不可解）")

═══ 场景 r2_source_partial：鲁棒性：源区拍不全（红/绿出主位，子站位可见）+ 步间裁判搬块换位换角 ═══
[FAIL] r2_source_partial: AssertionError('搬运目标位 (0.12, 0.1) 所有源站位都拍不到——超出合理范围（物理不可解）')

═══ 场景 r3_decoy_partial：鲁棒性：同色诱饵×局部可见×托盘旋转叠加（S5×S3×S6）——诱饵不得误放 ═══
[FAIL] r3_decoy_partial: AssertionError('R3：诱饵所有目标站位都拍不到——超出合理范围（物理不可解）')

═══ 场景 r4_kitchen_sink：鲁棒性：大杂烩——三挪托盘+源区出帧+硬角度+中途搬块（合理强度上限） ═══
[FAIL] r4_kitchen_sink: AssertionError("R4 挪动(seq3)：wide 位仅 5/6（['red', 'orange', 'yellow', 'blue', 'purple']）——超出合理范围（物理不可解）")

═══ 任务二验证汇总 ═══
[FAIL] r1_triple_tray（0s）
       R1 seq1 挪动位：主位 4/6 槽（offset=(-0.06, 0.105), yaw=+5°）
       错误首行: AssertionError("R1 挪动(seq3)：wide 位仅 5/6（['red', 'orange', 'yellow', 'blue', 'purple']）——超出合理范围（物理不可解）")
[FAIL] r2_source_partial（0s）
       R2 契约：主位外块 ['red', 'green']；各块可见站位 {'red': ['source_sub_1', 'source_sub_2'], 'orange': ['source_area_obs', 'source_sub_2'], 'yellow': ['source_area_obs'], 'green': ['source_sub_1', 'source_sub_2'], 'blue': ['source_area_obs', 'source_sub_2'], 'purple': ['source_area_obs']}
       错误首行: AssertionError('搬运目标位 (0.12, 0.1) 所有源站位都拍不到——超出合理范围（物理不可解）')
[FAIL] r3_decoy_partial（0s）
       错误首行: AssertionError('R3：诱饵所有目标站位都拍不到——超出合理范围（物理不可解）')
[FAIL] r4_kitchen_sink（0s）
       R4 契约：主位外块 ['red', 'green']；硬角度 ['red:+44°', 'orange:-38°', 'yellow:+25°', 'green:-15°', 'blue:+8°', 'purple:-44°']
       R4 seq1 挪动位：主位 4/6 槽（offset=(-0.06, 0.105), yaw=+5°）
       错误首行: AssertionError("R4 挪动(seq3)：wide 位仅 5/6（['red', 'orange', 'yellow', 'blue', 'purple']）——超出合理范围（物理不可解）")
共 4 场景：0 过 / 4 败；报告 data\task2_verify\robust_r\report.json
总耗时 34s；trace/证据在 data\task2_verify\robust_r\rig
