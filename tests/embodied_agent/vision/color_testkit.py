"""vision 测试颜色名单一事实来源（#576 手法，issue #611）。

中文色名为锚点（生产 ZH_TO_EN 键，测试侧唯一定义处）；英文色名全部自
生产映射派生，生产改名测试符号自动跟随。数据集真值契约（检出数/像素/容差）
不进本模块，留在各测试文件。
"""

from embodied_agent.vision.colors import ZH_TO_EN

ZH_RED = "红"
ZH_ORANGE = "橙"
ZH_YELLOW = "黄"
ZH_GREEN = "绿"
ZH_BLUE = "蓝"
ZH_PURPLE = "紫"

EN_RED = ZH_TO_EN[ZH_RED]
EN_ORANGE = ZH_TO_EN[ZH_ORANGE]
EN_YELLOW = ZH_TO_EN[ZH_YELLOW]
EN_GREEN = ZH_TO_EN[ZH_GREEN]
EN_BLUE = ZH_TO_EN[ZH_BLUE]
EN_PURPLE = ZH_TO_EN[ZH_PURPLE]

COLORS_ZH = tuple(ZH_TO_EN)
COLORS_EN = tuple(ZH_TO_EN.values())
