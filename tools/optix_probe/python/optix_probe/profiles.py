"""#914 固定测量矩阵。"""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class RenderProfile:
    name: str
    width: int
    height: int
    samples: int
    output_width: int = 3072
    output_height: int = 2048

    @property
    def uses_nis(self) -> bool:
        return (self.width, self.height) != (self.output_width, self.output_height)


PROFILES = (
    RenderProfile("direct", 3072, 2048, 16),
    RenderProfile("nis_2x", 1536, 1024, 16),
    RenderProfile("nis_1_5x_8spp", 2048, 1365, 8),
    RenderProfile("nis_1_5x_16spp", 2048, 1365, 16),
)
