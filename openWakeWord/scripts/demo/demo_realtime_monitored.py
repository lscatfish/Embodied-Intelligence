"""
"小具同学"唤醒词实时检测 Demo - 带性能监控版本

集成性能监控和指标收集，实时监控系统性能。

用法：
    uv run python demo_realtime_monitored.py [--model-type mlp|cnn1d|sgd]
"""

import argparse
import pickle
import time
from pathlib import Path

import numpy as np
import sounddevice as sd

from src.detector.enhanced_detector import EnhancedWakeWordDetector
from src.models.neural_classifier import WakeWordClassifier
from src.monitoring import PerformanceMonitor, MetricsCollector

PROJECT_ROOT = Path(__file__).parent.parent.parent
MODELS_DIR = PROJECT_ROOT / "src" / "models"
OUTPUT_DIR = PROJECT_ROOT / "output"

SAMPLE_RATE = 16000
CHUNK_SIZE = 1280  # 80ms，与 openWakeWord 一致


def load_classifier(model_type: str, device: str = "cpu"):
    """加载分类器"""
    if model_type in ["mlp", "cnn1d"]:
        model_path = OUTPUT_DIR / f"xiaoju_wakeword_{model_type}.pkl"
        if not model_path.exists():
            print(f"错误：神经网络模型文件不存在: {model_path}")
            print(f"请先运行: uv run python train_neural.py --model-type {model_type}")
            return None

        classifier = WakeWordClassifier.load(model_path, device=device)
        print(f"已加载神经网络模型: {model_path}")

        metadata_path = OUTPUT_DIR / f"xiaoju_wakeword_{model_type}_metadata.json"
        optimal_threshold = 0.6
        if metadata_path.exists():
            import json
            with open(metadata_path, "r", encoding="utf-8") as f:
                metadata = json.load(f)
                optimal_threshold = metadata.get("optimal_threshold", 0.6)
            print(f"最优阈值: {optimal_threshold:.4f}")

        return classifier, optimal_threshold

    else:
        model_path = OUTPUT_DIR / "xiaoju_wakeword.pkl"
        if not model_path.exists():
            print(f"错误：模型文件不存在: {model_path}")
            print("请先运行: uv run python train_model.py")
            return None

        with open(model_path, "rb") as f:
            data = pickle.load(f)
        classifier = data["model"]
        print(f"已加载 sklearn 模型: {model_path}")
        return classifier, 0.6


def main():
    parser = argparse.ArgumentParser(description="小具同学唤醒词实时检测 - 带性能监控版本")
    parser.add_argument(
        "--model-type",
        type=str,
        default="mlp",
        choices=["mlp", "cnn1d", "sgd"],
        help="模型类型",
    )
    parser.add_argument("--threshold", type=float, default=None, help="检测阈值")
    parser.add_argument("--vad-threshold", type=float, default=0.5, help="VAD 阈值")
    parser.add_argument("--no-vad", action="store_true", help="禁用 VAD")
    parser.add_argument("--no-noise-suppression", action="store_true", help="禁用噪声抑制")
    parser.add_argument("--device", type=int, default=None, help="音频输入设备索引")
    parser.add_argument("--list-devices", action="store_true", help="列出音频设备")
    parser.add_argument("--use-gpu", action="store_true", help="使用 GPU 加速")
    parser.add_argument("--metrics-dir", type=str, default="metrics", help="指标输出目录")
    args = parser.parse_args()

    if args.list_devices:
        print(sd.query_devices())
        return

    device = "cuda" if args.use_gpu else "cpu"

    # 加载分类器
    result = load_classifier(args.model_type, device=device)
    if result is None:
        return
    classifier, optimal_threshold = result

    # 使用最优阈值或用户指定阈值
    threshold = args.threshold if args.threshold is not None else optimal_threshold

    # 创建增强版检测器
    detector = EnhancedWakeWordDetector(
        melspec_path=MODELS_DIR / "melspectrogram.onnx",
        embedding_path=MODELS_DIR / "embedding_model.onnx",
        classifier=classifier,
        n_feature_frames=16,
        vad_threshold=args.vad_threshold,
        detection_threshold=threshold,
        cooldown_seconds=2.0,
        use_vad=not args.no_vad,
        use_noise_suppression=not args.no_noise_suppression,
        device=device,
    )

    # 创建性能监控器
    monitor = PerformanceMonitor(window_size=100)
    monitor.start_monitoring(interval=1.0)

    # 创建指标收集器
    metrics_collector = MetricsCollector(output_dir=Path(args.metrics_dir), save_interval=100)

    print(f"\n{'=' * 70}")
    print(f"  小具同学 唤醒词检测 Demo - 带性能监控版本")
    print(f"  模型类型: {args.model_type.upper()}")
    print(f"  检测阈值: {threshold:.4f}")
    print(f"  VAD 阈值: {args.vad_threshold}")
    print(f"  VAD 状态: {'启用' if not args.no_vad else '禁用'}")
    print(f"  噪声抑制: {'启用' if not args.no_noise_suppression else '禁用'}")
    print(f"  设备: {device}")
    print(f"  指标目录: {args.metrics_dir}")
    print(f"  按 Ctrl+C 退出")
    print(f"{'=' * 70}\n")
    print("正在监听...\n")

    last_print_time = time.time()

    def audio_callback(indata, frames, time_info, status):
        nonlocal last_print_time

        if status:
            print(f"[音频状态] {status}")

        audio_int16 = (indata[:, 0] * 32767).astype(np.int16)

        # 记录推理时间
        start_time = time.time()
        result = detector.process_audio_chunk(audio_int16)
        inference_time = time.time() - start_time

        # 记录性能指标
        monitor.record_inference(inference_time)

        if result is not None:
            # 记录检测指标
            metrics_collector.record_detection(
                detected=result["detected"],
                probability=result["probability"],
                vad_prob=result.get("vad_prob"),
                inference_time=inference_time,
            )

            if result["detected"]:
                monitor.record_detection()
                print(f"\n  >>> 检测到唤醒词「小具同学」! (置信度: {result['probability']:.3f}, 第 {result['count']} 次) <<<")
            elif result.get("is_speech", False) and result["probability"] >= threshold * 0.7:
                # 接近阈值时显示指示
                prob = result["probability"]
                vad_prob = result.get("vad_prob", 0.0)
                bar = "█" * int(prob * 20) + "░" * (20 - int(prob * 20))
                print(f"\r  [{bar}] 检测: {prob:.3f} | VAD: {vad_prob:.3f}", end="", flush=True)

            # 定期打印统计信息
            now = time.time()
            if now - last_print_time > 10.0:
                stats = detector.get_stats()
                perf_stats = monitor.get_stats()

                print(f"\n  [统计] 总块数: {stats['total_chunks']}, 语音块: {stats['speech_chunks']}, 检测次数: {stats['detection_count']}")
                if "inference_time" in perf_stats:
                    print(f"  [性能] 平均推理时间: {perf_stats['inference_time']['mean']:.2f}ms, "
                          f"P95: {perf_stats['inference_time']['p95']:.2f}ms")
                if "memory_usage" in perf_stats:
                    print(f"  [资源] 内存使用: {perf_stats['memory_usage']['current']:.2f}MB, "
                          f"CPU: {perf_stats['cpu_usage']['current']:.2f}%")

                last_print_time = now

    try:
        with sd.InputStream(
            samplerate=SAMPLE_RATE,
            channels=1,
            dtype="float32",
            blocksize=CHUNK_SIZE,
            device=args.device,
            callback=audio_callback,
        ):
            while True:
                sd.sleep(100)
    except KeyboardInterrupt:
        print(f"\n\n{'=' * 70}")
        print(f"检测结束")
        print(f"{'=' * 70}")

        # 打印性能统计
        monitor.print_stats()

        # 打印检测统计
        stats = detector.get_stats()
        print(f"\n检测统计:")
        print(f"  总音频块数: {stats['total_chunks']}")
        print(f"  语音块数: {stats['speech_chunks']}")
        print(f"  噪声抑制块数: {stats['noise_suppressed_chunks']}")
        print(f"  检测次数: {stats['detection_count']}")

        # 分析指标
        print(f"\n分析指标...")
        analysis = metrics_collector.analyze_metrics()
        if analysis:
            print(f"  总记录数: {analysis['total_records']}")
            print(f"  检测率: {analysis['detection_rate']:.2%}")
            print(f"  平均检测概率: {analysis['probability']['mean']:.3f}")
            if "inference_time" in analysis:
                print(f"  平均推理时间: {analysis['inference_time']['mean']*1000:.2f}ms")

        # 关闭收集器
        metrics_collector.close()
        monitor.stop_monitoring()

        print(f"\n指标已保存到: {args.metrics_dir}")


if __name__ == "__main__":
    main()
