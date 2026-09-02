# SPDX-License-Identifier: Apache-2.0
"""run_pc_service 的 loguru sink 配置（issue #124）。

GUI 启动语音服务时把 stderr 重定向到 console 捕获文件；loguru 默认 stderr sink
是 DEBUG 级，5s 一条的看门狗心跳（"pc hb alive"）会淹没该文件。重配后：
- stderr 只留 WARNING+（console 文件回归崩溃/告警取证本位）；
- INFO+ 仍写 speech_*.log JSONL 文件（Web 日志查看器的数据源）。
"""

from __future__ import annotations

import sys
from unittest.mock import patch

from embodied_agent.speech.pc import pc_service

# 接线锁豁免（tests/AGENTS.md 核心纪律 2 接线锁条款，issue #685）：_JsonFileSink 为
# 私有类名 import，仅作 isinstance 装配身份断言（验证 configure_logging 挂了 JSONL 文件
# sink），非读取内部状态；该类未列入 #790 公开化清单，保留留档，不改为 obj._member 口径。
from embodied_agent.speech.pc.pc_service import _JsonFileSink


def test_configure_logging_stderr_warning_file_info(tmp_path):
    with (
        patch.object(pc_service.logger, "remove") as remove_mock,
        patch.object(pc_service.logger, "add") as add_mock,
    ):
        pc_service.configure_logging(tmp_path)

    remove_mock.assert_called_once_with()
    assert add_mock.call_count == 2

    # 第一个 sink：stderr，WARNING 级——DEBUG 心跳不进 console 捕获文件
    stderr_args, stderr_kwargs = add_mock.call_args_list[0]
    assert stderr_args[0] is sys.stderr
    assert stderr_kwargs["level"] == "WARNING"

    # 第二个 sink：JSONL 文件，INFO 级，文件名仍是 speech_* 前缀（Web 日志源）
    file_args, file_kwargs = add_mock.call_args_list[1]
    assert isinstance(file_args[0], _JsonFileSink)
    assert file_kwargs["level"] == "INFO"
    created = [p.name for p in tmp_path.glob("speech_*.log")]
    assert len(created) == 1


def test_configure_logging_file_sink_failure_nonfatal(tmp_path):
    """文件 sink 启动失败不阻塞语音服务（目录不可写等场景）。"""
    with (
        patch.object(pc_service.logger, "remove"),
        patch.object(
            pc_service.logger,
            "add",
            side_effect=[0, OSError("disk read-only")],
        ) as add_mock,
    ):
        pc_service.configure_logging(tmp_path)  # 不抛异常

    assert add_mock.call_count == 2
