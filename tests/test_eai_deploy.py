"""EAI_BOX 一键部署模块测试（单元，不连真实盒子）。"""

from __future__ import annotations

from embodied_agent.gui.eai_deploy import (
    _SKIP_NAMES,
    LOCAL_DIST,
    SERVICE_NAME,
    UNIT_TEMPLATE,
    EaiBoxDeployer,
    _systemctl_cmd,
)


def test_unit_template_execstart():
    unit = UNIT_TEMPLATE.format(remote_dir="/home/u/MyProj/bridge_dist")
    assert "ExecStart=/home/u/MyProj/bridge_dist/venv/bin/python /home/u/MyProj/bridge_dist/eai_bridge.py" in unit
    assert "Restart=always" in unit
    assert "WantedBy=default.target" in unit


def test_systemctl_cmd():
    cmd = _systemctl_cmd("start")
    assert "XDG_RUNTIME_DIR=/run/user/$(id -u)" in cmd
    assert f"systemctl --user start {SERVICE_NAME}" in cmd


def test_deployer_defaults():
    d = EaiBoxDeployer("10.0.0.1", "lscatfish", "secret")
    assert d.remote_dir == "/home/lscatfish/MyProj/bridge_dist"
    assert d.ip == "10.0.0.1"


def test_deployer_remote_dir_override():
    d = EaiBoxDeployer("10.0.0.1", "u", "p", remote_dir="/opt/bridge")
    assert d.remote_dir == "/opt/bridge"


def test_local_dist_exists():
    # bridge_dist 必须在 PC 上存在，否则部署无文件可传
    assert LOCAL_DIST.exists()
    assert (LOCAL_DIST / "eai_bridge.py").exists()
    assert (LOCAL_DIST / "setup.sh").exists()


def test_skip_names_excludes_generated():
    # venv/logs/.env/pid 不应被传输；.env 现在作为配置源需要传输
    assert "venv" in _SKIP_NAMES
    assert "logs" in _SKIP_NAMES
    assert ".env" not in _SKIP_NAMES



def test_port_open_closed_port():
    from embodied_agent.gui.eai_deploy import _port_open

    assert _port_open(1) is False  # 端口 1 几乎必然未开


def test_pc_proxy_port_constant():
    from embodied_agent.gui.eai_deploy import PC_PROXY_PORT

    assert PC_PROXY_PORT == 18080
