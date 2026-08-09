"""issue 237：推理位置下拉联动与持久化前端契约。"""

from __future__ import annotations

from pathlib import Path

_FRONTEND_ROOT = Path(__file__).resolve().parents[2] / "src" / "embodied_agent" / "gui" / "frontend" / "src"


def test_home_owns_single_inference_location_draft() -> None:
    home = (_FRONTEND_ROOT / "views" / "HomeView.vue").read_text(encoding="utf-8")

    assert home.count("api.getInferenceLocation()") == 1
    assert ':inference-location="inferenceLocation"' in home
    assert ':saved-inference-location="savedInferenceLocation"' in home
    assert ':saved-speech-box-ip="savedSpeechBoxIp"' in home
    assert '@select-inference-location="selectInferenceLocation"' in home
    assert '@location-applied="applyInferenceLocation"' in home
    assert '@location-reverted="revertInferenceLocation"' in home
    assert "this.speechBoxIp = this.savedSpeechBoxIp" in home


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
    assert "boxIp: res.box_ip" in speech
    assert "api.updateInferenceLocation" not in deploy
    assert "api.updateInferenceLocation" not in env
