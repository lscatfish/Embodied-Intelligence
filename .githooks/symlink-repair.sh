#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# 符号链接自动修复：索引中为 120000、但工作区未物化为真链接的文件，用 blob 里的目标路径重建。
# 背景：Windows 上 core.symlinks=false（Git for Windows 默认）时，git 检出会把符号链接静默物化成
# "内容为目标路径"的普通文本文件。此函数在检出/合并后兜底重建真链接。
# 前置：Windows 需开发者模式或提权终端，否则 CreateSymbolicLink 无权限；失败时恢复原文件并告警。
repair_symlinks() {
  git ls-files -s 2>/dev/null | awk '$1 == "120000" { print $4 }' | while IFS= read -r path; do
    [ -n "$path" ] || continue          # 空路径跳过
    [ -e "$path" ] || continue          # 工作区无此文件（未检出/已删）不重建
    [ -L "$path" ] && continue          # 已是真符号链接
    target=$(git cat-file blob ":$path" 2>/dev/null) || continue
    # 只替换 git 物化的指针文件（内容 == 目标路径）；用户手改过的内容不碰
    [ "$(cat "$path" 2>/dev/null)" = "$target" ] || continue
    backup="$target"
    rm -f "$path"
    if MSYS=winsymlinks:nativestrict ln -s "$target" "$path" 2>/dev/null; then
      printf >&2 "── 重建符号链接 %s -> %s\n" "$path" "$target"
    else
      printf '%s' "$backup" > "$path" 2>/dev/null
      printf >&2 "警告：无法重建符号链接 %s -> %s（Windows 需开发者模式或管理员权限，已恢复原文件）\n" "$path" "$target"
    fi
  done
}
