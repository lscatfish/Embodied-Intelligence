<template>
  <div class="debug">
    <!-- 机械臂手动调试（issue #67）；共享移动组件的全量模式（issue #107） -->
    <ArmMovePanel />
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
