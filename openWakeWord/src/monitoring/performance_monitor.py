"""
性能监控器

监控推理延迟、内存使用、CPU 使用率等性能指标。
"""

import time
import psutil
import threading
from collections import deque
from typing import Dict, Optional


class PerformanceMonitor:
    """性能监控器"""

    def __init__(self, window_size: int = 100):
        """
        初始化性能监控器

        Args:
            window_size: 滑动窗口大小
        """
        self.window_size = window_size

        # 性能指标
        self.inference_times = deque(maxlen=window_size)
        self.memory_usage = deque(maxlen=window_size)
        self.cpu_usage = deque(maxlen=window_size)

        # 统计信息
        self.total_inferences = 0
        self.total_detections = 0

        # 进程对象
        self.process = psutil.Process()

        # 监控线程
        self.monitoring = False
        self.monitor_thread: Optional[threading.Thread] = None

    def start_monitoring(self, interval: float = 1.0):
        """
        启动监控

        Args:
            interval: 监控间隔（秒）
        """
        if self.monitoring:
            return

        self.monitoring = True
        self.monitor_thread = threading.Thread(target=self._monitor_loop, args=(interval,), daemon=True)
        self.monitor_thread.start()
        print("性能监控已启动")

    def stop_monitoring(self):
        """停止监控"""
        self.monitoring = False
        if self.monitor_thread is not None:
            self.monitor_thread.join(timeout=2.0)
        print("性能监控已停止")

    def _monitor_loop(self, interval: float):
        """监控循环"""
        while self.monitoring:
            # 记录内存使用
            memory_info = self.process.memory_info()
            self.memory_usage.append(memory_info.rss / 1024 / 1024)  # MB

            # 记录 CPU 使用率
            cpu_percent = self.process.cpu_percent(interval=interval)
            self.cpu_usage.append(cpu_percent)

    def record_inference(self, inference_time: float):
        """
        记录推理时间

        Args:
            inference_time: 推理时间（秒）
        """
        self.inference_times.append(inference_time * 1000)  # 转换为毫秒
        self.total_inferences += 1

    def record_detection(self):
        """记录检测事件"""
        self.total_detections += 1

    def get_stats(self) -> Dict:
        """
        获取统计信息

        Returns:
            统计信息字典
        """
        stats = {
            "total_inferences": self.total_inferences,
            "total_detections": self.total_detections,
            "detection_rate": self.total_detections / max(self.total_inferences, 1),
        }

        # 推理时间统计
        if self.inference_times:
            stats["inference_time"] = {
                "mean": sum(self.inference_times) / len(self.inference_times),
                "min": min(self.inference_times),
                "max": max(self.inference_times),
                "p50": sorted(self.inference_times)[len(self.inference_times) // 2],
                "p95": sorted(self.inference_times)[int(len(self.inference_times) * 0.95)],
                "p99": sorted(self.inference_times)[int(len(self.inference_times) * 0.99)],
            }

        # 内存使用统计
        if self.memory_usage:
            stats["memory_usage"] = {
                "current": self.memory_usage[-1],
                "mean": sum(self.memory_usage) / len(self.memory_usage),
                "max": max(self.memory_usage),
            }

        # CPU 使用统计
        if self.cpu_usage:
            stats["cpu_usage"] = {
                "current": self.cpu_usage[-1],
                "mean": sum(self.cpu_usage) / len(self.cpu_usage),
                "max": max(self.cpu_usage),
            }

        return stats

    def print_stats(self):
        """打印统计信息"""
        stats = self.get_stats()

        print("\n" + "=" * 60)
        print("性能统计")
        print("=" * 60)
        print(f"总推理次数: {stats['total_inferences']}")
        print(f"总检测次数: {stats['total_detections']}")
        print(f"检测率: {stats['detection_rate']:.2%}")

        if "inference_time" in stats:
            print(f"\n推理时间 (ms):")
            print(f"  平均: {stats['inference_time']['mean']:.2f}")
            print(f"  最小: {stats['inference_time']['min']:.2f}")
            print(f"  最大: {stats['inference_time']['max']:.2f}")
            print(f"  P50: {stats['inference_time']['p50']:.2f}")
            print(f"  P95: {stats['inference_time']['p95']:.2f}")
            print(f"  P99: {stats['inference_time']['p99']:.2f}")

        if "memory_usage" in stats:
            print(f"\n内存使用 (MB):")
            print(f"  当前: {stats['memory_usage']['current']:.2f}")
            print(f"  平均: {stats['memory_usage']['mean']:.2f}")
            print(f"  最大: {stats['memory_usage']['max']:.2f}")

        if "cpu_usage" in stats:
            print(f"\nCPU 使用率 (%):")
            print(f"  当前: {stats['cpu_usage']['current']:.2f}")
            print(f"  平均: {stats['cpu_usage']['mean']:.2f}")
            print(f"  最大: {stats['cpu_usage']['max']:.2f}")

        print("=" * 60)

    def reset(self):
        """重置统计信息"""
        self.inference_times.clear()
        self.memory_usage.clear()
        self.cpu_usage.clear()
        self.total_inferences = 0
        self.total_detections = 0
