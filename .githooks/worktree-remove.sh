#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# 删除 worktree 并同步清理 codebase-memory-mcp 中对应的索引项目
# 用法：sh .githooks/worktree-remove.sh [worktree路径] [git worktree remove 其余参数...]
# 建议 alias：git config alias.wrm '!bash "$(git rev-parse --show-toplevel)/.githooks/worktree-remove.sh"'
set -e

if [ "$#" -eq 0 ]; then
  echo "用法：$0 <worktree路径> [其余透传给 git worktree remove 的参数，如 --force]" >&2
  exit 1
fi

target="$1"
shift

# 路径归一为正斜杠，与 codebase-memory-mcp 的 root_path 对齐
norm_path=$(printf '%s' "$target" | sed 's|\\|/|g')

# 先删 worktree，成功后再清索引（避免索引删了树没删掉）
git worktree remove "$target" "$@"

# codebase-memory-mcp 未安装时跳过索引清理
if ! command -v codebase-memory-mcp >/dev/null 2>&1; then
  echo "警告：未找到 codebase-memory-mcp，跳过索引清理" >&2
  exit 0
fi

# 从 list_projects 按 root_path 反查项目名（名称含路径编码规则，不可自行拼造）
name=$(codebase-memory-mcp cli list_projects 2>/dev/null | node -e '
let d = "";
process.stdin.on("data", c => (d += c));
process.stdin.on("end", () => {
  try {
    const j = JSON.parse(d);
    const hit = (j.projects || []).find(p => p.root_path === process.argv[1]);
    console.log(hit ? hit.name : "");
  } catch { console.log(""); }
});' "$norm_path")

if [ -n "$name" ]; then
  codebase-memory-mcp cli delete_project --project "$name" && echo "已清理索引项目：$name"
else
  echo "codebase-memory-mcp 中没有对应索引项目，无需清理" >&2
fi
