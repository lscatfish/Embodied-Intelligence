"""模型清单与增量同步：SHA-256 manifest + 远端比对跳过未变化文件。

纯函数（build_manifest / diff_manifests）可单测；sync_models 依赖 paramiko SFTP
（fake 可测）。部署时首次全量（约 1GB），之后只传缺失/变化文件。
"""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path, PurePosixPath

_log = logging.getLogger(__name__)

MANIFEST_NAME = "model_manifest.json"


def sha256_file(path: Path) -> str:
    """计算文件 SHA-256（分块，避免大文件一次性读入内存）。"""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build_manifest(sources: list[tuple[Path, str]]) -> dict[str, str]:
    """sources: [(本地文件, 远端相对路径)] → {远端相对路径: sha256}。"""
    manifest: dict[str, str] = {}
    for local, rel in sources:
        if local.is_file():
            manifest[PurePosixPath(rel).as_posix()] = sha256_file(local)
    return manifest


def diff_manifests(remote: dict[str, str], local: dict[str, str]) -> tuple[list[str], list[str]]:
    """返回 (missing, changed)：远端缺失、或哈希不一致的相对路径列表（均升序）。"""
    missing = sorted(p for p in local if p not in remote)
    changed = sorted(p for p, digest in local.items() if p in remote and remote[p] != digest)
    return missing, changed


def read_remote_manifest(sftp, remote_dir: str) -> dict[str, str]:
    """读取远端 manifest；不存在或损坏时返回空（触发全量）。"""
    try:
        with sftp.open(f"{remote_dir}/{MANIFEST_NAME}", "r") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001 - 远端无清单即全量
        return {}


def _ensure_remote_dir(sftp, remote_path: str) -> None:
    """逐级创建远端目录（已存在则忽略）。"""
    current = ""
    for part in PurePosixPath(remote_path).parts[:-1]:
        current = f"{current}/{part}" if current else part
        try:
            sftp.mkdir(current)
        except OSError:
            pass


def sync_models(
    sftp,
    sources: list[tuple[Path, str]],
    remote_dir: str,
    *,
    force: bool = False,
) -> dict:
    """增量同步模型文件并回写远端 manifest。

    返回 {total, uploaded, skipped, force}；force=True 时全量重传。
    """
    local = build_manifest(sources)
    if force:
        targets = sorted(local)
    else:
        remote = read_remote_manifest(sftp, remote_dir)
        missing, changed = diff_manifests(remote, local)
        targets = sorted(set(missing) | set(changed))

    rel_to_local = {PurePosixPath(rel).as_posix(): local_path for local_path, rel in sources}
    uploaded = 0
    for rel in targets:
        local_path = rel_to_local[rel]
        remote_path = f"{remote_dir}/{rel}"
        _ensure_remote_dir(sftp, remote_path)
        try:
            sftp.put(str(local_path), remote_path)
            uploaded += 1
        except Exception as exc:  # noqa: BLE001 - 单个文件失败继续，最终由报告暴露
            _log.warning("模型上传失败 %s: %s", rel, exc)

    try:
        with sftp.open(f"{remote_dir}/{MANIFEST_NAME}", "w") as handle:
            handle.write(json.dumps(local, ensure_ascii=False, sort_keys=True))
    except Exception as exc:  # noqa: BLE001 - 清单写失败只告警
        _log.warning("写入远端模型清单失败: %s", exc)

    return {"total": len(local), "uploaded": uploaded, "skipped": len(local) - uploaded, "force": force}
