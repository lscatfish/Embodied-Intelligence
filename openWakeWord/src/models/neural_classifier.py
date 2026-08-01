"""
神经网络唤醒词分类器

使用 PyTorch 实现的小型神经网络，用于替换 SGDClassifier。
支持 MLP 和 1D-CNN 两种架构。
"""

import pickle
from pathlib import Path
from typing import List, Optional, Union

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F


class MLPClassifier(nn.Module):
    """多层感知机分类器"""

    def __init__(
        self,
        input_dim: int = 1536,
        hidden_dims: List[int] = [256, 128, 64],
        dropout: float = 0.3,
    ):
        super().__init__()
        self.input_dim = input_dim
        self.hidden_dims = hidden_dims

        layers = []
        prev_dim = input_dim
        for hidden_dim in hidden_dims:
            layers.extend([
                nn.Linear(prev_dim, hidden_dim),
                nn.ReLU(),
                nn.Dropout(dropout),
                nn.BatchNorm1d(hidden_dim),
            ])
            prev_dim = hidden_dim

        layers.append(nn.Linear(prev_dim, 1))
        self.network = nn.Sequential(*layers)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        """前向传播，返回 logit"""
        return self.network(x).squeeze(-1)

    def predict_proba(self, x: torch.Tensor) -> torch.Tensor:
        """预测概率"""
        return torch.sigmoid(self.forward(x))


class CNN1DClassifier(nn.Module):
    """1D-CNN 分类器，捕捉时序结构"""

    def __init__(
        self,
        n_frames: int = 16,
        n_features: int = 96,
        conv_channels: List[int] = [64, 32],
        kernel_size: int = 3,
        dropout: float = 0.3,
    ):
        super().__init__()
        self.n_frames = n_frames
        self.n_features = n_features
        self.input_dim = n_frames * n_features

        # 1D-CNN 层
        conv_layers = []
        in_channels = n_features
        for out_channels in conv_channels:
            conv_layers.extend([
                nn.Conv1d(in_channels, out_channels, kernel_size, padding=kernel_size // 2),
                nn.ReLU(),
                nn.BatchNorm1d(out_channels),
                nn.MaxPool1d(2),
                nn.Dropout(dropout),
            ])
            in_channels = out_channels

        self.conv_layers = nn.Sequential(*conv_layers)

        # 计算卷积后的特征维度
        conv_output_size = n_frames // (2 ** len(conv_channels))
        fc_input_dim = conv_channels[-1] * conv_output_size

        # 全连接层
        self.fc_layers = nn.Sequential(
            nn.Linear(fc_input_dim, 128),
            nn.ReLU(),
            nn.Dropout(dropout),
            nn.Linear(128, 1),
        )

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        """前向传播"""
        # x: (batch, n_frames * n_features)
        batch_size = x.shape[0]
        # 重塑为 (batch, n_features, n_frames)
        x = x.view(batch_size, self.n_frames, self.n_features).transpose(1, 2)
        # 卷积
        x = self.conv_layers(x)
        # 展平
        x = x.view(batch_size, -1)
        # 全连接
        return self.fc_layers(x).squeeze(-1)

    def predict_proba(self, x: torch.Tensor) -> torch.Tensor:
        """预测概率"""
        return torch.sigmoid(self.forward(x))


class WakeWordClassifier:
    """唤醒词分类器封装类，兼容 sklearn 接口"""

    def __init__(
        self,
        model_type: str = "mlp",
        input_dim: int = 1536,
        n_frames: int = 16,
        n_features: int = 96,
        device: str = "cpu",
        **kwargs,
    ):
        self.model_type = model_type
        self.input_dim = input_dim
        self.n_frames = n_frames
        self.n_features = n_features
        self.device = torch.device(device)

        # 创建模型
        if model_type == "mlp":
            self.model = MLPClassifier(input_dim=input_dim, **kwargs)
        elif model_type == "cnn1d":
            self.model = CNN1DClassifier(n_frames=n_frames, n_features=n_features, **kwargs)
        else:
            raise ValueError(f"未知的模型类型: {model_type}")

        self.model.to(self.device)
        self.scaler = None  # StandardScaler，用于特征标准化

    def fit(
        self,
        X: np.ndarray,
        y: np.ndarray,
        sample_weight: Optional[np.ndarray] = None,
        epochs: int = 10,
        batch_size: int = 256,
        learning_rate: float = 1e-3,
        validation_split: float = 0.1,
        early_stopping_patience: int = 3,
        verbose: bool = True,
    ) -> "WakeWordClassifier":
        """训练模型"""
        from sklearn.model_selection import train_test_split
        from sklearn.preprocessing import StandardScaler

        # 标准化
        if self.scaler is None:
            self.scaler = StandardScaler()
            X = self.scaler.fit_transform(X)
        else:
            X = self.scaler.transform(X)

        # 划分训练/验证集
        X_train, X_val, y_train, y_val = train_test_split(
            X, y, test_size=validation_split, random_state=42, stratify=y
        )

        # 转换为 PyTorch 张量
        X_train_t = torch.FloatTensor(X_train).to(self.device)
        y_train_t = torch.FloatTensor(y_train).to(self.device)
        X_val_t = torch.FloatTensor(X_val).to(self.device)
        y_val_t = torch.FloatTensor(y_val).to(self.device)

        # 处理样本权重
        if sample_weight is not None:
            sw_train, sw_val = train_test_split(
                sample_weight, test_size=validation_split, random_state=42, stratify=y
            )
            sw_train_t = torch.FloatTensor(sw_train).to(self.device)
            sw_val_t = torch.FloatTensor(sw_val).to(self.device)
        else:
            sw_train_t = torch.ones_like(y_train_t)
            sw_val_t = torch.ones_like(y_val_t)

        # 优化器和损失函数
        optimizer = torch.optim.Adam(self.model.parameters(), lr=learning_rate)
        scheduler = torch.optim.lr_scheduler.ReduceLROnPlateau(
            optimizer, mode="min", factor=0.5, patience=2
        )
        criterion = nn.BCEWithLogitsLoss(reduction="none")

        # 训练循环
        best_val_loss = float("inf")
        patience_counter = 0
        n_batches = int(np.ceil(len(X_train_t) / batch_size))

        for epoch in range(epochs):
            # 训练阶段
            self.model.train()
            train_loss = 0.0
            permutation = torch.randperm(len(X_train_t))

            for i in range(n_batches):
                indices = permutation[i * batch_size : (i + 1) * batch_size]
                batch_X = X_train_t[indices]
                batch_y = y_train_t[indices]
                batch_sw = sw_train_t[indices]

                optimizer.zero_grad()
                outputs = self.model(batch_X)
                loss = criterion(outputs, batch_y)
                loss = (loss * batch_sw).mean()
                loss.backward()
                optimizer.step()

                train_loss += loss.item()

            # 验证阶段
            self.model.eval()
            with torch.no_grad():
                val_outputs = self.model(X_val_t)
                val_loss = criterion(val_outputs, y_val_t)
                val_loss = (val_loss * sw_val_t).mean().item()

            scheduler.step(val_loss)

            if verbose:
                print(f"Epoch {epoch + 1}/{epochs} - Train Loss: {train_loss / n_batches:.4f}, Val Loss: {val_loss:.4f}")

            # 早停
            if val_loss < best_val_loss:
                best_val_loss = val_loss
                patience_counter = 0
                # 保存最佳模型
                self.best_model_state = self.model.state_dict().copy()
            else:
                patience_counter += 1
                if patience_counter >= early_stopping_patience:
                    if verbose:
                        print(f"早停于 epoch {epoch + 1}")
                    break

        # 恢复最佳模型
        if hasattr(self, "best_model_state"):
            self.model.load_state_dict(self.best_model_state)

        return self

    def predict_proba(self, X: np.ndarray) -> np.ndarray:
        """预测概率，返回形状 (n_samples, 2) 的数组，兼容 sklearn 接口"""
        if self.scaler is not None:
            X = self.scaler.transform(X)

        self.model.eval()
        with torch.no_grad():
            X_t = torch.FloatTensor(X).to(self.device)
            probs = self.model.predict_proba(X_t).cpu().numpy()

        # 返回 [负类概率, 正类概率]
        return np.column_stack([1 - probs, probs])

    def predict(self, X: np.ndarray) -> np.ndarray:
        """预测类别"""
        return (self.predict_proba(X)[:, 1] >= 0.5).astype(int)

    def save(self, path: Union[str, Path]):
        """保存模型"""
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)

        save_dict = {
            "model_type": self.model_type,
            "input_dim": self.input_dim,
            "n_frames": self.n_frames,
            "n_features": self.n_features,
            "model_state_dict": self.model.state_dict(),
            "scaler": self.scaler,
        }

        with open(path, "wb") as f:
            pickle.dump(save_dict, f)

    @classmethod
    def load(cls, path: Union[str, Path], device: str = "cpu") -> "WakeWordClassifier":
        """加载模型"""
        with open(path, "rb") as f:
            save_dict = pickle.load(f)

        classifier = cls(
            model_type=save_dict["model_type"],
            input_dim=save_dict["input_dim"],
            n_frames=save_dict["n_frames"],
            n_features=save_dict["n_features"],
            device=device,
        )
        classifier.model.load_state_dict(save_dict["model_state_dict"])
        classifier.scaler = save_dict["scaler"]
        classifier.model.to(classifier.device)

        return classifier


def create_classifier(
    model_type: str = "mlp",
    input_dim: int = 1536,
    n_frames: int = 16,
    n_features: int = 96,
    device: str = "cpu",
    **kwargs,
) -> WakeWordClassifier:
    """创建分类器的工厂函数"""
    return WakeWordClassifier(
        model_type=model_type,
        input_dim=input_dim,
        n_frames=n_frames,
        n_features=n_features,
        device=device,
        **kwargs,
    )
