# SPDX-License-Identifier: Apache-2.0
"""gui/ops/speech 子包：语音运维五件（issue #839）。

语音服务生命周期（service）、推理位置切换事务（location）、双端 .env 读写
（env / box_env）、盒子端推理部署（box_deploy）。纯内部组织子包，无对外转发；
消费方直连各模块（`gui.ops.speech.service` 等），不在本包做再导出。
"""
