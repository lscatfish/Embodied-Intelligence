"""
运行所有测试

用法：
    uv run python run_tests.py
    uv run python run_tests.py --verbose
    uv run python run_tests.py --test test_models
"""

import argparse
import sys
import unittest
from pathlib import Path


def run_tests(test_module=None, verbosity=1):
    """
    运行测试

    Args:
        test_module: 测试模块名称（None 则运行所有测试）
        verbosity: 详细程度 (0, 1, 2)
    """
    # 添加项目根目录到路径
    project_root = Path(__file__).parent.parent.parent
    sys.path.insert(0, str(project_root))

    # 创建测试加载器
    loader = unittest.TestLoader()

    # 加载测试
    if test_module:
        # 运行指定模块的测试
        suite = loader.loadTestsFromName(f"tests.{test_module}")
    else:
        # 运行所有测试
        suite = loader.discover("tests", pattern="test_*.py")

    # 运行测试
    runner = unittest.TextTestRunner(verbosity=verbosity)
    result = runner.run(suite)

    # 返回测试结果
    return result.wasSuccessful()


def main():
    parser = argparse.ArgumentParser(description="运行测试")
    parser.add_argument("--test", type=str, help="测试模块名称（如 test_models）")
    parser.add_argument("--verbose", action="store_true", help="详细输出")
    args = parser.parse_args()

    verbosity = 2 if args.verbose else 1

    print("=" * 70)
    print("运行测试")
    print("=" * 70)

    success = run_tests(test_module=args.test, verbosity=verbosity)

    print("\n" + "=" * 70)
    if success:
        print("所有测试通过！")
    else:
        print("部分测试失败！")
    print("=" * 70)

    sys.exit(0 if success else 1)


if __name__ == "__main__":
    main()
