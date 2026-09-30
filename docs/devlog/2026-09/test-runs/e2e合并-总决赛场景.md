F                                                                        [100%]
================================== FAILURES ===================================
__________________________ test_finals_single_stack ___________________________

finals_rig = namespace(rig=LinkedRig(world=<simulator.world.world.SimWorld object at 0x000001D8D377E210>, renderer=<simulator.rende...als0/evidence'), image_dir=WindowsPath('C:/Users/25619/AppData/Local/Temp/pytest-of-25619/pytest-6436/finals0/images'))
wait_until = <function wait_until.<locals>._wait at 0x000001D8D1603600>

    @pytest.mark.timeout(220)  # 两步全流程（建档+抓放+叠放复检）预计 30~120s
    @pytest.mark.asyncio(loop_scope="session")
    async def test_finals_single_stack(finals_rig, wait_until) -> None:
        """总决赛单叠放 1+1（orchestrator 全链）：蓝入黄槽 + 青叠蓝全成功——整卡
        report completed=2、引擎青块精确承载蓝块顶（蓝在黄槽）、播报含叠放步预告、
        报告叠放步 target_kind/dependency_seq 契约（#1844）。
    
        装配在实机数据 rig（runtime 航点 + 实机 FOV + 真实标定回放模型）上跑
        orchestrator 全链（唤醒 → 意图 → start() 建档 → 抓放 → 报告），叠放复检走
        生产默认门（#1819 修复后各门余量充足）。持块中止按设计停 ERROR 待人工
        （HaltRequired 口径）——成功回 IDLE，两者都是整卡终态，都放行到结果断言。
        """
        stack = finals_rig
        images_before = set(stack.image_dir.glob("00_*"))
        stack.ctx.ai = MockAI(intent="task2", assembly_tasks=list(ASSEMBLY_1_1))
    
        async with drive_orchestrator(stack.orch):
            await stack.speech.emit_wakeup()
            assert stack.orch.state is AgentState.WAITING
            await stack.speech.emit_asr("开始装配")
            await wait_until(
                lambda: (
                    any(stack.evidence_dir.glob("report_task2_*"))
                    and stack.orch.state in (AgentState.IDLE, AgentState.ERROR)
                ),
                timeout=_COMPLETION_TIMEOUT_S,
            )
    
        # CAPTURE 真到达仿真（任务流多次拍照落盘新渲染图）
        assert set(stack.image_dir.glob("00_*")) - images_before
    
        # 诊断：任务未全成功时 dump 报告/全量日志/播报
        if not any(f.endswith("task_done.wav") for f in stack.speech.files):
            _report = _load_report(stack.evidence_dir)
            _logs = [f"{m}.{a}: {d}" for m, a, d in stack.recorder.entries]
>           pytest.fail(
                "任务未全成功：\n"
                + json.dumps(_report, ensure_ascii=False, indent=2)
                + "\n=== 全量日志 ===\n"
                + "\n".join(_logs)
                + "\n=== 播报 ===\n"
                + "\n".join(stack.speech.spoken)
            )
E           Failed: 任务未全成功：
E           {
E             "time": "2026-09-25T04:36:23.142",
E             "success": false,
E             "status": "failed",
E             "duration_s": 4.72,
E             "card_total": 2,
E             "completed": 0,
E             "uncompleted": 2,
E             "steps": [
E               {
E                 "seq": 1,
E                 "status": "failed",
E                 "source_kind": "block",
E                 "source_color": "蓝",
E                 "target_kind": "tray",
E                 "target_color": "黄",
E                 "reason": "placement_failed",
E                 "dependency_seq": null,
E                 "recovery": "released_at_target",
E                 "geometry_fingerprint": "b4a730b757cf3b8629b09de0536380720238c93674f94af962b47e6da4c5deda",
E                 "image_evidence": [
E                   "C:\\Users\\25619\\AppData\\Local\\Temp\\pytest-of-25619\\pytest-6436\\finals0\\images\\00_202609250436197918.jpeg",
E                   "C:\\Users\\25619\\AppData\\Local\\Temp\\pytest-of-25619\\pytest-6436\\finals0\\images\\00_202609250436192572.jpeg",
E                   "C:\\Users\\25619\\AppData\\Local\\Temp\\pytest-of-25619\\pytest-6436\\finals0\\images\\00_202609250436230445.jpeg"
E                 ]
E               },
E               {
E                 "seq": 2,
E                 "status": "blocked",
E                 "source_kind": "block",
E                 "source_color": "青",
E                 "target_kind": "block",
E                 "target_color": "蓝",
E                 "reason": "承载方块未放置（第1步未完成）",
E                 "dependency_seq": 1,
E                 "recovery": null,
E                 "geometry_fingerprint": null,
E                 "image_evidence": []
E               }
E             ]
E           }
E           === 全量日志 ===
E           agent.wakeup: 唤醒词检测到，等待语音指令
E           agent.asr_received: 识别文本: 开始装配
E           agent.intent: 意图判断: task2
E           agent.task2_start: 开始执行task2
E           agent.recap: 识别完成，我将执行以下装配指令，共 2 步。
E           agent.mapping_start: 开始槽位建档(站位 target_area_obs)
E           agent.mapping_done: 建档完成,1 个基准位置
E           agent.board_align_skip: 建图槽位不足(1),跳过锚点比对
E           agent.pick_place: 第1步: 蓝→黄
E           robot.obs_skip: 已在观察位 target_area_obs，跳过 goto
E           agent.task_optical_centering: 找槽: 粗拍 (-397.6,306.4)mm → 归中移位 (+84.0,+42.0)mm → 精拍 (-396.5,307.0)mm
E           agent.task_optical_centering: 表面找块: 粗拍 (-431.5,-144.6)mm → 归中移位 (+0.1,-59.0)mm → 精拍 (-431.5,-145.6)mm
E           agent.task_optical_centering: 表面复检: 粗拍候选离期望超先验门，疑似同色托盘槽/贴边截断误检，已按期望位归中复检
E           agent.task_optical_centering: 表面复检: 粗拍 (-481.5,225.7)mm → 归中移位 (+85.1,+42.6)mm → 精拍 (-474.2,229.3)mm
E           agent.place_failed: 蓝→黄 异常（复测异常）
E           === 播报 ===
E           识别完成，我将执行以下装配指令，共 2 步。
E           第1步，把蓝方块放到黄托盘上。
E           蓝方块放置位置不合格，已脱离吸盘，请检查
E           本次装配失败，成功0步，未完成2步

tests\embodied_agent\e2e\test_task2_sim_chain.py:1319: Failed
-------------------------- Captured stderr teardown ---------------------------
ERROR:    Traceback (most recent call last):
  File "D:\code\Embodied-Intelligence\.venv\Lib\site-packages\starlette\routing.py", line 645, in lifespan
    await receive()
  File "D:\code\Embodied-Intelligence\.venv\Lib\site-packages\uvicorn\lifespan\on.py", line 137, in receive
    return await self.receive_queue.get()
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "D:\Python\Lib\asyncio\queues.py", line 186, in get
    await getter
asyncio.exceptions.CancelledError

---------------------------- Captured log teardown ----------------------------
ERROR    uvicorn.error:on.py:134 Traceback (most recent call last):
  File "D:\code\Embodied-Intelligence\.venv\Lib\site-packages\starlette\routing.py", line 645, in lifespan
    await receive()
  File "D:\code\Embodied-Intelligence\.venv\Lib\site-packages\uvicorn\lifespan\on.py", line 137, in receive
    return await self.receive_queue.get()
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "D:\Python\Lib\asyncio\queues.py", line 186, in get
    await getter
asyncio.exceptions.CancelledError
=========================== short test summary info ===========================
FAILED tests/embodied_agent/e2e/test_task2_sim_chain.py::test_finals_single_stack
1 failed in 53.27s
