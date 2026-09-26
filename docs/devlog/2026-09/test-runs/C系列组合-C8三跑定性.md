[rig] 构建实机数据 chain rig（bj1 + runtime 重锚 + 实机 FOV + 真实标定回放）…
[rig] chain rig 就绪（33s）
[rig] 构建总决赛九块 rig（bj1-3 + 标定产物移植，场景 c8_learn_midsession_twist 专用）…
ERROR:    Traceback (most recent call last):
  File "D:\code\Embodied-Intelligence\.agents\worktree\combos-20260927\.venv\Lib\site-packages\starlette\routing.py", line 645, in lifespan
    await receive()
  File "D:\code\Embodied-Intelligence\.agents\worktree\combos-20260927\.venv\Lib\site-packages\uvicorn\lifespan\on.py", line 137, in receive
    return await self.receive_queue.get()
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "D:\Python\Lib\asyncio\queues.py", line 186, in get
    await getter
asyncio.exceptions.CancelledError

[rig] finals rig 就绪（14s）

═══ 场景 c8_learn_midsession_twist：组合：2 轮学习轮间板拧 45°（守卫重建，单测只锁过 10°）→学后再拧 −63.56°→1+1 ═══
[FAIL] c8_learn_midsession_twist: AssertionError('C8 未全成: {"time": "2026-09-27T03:14:07.393", "success": false, "status": "completed_with_skips", "duration_s": 12.23, "card_total": 2, "completed": 1, "uncompleted": 1, "steps": [{"seq": 1, "status": "completed", "source_kind": "block", "source_color": "蓝", "target_kind": "tray", "target_color": "黄", "reason": null, "dependency_seq": null, "recovery": null, "geometry_fingerprint": "d35c865c380d189b2d1aea9d00c2c854b03ad6579c546680759ed540dbd8731f", "image_evidence": ["data\\\\task2_verify\\\\20260927_031223\\\\rig\\\\finals_c8_learn_midsession_twist\\\\images\\\\00_202609270313568034.jpeg", "data\\\\task2_verify\\\\20260927_031223\\\\rig\\\\finals_c8_learn_midsession_twist\\\\images\\\\00_202609270313562832.jpeg", "data\\\\task2_verify\\\\20260927_031223\\\\rig\\\\finals_c8_learn_midsession_twist\\\\images\\\\00_202609270314000338.jpeg"]}, {"seq": 2, "status": "failed", "source_kind": "block", "source_color": "青", "target_kind": "block", "target_color": "蓝", "reason": "placement_failed", "dependency_seq": 1, "recovery": "failed", "geometry_fingerprint": "d35c865c380d189b2d1aea9d00c2c854b03ad6579c546680759ed540dbd8731f", "image_evidence": ["data\\\\task2_verify\\\\20260927_031223\\\\rig\\\\finals_c8_learn_midsession_twist\\\\images\\\\00_202609270314026437.jpeg", "data\\\\task2_verify\\\\20260927_031223\\\\rig\\\\finals_c8_learn_midsession_twist\\\\images\\\\00_202609270314038282.jpeg", "data\\\\task2_verify\\\\20260927_031223\\\\rig\\\\finals_c8_learn_midsession_twist\\\\images\\\\00_202609270314063127.jpeg"]}]}')

═══ 任务二验证汇总 ═══
[FAIL] c8_learn_midsession_twist（57s）
       C8 两轮学习 12 样本（failed []；轮间 45° 扭转后轮 2 全部入账）
       错误首行: AssertionError('C8 未全成: {"time": "2026-09-27T03:14:07.393", "success": false, "status": "completed_with_skips", "duration_s": 12.23, "card_total": 2, "completed": 1, "uncompleted": 1, "steps": [{"seq": 1, "status": "completed", "source_kind": "block", "source_color": "蓝", "target_kind": "tray", "target_color": "黄", "reason": null, "dependency_seq": null, "recovery": null, "geometry_fingerprint": "d35c865c380d189b2d1aea9d00c2c854b03ad6579c546680759ed540dbd8731f", "image_evidence": ["data\\\\task2_verify\\\\20260927_031223\\\\rig\\\\finals_c8_learn_midsession_twist\\\\images\\\\00_202609270313568034.jpeg", "data\\\\task2_verify\\\\20260927_031223\\\\rig\\\\finals_c8_learn_midsession_twist\\\\images\\\\00_202609270313562832.jpeg", "data\\\\task2_verify\\\\20260927_031223\\\\rig\\\\finals_c8_learn_midsession_twist\\\\images\\\\00_202609270314000338.jpeg"]}, {"seq": 2, "status": "failed", "source_kind": "block", "source_color": "青", "target_kind": "block", "target_color": "蓝", "reason": "placement_failed", "dependency_seq": 1, "recovery": "failed", "geometry_fingerprint": "d35c865c380d189b2d1aea9d00c2c854b03ad6579c546680759ed540dbd8731f", "image_evidence": ["data\\\\task2_verify\\\\20260927_031223\\\\rig\\\\finals_c8_learn_midsession_twist\\\\images\\\\00_202609270314026437.jpeg", "data\\\\task2_verify\\\\20260927_031223\\\\rig\\\\finals_c8_learn_midsession_twist\\\\images\\\\00_202609270314038282.jpeg", "data\\\\task2_verify\\\\20260927_031223\\\\rig\\\\finals_c8_learn_midsession_twist\\\\images\\\\00_202609270314063127.jpeg"]}]}')
共 1 场景：0 过 / 1 败；报告 data\task2_verify\20260927_031223\report.json
总耗时 105s；trace/证据在 data\task2_verify\20260927_031223\rig
