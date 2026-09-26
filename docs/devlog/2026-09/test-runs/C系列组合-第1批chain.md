ERROR:    Traceback (most recent call last):
  File "D:\code\Embodied-Intelligence\.agents\worktree\combos-20260927\.venv\Lib\site-packages\starlette\routing.py", line 645, in lifespan
    await receive()
  File "D:\code\Embodied-Intelligence\.agents\worktree\combos-20260927\.venv\Lib\site-packages\uvicorn\lifespan\on.py", line 137, in receive
    return await self.receive_queue.get()
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "D:\Python\Lib\asyncio\queues.py", line 186, in get
    await getter
asyncio.exceptions.CancelledError

[rig] 构建实机数据 chain rig（bj1 + runtime 重锚 + 实机 FOV + 真实标定回放）…
[rig] chain rig 就绪（33s）

═══ 场景 c1_step_twist_90：组合：步间板扭转 90°（wrap90 档位切换+网格重排+框角盲区，位置通道跟随） ═══
[trace] C1 未完成步（诚实）: [(2, 'skipped', 'tray_pose_uncertain')]

═══ 场景 c2_step_twist_179：组合：步间板扭转 179.46°（中心对称歧义最高档，实机 1317 同角度步间首测） ═══
[trace] C2 未完成步（诚实）: [(2, 'skipped', 'tray_pose_uncertain')]

═══ 场景 c3_residual_blocks_newcard：组合：残块开局（物理占用≠账本占用，红/蓝留黄/紫槽，源块失踪诚实链） ═══
[FAIL] c3_residual_blocks_newcard: AssertionError('绿 槽位 BlockColor.YELLOW ≠ 红')

═══ 场景 c4_open_twist_step_nudge：组合：开局 63.56° 扭转（档位差 26.44° 斜入）+ 步间回拧 −8° + 六块 ±45° ═══

═══ 场景 c11_dup_target_bad_card：组合：坏卡重复目标槽（红→黄+绿→黄）——资源预检诚实、绝不静默双叠 ═══

═══ 场景 c12_fold_boundary_block_rz：组合：折叠界块角 88/91/−89/−92°（mod90 吸附边界检出与就近对正） ═══

═══ 任务二验证汇总 ═══
[PASS] c1_step_twist_90（23s）
       [log] agent/board_follow_abort: 红 选中候选不在板几何上(触发 position_deviation)——疑似残留块误识别,中止该步
       [log] agent/board_follow_applied: 板位姿跟随(触发 position_deviation):平移 (-275.4, +774.9)mm 旋转 +90.02°,inlier 5,RMS 0.07mm;建议跑一轮验证模式确认跟随后精度
       C1: 完成 5/6，落点误差均值 0.232mm / 最大 0.674mm
[PASS] c2_step_twist_179（23s）
       [log] agent/board_follow_abort: 红 选中候选不在板几何上(触发 position_deviation)——疑似残留块误识别,中止该步
       [log] agent/board_follow_applied: 板位姿跟随(触发 position_deviation):平移 (-1018.7, +533.2)mm 旋转 +179.61°,inlier 4,RMS 0.33mm;建议跑一轮验证模式确认跟随后精度
       C2: 完成 5/6，落点误差均值 0.367mm / 最大 0.765mm
[FAIL] c3_residual_blocks_newcard（17s）
       错误首行: AssertionError('绿 槽位 BlockColor.YELLOW ≠ 红')
[PASS] c4_open_twist_step_nudge（27s）
       [log] agent/board_follow_applied: 板位姿跟随(触发 frame_angle_jump):平移 (-41.3, -68.8)mm 旋转 -7.99°,inlier 5,RMS 0.09mm;建议跑一轮验证模式确认跟随后精度
       C4: 完成 6/6，落点误差均值 0.647mm / 最大 1.056mm
[PASS] c11_dup_target_bad_card（22s）
       C11: 完成 5/6，落点误差均值 0.432mm / 最大 0.78mm
[PASS] c12_fold_boundary_block_rz（27s）
       C12: 完成 6/6，落点误差均值 0.411mm / 最大 0.758mm
共 6 场景：5 过 / 1 败；报告 data\task2_verify\20260927_023345\report.json
总耗时 173s；trace/证据在 data\task2_verify\20260927_023345\rig
