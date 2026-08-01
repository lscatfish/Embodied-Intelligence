"""
生成综合评估报告

比较多个模型的性能，生成详细的评估报告和可视化图表。

用法：
    uv run python generate_evaluation_report.py [--models mlp cnn1d sgd]
"""

import argparse
import json
from pathlib import Path
from typing import List, Dict

import matplotlib.pyplot as plt
import numpy as np
import seaborn as sns

PROJECT_ROOT = Path(__file__).parent.parent.parent

# 设置绘图风格
sns.set_style("whitegrid")
plt.rcParams["font.sans-serif"] = ["SimHei", "DejaVu Sans"]
plt.rcParams["axes.unicode_minus"] = False


def load_evaluation_results(model_types: List[str], results_dir: Path) -> Dict[str, dict]:
    """加载评估结果"""
    results = {}
    for model_type in model_types:
        summary_path = results_dir / f"evaluation_summary_{model_type}.json"
        if summary_path.exists():
            with open(summary_path, "r", encoding="utf-8") as f:
                results[model_type] = json.load(f)
        else:
            print(f"警告: 未找到 {model_type} 的评估结果: {summary_path}")
    return results


def plot_model_comparison(results: Dict[str, dict], save_path: Path):
    """绘制模型对比图"""
    model_types = list(results.keys())
    metrics = ["accuracy", "roc_auc", "eer"]
    metric_names = ["准确率", "ROC AUC", "EER (越低越好)"]

    fig, axes = plt.subplots(1, 3, figsize=(18, 5))

    for idx, (metric, name) in enumerate(zip(metrics, metric_names)):
        values = [results[mt][metric] for mt in model_types]

        # 对于 EER，值越小越好
        if metric == "eer":
            colors = ["green" if v == min(values) else "skyblue" for v in values]
        else:
            colors = ["green" if v == max(values) else "skyblue" for v in values]

        axes[idx].bar(model_types, values, color=colors, alpha=0.7, edgecolor="black")
        axes[idx].set_ylabel(name, fontsize=12)
        axes[idx].set_xlabel("模型类型", fontsize=12)
        axes[idx].set_title(f"{name}对比", fontsize=14, fontweight="bold")
        axes[idx].grid(axis="y", alpha=0.3)

        # 添加数值标签
        for i, v in enumerate(values):
            axes[idx].text(i, v, f"{v:.4f}", ha="center", va="bottom", fontsize=10)

    plt.tight_layout()
    plt.savefig(save_path, dpi=300, bbox_inches="tight")
    plt.close()

    print(f"模型对比图已保存: {save_path}")


def plot_far_frr_comparison(results: Dict[str, dict], save_path: Path):
    """绘制 FAR-FRR 对比图"""
    fig, ax = plt.subplots(figsize=(10, 8))

    for model_type, result in results.items():
        detailed_results = result["detailed_results"]
        y_true = [r["label"] for r in detailed_results]
        y_scores = [r["max_prob"] for r in detailed_results]

        # 计算 FAR 和 FRR
        thresholds = np.linspace(0, 1, 100)
        far_list = []
        frr_list = []

        for threshold in thresholds:
            fp = sum(1 for i, label in enumerate(y_true) if label == 0 and y_scores[i] >= threshold)
            tn = sum(1 for i, label in enumerate(y_true) if label == 0 and y_scores[i] < threshold)
            fn = sum(1 for i, label in enumerate(y_true) if label == 1 and y_scores[i] < threshold)
            tp = sum(1 for i, label in enumerate(y_true) if label == 1 and y_scores[i] >= threshold)

            far = fp / (fp + tn) if (fp + tn) > 0 else 0
            frr = fn / (fn + tp) if (fn + tp) > 0 else 0

            far_list.append(far)
            frr_list.append(frr)

        ax.plot(far_list, frr_list, label=model_type.upper(), linewidth=2)

    # 绘制对角线（EER 线）
    ax.plot([0, 1], [0, 1], "k--", label="EER 线", alpha=0.5)

    ax.set_xlabel("FAR (False Accept Rate)", fontsize=12)
    ax.set_ylabel("FRR (False Reject Rate)", fontsize=12)
    ax.set_title("FAR-FRR 曲线对比", fontsize=14, fontweight="bold")
    ax.legend(fontsize=10)
    ax.grid(True, alpha=0.3)
    ax.set_xlim([0, 1])
    ax.set_ylim([0, 1])

    plt.tight_layout()
    plt.savefig(save_path, dpi=300, bbox_inches="tight")
    plt.close()

    print(f"FAR-FRR 对比图已保存: {save_path}")


def plot_threshold_analysis(results: Dict[str, dict], save_path: Path):
    """绘制阈值分析图"""
    fig, axes = plt.subplots(2, 2, figsize=(16, 12))

    for model_type, result in results.items():
        detailed_results = result["detailed_results"]
        y_true = [r["label"] for r in detailed_results]
        y_scores = [r["max_prob"] for r in detailed_results]

        thresholds = np.linspace(0, 1, 100)
        far_list = []
        frr_list = []
        accuracy_list = []

        for threshold in thresholds:
            fp = sum(1 for i, label in enumerate(y_true) if label == 0 and y_scores[i] >= threshold)
            tn = sum(1 for i, label in enumerate(y_true) if label == 0 and y_scores[i] < threshold)
            fn = sum(1 for i, label in enumerate(y_true) if label == 1 and y_scores[i] < threshold)
            tp = sum(1 for i, label in enumerate(y_true) if label == 1 and y_scores[i] >= threshold)

            far = fp / (fp + tn) if (fp + tn) > 0 else 0
            frr = fn / (fn + tp) if (fn + tp) > 0 else 0
            accuracy = (tp + tn) / (tp + tn + fp + fn) if (tp + tn + fp + fn) > 0 else 0

            far_list.append(far)
            frr_list.append(frr)
            accuracy_list.append(accuracy)

        # FAR 曲线
        axes[0, 0].plot(thresholds, far_list, label=model_type.upper(), linewidth=2)
        # FRR 曲线
        axes[0, 1].plot(thresholds, frr_list, label=model_type.upper(), linewidth=2)
        # 准确率曲线
        axes[1, 0].plot(thresholds, accuracy_list, label=model_type.upper(), linewidth=2)
        # FAR-FRR 差值
        axes[1, 1].plot(thresholds, np.abs(np.array(far_list) - np.array(frr_list)), label=model_type.upper(), linewidth=2)

    # 设置子图标题和标签
    axes[0, 0].set_title("FAR vs 阈值", fontsize=12, fontweight="bold")
    axes[0, 0].set_xlabel("阈值")
    axes[0, 0].set_ylabel("FAR")
    axes[0, 0].legend()
    axes[0, 0].grid(True, alpha=0.3)

    axes[0, 1].set_title("FRR vs 阈值", fontsize=12, fontweight="bold")
    axes[0, 1].set_xlabel("阈值")
    axes[0, 1].set_ylabel("FRR")
    axes[0, 1].legend()
    axes[0, 1].grid(True, alpha=0.3)

    axes[1, 0].set_title("准确率 vs 阈值", fontsize=12, fontweight="bold")
    axes[1, 0].set_xlabel("阈值")
    axes[1, 0].set_ylabel("准确率")
    axes[1, 0].legend()
    axes[1, 0].grid(True, alpha=0.3)

    axes[1, 1].set_title("|FAR - FRR| vs 阈值", fontsize=12, fontweight="bold")
    axes[1, 1].set_xlabel("阈值")
    axes[1, 1].set_ylabel("|FAR - FRR|")
    axes[1, 1].legend()
    axes[1, 1].grid(True, alpha=0.3)

    plt.tight_layout()
    plt.savefig(save_path, dpi=300, bbox_inches="tight")
    plt.close()

    print(f"阈值分析图已保存: {save_path}")


def generate_markdown_report(results: Dict[str, dict], save_path: Path):
    """生成 Markdown 格式的评估报告"""
    report = []
    report.append("# 唤醒词检测模型评估报告\n")
    report.append("## 概述\n")
    report.append("本报告对比了不同模型在「小具同学」唤醒词检测任务上的性能。\n")

    report.append("## 模型性能对比\n")
    report.append("| 模型 | 准确率 | ROC AUC | EER | 最优阈值 |")
    report.append("|------|--------|---------|-----|----------|")

    for model_type, result in results.items():
        report.append(
            f"| {model_type.upper()} | {result['accuracy']:.4f} | {result['roc_auc']:.4f} | "
            f"{result['eer']:.4f} | {result['optimal_threshold']:.4f} |"
        )

    report.append("\n## 详细指标\n")

    for model_type, result in results.items():
        report.append(f"\n### {model_type.upper()} 模型\n")
        report.append(f"- **总样本数**: {result['total_samples']}")
        report.append(f"- **正样本数**: {result['positive_samples']}")
        report.append(f"- **负样本数**: {result['negative_samples']}")
        report.append(f"- **准确率**: {result['accuracy']:.4f}")
        report.append(f"- **ROC AUC**: {result['roc_auc']:.4f}")
        report.append(f"- **EER**: {result['eer']:.4f}")
        report.append(f"- **EER 阈值**: {result['eer_threshold']:.4f}")
        report.append(f"- **最优阈值**: {result['optimal_threshold']:.4f}")

    report.append("\n## 推荐模型\n")

    # 找到最佳模型
    best_model = max(results.items(), key=lambda x: x[1]["roc_auc"])
    report.append(f"根据 ROC AUC 指标，推荐使用 **{best_model[0].upper()}** 模型。\n")
    report.append(f"- ROC AUC: {best_model[1]['roc_auc']:.4f}")
    report.append(f"- EER: {best_model[1]['eer']:.4f}")
    report.append(f"- 推荐阈值: {best_model[1]['optimal_threshold']:.4f}")

    report.append("\n## 使用建议\n")
    report.append("1. **阈值选择**: 根据实际应用场景调整阈值")
    report.append("   - 如果更注重低误唤醒率，使用较高的阈值")
    report.append("   - 如果更注重高唤醒成功率，使用较低的阈值")
    report.append("   - 推荐使用 EER 阈值作为平衡点")
    report.append("\n2. **模型选择**:")
    report.append("   - MLP: 平衡性能和速度，适合大多数场景")
    report.append("   - CNN1D: 性能最好，适合对准确率要求高的场景")
    report.append("   - SGD: 速度最快，适合资源受限的场景")

    # 保存报告
    with open(save_path, "w", encoding="utf-8") as f:
        f.write("\n".join(report))

    print(f"评估报告已保存: {save_path}")


def main():
    parser = argparse.ArgumentParser(description="生成综合评估报告")
    parser.add_argument(
        "--models",
        type=str,
        nargs="+",
        default=["mlp", "cnn1d", "sgd"],
        help="要比较的模型类型",
    )
    parser.add_argument(
        "--results-dir",
        type=str,
        default=str(PROJECT_ROOT / "evaluation_results"),
        help="评估结果目录",
    )
    parser.add_argument(
        "--output-dir",
        type=str,
        default=str(PROJECT_ROOT / "evaluation_report"),
        help="报告输出目录",
    )
    args = parser.parse_args()

    results_dir = Path(args.results_dir)
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    # 加载评估结果
    print("加载评估结果...")
    results = load_evaluation_results(args.models, results_dir)

    if not results:
        print("错误: 未找到任何评估结果")
        print(f"请先运行: uv run python evaluate_model.py --model-type <model_type>")
        return

    print(f"找到 {len(results)} 个模型的评估结果")

    # 生成可视化图表
    print("\n生成可视化图表...")
    plot_model_comparison(results, output_dir / "model_comparison.png")
    plot_far_frr_comparison(results, output_dir / "far_frr_comparison.png")
    plot_threshold_analysis(results, output_dir / "threshold_analysis.png")

    # 生成 Markdown 报告
    print("\n生成评估报告...")
    generate_markdown_report(results, output_dir / "evaluation_report.md")

    print(f"\n所有报告已保存到: {output_dir}")
    print(f"  - 模型对比图: model_comparison.png")
    print(f"  - FAR-FRR 对比图: far_frr_comparison.png")
    print(f"  - 阈值分析图: threshold_analysis.png")
    print(f"  - 评估报告: evaluation_report.md")


if __name__ == "__main__":
    main()
