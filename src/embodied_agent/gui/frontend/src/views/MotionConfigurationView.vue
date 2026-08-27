<!-- SPDX-License-Identifier: Apache-2.0 -->
<template>
  <div class="motion-page">
    <div class="page-toolbar">
      <div>
        <h2>{{ $t('motionConfig.title') }}</h2>
        <span v-if="configuration" class="revision">{{ $t('motionConfig.revision', { revision: configuration.revision }) }}</span>
      </div>
      <div class="toolbar-actions">
        <span v-if="dirtyCount" class="dirty-count">{{ $t('motionConfig.unsaved', { count: dirtyCount }) }}</span>
        <button :disabled="busy || !dirtyCount" @click="discardDraft">{{ $t('motionConfig.discard') }}</button>
        <button class="primary" :disabled="busy || !dirtyCount" @click="requestSave">
          {{ busy ? $t('motionConfig.saving') : $t('motionConfig.save') }}
        </button>
      </div>
    </div>

    <div v-if="error" class="notice error">
      <span>{{ error }}</span>
      <button v-if="conflictRevision" @click="reloadAfterConflict">{{ $t('motionConfig.reload') }}</button>
    </div>
    <div v-if="saved" class="notice success">{{ $t('motionConfig.saved') }}</div>

    <section class="profile-section">
      <div class="section-heading">
        <div>
          <h3>{{ $t('motionConfig.profilesTitle') }}</h3>
          <span :class="['live-state', profiles.available ? 'available' : 'unavailable']">
            {{ profiles.available ? $t('motionConfig.live') : $t('motionConfig.unavailable') }}
          </span>
        </div>
        <button :disabled="profilesLoading" @click="loadProfiles">{{ $t('motionConfig.refresh') }}</button>
      </div>
      <div v-if="profilesLoading" class="empty-state">{{ $t('motionConfig.loading') }}</div>
      <div v-else-if="!profiles.available" class="empty-state warn-text">{{ profiles.message || $t('motionConfig.unavailable') }}</div>
      <div v-else class="table-scroll">
        <table class="profiles-table">
          <thead>
            <tr>
              <th>{{ $t('motionConfig.profile') }}</th>
              <th>{{ $t('motionConfig.jointVelocity') }}</th>
              <th>{{ $t('motionConfig.jointAcceleration') }}</th>
              <th>{{ $t('motionConfig.endVelocity') }}</th>
              <th>{{ $t('motionConfig.endAcceleration') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="profile in profiles.profiles" :key="profile.id">
              <td class="profile-id">{{ profile.id }}</td>
              <td class="mono">{{ number(profile.joint_velocity) }}</td>
              <td class="mono">{{ number(profile.joint_acceleration) }}</td>
              <td class="mono">{{ number(profile.end_velocity) }}</td>
              <td class="mono">{{ number(profile.end_acceleration) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <div v-if="configurationLoading" class="empty-state page-loading">{{ $t('motionConfig.loading') }}</div>
    <template v-else-if="configuration">
      <section v-for="group in groupedActions" :key="group.id" class="flow-section">
        <div class="flow-heading">
          <h3>{{ flowLabel(group.id) }}</h3>
          <span>{{ $t('motionConfig.actionCount', { count: group.actions.length }) }}</span>
        </div>
        <div class="table-scroll">
          <table class="actions-table">
            <thead>
              <tr>
                <th>{{ $t('motionConfig.action') }}</th>
                <th>{{ $t('motionConfig.risk') }}</th>
                <th>{{ $t('motionConfig.recommended') }}</th>
                <th>{{ $t('motionConfig.selected') }}</th>
                <th>{{ $t('motionConfig.state') }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="action in group.actions" :key="action.id" :class="{ 'risk-row': isOver(action) }">
                <td>
                  <div class="action-label">{{ action.label }}</div>
                  <div class="action-id">{{ action.id }}</div>
                </td>
                <td>{{ riskLabel(action.risk_level) }}</td>
                <td class="profile-id">{{ action.recommended_max }}</td>
                <td>
                  <select v-model="draft[action.id]" :class="{ 'over-select': isOver(action) }" :disabled="busy" @change="saved = false">
                    <option v-for="profile in configuration.profiles" :key="profile" :value="profile">{{ profile }}</option>
                  </select>
                </td>
                <td>
                  <span v-if="isOver(action)" class="risk-state">
                    {{ isExistingConfirmation(action) ? $t('motionConfig.confirmedRisk') : $t('motionConfig.needsConfirmation') }}
                  </span>
                  <span v-else class="normal-state">{{ $t('motionConfig.withinLimit') }}</span>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>
    </template>

    <div v-if="confirmRisks.length" class="modal-backdrop" @click.self="cancelConfirmation">
      <div class="risk-dialog" role="dialog" aria-modal="true" :aria-label="$t('motionConfig.warningTitle')">
        <h3>{{ $t('motionConfig.warningTitle') }}</h3>
        <p>{{ $t('motionConfig.warningBody', { count: confirmRisks.length }) }}</p>
        <div class="risk-list">
          <div v-for="risk in confirmRisks" :key="risk.action_id" class="risk-item">
            <strong>{{ risk.label }}</strong>
            <span>{{ risk.selected_profile }} &gt; {{ risk.recommended_max }}</span>
          </div>
        </div>
        <div class="dialog-actions">
          <button :disabled="busy" @click="cancelConfirmation">{{ $t('motionConfig.cancel') }}</button>
          <button class="warning" :disabled="busy" @click="confirmAndSave">{{ $t('motionConfig.confirmSave') }}</button>
        </div>
      </div>
    </div>
  </div>
</template>

<script>
import { api } from '../api.js'

const PROFILE_ORDER = ['VERY_SLOW', 'SLOW', 'MEDIUM', 'FAST', 'VERY_FAST']

export default {
  name: 'MotionConfigurationView',
  data() {
    return {
      configuration: null,
      draft: {},
      profiles: { available: false, profiles: [], message: '' },
      configurationLoading: true,
      profilesLoading: true,
      busy: false,
      error: '',
      saved: false,
      conflictRevision: null,
      confirmRisks: [],
    }
  },
  computed: {
    dirtyCount() {
      if (!this.configuration) return 0
      return this.configuration.actions.filter(action => this.draft[action.id] !== this.configuration.assignments[action.id]).length
    },
    groupedActions() {
      const groups = []
      const byId = new Map()
      for (const action of this.configuration?.actions || []) {
        if (!byId.has(action.flow)) {
          const group = { id: action.flow, actions: [] }
          byId.set(action.flow, group)
          groups.push(group)
        }
        byId.get(action.flow).actions.push(action)
      }
      return groups
    },
    pendingRisks() {
      return (this.configuration?.actions || [])
        .filter(action => this.isOver(action) && !this.isExistingConfirmation(action))
        .map(action => ({
          action_id: action.id,
          label: action.label,
          selected_profile: this.draft[action.id],
          recommended_max: action.recommended_max,
        }))
    },
  },
  async mounted() {
    await Promise.all([this.loadConfiguration(), this.loadProfiles()])
  },
  methods: {
    number(value) { return Number(value).toFixed(3).replace(/0+$/, '').replace(/\.$/, '') },
    flowLabel(flow) { return this.$t(`motionConfig.flows.${flow}`) },
    riskLabel(risk) { return this.$t(`motionConfig.risks.${risk}`) },
    isOver(action) {
      return PROFILE_ORDER.indexOf(this.draft[action.id]) > PROFILE_ORDER.indexOf(action.recommended_max)
    },
    isExistingConfirmation(action) {
      return action.override_confirmed && this.draft[action.id] === this.configuration.assignments[action.id]
    },
    applyConfiguration(configuration) {
      this.configuration = configuration
      this.draft = { ...configuration.assignments }
      this.conflictRevision = null
    },
    async loadConfiguration() {
      this.configurationLoading = true
      this.error = ''
      try {
        this.applyConfiguration(await api.getMotionConfiguration())
      } catch (error) {
        this.error = String(error.message || error)
      } finally {
        this.configurationLoading = false
      }
    },
    async loadProfiles() {
      this.profilesLoading = true
      try {
        this.profiles = await api.getMotionProfiles()
      } catch {
        this.profiles = { available: false, profiles: [], message: this.$t('motionConfig.unavailable') }
      } finally {
        this.profilesLoading = false
      }
    },
    discardDraft() {
      this.draft = { ...this.configuration.assignments }
      this.error = ''
      this.saved = false
      this.conflictRevision = null
    },
    requestSave() {
      this.saved = false
      this.error = ''
      if (this.pendingRisks.length) {
        this.confirmRisks = this.pendingRisks
        return
      }
      void this.saveDraft([])
    },
    cancelConfirmation() { this.confirmRisks = [] },
    confirmAndSave() {
      const confirmations = this.confirmRisks.map(risk => ({
        action_id: risk.action_id,
        selected_profile: risk.selected_profile,
        recommended_max: risk.recommended_max,
      }))
      this.confirmRisks = []
      void this.saveDraft(confirmations)
    },
    async saveDraft(confirmations) {
      this.busy = true
      this.error = ''
      try {
        const saved = await api.updateMotionConfiguration(
          this.configuration.revision,
          this.draft,
          confirmations,
        )
        this.applyConfiguration(saved)
        this.saved = true
      } catch (error) {
        if (error.status === 409 && error.detail?.reason === 'revision_conflict') {
          this.conflictRevision = error.detail.current_revision
          this.error = this.$t('motionConfig.conflict', { revision: this.conflictRevision })
        } else if (error.status === 409 && error.detail?.reason === 'override_confirmation_required') {
          this.confirmRisks = error.detail.risks || []
        } else {
          this.error = String(error.message || error)
        }
      } finally {
        this.busy = false
      }
    },
    async reloadAfterConflict() {
      if (!window.confirm(this.$t('motionConfig.reloadConfirm'))) return
      await this.loadConfiguration()
    },
  },
}
</script>

<style scoped>
.motion-page { max-width: 1120px; margin: 0 auto; color: #27272a; }
.page-toolbar, .section-heading, .flow-heading { display: flex; align-items: center; justify-content: space-between; gap: 16px; }
.page-toolbar { min-height: 52px; margin-bottom: 14px; }
h2 { font-size: 20px; margin: 0; }
h3 { font-size: 15px; margin: 0; }
.revision, .flow-heading span { color: #71717a; font-size: 12px; }
.toolbar-actions, .dialog-actions { display: flex; align-items: center; gap: 8px; }
.dirty-count { color: #9a3412; font-size: 13px; }
button { min-height: 32px; padding: 5px 12px; border: 1px solid #d4d4d8; border-radius: 4px; background: #fff; color: #27272a; cursor: pointer; }
button:hover:not(:disabled) { background: #f4f4f5; }
button:disabled { opacity: .5; cursor: not-allowed; }
button.primary { border-color: #1d4ed8; background: #1d4ed8; color: #fff; }
button.primary:hover:not(:disabled) { background: #1e40af; }
button.warning { border-color: #b45309; background: #b45309; color: #fff; }
.notice { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 9px 12px; border-left: 3px solid; margin-bottom: 12px; font-size: 13px; }
.notice.error { border-color: #dc2626; background: #fef2f2; color: #991b1b; }
.notice.success { border-color: #16a34a; background: #f0fdf4; color: #166534; }
.profile-section, .flow-section { background: #fff; border: 1px solid #e4e4e7; border-radius: 6px; margin-bottom: 14px; }
.section-heading, .flow-heading { padding: 12px 14px; border-bottom: 1px solid #e4e4e7; }
.section-heading > div, .flow-heading { align-items: baseline; }
.live-state { margin-left: 10px; font-size: 12px; }
.live-state.available, .normal-state { color: #15803d; }
.live-state.unavailable, .risk-state, .warn-text { color: #b45309; }
.table-scroll { width: 100%; overflow-x: auto; }
table { width: 100%; border-collapse: collapse; font-size: 13px; }
th { padding: 8px 12px; background: #fafafa; color: #52525b; font-weight: 600; text-align: left; white-space: nowrap; }
td { padding: 9px 12px; border-top: 1px solid #f0f0f2; vertical-align: middle; }
.profiles-table th:not(:first-child), .profiles-table td:not(:first-child) { text-align: right; }
.profiles-table { min-width: 680px; }
.actions-table { min-width: 820px; table-layout: fixed; }
.actions-table th:nth-child(1) { width: 34%; }
.actions-table th:nth-child(2) { width: 16%; }
.actions-table th:nth-child(3) { width: 15%; }
.actions-table th:nth-child(4) { width: 18%; }
.actions-table th:nth-child(5) { width: 17%; }
.action-label { font-weight: 600; }
.action-id { margin-top: 2px; color: #a1a1aa; font: 11px/1.3 monospace; overflow-wrap: anywhere; }
.profile-id { font-family: monospace; font-weight: 600; }
.mono { font-family: monospace; font-variant-numeric: tabular-nums; }
select { width: 100%; min-height: 32px; padding: 4px 8px; border: 1px solid #d4d4d8; border-radius: 4px; background: #fff; }
select.over-select { border-color: #d97706; background: #fffbeb; }
tr.risk-row td:first-child { box-shadow: inset 3px 0 #d97706; }
.risk-state, .normal-state { font-size: 12px; font-weight: 600; }
.empty-state { padding: 22px 14px; color: #71717a; text-align: center; font-size: 13px; }
.page-loading { background: #fff; border: 1px solid #e4e4e7; }
.modal-backdrop { position: fixed; inset: 0; z-index: 1000; display: grid; place-items: center; padding: 18px; background: rgba(24, 24, 27, .5); }
.risk-dialog { width: min(560px, 100%); max-height: min(680px, 86vh); overflow: auto; padding: 18px; border-radius: 6px; background: #fff; box-shadow: 0 16px 48px rgba(0, 0, 0, .24); }
.risk-dialog h3 { font-size: 17px; color: #9a3412; }
.risk-dialog p { margin: 10px 0 14px; color: #52525b; font-size: 13px; }
.risk-list { border-top: 1px solid #e4e4e7; }
.risk-item { display: flex; align-items: center; justify-content: space-between; gap: 16px; padding: 10px 0; border-bottom: 1px solid #e4e4e7; font-size: 13px; }
.risk-item span { flex: none; color: #b45309; font-family: monospace; }
.dialog-actions { justify-content: flex-end; margin-top: 16px; }
@media (max-width: 680px) {
  .page-toolbar { align-items: flex-start; flex-direction: column; }
  .toolbar-actions { width: 100%; flex-wrap: wrap; }
  .toolbar-actions .dirty-count { margin-right: auto; }
  .section-heading { align-items: flex-start; }
}
</style>
