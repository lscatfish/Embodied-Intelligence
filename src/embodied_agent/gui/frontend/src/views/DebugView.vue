<template>
  <div class="debug">
    <!-- 机械臂手动调试（issue #67） -->
    <ArmDebugPanel />
  </div>
</template>

<script>
import ArmDebugPanel from '../components/ArmDebugPanel.vue'

export default {
  name: 'DebugView',
  components: { ArmDebugPanel },
}
</script>

<style scoped>
.debug { display: flex; flex-direction: column; gap: 16px; }
</style>
