"""九点标定脚本（预留，用户后续实现）。

控制机械臂在 9 个位置拍照，
对比 VM 返回坐标和机械臂实际坐标，
计算映射矩阵，保存在 VM 内部。
"""

from __future__ import annotations


class NinePointCalibration:
    """九点标定程序。TODO: 用户后续实现。"""

    def run_calibration(self, robot, vm_client) -> dict:
        """执行九点标定流程，返回标定参数。"""
        raise NotImplementedError("九点标定待实现")

    def save(self, path: str) -> None:
        """保存标定结果到文件。"""
        raise NotImplementedError("九点标定待实现")

    def load(self, path: str) -> dict:
        """加载已有标定结果。"""
        raise NotImplementedError("九点标定待实现")
