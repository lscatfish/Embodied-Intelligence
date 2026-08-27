# SPDX-License-Identifier: Apache-2.0
"""子观察点自动命名公式锁（issue #618）。

锁生产公式具体输出：改名实验时本文件的红为合法红——同类先例见
test_assembly_position_prior.py:110-114（test_default_tray_station_is_main_obs
对生产常量值做硬编码断言，生产改名时同为合法红）；其余测试一律经
sub_station_name/sub_station_note 符号引用、自动跟随。
"""

from __future__ import annotations

from embodied_agent.agent.tasks.observation_stations import sub_station_name, sub_station_note


def test_sub_station_name_formula_locked():
    assert sub_station_name("source", 1) == "source_sub_1"
    assert sub_station_name("target", 1) == "target_sub_1"


def test_sub_station_note_formula_locked():
    assert sub_station_note("source", 1) == "源区补充位1"
    assert sub_station_note("target", 2) == "托盘区补充位2"
