<!-- SPDX-License-Identifier: Apache-2.0 -->
<template>
  <div class="heights-page">
    <div class="page-toolbar">
      <div>
        <h2>{{ $t('assemblyHeights.title') }}</h2>
        <span v-if="profile" class="revision">{{ $t('assemblyHeights.revision', { revision: profile.revision }) }}</span>
      </div>
      <div class="toolbar-actions">
        <span v-if="isDirty" class="dirty-count">{{ $t('assemblyHeights.unsaved') }}</span>
        <button :disabled="busy || !isDirty" @click="discardDraft">{{ $t('assemblyHeights.discard') }}</button>
        <button class="primary" :disabled="busy || !isDirty" @click="requestSave">
          {{ busy ? $t('assemblyHeights.saving') : $t('assemblyHeights.save') }}
        </button>
      </div>
    </div>

    <div v-if="error" class="notice error">
      <span>{{ error }}</span>
      <button v-if="conflictRevision != null" @click="reloadAfterConflict">{{ $t('assemblyHeights.reload') }}</button>
    </div>
    <div v-if="saved" class="notice success">{{ $t('assemblyHeights.saved') }}</div>

    <div v-if="loading" class="empty-state page-loading">{{ $t('assemblyHeights.loading') }}</div>
    <section v-else-if="profile" class="heights-section">
      <div class="section-note">{{ $t('assemblyHeights.specNote') }}</div>
      <div class="table-scroll">
        <table class="heights-table">
          <thead>
            <tr>
              <th>{{ $t('assemblyHeights.color') }}</th>
              <th>{{ $t('assemblyHeights.topSize') }}</th>
              <th>{{ $t('assemblyHeights.heightMm') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="color in colors" :key="color">
              <td class="color-name">{{ $t(`assemblyHeights.colors.${color}`) }}</td>
              <td class="mono top-size">{{ topSizeMm(color) }} mm</td>
              <td class="height-cell">
                <input
                  v-model="draft[color]"
                  type="number"
                  min="0"
                  step="0.1"
                  :placeholder="$t('assemblyHeights.emptyHint')"
                  :disabled="busy"
                  @input="saved = false"
                />
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>
  </div>
</template>

<script>
import { api } from '../api.js'

// 九色固定顺序（对齐后端 BLOCK_HEIGHT_COLORS 派生顺序：robot_protocol.colors.ZH_TO_EN）
const NINE_COLORS = ['RED', 'ORANGE', 'YELLOW', 'GREEN', 'BLUE', 'PURPLE', 'CYAN', 'PINK', 'BROWN']
// 顶面边长规格（mm）：30=红橙黄绿蓝紫，28=青粉棕。仅作规格说明文案，绝不写进高度字段
// （#1340 §一.3：30/28 只表示顶面平面尺寸，不表示物块高度）
const TOP_SIZE_MM = {
  RED: 30, ORANGE: 30, YELLOW: 30, GREEN: 30, BLUE: 30, PURPLE: 30,
  CYAN: 28, PINK: 28, BROWN: 28,
}

export default {
  name: 'AssemblyHeightsView',
  data() {
    return {
      colors: NINE_COLORS,
      profile: null,
      draft: {},
      loading: true,
      busy: false,
      error: '',
      saved: false,
      conflictRevision: null,
    }
  },
  computed: {
    isDirty() {
      if (!this.profile) return false
      const current = this.normalize(this.draft)
      const base = this.normalize(this.profile.heights_mm)
      return NINE_COLORS.some(color => current[color] !== base[color])
    },
  },
  async mounted() {
    await this.loadProfile()
  },
  methods: {
    topSizeMm(color) { return TOP_SIZE_MM[color] },
    // 草稿/档案统一口径：空串/null/undefined → null（未填写），否则数值化
    normalize(values) {
      const out = {}
      for (const color of NINE_COLORS) {
        const raw = values[color]
        out[color] = raw === '' || raw === null || raw === undefined ? null : Number(raw)
      }
      return out
    },
    applyProfile(profile) {
      this.profile = profile
      this.draft = {}
      for (const color of NINE_COLORS) {
        const value = profile.heights_mm?.[color]
        this.draft[color] = value === null || value === undefined ? '' : String(value)
      }
      this.conflictRevision = null
    },
    async loadProfile() {
      this.loading = true
      this.error = ''
      try {
        this.applyProfile(await api.getAssemblyHeights())
      } catch (error) {
        this.error = String(error.message || error)
      } finally {
        this.loading = false
      }
    },
    discardDraft() {
      this.applyProfile(this.profile)
      this.error = ''
      this.saved = false
    },
    requestSave() {
      this.saved = false
      this.error = ''
      // 客户端基础校验（非法值仍由后端权威 400 兜底）：非空必须是有限正数
      for (const color of NINE_COLORS) {
        const raw = this.draft[color]
        if (raw === '' || raw === null) continue
        const value = Number(raw)
        if (!Number.isFinite(value) || value <= 0) {
          this.error = this.$t('assemblyHeights.invalidValue', { color: this.$t(`assemblyHeights.colors.${color}`) })
          return
        }
      }
      void this.saveDraft()
    },
    async saveDraft() {
      this.busy = true
      this.error = ''
      try {
        const saved = await api.updateAssemblyHeights(this.profile.revision, this.normalize(this.draft))
        this.applyProfile(saved)
        this.saved = true
      } catch (error) {
        if (error.status === 409 && error.detail?.reason === 'revision_conflict') {
          this.conflictRevision = error.detail.current_revision
          this.error = this.$t('assemblyHeights.conflict', { revision: this.conflictRevision })
        } else {
          this.error = String(error.message || error)
        }
      } finally {
        this.busy = false
      }
    },
    async reloadAfterConflict() {
      if (!window.confirm(this.$t('assemblyHeights.reloadConfirm'))) return
      await this.loadProfile()
    },
  },
}
</script>

<style scoped>
.heights-page { max-width: 640px; margin: 0 auto; color: #27272a; }
.page-toolbar { display: flex; align-items: center; justify-content: space-between; gap: 16px; min-height: 52px; margin-bottom: 14px; }
h2 { font-size: 20px; margin: 0; }
.revision { color: #71717a; font-size: 12px; }
.toolbar-actions { display: flex; align-items: center; gap: 8px; }
.dirty-count { color: #9a3412; font-size: 13px; }
button { min-height: 32px; padding: 5px 12px; border: 1px solid #d4d4d8; border-radius: 4px; background: #fff; color: #27272a; cursor: pointer; }
button:hover:not(:disabled) { background: #f4f4f5; }
button:disabled { opacity: .5; cursor: not-allowed; }
button.primary { border-color: #1d4ed8; background: #1d4ed8; color: #fff; }
button.primary:hover:not(:disabled) { background: #1e40af; }
.notice { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 9px 12px; border-left: 3px solid; margin-bottom: 12px; font-size: 13px; }
.notice.error { border-color: #dc2626; background: #fef2f2; color: #991b1b; }
.notice.success { border-color: #16a34a; background: #f0fdf4; color: #166534; }
.heights-section { background: #fff; border: 1px solid #e4e4e7; border-radius: 6px; }
.section-note { padding: 10px 14px; border-bottom: 1px solid #e4e4e7; color: #52525b; font-size: 12px; line-height: 1.6; }
.table-scroll { width: 100%; overflow-x: auto; }
table { width: 100%; border-collapse: collapse; font-size: 13px; }
th { padding: 8px 12px; background: #fafafa; color: #52525b; font-weight: 600; text-align: left; white-space: nowrap; }
td { padding: 9px 12px; border-top: 1px solid #f0f0f2; vertical-align: middle; }
.color-name { font-weight: 600; }
.top-size { color: #71717a; }
.mono { font-family: monospace; font-variant-numeric: tabular-nums; }
.height-cell input {
  width: 120px;
  min-height: 32px;
  padding: 4px 8px;
  border: 1px solid #d4d4d8;
  border-radius: 4px;
  background: #fff;
  font: 13px/1.4 monospace;
}
.height-cell input:focus { border-color: #1d4ed8; outline: none; }
.empty-state { padding: 22px 14px; color: #71717a; text-align: center; font-size: 13px; }
.page-loading { background: #fff; border: 1px solid #e4e4e7; }
</style>
