<template>
  <div class="panel">
    <h3>AI 盒子（EAI_BOX）配置</h3>
    <div class="fields">
      <label>IP <input v-model="ip" placeholder="192.168.1.153" /></label>
      <label>用户名 <input v-model="user" placeholder="root" /></label>
      <label>密码 <input v-model="password" type="password" placeholder="****" /></label>
    </div>
    <div class="actions">
      <button @click="test">测试连接</button>
      <button @click="deploy">部署服务</button>
      <button @click="start">启动服务</button>
      <button @click="status">检查状态</button>
    </div>
    <p class="msg" :class="result.ok ? 'ok' : 'fail'" v-if="result.msg">{{ result.msg }}</p>
  </div>
</template>

<script>
import { api } from '../api.js'

export default {
  name: 'EaiBoxPanel',
  data() {
    return { ip: '192.168.1.153', user: 'root', password: '', result: {} }
  },
  methods: {
    async test() { this.result = await api.eaiBoxTest(this.ip, this.user, this.password) },
    async deploy() { this.result = await api.eaiBoxDeploy(this.ip, this.user, this.password) },
    async start() { this.result = await api.eaiBoxStart(this.ip, this.user, this.password) },
    async status() {
      const r = await fetch(`/api/eai_box/status?ip=${this.ip}&port=8765`)
      this.result = await r.json()
    },
  },
}
</script>

<style scoped>
.panel { background: #fff; border-radius: 8px; padding: 12px 16px; margin-bottom: 16px; box-shadow: 0 1px 3px rgba(0,0,0,.1); }
h3 { font-size: 14px; margin-bottom: 8px; }
.fields { display: flex; gap: 12px; margin-bottom: 10px; flex-wrap: wrap; }
.fields label { font-size: 13px; color: #555; display: flex; align-items: center; gap: 6px; }
.fields input { padding: 4px 8px; border: 1px solid #d1d5db; border-radius: 4px; font-size: 13px; width: 160px; }
.actions { display: flex; gap: 8px; flex-wrap: wrap; }
.actions button { padding: 5px 14px; background: #3b82f6; color: #fff; border: none; border-radius: 4px; cursor: pointer; font-size: 13px; }
.actions button:hover { background: #2563eb; }
.msg { margin-top: 8px; font-size: 13px; }
.msg.ok { color: #166534; }
.msg.fail { color: #991b1b; }
</style>
