"""
模型管理命令行工具

管理模型版本、查看元数据、比较性能等。

用法：
    uv run python manage_models.py list
    uv run python manage_models.py save <model_path> [--version <version>] [--tags tag1 tag2]
    uv run python manage_models.py load <version>
    uv run python manage_models.py delete <version>
    uv run python manage_models.py compare <version1> <version2> ...
"""

import argparse
import json
import pickle
from pathlib import Path

from src.models.model_manager import ModelManager


def main():
    parser = argparse.ArgumentParser(description="模型版本管理工具")
    parser.add_argument("--model-dir", type=str, default="model_versions", help="模型存储目录")

    subparsers = parser.add_subparsers(dest="command", help="命令")

    # list 命令
    list_parser = subparsers.add_parser("list", help="列出所有模型版本")
    list_parser.add_argument("--tags", type=str, nargs="+", help="过滤标签")

    # save 命令
    save_parser = subparsers.add_parser("save", help="保存模型")
    save_parser.add_argument("model_path", type=str, help="模型文件路径")
    save_parser.add_argument("--version", type=str, help="版本号")
    save_parser.add_argument("--tags", type=str, nargs="+", help="标签")
    save_parser.add_argument("--metadata", type=str, help="元数据 JSON 文件路径")

    # load 命令
    load_parser = subparsers.add_parser("load", help="加载模型")
    load_parser.add_argument("version", type=str, nargs="?", help="版本号（不指定则加载最新版本）")

    # delete 命令
    delete_parser = subparsers.add_parser("delete", help="删除模型版本")
    delete_parser.add_argument("version", type=str, help="版本号")

    # compare 命令
    compare_parser = subparsers.add_parser("compare", help="比较模型版本")
    compare_parser.add_argument("versions", type=str, nargs="+", help="版本号列表")

    # export 命令
    export_parser = subparsers.add_parser("export", help="导出模型版本")
    export_parser.add_argument("version", type=str, help="版本号")
    export_parser.add_argument("export_path", type=str, help="导出路径")

    # import 命令
    import_parser = subparsers.add_parser("import", help="导入模型版本")
    import_parser.add_argument("import_path", type=str, help="导入路径")
    import_parser.add_argument("--version", type=str, help="版本号")

    args = parser.parse_args()

    # 创建模型管理器
    manager = ModelManager(args.model_dir)

    if args.command == "list":
        # 列出所有版本
        versions = manager.list_versions(tags=args.tags)
        if not versions:
            print("没有找到模型版本")
            return

        print(f"\n{'版本':<20} {'创建时间':<20} {'标签':<30}")
        print("-" * 70)
        for v in versions:
            tags_str = ", ".join(v.get("tags", []))
            print(f"{v['version']:<20} {v['created_at']:<20} {tags_str:<30}")

        latest = manager.index.get("latest")
        if latest:
            print(f"\n最新版本: {latest}")

    elif args.command == "save":
        # 保存模型
        model_path = Path(args.model_path)
        if not model_path.exists():
            print(f"错误: 模型文件不存在: {model_path}")
            return

        # 加载模型
        with open(model_path, "rb") as f:
            model = pickle.load(f)

        # 加载元数据
        metadata = {}
        if args.metadata:
            metadata_path = Path(args.metadata)
            if metadata_path.exists():
                with open(metadata_path, "r", encoding="utf-8") as f:
                    metadata = json.load(f)

        # 保存模型
        version = manager.save_model(model, metadata, version=args.version, tags=args.tags)
        print(f"模型已保存，版本号: {version}")

    elif args.command == "load":
        # 加载模型
        try:
            model = manager.load_model(version=args.version)
            print(f"模型加载成功")

            # 显示元数据
            metadata = manager.get_metadata(version=args.version)
            print(f"\n元数据:")
            print(json.dumps(metadata, ensure_ascii=False, indent=2))
        except Exception as e:
            print(f"错误: {e}")

    elif args.command == "delete":
        # 删除模型版本
        try:
            manager.delete_version(args.version)
        except Exception as e:
            print(f"错误: {e}")

    elif args.command == "compare":
        # 比较模型版本
        comparison = manager.compare_versions(args.versions)

        print(f"\n模型版本比较:")
        print(f"{'版本':<20} {'创建时间':<20} {'标签':<30}")
        print("-" * 70)
        for version, info in comparison.items():
            tags_str = ", ".join(info.get("tags", []))
            print(f"{version:<20} {info['created_at']:<20} {tags_str:<30}")

        # 显示性能指标
        print(f"\n性能指标:")
        for version, info in comparison.items():
            metrics = info.get("metrics", {})
            if metrics:
                print(f"\n{version}:")
                for key, value in metrics.items():
                    print(f"  {key}: {value}")

    elif args.command == "export":
        # 导出模型版本
        try:
            manager.export_version(args.version, args.export_path)
        except Exception as e:
            print(f"错误: {e}")

    elif args.command == "import":
        # 导入模型版本
        try:
            version = manager.import_version(args.import_path, version=args.version)
            print(f"模型版本已导入: {version}")
        except Exception as e:
            print(f"错误: {e}")

    else:
        parser.print_help()


if __name__ == "__main__":
    main()
