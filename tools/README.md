# 工具目录

## 组织方式

每个工具独立成包，包名即工具名：

```
tools/<工具名>/
├── __init__.py
├── main.py          # 主入口
├── README.md        # 创建时间、功能清单、作者、用法
└── tests/           # 该工具的测试（无测试则不创建）
```

- 新增工具必须附带 README.md，记录创建时间、所有功能、所有贡献人、用法。
- 工具间不互相 import；共享逻辑提到 src/ 里。

## 工具列表

| 包名 | 用途 | 作者 |
| ------ | ------ | ------ |
| `speech_mock/` | Speech WebSocket mock 服务端（:8765），模拟 EAI_BOX 语音事件 | lscatfish |
| `speech_assets/` | 批量生成预合成 TTS 语音文件 | lscatfish |
| `vm_smoke_server/` | VisionMaster TCP 冒烟模拟服务端（V2.0 协议，--region 定区域；含 CAPTURE 拍照与 HTTP 自定义图像池） | lscatfish |
| `vm_tcp_test/` | VisionMaster TCP 协议全面测试（六色/边界/连续/恢复） | lscatfish |
| `optix_probe/` | #914/#924 OptiX 生产 wheel 正式测量 harness（六色 + 200ms 门槛；native 实现在 `native/simulator_optix/`） | lscatfish |
| `benchmarks/` | 一次性基准脚本（如 tts_cpu_vs_gpu.py），非独立包、无 README | lscatfish |
| `field_env_check.py` | 赛场急救单文件：一屏确认实机/仿真配置、标定关键位、代码版本（用法见脚本 docstring） | lscatfish |
| `field_game_report.py` | 赛场急救单文件：一局速览（步骤结果/复检失败明细/颜色链事件/语音/错误） | lscatfish |
| `field_color_audit.py` | 赛场急救单文件：颜色档案冲突审计 + HSV 落窗查询 + 现场照片色块诊断 | lscatfish |
| `field_recheck_trace.py` | 赛场急救单文件：按颜色/步号过滤日志的复检链轨迹 | lscatfish |
| `task2_verify/` | 任务二验证套件（CLI，非 pytest）：实机数据 rig 跑真实业务管线全流程（S 系列 + 总决赛 + 标定 e×旋转归因），场景失败=业务问题暴露 | lscatfish |

各工具的用法见其自身 README.md。
