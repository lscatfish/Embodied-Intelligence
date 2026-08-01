"""
模型版本管理器

管理模型的版本、元数据和加载。
"""

import json
import pickle
import shutil
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Union

import numpy as np


class ModelManager:
    """模型版本管理器"""

    def __init__(self, model_dir: Union[str, Path]):
        """
        初始化模型管理器

        Args:
            model_dir: 模型存储目录
        """
        self.model_dir = Path(model_dir)
        self.model_dir.mkdir(parents=True, exist_ok=True)

        # 版本索引文件
        self.index_path = self.model_dir / "model_index.json"
        self.index = self._load_index()

    def _load_index(self) -> Dict:
        """加载模型索引"""
        if self.index_path.exists():
            with open(self.index_path, "r", encoding="utf-8") as f:
                return json.load(f)
        return {"versions": [], "latest": None}

    def _save_index(self):
        """保存模型索引"""
        with open(self.index_path, "w", encoding="utf-8") as f:
            json.dump(self.index, f, ensure_ascii=False, indent=2)

    def save_model(
        self,
        model,
        metadata: Dict,
        version: Optional[str] = None,
        tags: Optional[List[str]] = None,
    ) -> str:
        """
        保存模型和元数据

        Args:
            model: 模型对象
            metadata: 元数据字典
            version: 版本号（None 则自动生成）
            tags: 标签列表

        Returns:
            版本号
        """
        # 生成版本号
        if version is None:
            version = datetime.now().strftime("%Y%m%d_%H%M%S")

        # 创建版本目录
        version_dir = self.model_dir / version
        version_dir.mkdir(parents=True, exist_ok=True)

        # 保存模型
        model_path = version_dir / "model.pkl"
        if hasattr(model, "save"):
            # 如果模型有 save 方法，使用它
            model.save(model_path)
        else:
            # 否则使用 pickle
            with open(model_path, "wb") as f:
                pickle.dump(model, f)

        # 保存元数据
        metadata_path = version_dir / "metadata.json"
        full_metadata = {
            "version": version,
            "created_at": datetime.now().isoformat(),
            "tags": tags or [],
            **metadata,
        }
        with open(metadata_path, "w", encoding="utf-8") as f:
            json.dump(full_metadata, f, ensure_ascii=False, indent=2)

        # 更新索引
        self.index["versions"].append({
            "version": version,
            "created_at": full_metadata["created_at"],
            "tags": tags or [],
            "path": str(version_dir.relative_to(self.model_dir)),
        })
        self.index["latest"] = version
        self._save_index()

        print(f"模型已保存: {version}")
        return version

    def load_model(self, version: Optional[str] = None):
        """
        加载模型

        Args:
            version: 版本号（None 则加载最新版本）

        Returns:
            模型对象
        """
        if version is None:
            version = self.index.get("latest")
            if version is None:
                raise ValueError("没有可用的模型版本")

        version_dir = self.model_dir / version
        if not version_dir.exists():
            raise ValueError(f"模型版本不存在: {version}")

        model_path = version_dir / "model.pkl"
        if not model_path.exists():
            raise ValueError(f"模型文件不存在: {model_path}")

        # 尝试使用模型的 load 方法
        try:
            from .neural_classifier import WakeWordClassifier
            model = WakeWordClassifier.load(model_path)
            print(f"已加载神经网络模型: {version}")
            return model
        except:
            # 否则使用 pickle
            with open(model_path, "rb") as f:
                model = pickle.load(f)
            print(f"已加载模型: {version}")
            return model

    def get_metadata(self, version: Optional[str] = None) -> Dict:
        """
        获取模型元数据

        Args:
            version: 版本号（None 则获取最新版本）

        Returns:
            元数据字典
        """
        if version is None:
            version = self.index.get("latest")
            if version is None:
                raise ValueError("没有可用的模型版本")

        version_dir = self.model_dir / version
        metadata_path = version_dir / "metadata.json"

        if not metadata_path.exists():
            raise ValueError(f"元数据文件不存在: {metadata_path}")

        with open(metadata_path, "r", encoding="utf-8") as f:
            return json.load(f)

    def list_versions(self, tags: Optional[List[str]] = None) -> List[Dict]:
        """
        列出所有模型版本

        Args:
            tags: 过滤标签（None 则列出所有）

        Returns:
            版本信息列表
        """
        versions = self.index.get("versions", [])

        if tags is not None:
            versions = [v for v in versions if any(tag in v.get("tags", []) for tag in tags)]

        return sorted(versions, key=lambda x: x["created_at"], reverse=True)

    def delete_version(self, version: str):
        """
        删除模型版本

        Args:
            version: 版本号
        """
        version_dir = self.model_dir / version
        if not version_dir.exists():
            raise ValueError(f"模型版本不存在: {version}")

        # 删除目录
        shutil.rmtree(version_dir)

        # 更新索引
        self.index["versions"] = [v for v in self.index["versions"] if v["version"] != version]
        if self.index.get("latest") == version:
            # 如果删除的是最新版本，更新 latest
            if self.index["versions"]:
                self.index["latest"] = self.index["versions"][-1]["version"]
            else:
                self.index["latest"] = None
        self._save_index()

        print(f"已删除模型版本: {version}")

    def compare_versions(self, versions: List[str]) -> Dict:
        """
        比较多个版本的性能

        Args:
            versions: 版本号列表

        Returns:
            比较结果字典
        """
        comparison = {}
        for version in versions:
            try:
                metadata = self.get_metadata(version)
                comparison[version] = {
                    "created_at": metadata.get("created_at"),
                    "tags": metadata.get("tags", []),
                    "metrics": metadata.get("metrics", {}),
                }
            except Exception as e:
                print(f"警告: 无法加载版本 {version} 的元数据: {e}")

        return comparison

    def export_version(self, version: str, export_path: Union[str, Path]):
        """
        导出模型版本

        Args:
            version: 版本号
            export_path: 导出路径
        """
        version_dir = self.model_dir / version
        if not version_dir.exists():
            raise ValueError(f"模型版本不存在: {version}")

        export_path = Path(export_path)
        export_path.mkdir(parents=True, exist_ok=True)

        # 复制模型文件
        shutil.copytree(version_dir, export_path / version, dirs_exist_ok=True)

        print(f"模型版本已导出: {version} -> {export_path / version}")

    def import_version(self, import_path: Union[str, Path], version: Optional[str] = None):
        """
        导入模型版本

        Args:
            import_path: 导入路径
            version: 版本号（None 则使用导入路径的目录名）

        Returns:
            版本号
        """
        import_path = Path(import_path)
        if not import_path.exists():
            raise ValueError(f"导入路径不存在: {import_path}")

        if version is None:
            version = import_path.name

        version_dir = self.model_dir / version
        if version_dir.exists():
            raise ValueError(f"模型版本已存在: {version}")

        # 复制模型文件
        shutil.copytree(import_path, version_dir)

        # 加载元数据
        metadata_path = version_dir / "metadata.json"
        if metadata_path.exists():
            with open(metadata_path, "r", encoding="utf-8") as f:
                metadata = json.load(f)
        else:
            metadata = {
                "version": version,
                "created_at": datetime.now().isoformat(),
                "tags": [],
            }

        # 更新索引
        self.index["versions"].append({
            "version": version,
            "created_at": metadata["created_at"],
            "tags": metadata.get("tags", []),
            "path": str(version_dir.relative_to(self.model_dir)),
        })
        self.index["latest"] = version
        self._save_index()

        print(f"模型版本已导入: {version}")
        return version
