<!-- SPDX-License-Identifier: Apache-2.0 -->
<template>
  <div class="debug">
    <!-- 机械臂手动调试（issue #67）；共享移动组件的全量模式（issue #107）；
         module="debug" 显式激活统一运动控制（issue #667 期 4a） -->
    <ArmMovePanel module="debug" />
  </div>
</template>

<script>
import ArmMovePanel from '../components/ArmMovePanel.vue'

export default {
  name: 'DebugView',
  components: { ArmMovePanel },
}
</script>

<style scoped>
.debug { display: flex; flex-direction: column; gap: 16px; }
</style>
