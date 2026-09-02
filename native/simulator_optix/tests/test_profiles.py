# SPDX-License-Identifier: Apache-2.0
"""四档命名档精确锁定（#924：与 #914 P0 测量矩阵一一对应；#961 档名定稿）。"""

import pytest
from simulator_optix.profiles import PROFILES, RenderProfile, get_profile


def test_registry_locks_four_production_profiles():
    assert PROFILES == (
        RenderProfile("performance", 1536, 1024, 16),
        RenderProfile("balanced", 2048, 1365, 8),
        RenderProfile("quality", 2048, 1365, 16),
        RenderProfile("full_resolution", 3072, 2048, 2),  # #959：PBR+MIS 内核 ~3× + 热衰减，16→2 spp 保红线
    )


def test_all_profiles_output_3072x2048():
    for profile in PROFILES:
        assert (profile.output_width, profile.output_height) == (3072, 2048)


def test_nis_usage_only_where_render_resolution_lower():
    assert [profile.uses_nis for profile in PROFILES] == [True, True, True, False]


def test_get_profile_resolves_by_name():
    assert get_profile("quality").samples == 16
    assert get_profile("balanced").samples == 8
    assert get_profile("full_resolution").samples == 2


def test_get_profile_unknown_name_raises():
    with pytest.raises(ValueError, match="未知 OptiX 渲染档 'turbo'"):
        get_profile("turbo")


def test_get_profile_legacy_reference_name_removed():
    """旧名 reference 直接删除不保留别名（#961 / ADR 0025 决策 7：v1.0.0
    破坏性 schema 收口期，明确报错引导迁移，不静默回落）。"""
    with pytest.raises(ValueError, match="未知 OptiX 渲染档 'reference'"):
        get_profile("reference")


def test_registry_is_read_only_tuple():
    with pytest.raises(AttributeError):
        PROFILES.append(RenderProfile("turbo", 1, 1, 1))  # type: ignore[attr-defined]
