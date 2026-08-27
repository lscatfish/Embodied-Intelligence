<!-- SPDX-License-Identifier: Apache-2.0 -->
<template>
  <!-- 拍照预览（纯预览，不触发标定流程；issue #107）。自包含：状态与请求都在本组件内 -->
  <div class="snapshot-area">
    <div class="snapshot-row">
      <button :disabled="snapshotting" @click="onSnapshot">
        {{ snapshotting ? $t('debugView.arm.snapshotting') : $t('debugView.arm.snapshotBtn') }}
      </button>
      <span class="hint" v-if="previewFilename">{{ $t('debugView.arm.previewHint') }}</span>
    </div>
    <!-- 容器尺寸固定：不随图片尺寸变化，object-fit: contain 适配 -->
    <div class="preview-box" @click="previewFilename && (previewZoom = true)">
      <img v-if="previewFilename" :src="previewUrl" class="preview-img" />
      <div v-else class="preview-placeholder">{{ $t('debugView.arm.noPreview') }}</div>
    </div>

    <!-- 点击放大：全屏遮罩，再点任意处关闭 -->
    <div v-if="previewZoom" class="zoom-overlay" @click="previewZoom = false">
      <img :src="previewUrl" class="zoom-img" />
    </div>

    <p v-if="err" class="msg fail">{{ err }}</p>
  </div>
</template>

<script>
import { api } from '../api.js'

export default {
  name: 'ArmSnapshot',
  data() {
    return {
      previewFilename: '',
      previewTs: 0,  // src 加时间戳强制 <img> 重新请求（ETag 语义保证内容没变时 304）
      previewZoom: false,
      snapshotting: false,
      err: '',
    }
  },
  computed: {
    previewUrl() {
      return `/api/images/${this.previewFilename}?t=${this.previewTs}`
    },
  },
  methods: {
    // 纯拍一张看视野，不触发任何标定流程（后端覆写固定名 _preview.<扩展名>）
    async onSnapshot() {
      this.snapshotting = true
      this.err = ''
      try {
        const res = await api.cameraSnapshot()
        this.previewFilename = res.image_filename
        this.previewTs = Date.now()
      } catch (e) { this.err = String(e) }
      finally { this.snapshotting = false }
    },
  },
}
</script>

<style scoped>
.snapshot-area { margin-bottom: 4px; }
.snapshot-row { display: flex; gap: 8px; align-items: center; margin-bottom: 6px; }
.snapshot-row button { padding: 4px 12px; background: #3b82f6; color: #fff; border: none; border-radius: 4px; cursor: pointer; font-size: 13px; }
.snapshot-row button:disabled { opacity: .5; cursor: not-allowed; }
.snapshot-row .hint { font-size: 12px; color: #9ca3af; }
/* 预览容器尺寸固定：不随图片尺寸变化 */
.preview-box { width: 320px; max-width: 100%; height: 200px; background: #111827; border-radius: 6px; overflow: hidden; display: flex; align-items: center; justify-content: center; }
.preview-img { width: 100%; height: 100%; object-fit: contain; cursor: zoom-in; }
.preview-placeholder { color: #6b7280; font-size: 13px; }
.zoom-overlay { position: fixed; inset: 0; background: rgba(0,0,0,.8); display: flex; align-items: center; justify-content: center; z-index: 1000; cursor: zoom-out; }
.zoom-img { max-width: 90vw; max-height: 90vh; object-fit: contain; }
.msg { font-size: 13px; margin-top: 6px; }
.msg.fail { color: #991b1b; }
</style>
