<template>
  <div class="debug">
    <!-- 机械臂手动调试（issue #67） -->
    <ArmDebugPanel />
    <!-- 视觉模块调试（从原 DebugView 拆出，退居次位） -->
    <VisionDebugPanel />
  </div>
</template>

<script>
import ArmDebugPanel from '../components/ArmDebugPanel.vue'
import VisionDebugPanel from '../components/VisionDebugPanel.vue'

export default {
  name: 'DebugView',
  components: { ArmDebugPanel, VisionDebugPanel },
}
</script>

<style scoped>
.debug { display: flex; flex-direction: column; gap: 16px; }
</style>
