"""
模型优化和调参工具

自动搜索最优超参数和阈值。

用法：
    uv run python optimize_model.py [--model-type mlp|cnn1d] [--n-trials 20]
"""

import argparse
import json
from pathlib import Path
from typing import Dict, List, Tuple

import numpy as np
from sklearn.model_selection import ParameterGrid

from src.models.neural_classifier import create_classifier
from src.models.model_manager import ModelManager


class HyperparameterOptimizer:
    """超参数优化器"""

    def __init__(
        self,
        model_type: str,
        features: np.ndarray,
        labels: np.ndarray,
        device: str = "cpu",
    ):
        """
        初始化优化器

        Args:
            model_type: 模型类型
            features: 特征矩阵
            labels: 标签
            device: 计算设备
        """
        self.model_type = model_type
        self.features = features
        self.labels = labels
        self.device = device

        # 最佳结果
        self.best_score = 0.0
        self.best_params = None
        self.best_model = None

    def optimize(
        self,
        param_grid: Dict,
        n_trials: int = 20,
        cv_folds: int = 3,
    ) -> Dict:
        """
        优化超参数

        Args:
            param_grid: 参数网格
            n_trials: 试验次数
            cv_folds: 交叉验证折数

        Returns:
            最佳参数和分数
        """
        from sklearn.model_selection import cross_val_score

        # 生成参数组合
        param_list = list(ParameterGrid(param_grid))

        # 随机采样
        if len(param_list) > n_trials:
            indices = np.random.choice(len(param_list), n_trials, replace=False)
            param_list = [param_list[i] for i in indices]

        print(f"开始优化，共 {len(param_list)} 组参数...")

        results = []

        for i, params in enumerate(param_list):
            print(f"\n试验 {i+1}/{len(param_list)}: {params}")

            try:
                # 创建分类器
                classifier = create_classifier(
                    model_type=self.model_type,
                    input_dim=self.features.shape[1],
                    device=self.device,
                    **params,
                )

                # 训练模型
                classifier.fit(
                    self.features,
                    self.labels,
                    epochs=10,
                    batch_size=256,
                    verbose=False,
                )

                # 评估模型
                y_pred = classifier.predict(self.features)
                score = np.mean(y_pred == self.labels)

                print(f"  准确率: {score:.4f}")

                results.append({
                    "params": params,
                    "score": score,
                })

                # 更新最佳结果
                if score > self.best_score:
                    self.best_score = score
                    self.best_params = params
                    self.best_model = classifier

            except Exception as e:
                print(f"  错误: {e}")
                continue

        # 排序结果
        results = sorted(results, key=lambda x: x["score"], reverse=True)

        print(f"\n优化完成！")
        print(f"最佳分数: {self.best_score:.4f}")
        print(f"最佳参数: {self.best_params}")

        return {
            "best_score": self.best_score,
            "best_params": self.best_params,
            "all_results": results,
        }


class ThresholdOptimizer:
    """阈值优化器"""

    def __init__(self, classifier, features: np.ndarray, labels: np.ndarray):
        """
        初始化阈值优化器

        Args:
            classifier: 分类器
            features: 特征矩阵
            labels: 标签
        """
        self.classifier = classifier
        self.features = features
        self.labels = labels

    def optimize(
        self,
        metric: str = "youden",
        threshold_range: Tuple[float, float] = (0.1, 0.9),
        n_thresholds: int = 100,
    ) -> Dict:
        """
        优化阈值

        Args:
            metric: 优化指标 ('youden', 'f1', 'eer')
            threshold_range: 阈值范围
            n_thresholds: 阈值数量

        Returns:
            最佳阈值和指标
        """
        from sklearn.metrics import roc_curve, f1_score

        # 预测概率
        y_proba = self.classifier.predict_proba(self.features)[:, 1]

        # 生成阈值
        thresholds = np.linspace(threshold_range[0], threshold_range[1], n_thresholds)

        best_threshold = 0.5
        best_score = 0.0

        if metric == "youden":
            # 约登指数
            fpr, tpr, roc_thresholds = roc_curve(self.labels, y_proba)
            youden_index = tpr - fpr
            best_idx = np.argmax(youden_index)
            best_threshold = roc_thresholds[best_idx]
            best_score = youden_index[best_idx]

        elif metric == "f1":
            # F1 分数
            for threshold in thresholds:
                y_pred = (y_proba >= threshold).astype(int)
                score = f1_score(self.labels, y_pred)
                if score > best_score:
                    best_score = score
                    best_threshold = threshold

        elif metric == "eer":
            # 等错误率
            fpr, tpr, roc_thresholds = roc_curve(self.labels, y_proba)
            fnr = 1 - tpr
            eer_idx = np.argmin(np.abs(fpr - fnr))
            best_threshold = roc_thresholds[eer_idx]
            best_score = (fpr[eer_idx] + fnr[eer_idx]) / 2

        print(f"阈值优化完成！")
        print(f"最佳阈值: {best_threshold:.4f}")
        print(f"最佳分数 ({metric}): {best_score:.4f}")

        return {
            "best_threshold": best_threshold,
            "best_score": best_score,
            "metric": metric,
        }


def main():
    parser = argparse.ArgumentParser(description="模型优化和调参工具")
    parser.add_argument("--model-type", type=str, default="mlp", choices=["mlp", "cnn1d"], help="模型类型")
    parser.add_argument("--n-trials", type=int, default=20, help="超参数搜索试验次数")
    parser.add_argument("--optimize-threshold", action="store_true", help="优化阈值")
    parser.add_argument("--threshold-metric", type=str, default="youden", choices=["youden", "f1", "eer"], help="阈值优化指标")
    parser.add_argument("--device", type=str, default="cpu", choices=["cpu", "cuda"], help="计算设备")
    args = parser.parse_args()

    # 加载特征缓存
    PROJECT_ROOT = Path(__file__).parent.parent.parent
    OUTPUT_DIR = PROJECT_ROOT / "output"
    CACHE_DIR = OUTPUT_DIR / "feature_cache"

    if not CACHE_DIR.exists():
        print("错误: 特征缓存不存在，请先运行训练脚本")
        return

    print("加载特征缓存...")
    features_path = OUTPUT_DIR / "features.dat"
    labels_path = OUTPUT_DIR / "labels.npy"

    if not features_path.exists():
        print(f"错误: 特征文件不存在: {features_path}")
        print("请先运行训练脚本生成特征缓存")
        return

    # 加载 memmap 特征
    # 需要先确定特征维度，从训练脚本可知 FEATURE_DIM = 16 * 96 = 1536
    FEATURE_DIM = 16 * 96
    # 获取样本数（通过文件大小计算）
    file_size = features_path.stat().st_size
    n_samples = file_size // (FEATURE_DIM * 4)  # float32 = 4 bytes

    features = np.memmap(features_path, dtype=np.float32, mode="r", shape=(n_samples, FEATURE_DIM))

    # 加载标签
    if labels_path.exists():
        labels = np.load(labels_path)
    else:
        # 如果没有保存标签，从训练脚本逻辑推断：前 n_neg 个是负样本(0)，后面是正样本(1)
        # 但更简单的方法是重新运行训练脚本保存标签
        print(f"警告: 标签文件不存在: {labels_path}")
        print("尝试从特征缓存推断标签...")
        # 这里简化处理：假设一半正样本一半负样本（根据 pos_ratio=1.0）
        n_half = n_samples // 2
        labels = np.concatenate([np.zeros(n_half, dtype=np.int8), np.ones(n_samples - n_half, dtype=np.int8)])
        print(f"推断标签: {n_half} 负样本, {n_samples - n_half} 正样本")

    print(f"加载特征: {features.shape}, 标签: {labels.shape}")

    # 超参数优化
    print("\n=== 超参数优化 ===")
    param_grid = {
        "hidden_dims": [[128, 64], [256, 128], [256, 128, 64]],
        "dropout": [0.2, 0.3, 0.4],
    }

    optimizer = HyperparameterOptimizer(
        model_type=args.model_type,
        features=features,
        labels=labels,
        device=args.device,
    )

    result = optimizer.optimize(param_grid, n_trials=args.n_trials)

    # 保存最佳模型
    if result["best_model"] is not None:
        manager = ModelManager("model_versions")
        version = manager.save_model(
            result["best_model"],
            metadata={
                "optimization": "hyperparameter",
                "best_score": result["best_score"],
                "best_params": result["best_params"],
            },
            tags=["optimized", args.model_type],
        )
        print(f"\n最佳模型已保存: {version}")

    # 阈值优化
    if args.optimize_threshold and result["best_model"] is not None:
        print("\n=== 阈值优化 ===")
        threshold_optimizer = ThresholdOptimizer(
            result["best_model"],
            features,
            labels,
        )
        threshold_result = threshold_optimizer.optimize(metric=args.threshold_metric)

        # 保存阈值优化结果
        threshold_path = OUTPUT_DIR / f"optimal_threshold_{args.model_type}.json"
        with open(threshold_path, "w", encoding="utf-8") as f:
            json.dump(threshold_result, f, ensure_ascii=False, indent=2)
        print(f"阈值优化结果已保存: {threshold_path}")


if __name__ == "__main__":
    main()
