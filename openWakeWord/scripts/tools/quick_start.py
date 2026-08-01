"""
快速启动脚本

提供交互式菜单，方便用户快速使用各种功能。

用法：
    uv run python quick_start.py
"""

import subprocess
import sys
from pathlib import Path


def print_menu():
    """打印菜单"""
    print("\n" + "=" * 70)
    print("  小具同学唤醒词检测 - 快速启动")
    print("=" * 70)
    print("\n【训练模型】")
    print("  1. 训练基础神经网络模型 (MLP)")
    print("  2. 训练高级神经网络模型 (1D-CNN)")
    print("  3. 训练增强版模型 (混响 + 远场 + 噪声混合)")
    print("  4. 训练传统 SGD 模型")
    print("\n【实时检测】")
    print("  5. 基础实时检测 (神经网络)")
    print("  6. VAD 增强版实时检测")
    print("  7. 完整增强版实时检测 (VAD + 噪声抑制)")
    print("  8. 带性能监控的实时检测")
    print("\n【模型评估】")
    print("  9. 评估单个模型")
    print("  10. 生成综合评估报告")
    print("\n【模型管理】")
    print("  11. 列出所有模型版本")
    print("  12. 保存模型版本")
    print("  13. 比较模型版本")
    print("\n【服务部署】")
    print("  14. 启动 WebSocket 服务器")
    print("  15. 启动 WebSocket 客户端")
    print("\n【其他】")
    print("  16. 运行测试")
    print("  17. 查看文档")
    print("  0. 退出")
    print("\n" + "=" * 70)


def run_command(cmd: list, description: str):
    """运行命令"""
    print(f"\n>>> {description}...")
    print(f"命令: {' '.join(cmd)}\n")
    try:
        subprocess.run(cmd, check=True)
        print(f"\n✓ {description}完成")
    except subprocess.CalledProcessError as e:
        print(f"\n✗ {description}失败: {e}")
    except KeyboardInterrupt:
        print(f"\n\n{description}已取消")


def main():
    """主函数"""
    while True:
        print_menu()
        choice = input("\n请选择操作 (0-17): ").strip()

        if choice == "0":
            print("\n再见！")
            break

        elif choice == "1":
            # 训练基础神经网络模型 (MLP)
            run_command(
                ["uv", "run", "python", "scripts/training/train_neural.py", "--model-type", "mlp"],
                "训练 MLP 模型"
            )

        elif choice == "2":
            # 训练高级神经网络模型 (1D-CNN)
            run_command(
                ["uv", "run", "python", "scripts/training/train_neural.py", "--model-type", "cnn1d"],
                "训练 1D-CNN 模型"
            )

        elif choice == "3":
            # 训练增强版模型
            run_command(
                ["uv", "run", "python", "scripts/training/train_enhanced.py", "--model-type", "cnn1d",
                 "--use-reverb", "--use-far-field", "--use-noise-mix"],
                "训练增强版模型"
            )

        elif choice == "4":
            # 训练传统 SGD 模型
            run_command(
                ["uv", "run", "python", "scripts/training/train_model.py"],
                "训练 SGD 模型"
            )

        elif choice == "5":
            # 基础实时检测
            model_type = input("模型类型 (mlp/cnn1d/sgd) [默认: mlp]: ").strip() or "mlp"
            run_command(
                ["uv", "run", "python", "demo_realtime_neural.py", "--model-type", model_type],
                "基础实时检测"
            )

        elif choice == "6":
            # VAD 增强版实时检测
            model_type = input("模型类型 (mlp/cnn1d/sgd) [默认: mlp]: ").strip() or "mlp"
            run_command(
                ["uv", "run", "python", "scripts/demo/demo_realtime_vad.py", "--model-type", model_type],
                "VAD 增强版实时检测"
            )

        elif choice == "7":
            # 完整增强版实时检测
            model_type = input("模型类型 (mlp/cnn1d/sgd) [默认: mlp]: ").strip() or "mlp"
            run_command(
                ["uv", "run", "python", "scripts/demo/demo_realtime_enhanced.py", "--model-type", model_type],
                "完整增强版实时检测"
            )

        elif choice == "8":
            # 带性能监控的实时检测
            model_type = input("模型类型 (mlp/cnn1d/sgd) [默认: mlp]: ").strip() or "mlp"
            run_command(
                ["uv", "run", "python", "scripts/demo/demo_realtime_monitored.py", "--model-type", model_type],
                "带性能监控的实时检测"
            )

        elif choice == "9":
            # 评估单个模型
            model_type = input("模型类型 (mlp/cnn1d/sgd) [默认: mlp]: ").strip() or "mlp"
            run_command(
                ["uv", "run", "python", "scripts/evaluation/evaluate_model.py", "--model-type", model_type],
                "评估模型"
            )

        elif choice == "10":
            # 生成综合评估报告
            run_command(
                ["uv", "run", "python", "scripts/evaluation/generate_evaluation_report.py",
                 "--models", "mlp", "cnn1d", "sgd"],
                "生成综合评估报告"
            )

        elif choice == "11":
            # 列出所有模型版本
            run_command(
                ["uv", "run", "python", "scripts/tools/manage_models.py", "list"],
                "列出模型版本"
            )

        elif choice == "12":
            # 保存模型版本
            model_path = input("模型文件路径: ").strip()
            version = input("版本号 (留空自动生成): ").strip() or None
            tags = input("标签 (空格分隔): ").strip().split() or []
            cmd = ["uv", "run", "python", "scripts/tools/manage_models.py", "save", model_path]
            if version:
                cmd.extend(["--version", version])
            if tags:
                cmd.extend(["--tags"] + tags)
            run_command(cmd, "保存模型版本")

        elif choice == "13":
            # 比较模型版本
            versions = input("版本号 (空格分隔): ").strip().split()
            if versions:
                run_command(
                    ["uv", "run", "python", "scripts/tools/manage_models.py", "compare"] + versions,
                    "比较模型版本"
                )
            else:
                print("请输入至少一个版本号")

        elif choice == "14":
            # 启动 WebSocket 服务器
            model_type = input("模型类型 (mlp/cnn1d/sgd) [默认: mlp]: ").strip() or "mlp"
            port = input("端口 [默认: 8765]: ").strip() or "8765"
            run_command(
                ["uv", "run", "python", "src/api/websocket_server.py",
                 "--model-type", model_type, "--port", port],
                "启动 WebSocket 服务器"
            )

        elif choice == "15":
            # 启动 WebSocket 客户端
            uri = input("服务器地址 [默认: ws://localhost:8765]: ").strip() or "ws://localhost:8765"
            run_command(
                ["uv", "run", "python", "src/api/websocket_client.py", "--uri", uri],
                "启动 WebSocket 客户端"
            )

        elif choice == "16":
            # 运行测试
            verbose = input("详细输出? (y/n) [默认: n]: ").strip().lower() == "y"
            cmd = ["uv", "run", "python", "scripts/tools/run_tests.py"]
            if verbose:
                cmd.append("--verbose")
            run_command(cmd, "运行测试")

        elif choice == "17":
            # 查看文档
            print("\n可用文档:")
            print("  1. README.md - 项目概述")
            print("  2. NEURAL_MODEL_GUIDE.md - 神经网络模型使用指南")
            print("  3. OPTIMIZATION_GUIDE.md - 完整优化方案文档")
            doc_choice = input("\n请选择文档 (1-3): ").strip()
            if doc_choice == "1":
                doc_file = "docs/README.md"
            elif doc_choice == "2":
                doc_file = "docs/NEURAL_MODEL_GUIDE.md"
            elif doc_choice == "3":
                doc_file = "docs/OPTIMIZATION_GUIDE.md"
            else:
                print("无效选择")
                continue

            doc_path = Path(doc_file)
            if doc_path.exists():
                print(f"\n打开文档: {doc_file}")
                if sys.platform == "win32":
                    subprocess.run(["start", doc_file], shell=True)
                elif sys.platform == "darwin":
                    subprocess.run(["open", doc_file])
                else:
                    subprocess.run(["xdg-open", doc_file])
            else:
                print(f"文档不存在: {doc_file}")

        else:
            print("\n无效选择，请重试")

        input("\n按回车键继续...")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n\n再见！")
        sys.exit(0)
