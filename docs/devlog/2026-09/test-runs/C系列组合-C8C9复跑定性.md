[rig] 构建实机数据 chain rig（bj1 + runtime 重锚 + 实机 FOV + 真实标定回放）…
[rig] chain rig 就绪（33s）
[rig] 构建总决赛九块 rig（bj1-3 + 标定产物移植，场景 c8_learn_midsession_twist 专用）…
[rig] finals rig 就绪（14s）

═══ 场景 c8_learn_midsession_twist：组合：2 轮学习轮间板拧 45°（守卫重建，单测只锁过 10°）→学后再拧 −63.56°→1+1 ═══
[FAIL] c8_learn_midsession_twist: AssertionError('C8 未全成: {"time": "2026-09-27T03:08:04.360", "success": false, "status": "completed_with_skips", "duration_s": 12.17, "card_total": 2, "completed": 1, "uncompleted": 1, "steps": [{"seq": 1, "status": "completed", "source_kind": "block", "source_color": "蓝", "target_kind": "tray", "target_color": "黄", "reason": null, "dependency_seq": null, "recovery": null, "geometry_fingerprint": "830d44e2fd99ae315cf8f3c60545d7ebe9744ac82125a966da7fe45a68a9df1c", "image_evidence": ["data\\\\task2_verify\\\\20260927_030620\\\\rig\\\\finals_c8_learn_midsession_twist\\\\images\\\\00_202609270307537787.jpeg", "data\\\\task2_verify\\\\20260927_030620\\\\rig\\\\finals_c8_learn_midsession_twist\\\\images\\\\00_202609270307532710.jpeg", "data\\\\task2_verify\\\\20260927_030620\\\\rig\\\\finals_c8_learn_midsession_twist\\\\images\\\\00_202609270307570139.jpeg"]}, {"seq": 2, "status": "failed", "source_kind": "block", "source_color": "青", "target_kind": "block", "target_color": "蓝", "reason": "placement_failed", "dependency_seq": 1, "recovery": "failed", "geometry_fingerprint": "830d44e2fd99ae315cf8f3c60545d7ebe9744ac82125a966da7fe45a68a9df1c", "image_evidence": ["data\\\\task2_verify\\\\20260927_030620\\\\rig\\\\finals_c8_learn_midsession_twist\\\\images\\\\00_202609270307596109.jpeg", "data\\\\task2_verify\\\\20260927_030620\\\\rig\\\\finals_c8_learn_midsession_twist\\\\images\\\\00_202609270308007903.jpeg", "data\\\\task2_verify\\\\20260927_030620\\\\rig\\\\finals_c8_learn_midsession_twist\\\\images\\\\00_202609270308032963.jpeg"]}]}')
[rig] 构建总决赛九块 rig（bj1-3 + 标定产物移植，场景 c9_residual_mixed_anchor 专用）…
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

═══ 场景 c9_residual_mixed_anchor：组合：学习→残块 2 槽占观测+63.56° 扭转→1+1（混合锚点 4 对框角+残块随动） ═══
[FAIL] c9_residual_mixed_anchor: AssertionError('C9 未全成: {"time": "2026-09-27T03:08:43.077", "success": false, "status": "failed", "duration_s": 1.88, "card_total": 2, "completed": 0, "uncompleted": 2, "steps": [{"seq": 1, "status": "skipped", "source_kind": "block", "source_color": "青", "target_kind": "tray", "target_color": "红", "reason": "tray_pose_uncertain", "dependency_seq": null, "recovery": null, "geometry_fingerprint": "830d44e2fd99ae315cf8f3c60545d7ebe9744ac82125a966da7fe45a68a9df1c", "image_evidence": ["data\\\\task2_verify\\\\20260927_030620\\\\rig\\\\finals_c9_residual_mixed_anchor\\\\images\\\\00_202609270308424287.jpeg"]}, {"seq": 2, "status": "blocked", "source_kind": "block", "source_color": "棕", "target_kind": "block", "target_color": "青", "reason": "承载方块未放置（第1步未完成）", "dependency_seq": 1, "recovery": null, "geometry_fingerprint": null, "image_evidence": []}]}')

═══ 任务二验证汇总 ═══
[FAIL] c8_learn_midsession_twist（57s）
       C8 两轮学习 12 样本（failed []；轮间 45° 扭转后轮 2 全部入账）
       错误首行: AssertionError('C8 未全成: {"time": "2026-09-27T03:08:04.360", "success": false, "status": "completed_with_skips", "duration_s": 12.17, "card_total": 2, "completed": 1, "uncompleted": 1, "steps": [{"seq": 1, "status": "completed", "source_kind": "block", "source_color": "蓝", "target_kind": "tray", "target_color": "黄", "reason": null, "dependency_seq": null, "recovery": null, "geometry_fingerprint": "830d44e2fd99ae315cf8f3c60545d7ebe9744ac82125a966da7fe45a68a9df1c", "image_evidence": ["data\\\\task2_verify\\\\20260927_030620\\\\rig\\\\finals_c8_learn_midsession_twist\\\\images\\\\00_202609270307537787.jpeg", "data\\\\task2_verify\\\\20260927_030620\\\\rig\\\\finals_c8_learn_midsession_twist\\\\images\\\\00_202609270307532710.jpeg", "data\\\\task2_verify\\\\20260927_030620\\\\rig\\\\finals_c8_learn_midsession_twist\\\\images\\\\00_202609270307570139.jpeg"]}, {"seq": 2, "status": "failed", "source_kind": "block", "source_color": "青", "target_kind": "block", "target_color": "蓝", "reason": "placement_failed", "dependency_seq": 1, "recovery": "failed", "geometry_fingerprint": "830d44e2fd99ae315cf8f3c60545d7ebe9744ac82125a966da7fe45a68a9df1c", "image_evidence": ["data\\\\task2_verify\\\\20260927_030620\\\\rig\\\\finals_c8_learn_midsession_twist\\\\images\\\\00_202609270307596109.jpeg", "data\\\\task2_verify\\\\20260927_030620\\\\rig\\\\finals_c8_learn_midsession_twist\\\\images\\\\00_202609270308007903.jpeg", "data\\\\task2_verify\\\\20260927_030620\\\\rig\\\\finals_c8_learn_midsession_twist\\\\images\\\\00_202609270308032963.jpeg"]}]}')
[FAIL] c9_residual_mixed_anchor（24s）
       [log] agent/board_align_applied: 开局锚点对齐:平移 (-45.2, +602.4)mm 旋转 +63.40°,inlier 2;建议跑一轮验证模式确认对齐后精度
       [log] agent/board_follow_abort: 板位姿不可重建(触发 ambiguity,检出 3 槽)——特征不足或几何矛盾,中止该步
       错误首行: AssertionError('C9 未全成: {"time": "2026-09-27T03:08:43.077", "success": false, "status": "failed", "duration_s": 1.88, "card_total": 2, "completed": 0, "uncompleted": 2, "steps": [{"seq": 1, "status": "skipped", "source_kind": "block", "source_color": "青", "target_kind": "tray", "target_color": "红", "reason": "tray_pose_uncertain", "dependency_seq": null, "recovery": null, "geometry_fingerprint": "830d44e2fd99ae315cf8f3c60545d7ebe9744ac82125a966da7fe45a68a9df1c", "image_evidence": ["data\\\\task2_verify\\\\20260927_030620\\\\rig\\\\finals_c9_residual_mixed_anchor\\\\images\\\\00_202609270308424287.jpeg"]}, {"seq": 2, "status": "blocked", "source_kind": "block", "source_color": "棕", "target_kind": "block", "target_color": "青", "reason": "承载方块未放置（第1步未完成）", "dependency_seq": 1, "recovery": null, "geometry_fingerprint": null, "image_evidence": []}]}')
共 2 场景：0 过 / 2 败；报告 data\task2_verify\20260927_030620\report.json
总耗时 143s；trace/证据在 data\task2_verify\20260927_030620\rig
