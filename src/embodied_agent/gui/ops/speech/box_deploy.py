# SPDX-License-Identifier: Apache-2.0
"""盒子端推理服务（speech_dist）一键部署：paramiko（密码认证）传输代码与模型 + systemd。

与 `EaiBoxDeployer`（bridge_dist）共享 `_SshDeployerBase` 骨架（eai_deploy.py，issue #1074）：
SSH 连接、PC 代理（proxy.py :18080）装依赖、systemd 用户服务、linger 持久化、逐步进度
均为基类单一实现；本模块只登记 speech 差异点：
- 传输目标为 speech_dist（盒子端完整语音服务），含 engines/ 子目录；
- 额外增量传输模型（SHA-256 manifest，见 gui/ops/model_sync.py），首次全量约 1GB；
- systemd 服务名 eai-speech.service；
- 部署完成后从 PC 请求盒子 /health 验证。

网络策略与 bridge 一致：盒子安装默认走 PC 代理，绝不直接使用盒子网络。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from embodied_agent.gui.ops.eai_deploy import _SshDeployerBase
from embodied_agent.gui.ops.model_sync import build_model_sources, sync_models
from embodied_agent.gui.ops.speech.box_env import LOCAL_SPEECH_DIST
from embodied_agent.net.speech_endpoints import DEFAULT_SPEECH_ENDPOINTS
from embodied_agent.speech.client.health_probe import WORDING_LOCAL_SERVICE, probe_speech_health_sync

if TYPE_CHECKING:
    import paramiko

SERVICE_NAME = "eai-speech.service"
# 对端互斥服务（PC 端推理音频桥）：两语音服务抢同一麦克风/喇叭，绝不允许同时运行（issue #237）
PEER_SERVICE_NAME = "eai-bridge.service"
REMOTE_MODELS_DIR = "MyProj/speech_models"

UNIT_TEMPLATE = """[Unit]
Description=EAI_BOX Speech Service (box-side inference)
After=network.target
Conflicts=eai-bridge.service

[Service]
Type=simple
WorkingDirectory={remote_dir}
ExecStart={remote_dir}/venv/bin/python {remote_dir}/box_service.py
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
"""


class SpeechBoxDeployer(_SshDeployerBase):
    """一键部署 speech_dist 到 EAI_BOX 并安装 systemd 用户服务。"""

    # 模板字段登记（右侧取本模块级常量：模块常量是对外单一事实源，
    # api/eai.py、ops/speech/location.py、deploy/linux/remote_deploy.py 均从模块级导入）
    SERVICE_NAME = SERVICE_NAME
    PEER_SERVICE_NAME = PEER_SERVICE_NAME
    UNIT_TEMPLATE = UNIT_TEMPLATE
    REMOTE_DIR_NAME = "speech_dist"

    # 骨架差异点（缺省值见 _SshDeployerBase）：含模型加载，依赖安装窗口比 bridge 长；
    # .env 回显额外含引擎/供应商键；完成文案与传输步骤展示名不同
    SETUP_TIMEOUT = 900.0
    ENV_GREP_KEYS = "HOST|PORT|PROVIDER|ENGINE"
    SUCCESS_MSG = "部署完成，盒子端推理服务已就绪"
    TRANSFER_STEP_NAME = "传输代码"
    TRANSFER_COUNT_LABEL = "个文件"

    def __init__(
        self,
        ip: str,
        user: str,
        password: str,
        remote_dir: str | None = None,
        *,
        force_models: bool = False,
        ssh_client: "paramiko.SSHClient | None" = None,
    ) -> None:
        """force_models=True 时跳过 manifest 比对全量重传模型；ssh_client 注入语义见基类。"""
        super().__init__(ip, user, password, remote_dir, ssh_client=ssh_client)
        self.remote_models_dir = f"/home/{user}/{REMOTE_MODELS_DIR}"
        self.force_models = force_models

    def _mkdir_cmd(self) -> str:
        return f"mkdir -p {self.remote_dir}/engines {self.remote_models_dir}"

    def _upload_entries(self, sftp, transferred: list[str]) -> None:
        # LOCAL_SPEECH_DIST 取模块级（测试 monkeypatch 部署包目录的接缝）
        for p in LOCAL_SPEECH_DIST.iterdir():
            if p.is_dir():
                continue
            if self._transfer_skipped(p.name):
                continue
            remote_path = f"{self.remote_dir}/{p.name}"
            self._put_normalized(sftp, p, remote_path)
            sftp.chmod(remote_path, p.stat().st_mode)
            transferred.append(p.name)
        # engines 子目录
        for p in (LOCAL_SPEECH_DIST / "engines").iterdir():
            if p.is_file() and not p.name.endswith((".pyc", ".pyo")):
                remote_path = f"{self.remote_dir}/engines/{p.name}"
                self._put_normalized(sftp, p, remote_path)
                transferred.append(f"engines/{p.name}")

    def _sync_extras(self) -> None:
        """代码包之外的增量负载：模型 SHA-256 manifest 增量同步（speech 特有）。"""
        sftp = self._client.open_sftp()
        try:
            sources = build_model_sources()
            report = sync_models(sftp, sources, self.remote_models_dir, force=self.force_models)
            label = "全量重传" if report["force"] else "增量同步"
            self._steps.append(
                {
                    "name": f"传输模型({label})",
                    "ok": True,
                    "output": (
                        f"共 {report['total']} 个文件，本次上传 {report['uploaded']}，跳过 {report['skipped']}"
                        + ("（强制重传）" if report["force"] else "")
                    ),
                }
            )
        except Exception as exc:  # noqa: BLE001
            self._steps.append({"name": "传输模型", "ok": False, "output": str(exc)})
        finally:
            sftp.close()

    def _verify_health(self) -> None:
        """从 PC 请求盒子 /health 验证服务就绪（2.5s 超时 × 12 轮）。"""
        # 就绪判定唯一实现：speech/health_probe.py（issue #410）；
        # 盒子 URL 由端点值对象派生（端口单源化）
        result = probe_speech_health_sync(
            DEFAULT_SPEECH_ENDPOINTS.box_url(self.ip),
            timeout=2.5,
            retries=12,
            retry_interval_s=2.5,
            # 本步骤只用 ready/error/status_code 明细自渲染输出，msg 不进步骤文案；
            # wording 必填（issue #416 评审），传本地服务预设占位
            wording=WORDING_LOCAL_SERVICE,
        )
        if result.ready:
            output = "盒子端推理服务已就绪"
        elif result.error is not None:
            output = f"未就绪: {result.error[:200]}"
        elif result.status_code == 200:
            output = f"未就绪: ready={result.ready} checks={result.checks}"
        else:
            output = f"未就绪: HTTP {result.status_code}"
        self._steps.append(
            {
                "name": "健康验证(/health)",
                "ok": result.ready,
                "output": output,
            }
        )
