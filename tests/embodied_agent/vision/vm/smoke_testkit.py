# SPDX-License-Identifier: Apache-2.0
"""vm 冒烟服务端测试装配单一事实源（#1836 收敛自 test_vm_client / test_vm_reconnect）。

importlib 加载 tools/vm_smoke_server/main.py（tools/ 无包结构，不能常规 import）为
模块级 ``smoke``：vm/ 目录内测试一律经本模块消费，不再各自加载。原两文件各执行
一次 exec_module 并向 sys.modules 注入同名 ``vm_smoke_main``（#1722 登记隐患），
收敛后全进程只加载一次。
"""

from __future__ import annotations

import importlib.util
import sys
import threading
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "vm_smoke_main", Path(__file__).resolve().parents[4] / "tools" / "vm_smoke_server" / "main.py"
)
smoke = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = smoke  # dataclass 处理需要在 sys.modules 中可查找
_spec.loader.exec_module(smoke)


class SmokeServerHandle:
    """VmSmokeServer 线程句柄：地址/端口 + stop 收口（shutdown → close → join）。"""

    def __init__(self, server, thread):
        self.server = server
        self.thread = thread
        self.address = server.server_address

    @property
    def port(self) -> int:
        return self.address[1]

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


def start_smoke_server(region="block", *, port=0, **kwargs) -> SmokeServerHandle:
    """起一个冒烟服务端线程（port=0 随机端口，测试可传固定端口模拟重启）。"""
    server = smoke.VmSmokeServer(("127.0.0.1", port), smoke.Scene({}), region, **kwargs)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return SmokeServerHandle(server, thread)
