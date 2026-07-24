<template>
  <div class="panel">
    <h3>{{ $t('imagePreview.title') }}</h3>
    <div v-if="images.length" class="img-list">
      <span v-for="img in images.slice(0, 5)" :key="img" class="img-tag">{{ img }}</span>
    </div>
    <p v-else class="empty">{{ $t('imagePreview.empty') }}</p>
  </div>
</template>

<script>
export default {
  name: 'ImagePreview',
  props: { images: { type: Array, default: () => [] } },
}
</script>

<style scoped>
.panel { background: #fff; border-radius: 8px; padding: 12px 16px; box-shadow: 0 1px 3px rgba(0,0,0,.1); }
h3 { font-size: 14px; margin-bottom: 8px; }
.img-list { display: flex; flex-wrap: wrap; gap: 6px; }
.img-tag { font-size: 12px; background: #f3f4f6; padding: 2px 8px; border-radius: 3px; font-family: monospace; }
.empty { color: #999; font-size: 13px; }
</style>
