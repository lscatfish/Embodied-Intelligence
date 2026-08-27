# SPDX-License-Identifier: Apache-2.0
"""任务对象包。"""

from embodied_agent.agent.tasks.assembly_task import AssemblyTaskRunner
from embodied_agent.agent.tasks.base import BaseTask
from embodied_agent.agent.tasks.scene_task import SceneRecognitionTask

__all__ = ["AssemblyTaskRunner", "BaseTask", "SceneRecognitionTask"]
