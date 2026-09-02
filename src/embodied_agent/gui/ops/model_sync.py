# SPDX-License-Identifier: Apache-2.0
"""模型清单与增量同步：SHA-256 manifest + 远端比对跳过未变化文件。

纯函数（build_manifest / diff_manifests）可单测；sync_models 的传输后端参数化
（SFTP 后端供 GUI 部署器，ssh/scp 后端在 deploy/linux/remote_deploy.py，issue #1294），
编排（校验 → diff → 传输 → manifest 回写）单源。部署时首次全量（约 1GB），
之后只传缺失/变化文件。

build_model_sources 是模型传输范围的唯一来源：GUI 部署器（`gui/ops/speech/box_deploy.py`）
与 CLI（deploy/linux/remote_deploy.py）共用，改动一处两端一致。
"""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path, PurePosixPath

from embodied_agent.speech.engines.kws_wakeup import KWS_MODEL_DIR_NAME

_log = logging.getLogger(__name__)

MANIFEST_NAME = "model_manifest.json"
ASR_DECODER_REL = "asr/decoder.int8.onnx"
# Qwen3-ASR 0.6B 在 Linux CPU 上必须使用该上游 decoder；旧文件会稳定输出乱码（issue #237）。
EXPECTED_ASR_DECODER_SHA256 = "4f6885be5959ae26af3089d38ee7972c5fafbeeb1cf8d5e76eab6d8b61ca5771"

REPO_ROOT = Path(__file__).resolve().parents[4]


class ModelSyncError(RuntimeError):
    """模型同步失败（上传或 manifest 回写）；部署步骤应据此判定失败。"""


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


def validate_model_manifest(manifest: dict[str, str]) -> None:
    """拒绝已知不兼容的 ASR decoder，避免坏模型随 manifest 在盒端长期生效。"""
    decoder_hash = manifest.get(ASR_DECODER_REL)
    if decoder_hash is not None and decoder_hash != EXPECTED_ASR_DECODER_SHA256:
        raise ModelSyncError(
            f"{ASR_DECODER_REL} 版本不兼容（SHA-256={decoder_hash}），必须使用 {EXPECTED_ASR_DECODER_SHA256}"
        )


def build_model_sources(repo_root: Path = REPO_ROOT) -> list[tuple[Path, str]]:
    """枚举本地模型文件 → (本地路径, 盒子端相对路径)。

    模型布局见 deploy/linux/speech_dist/README.md；只收录存在的文件。
    必传范围：ASR 全套 + VAD + 中文 TTS + Azure 唤醒表 + KWS 模型与关键词 + 唤醒应答音频
    （英文 TTS 不进盒子）。
    """
    sources: list[tuple[Path, str]] = []
    models = repo_root / "speech_models"

    def add_dir(local_dir: Path, remote_rel: str) -> None:
        if not local_dir.is_dir():
            return
        for p in sorted(local_dir.rglob("*")):
            if p.is_file() and p.name != ".gitattributes":
                sources.append((p, f"{remote_rel}/{p.relative_to(local_dir).as_posix()}"))

    def add_file(local: Path, remote_rel: str) -> None:
        if local.is_file():
            sources.append((local, remote_rel))

    add_dir(models / "asr", "asr")
    add_file(models / "speech_resources" / "silero_vad.onnx", "speech_resources/silero_vad.onnx")
    add_file(models / "speech_resources" / "wakeup_xiaoyitx.table", "speech_resources/wakeup_xiaoyitx.table")
    add_dir(models / "tts" / "zh", "tts/zh")
    add_dir(repo_root / "kws" / KWS_MODEL_DIR_NAME, f"kws/{KWS_MODEL_DIR_NAME}")
    add_file(repo_root / "kws" / "keywords_xiaoju.txt", "kws/keywords_xiaoju.txt")
    add_dir(repo_root / "assets" / "speech", "speech")
    return sources


def diff_manifests(remote: dict[str, str], local: dict[str, str]) -> tuple[list[str], list[str]]:
    """返回 (missing, changed)：远端缺失、或哈希不一致的相对路径列表（均升序）。"""
    missing = sorted(p for p in local if p not in remote)
    changed = sorted(p for p, digest in local.items() if p in remote and remote[p] != digest)
    return missing, changed


class SftpSyncBackend:
    """SFTP 传输后端（GUI 部署器用）：sync_models 的文件通道之一（issue #1294）。

    duck-typed 协议（CLI 侧 ssh/scp 后端在 deploy/linux/remote_deploy.py 按同一协议实现）：
    read_json(path) / ensure_dir(dir) / upload(local, remote) / write_text(path, text)。
    """

    def __init__(self, sftp) -> None:
        self._sftp = sftp

    def read_json(self, remote_path: str):
        with self._sftp.open(remote_path, "r") as handle:
            return json.load(handle)

    def ensure_dir(self, remote_dir: str) -> None:
        # SFTP mkdir 无 -p：逐级创建，已存在则忽略
        current = ""
        for part in PurePosixPath(remote_dir).parts:
            current = f"{current}/{part}" if current else part
            try:
                self._sftp.mkdir(current)
            except OSError:
                pass

    def upload(self, local: str, remote: str) -> None:
        self._sftp.put(local, remote)

    def write_text(self, remote_path: str, text: str) -> None:
        with self._sftp.open(remote_path, "w") as handle:
            handle.write(text)


def _read_manifest_safe(backend, remote_dir: str) -> dict[str, str]:
    """读远端 manifest（不存在/损坏返回空，触发全量）；容错在编排层，对两类后端一致。"""
    try:
        data = backend.read_json(f"{remote_dir}/{MANIFEST_NAME}")
    except Exception:  # noqa: BLE001 - 远端无清单即全量
        return {}
    return data if isinstance(data, dict) else {}


def sync_models(
    backend,
    sources: list[tuple[Path, str]],
    remote_dir: str,
    *,
    force: bool = False,
) -> dict:
    """增量同步模型文件并回写远端 manifest（传输后端参数化，issue #1294）。

    backend 为 duck-typed 传输后端（SFTP 见 SftpSyncBackend；CLI ssh/scp 后端见
    deploy/linux/remote_deploy.py）。返回 {total, uploaded, skipped, force}；force=True
    时全量重传。任一文件上传失败或 manifest 回写失败都会抛 ModelSyncError——失败文件绝不
    写入远端 manifest，下次同步会重试（不会被误标为已同步而永久跳过）。
    """
    local = build_manifest(sources)
    validate_model_manifest(local)
    if force:
        targets = sorted(local)
    else:
        remote = _read_manifest_safe(backend, remote_dir)
        missing, changed = diff_manifests(remote, local)
        targets = sorted(set(missing) | set(changed))

    rel_to_local = {PurePosixPath(rel).as_posix(): local_path for local_path, rel in sources}
    uploaded = 0
    failures: list[str] = []
    for rel in targets:
        local_path = rel_to_local[rel]
        remote_path = f"{remote_dir}/{rel}"
        backend.ensure_dir(str(PurePosixPath(remote_path).parent))
        try:
            backend.upload(str(local_path), remote_path)
            uploaded += 1
        except Exception as exc:  # noqa: BLE001 - 收集全部失败后统一抛出
            _log.warning("模型上传失败 %s: %s", rel, exc)
            failures.append(f"{rel}: {exc}")

    if failures:
        raise ModelSyncError(f"{len(failures)} 个模型文件上传失败: " + "; ".join(failures[:5]))

    try:
        backend.write_text(f"{remote_dir}/{MANIFEST_NAME}", json.dumps(local, ensure_ascii=False, sort_keys=True))
    except Exception as exc:  # noqa: BLE001
        raise ModelSyncError(f"写入远端模型清单失败（下次同步将全量重传）: {exc}") from exc

    return {"total": len(local), "uploaded": uploaded, "skipped": len(local) - uploaded, "force": force}
