# SPDX-License-Identifier: Apache-2.0
"""issue 237：推理位置下拉联动与持久化前端契约。"""

from __future__ import annotations

import sys
from pathlib import Path

# frontend_text_testkit.py 同目录导入（同 payloads 纪律）
sys.path.insert(0, str(Path(__file__).resolve().parent))

from frontend_text_testkit import contains_normalized  # noqa: E402

_FRONTEND_ROOT = Path(__file__).resolve().parents[3] / "src" / "embodied_agent" / "gui" / "frontend" / "src"


def test_app_owns_single_inference_location_draft_across_routes() -> None:
    app = (_FRONTEND_ROOT / "App.vue").read_text(encoding="utf-8")
    home = (_FRONTEND_ROOT / "views" / "HomeView.vue").read_text(encoding="utf-8")

    assert app.count("api.getInferenceLocation()") == 1
    assert "inferenceLocationState" in app
    assert "provide()" in app
    assert "inferenceLocationState" in home
    assert "api.getInferenceLocation()" not in home
    assert ':inference-location="inferenceLocation"' in home
    assert ':saved-inference-location="savedInferenceLocation"' in home
    assert ':saved-speech-box-ip="savedSpeechBoxIp"' in home
    assert '@select-inference-location="selectInferenceLocation"' in home
    assert '@location-applied="applyInferenceLocation"' in home
    assert '@location-reverted="revertInferenceLocation"' in home
    # revert 回填盒子 IP（赋值表达式锁归一化空白匹配，#1841：折行/重排不误红）
    assert contains_normalized(home, "this.speechBoxIp = this.savedSpeechBoxIp")


def test_eai_panel_exposes_both_runtime_service_states() -> None:
    panel = (_FRONTEND_ROOT / "components" / "EaiBoxPanel.vue").read_text(encoding="utf-8")

    assert "serviceStates.bridge" in panel
    assert "serviceStates.speech" in panel
    assert "savedInferenceLocation" in panel
    assert "routingMatches" in panel


def test_all_location_selects_use_parent_draft_and_only_apply_calls_api() -> None:
    component_dir = _FRONTEND_ROOT / "components"
    speech = (component_dir / "SpeechServicePanel.vue").read_text(encoding="utf-8")
    deploy = (component_dir / "EaiBoxPanel.vue").read_text(encoding="utf-8")
    env = (component_dir / "EaiBoxEnvPanel.vue").read_text(encoding="utf-8")

    for component in (speech, deploy, env):
        assert "inferenceLocation" in component
        assert "select-inference-location" in component
        assert "api.getInferenceLocation()" not in component

    assert "api.updateInferenceLocation" in speech
    assert "location-applied" in speech
    assert "location-reverted" in speech
    assert "locationDirty" in speech
    # 后端字段名 res.box_ip → 前端 boxIp 的对应（字段级合法契约，归一化空白，#1841）
    assert contains_normalized(speech, "boxIp: res.box_ip")
    assert "api.updateInferenceLocation" not in deploy
    assert "api.updateInferenceLocation" not in env
