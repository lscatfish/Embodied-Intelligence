<!-- SPDX-License-Identifier: Apache-2.0 -->
<template>
  <div class="panel">
    <h3>{{ $t('textCommand.title') }}</h3>
    <div class="input-row">
      <input v-model="text" :placeholder="$t('textCommand.placeholder')" @keyup.enter="send" />
      <button @click="send">{{ $t('textCommand.send') }}</button>
    </div>
  </div>
</template>

<script>
export default {
  name: 'TextCommand',
  emits: ['send'],
  data() { return { text: '' } },
  methods: {
    send() {
      if (!this.text.trim()) return
      this.$emit('send', this.text.trim())
      this.text = ''
    },
  },
}
</script>

<style scoped>
.panel { background: #fff; border-radius: 8px; padding: 12px 16px; box-shadow: 0 1px 3px rgba(0,0,0,.1); }
h3 { font-size: 14px; margin-bottom: 8px; }
.input-row { display: flex; gap: 8px; }
input { flex: 1; padding: 6px 10px; border: 1px solid #d1d5db; border-radius: 4px; font-size: 14px; }
button { padding: 6px 16px; background: #3b82f6; color: #fff; border: none; border-radius: 4px; cursor: pointer; }
button:hover { background: #2563eb; }
</style>
