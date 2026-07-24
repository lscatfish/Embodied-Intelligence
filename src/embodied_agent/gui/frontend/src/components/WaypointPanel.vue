<template>
  <div class="panel">
    <h3>{{ $t('waypointPanel.title') }}</h3>
    <table>
      <thead><tr><th>{{ $t('waypointPanel.name') }}</th><th>{{ $t('waypointPanel.x') }}</th><th>{{ $t('waypointPanel.y') }}</th><th>{{ $t('waypointPanel.z') }}</th><th>{{ $t('waypointPanel.note') }}</th><th>{{ $t('waypointPanel.action') }}</th></tr></thead>
      <tbody>
        <tr v-for="(wp, name) in waypoints" :key="name">
          <td>{{ name }}</td>
          <td>{{ wp.x?.toFixed(3) }}</td>
          <td>{{ wp.y?.toFixed(3) }}</td>
          <td>{{ wp.z?.toFixed(3) }}</td>
          <td>{{ wp.note }}</td>
          <td>
            <button class="sm" @click="$emit('goto', name)">{{ $t('waypointPanel.goto') }}</button>
            <button class="sm" @click="$emit('capture', name, wp.note)">{{ $t('waypointPanel.overwrite') }}</button>
            <button class="sm danger" @click="$emit('delete', name)">{{ $t('waypointPanel.delete') }}</button>
          </td>
        </tr>
      </tbody>
    </table>
    <div class="create-row">
      <input v-model="newName" :placeholder="$t('waypointPanel.newNamePlaceholder')" />
      <input v-model="newNote" :placeholder="$t('waypointPanel.newNotePlaceholder')" />
      <button @click="create">{{ $t('waypointPanel.create') }}</button>
      <button @click="captureNew">{{ $t('waypointPanel.captureCurrent') }}</button>
    </div>
  </div>
</template>

<script>
export default {
  name: 'WaypointPanel',
  props: { waypoints: { type: Object, default: () => ({}) } },
  emits: ['capture', 'goto', 'create', 'delete'],
  data() { return { newName: '', newNote: '' } },
  methods: {
    create() {
      if (!this.newName.trim()) return
      this.$emit('create', this.newName.trim(), this.newNote.trim())
      this.newName = ''; this.newNote = ''
    },
    captureNew() {
      if (!this.newName.trim()) return
      this.$emit('capture', this.newName.trim(), this.newNote.trim())
      this.newName = ''; this.newNote = ''
    },
  },
}
</script>

<style scoped>
.panel { background: #fff; border-radius: 8px; padding: 12px 16px; margin-bottom: 16px; box-shadow: 0 1px 3px rgba(0,0,0,.1); }
h3 { font-size: 14px; margin-bottom: 8px; }
table { width: 100%; border-collapse: collapse; font-size: 13px; }
th, td { padding: 4px 8px; border-bottom: 1px solid #eee; text-align: left; }
th { font-weight: 600; color: #666; }
button.sm { padding: 2px 8px; font-size: 12px; margin-right: 4px; background: #e5e7eb; border: none; border-radius: 3px; cursor: pointer; }
button.sm:hover { background: #d1d5db; }
button.sm.danger { background: #fee2e2; color: #b91c1c; }
button.sm.danger:hover { background: #fecaca; }
.create-row { display: flex; gap: 8px; margin-top: 10px; }
.create-row input { flex: 1; padding: 4px 8px; border: 1px solid #d1d5db; border-radius: 4px; font-size: 13px; }
.create-row button { padding: 4px 12px; background: #3b82f6; color: #fff; border: none; border-radius: 4px; cursor: pointer; font-size: 13px; }
</style>
