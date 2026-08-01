"""
指标收集器

收集和存储检测指标，用于后续分析。
"""

import json
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional


class MetricsCollector:
    """指标收集器"""

    def __init__(self, output_dir: Path, save_interval: int = 100):
        """
        初始化指标收集器

        Args:
            output_dir: 输出目录
            save_interval: 保存间隔（多少条记录保存一次）
        """
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.save_interval = save_interval

        # 指标记录
        self.records: List[Dict] = []
        self.record_count = 0

        # 文件路径
        self.metrics_file = self.output_dir / f"metrics_{datetime.now().strftime('%Y%m%d_%H%M%S')}.jsonl"

    def record_detection(
        self,
        detected: bool,
        probability: float,
        vad_prob: Optional[float] = None,
        inference_time: Optional[float] = None,
        metadata: Optional[Dict] = None,
    ):
        """
        记录检测事件

        Args:
            detected: 是否检测到唤醒词
            probability: 检测概率
            vad_prob: VAD 概率
            inference_time: 推理时间（秒）
            metadata: 额外的元数据
        """
        record = {
            "timestamp": time.time(),
            "datetime": datetime.now().isoformat(),
            "detected": detected,
            "probability": probability,
            "vad_prob": vad_prob,
            "inference_time": inference_time,
            "metadata": metadata or {},
        }

        self.records.append(record)
        self.record_count += 1

        # 定期保存
        if self.record_count % self.save_interval == 0:
            self.save()

    def save(self):
        """保存指标到文件"""
        if not self.records:
            return

        # 追加写入 JSONL 文件
        with open(self.metrics_file, "a", encoding="utf-8") as f:
            for record in self.records:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")

        print(f"已保存 {len(self.records)} 条指标记录到 {self.metrics_file}")
        self.records.clear()

    def load_metrics(self, metrics_file: Optional[Path] = None) -> List[Dict]:
        """
        加载指标记录

        Args:
            metrics_file: 指标文件路径（None 则加载最新文件）

        Returns:
            指标记录列表
        """
        if metrics_file is None:
            # 找到最新的指标文件
            metrics_files = sorted(self.output_dir.glob("metrics_*.jsonl"))
            if not metrics_files:
                return []
            metrics_file = metrics_files[-1]

        records = []
        with open(metrics_file, "r", encoding="utf-8") as f:
            for line in f:
                records.append(json.loads(line))

        return records

    def analyze_metrics(self, records: Optional[List[Dict]] = None) -> Dict:
        """
        分析指标记录

        Args:
            records: 指标记录列表（None 则加载最新记录）

        Returns:
            分析结果字典
        """
        if records is None:
            records = self.load_metrics()

        if not records:
            return {}

        # 统计检测事件
        total_records = len(records)
        detected_records = [r for r in records if r["detected"]]
        total_detections = len(detected_records)

        # 计算概率统计
        probabilities = [r["probability"] for r in records]
        detected_probs = [r["probability"] for r in detected_records]

        # 计算推理时间统计
        inference_times = [r["inference_time"] for r in records if r.get("inference_time") is not None]

        analysis = {
            "total_records": total_records,
            "total_detections": total_detections,
            "detection_rate": total_detections / total_records if total_records > 0 else 0,
            "probability": {
                "mean": sum(probabilities) / len(probabilities) if probabilities else 0,
                "min": min(probabilities) if probabilities else 0,
                "max": max(probabilities) if probabilities else 0,
            },
            "detected_probability": {
                "mean": sum(detected_probs) / len(detected_probs) if detected_probs else 0,
                "min": min(detected_probs) if detected_probs else 0,
                "max": max(detected_probs) if detected_probs else 0,
            },
        }

        if inference_times:
            analysis["inference_time"] = {
                "mean": sum(inference_times) / len(inference_times),
                "min": min(inference_times),
                "max": max(inference_times),
            }

        return analysis

    def close(self):
        """关闭收集器"""
        self.save()
