"""网络抽象层：行分隔 TCP 客户端基类 + HTTP 客户端工厂（共享 SSLContext）。"""

from embodied_agent.net.http import new_async_client, new_client, shared_ssl_context
from embodied_agent.net.tcp_line_client import TcpLineClient

__all__ = ["TcpLineClient", "new_async_client", "new_client", "shared_ssl_context"]
