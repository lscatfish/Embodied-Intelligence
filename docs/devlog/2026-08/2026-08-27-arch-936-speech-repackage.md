# 2026-08-27 arch #936：speech 12 文件平铺收编 client/ 与 pc/ 子包

issue：[#936](https://github.com/lscatfish/Embodied-Intelligence/issues/936)（母票：agent 模块目录收编与去重）。纯位置迁移，零逻辑改动，全部变更 = import 路径 + 文档。

## 功能点

### 目录树 before → after

```text
before（顶层 12 平铺 + engines/）        after
speech/                                  speech/
  __init__.py（零 re-export，维持）         __init__.py（零 re-export，维持）
  client.py        ──┐                     client/            # Agent 端消费面
  announcer.py     ──┼─ git mv ──►          __init__.py（零 re-export，新建）
  health_probe.py  ──┘                     client.py / announcer.py / health_probe.py
  pc_service.py    ──┐                     pc/                # PC 推理服务（speech_dist 部署源）
  session.py       ──┤                     __init__.py（零 re-export，新建）
  vad.py           ──┼─ git mv ──►          pc_service.py / session.py / vad.py / bridge.py
  bridge.py        ──┘                     engines/           # 不动
  config.py / protocol.py /               config.py / protocol.py / audio_io.py / backoff.py
  audio_io.py / backoff.py                eai_bridge.py       # 盒子桥接（bridge_dist 部署源），留顶层
  eai_bridge.py / engines/（均不动）
```

- 文件名一律不改，保部署包按文件名映射拷贝的稳定性。
- 包内互引三处改新路径：`pc/pc_service.py` → `pc.bridge`/`pc.session`，`pc/session.py` → `pc.vad`；client/ 内无互引（client.py 仅引顶层 backoff）。
- 外部消费方 30 文件（src 6 + tests 24）import 与 `patch()` 字符串同步改写：SpeechClient/Announcer/health_probe → `embodied_agent.speech.client.*`，pc_service/session/vad → `embodied_agent.speech.pc.*`。

### 部署同步纪律变更（不改部署包文件本身）

- `speech/AGENTS.md` 文件地图整节重写（client/ / pc/ / 顶层共享层三分组）；「改代码必须同步部署包」条目改写：bridge_dist 清单不变（四文件仍顶层可寻址），speech_dist 清单改 `pc/pc_service.py` → speech_dist/pc_service.py（去子包铺平）、`pc/session.py`、`pc/vad.py` + config/protocol/audio_io/engines；补 import 改写规则「子包路径 `embodied_agent.speech.pc.X` / `embodied_agent.speech.client.X` 一并改为裸 `X`」。
- `deploy/AGENTS.md` 同步映射表同口径改写；`src/embodied_agent/AGENTS.md` health.py 条目中 `speech/health_probe.py` 路径引用同步为新路径。
- 部署包 `deploy/linux/bridge_dist`、`deploy/linux/speech_dist` 零拷贝零改动；`test_box_speech_pipeline.py`/`test_box_log_push.py` 走 sys.path 铺平 import 部署包，不受影响。

## 测试结果

- `uv run ruff format src/ tests/` + `uv run ruff check src/ tests/`：通过（ruff 顺手修了路径变更引起的两处 import 字母序 + 一处长行折行）。
- 验收子集 `uv run pytest tests/embodied_agent/speech/ tests/embodied_agent/agent/ tests/embodied_agent/gui/ tests/embodied_agent/net/ -v`：857 passed, 16 skipped。
- 全量 `uv run pytest tests/ -q`：2043 passed, 21 skipped, 1 failed——`e2e/test_task2_linked_flow.py::TestAllDoneRound::test_task1_then_task2_reaches_all_done@webgl_gpu` 全量负载下超时（票外已知偶发，单跑该文件 2 passed 即过，非本票引入）。
- CLI 冒烟：`embodied-agent speech pc --help` / `embodied-agent speech eai-bridge --help` 均正常加载（exit 0）。
- 残留扫描（方案验收原文 grep）零残留。

## 遗留问题

- webgl_gpu e2e 偶发超时为既有票外问题，未处理；若持续恶化需单开 issue。
- 部署包文件本票未同步铺平（内容零改动故无需同步）；后续真改 `pc/pc_service.py` 等内容时按 speech/AGENTS.md 新映射同步。
