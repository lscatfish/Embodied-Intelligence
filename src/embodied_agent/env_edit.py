# SPDX-License-Identifier: Apache-2.0
"""`.env` 保留式编辑共享函数（issue #373 / #381）。

全仓库 .env 编辑算法的唯一实现来源：此前 `config.py::AppConfig.save` 与
`gui/ops` 三个模块（env_file / `speech/env` / `speech/box_env`）各持有一份近似但
不完全一致的编辑算法，本模块收敛为一份，落盘一律走 `atomic_io.write_text_atomic`
原子写（同目录临时文件 + fsync + replace），现场断电/进程被杀不留半截文件。

统一语义（调用方只传干净的 `dict[str, str]`；白名单/枚举/整数校验、值格式化、
缺失文件模板均为调用方策略，留在调用方原处）：

- 键匹配大小写不敏感（行键与 updates 键双侧 upper 后比较）。
- 替换行保留原行前导空白与原键写法（原样保留到第一个 ``=`` 的前缀），仅替换值。
- 未触碰行（注释、空行、未知键）原样保留，含原行尾（keepends 语义）。
- 替换行与追加行行尾统一为 ``\\n``；文件保证以 ``\\n`` 结尾。
- 缺失键追加到文件末尾：追加前若末行非空先插入一个空行分隔；
  追加顺序 = updates 插入序；追加行使用 updates 中的键原样写法。
- 文件缺失视为空内容开始追加（不创建模板）。
- ``export KEY=...`` 行的键为 ``EXPORT KEY``，天然不匹配，视为未知行保留不更新。
- 同一键出现多行（重复键）时全部替换。
- 编码固定 utf-8。
"""

from __future__ import annotations

from pathlib import Path

from embodied_agent.atomic_io import write_text_atomic


def update_env(path: Path, updates: dict[str, str]) -> None:
    """保留式编辑 .env 文件：替换已知键的值、追加缺失键，其余行原样保留。

    语义见模块 docstring。updates 的值必须是已格式化好的字符串。
    """
    path = Path(path)
    # 大小写不敏感索引：行键 upper → updates 键 upper
    by_upper = {key.strip().upper(): (key, value) for key, value in updates.items()}

    if path.exists():
        # newline="" 关闭读取换行转换，未触碰行的原行尾（如 \r\n）得以原样保留
        with path.open("r", encoding="utf-8", newline="") as stream:
            lines = stream.read().splitlines(keepends=True)
    else:
        lines = []

    replaced: set[str] = set()
    for i, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        candidate = stripped.split("=", 1)[0].strip().upper()
        if candidate not in by_upper:
            continue
        # 保留原行前导空白与原键写法（到第一个 = 的前缀），仅替换值
        prefix = line[: line.index("=") + 1]
        lines[i] = f"{prefix}{by_upper[candidate][1]}\n"
        replaced.add(candidate)

    # 追加顺序 = updates 插入序；追加行使用 updates 中的键原样写法
    missing = [(key, value) for upper, (key, value) in by_upper.items() if upper not in replaced]
    if missing:
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n"
        if lines and lines[-1].strip():
            lines.append("\n")  # 追加段与原文之间空行分隔
        lines.extend(f"{key}={value}\n" for key, value in missing)

    # 文件保证以 \n 结尾（未触碰的末行可能原本无换行）
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"

    write_text_atomic(path, "".join(lines))
