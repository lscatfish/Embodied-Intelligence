# SPDX-License-Identifier: Apache-2.0
"""点动步长校验原子（plane/homography 两域共享，#853 环解法）。

plane 与 homography 两会话共用的平移点动步长表与合法性谓词——纯常量 + 纯谓词、
零依赖、无 I/O。原实现位于 ``plane/session.py``，因 plane↔homography 双向 import
构成的顺序敏感循环 import（issue #853）下沉为 calibration 域内中立小模块，两域消费方
一律直连本文件，环断开。
"""

# 平移点动步长表（mm）：z 高度用户逐档控制，细步防撞（原复用垂直度尖点表，#648 尖点下线后本地化）
JOG_TRANSLATION_STEPS_MM = (0.5, 1.0, 2.0, 5.0, 10.0)


def is_valid_jog_step_mm(step_mm: float) -> bool:
    """会话内平移点动步长合法性：步长表首尾闭区间（issue #667 期 4b）。

    统一面板（ArmMovePanel）步长滑块为自由整数值，白名单粒度退役；安全上限
    不变——超过表内最大档（10mm）依旧拒绝（贴近工件触摸时大步长危险）。
    homography/plane 两会话共用本单点实现。
    """
    return JOG_TRANSLATION_STEPS_MM[0] <= step_mm <= JOG_TRANSLATION_STEPS_MM[-1]
