"""四档命名档精确锁定（#924：与 #914 P0 测量矩阵一一对应）。"""

import pytest
from simulator_optix.profiles import PROFILES, RenderProfile, get_profile


def test_registry_locks_four_production_profiles():
    assert PROFILES == (
        RenderProfile("performance", 1536, 1024, 16),
        RenderProfile("balanced", 2048, 1365, 8),
        RenderProfile("quality", 2048, 1365, 16),
        RenderProfile("reference", 3072, 2048, 16),
    )


def test_all_profiles_output_3072x2048():
    for profile in PROFILES:
        assert (profile.output_width, profile.output_height) == (3072, 2048)


def test_nis_usage_only_where_render_resolution_lower():
    assert [profile.uses_nis for profile in PROFILES] == [True, True, True, False]


def test_get_profile_resolves_by_name():
    assert get_profile("quality").samples == 16
    assert get_profile("balanced").samples == 8


def test_get_profile_unknown_name_raises():
    with pytest.raises(ValueError, match="未知 OptiX 渲染档 'turbo'"):
        get_profile("turbo")


def test_registry_is_read_only_tuple():
    with pytest.raises(AttributeError):
        PROFILES.append(RenderProfile("turbo", 1, 1, 1))  # type: ignore[attr-defined]
