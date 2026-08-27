# SPDX-License-Identifier: Apache-2.0
"""盒子端推理服务入口：uvicorn 启动 FastAPI 语音服务。"""

from pc_service import run_box_service

if __name__ == "__main__":
    run_box_service()
