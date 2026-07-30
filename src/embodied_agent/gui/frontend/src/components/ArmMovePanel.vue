<template>
  <div class="panel arm-panel">
    <h3>
      {{ compact ? $t('debugView.arm.moveTitle') : $t('debugView.arm.title') }}
      <span class="badge" :class="connected ? 'ok' : 'fail'">{{ connected ? $t('debugView.arm.online') : $t('debugView.arm.offline') }}</span>
    </h3>

    <div class="arm-cols">
      <!-- 左栏：位姿 / 滑块 / jog / 点位 / 拍照预览 -->
      <div class="arm-left">
        <!-- 实时位姿（250ms 轮询） -->
        <div class="pose-grid" v-if="pose">
          <div><span>X</span><b>{{ (pose.x * 1000).toFixed(1) }}</b><i>mm</i></div>
          <div><span>Y</span><b>{{ (pose.y * 1000).toFixed(1) }}</b><i>mm</i></div>
          <div><span>Z</span><b>{{ (pose.z * 1000).toFixed(1) }}</b><i>mm</i></div>
          <div><span>Roll</span><b>{{ pose.rx_deg.toFixed(1) }}</b><i>°</i></div>
          <div><span>Pitch</span><b>{{ pose.ry_deg.toFixed(1) }}</b><i>°</i></div>
          <div><span>Yaw</span><b>{{ pose.rz_deg.toFixed(1) }}</b><i>°</i></div>
        </div>

        <!-- 调节滑块 -->
        <div class="sliders">
          <label>{{ $t('debugView.arm.speed') }}:
            <input type="range" min="0.01" max="0.25" step="0.01" v-model.number="speed" @change="setSpeed" />
            <b>{{ speed.toFixed(2) }}</b> m/s</label>
          <label>{{ $t('debugView.arm.posStep') }}:
            <input type="range" min="1" max="50" step="1" v-model.number="posStep" />
            <b>{{ posStep }}</b> mm</label>
          <label>{{ $t('debugView.arm.rotStep') }}:
            <input type="range" min="1" max="30" step="1" v-model.number="rotStep" />
            <b>{{ rotStep }}</b> °</label>
        </div>

        <!-- 软限幅（目标预检：Z 下限=极限层 / XY 半径），回车/失焦即存，与设置页同一份配置 -->
        <div class="limits-bar" v-if="!compact">
          <span class="limits-title">{{ $t('debugView.arm.limits') }}</span>
          <label>{{ $t('debugView.arm.zLower') }}
            <input type="number" step="0.01" min="0" v-model.number="limits.z_lower_m" @keyup.enter="saveLimits" @blur="saveLimits" /><i>m</i></label>
          <label>{{ $t('debugView.arm.xyRadius') }}
            <input type="number" step="0.05" min="0" v-model.number="limits.xy_radius_m" @keyup.enter="saveLimits" @blur="saveLimits" /><i>m</i></label>
        </div>

        <div class="jog-area">
          <!-- 平移键 -->
          <div class="key-group">
            <div class="group-title">{{ $t('debugView.arm.translate') }}</div>
            <div class="pad">
              <button @mousedown.prevent="startJog('x', 1)" @mouseup="stopJog" @mouseleave="stopJog" @touchstart.prevent="startJog('x', 1)" @touchend="stopJog">X+<small>W</small></button>
              <button @mousedown.prevent="startJog('x', -1)" @mouseup="stopJog" @mouseleave="stopJog" @touchstart.prevent="startJog('x', -1)" @touchend="stopJog">X-<small>S</small></button>
              <button @mousedown.prevent="startJog('y', 1)" @mouseup="stopJog" @mouseleave="stopJog" @touchstart.prevent="startJog('y', 1)" @touchend="stopJog">Y+<small>D</small></button>
              <button @mousedown.prevent="startJog('y', -1)" @mouseup="stopJog" @mouseleave="stopJog" @touchstart.prevent="startJog('y', -1)" @touchend="stopJog">Y-<small>A</small></button>
              <button @mousedown.prevent="startJog('z', 1)" @mouseup="stopJog" @mouseleave="stopJog" @touchstart.prevent="startJog('z', 1)" @touchend="stopJog">Z+<small>Q</small></button>
              <button @mousedown.prevent="startJog('z', -1)" @mouseup="stopJog" @mouseleave="stopJog" @touchstart.prevent="startJog('z', -1)" @touchend="stopJog">Z-<small>E</small></button>
            </div>
          </div>

          <!-- 旋转键 -->
          <div class="key-group">
            <div class="group-title">{{ $t('debugView.arm.rotate') }}</div>
            <div class="pad">
              <button @mousedown.prevent="startJog('roll', 1)" @mouseup="stopJog" @mouseleave="stopJog" @touchstart.prevent="startJog('roll', 1)" @touchend="stopJog">Roll+<small>O</small></button>
              <button @mousedown.prevent="startJog('roll', -1)" @mouseup="stopJog" @mouseleave="stopJog" @touchstart.prevent="startJog('roll', -1)" @touchend="stopJog">Roll-<small>U</small></button>
              <button @mousedown.prevent="startJog('pitch', 1)" @mouseup="stopJog" @mouseleave="stopJog" @touchstart.prevent="startJog('pitch', 1)" @touchend="stopJog">Pitch+<small>I</small></button>
              <button @mousedown.prevent="startJog('pitch', -1)" @mouseup="stopJog" @mouseleave="stopJog" @touchstart.prevent="startJog('pitch', -1)" @touchend="stopJog">Pitch-<small>K</small></button>
              <button @mousedown.prevent="startJog('yaw', 1)" @mouseup="stopJog" @mouseleave="stopJog" @touchstart.prevent="startJog('yaw', 1)" @touchend="stopJog">Yaw+<small>L</small></button>
              <button @mousedown.prevent="startJog('yaw', -1)" @mouseup="stopJog" @mouseleave="stopJog" @touchstart.prevent="startJog('yaw', -1)" @touchend="stopJog">Yaw-<small>J</small></button>
            </div>
          </div>
        </div>

        <!-- 键盘说明 -->
        <details class="kbd-help">
          <summary>{{ $t('debugView.arm.kbdHelp') }}</summary>
          <p class="kbd-hint">{{ $t('debugView.arm.kbdHint') }}</p>
          <ul class="kbd-list">
            <li><kbd>W</kbd>/<kbd>S</kbd> -> X+ / X-</li>
            <li><kbd>A</kbd>/<kbd>D</kbd> -> Y- / Y+</li>
            <li><kbd>Q</kbd>/<kbd>E</kbd> -> Z+ / Z-</li>
            <li><kbd>U</kbd>/<kbd>O</kbd> -> Roll- / Roll+</li>
            <li><kbd>I</kbd>/<kbd>K</kbd> -> Pitch+ / Pitch-</li>
            <li><kbd>J</kbd>/<kbd>L</kbd> -> Yaw- / Yaw+</li>
          </ul>
        </details>

        <!-- 点位快捷 -->
        <div class="waypoints" v-if="!compact">
          <select v-model="wpName">
            <option v-for="w in waypoints" :key="w.key" :value="w.key">{{ w.note }}</option>
          </select>
          <button @click="goto">{{ $t('debugView.arm.goto') }}</button>
          <input v-model="saveName" :placeholder="$t('debugView.arm.saveName')" />
          <button @click="save">{{ $t('debugView.arm.save') }}</button>
        </div>

        <!-- 拍照预览（纯预览，不触发标定流程；issue #107） -->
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
        </div>
      </div>

      <!-- 右栏：手动位姿 / 命令终端 / 快捷命令（仿冒烟服务控制台客户端；仅全量模式） -->
      <div class="arm-right" v-if="!compact">
        <!-- 手动位姿 -->
        <div class="card">
          <div class="card-title">{{ $t('debugView.arm.manualPose') }}</div>
          <div class="pose-inputs">
            <label>X<input type="number" step="0.1" v-model.number="manualPose.x" /><i>mm</i></label>
            <label>Y<input type="number" step="0.1" v-model.number="manualPose.y" /><i>mm</i></label>
            <label>Z<input type="number" step="0.1" v-model.number="manualPose.z" /><i>mm</i></label>
            <label>RX<input type="number" step="0.1" v-model.number="manualPose.rx" /><i>°</i></label>
            <label>RY<input type="number" step="0.1" v-model.number="manualPose.ry" /><i>°</i></label>
            <label>RZ<input type="number" step="0.1" v-model.number="manualPose.rz" /><i>°</i></label>
          </div>
          <div class="card-row">
            <label class="linear-toggle"><input type="checkbox" v-model="linear" /> {{ $t('debugView.arm.linear') }}</label>
            <button @click="readCurrentPose">{{ $t('debugView.arm.readCurrent') }}</button>
            <button class="primary" @click="applyPose">{{ $t('debugView.arm.applyPose') }}</button>
          </div>
        </div>

        <!-- 命令终端 -->
        <div class="card">
          <div class="card-title">{{ $t('debugView.arm.terminal') }}</div>
          <div class="terminal-input">
            <input v-model="cmdInput" :placeholder="$t('debugView.arm.cmdPlaceholder')" @keyup.enter="sendCmd" />
            <button @click="sendCmd">{{ $t('debugView.arm.send') }}</button>
          </div>
          <div class="terminal-log" ref="termLog">
            <div v-for="(e, i) in cmdLog" :key="i" class="log-line">
              <span class="log-cmd">&gt; {{ e.cmd }}</span>
              <span :class="['log-resp', e.err ? 'err' : 'ok']">&lt; {{ e.resp }}</span>
            </div>
          </div>
        </div>

        <!-- 快捷命令 -->
        <div class="card">
          <div class="card-title">{{ $t('debugView.arm.quickCmd') }}</div>
          <div class="quick-cmds">
            <button v-for="q in quickCmds" :key="q.label" @click="quickCmd(q.cmd)">{{ q.label }}</button>
          </div>
        </div>
      </div>
    </div>

    <p v-if="msg" class="msg" :class="msg.kind">{{ msg.text }}</p>

    <!-- 点击放大：全屏遮罩，再点任意处关闭 -->
    <div v-if="previewZoom" class="zoom-overlay" @click="previewZoom = false">
      <img :src="previewUrl" class="zoom-img" />
    </div>
  </div>
</template>

<script>
import { api } from '../api.js'

// 键盘码 -> [axis, dir]
const KBD_MAP = {
  KeyW: ['x', 1], KeyS: ['x', -1],
  KeyD: ['y', 1], KeyA: ['y', -1],
  KeyQ: ['z', 1], KeyE: ['z', -1],
  KeyO: ['roll', 1], KeyU: ['roll', -1],
  KeyI: ['pitch', 1], KeyK: ['pitch', -1],
  KeyL: ['yaw', 1], KeyJ: ['yaw', -1],
}

// 快捷命令（对标冒烟服务控制台；按钮=预填命令串，走 /command）
const QUICK_CMDS = [
  { label: 'GETPOSE', cmd: 'GETPOSE' },
  { label: 'HOME', cmd: 'HOME' },
  { label: 'GRIP', cmd: 'GRIP' },
  { label: 'RELEASE', cmd: 'RELEASE' },
  { label: 'LIGHT_ON', cmd: 'LIGHT_ON' },
  { label: 'LIGHT_OFF', cmd: 'LIGHT_OFF' },
  { label: 'DESCEND 5cm', cmd: 'DESCEND,0.05' },
  { label: 'ASCEND 5cm', cmd: 'ASCEND,0.05' },
]

const POLL_MS = 250
const JOG_INTERVAL_MS = 200

// 焦点在可输入元素上时不响应键盘 jog（否则输入框打字 W/A/S/D 会误触机械臂）
function isEditableTarget(t) {
  if (!t || !t.tagName) return false
  return ['INPUT', 'TEXTAREA', 'SELECT'].includes(t.tagName) || t.isContentEditable
}

export default {
  name: 'ArmMovePanel',
  props: {
    // 精简模式（标定页嵌入）：只显示 位姿/滑块/jog/键盘说明/拍照预览；
    // 软限幅、点位、手动位姿、终端、快捷命令留在调试页（全量模式）
    compact: { type: Boolean, default: false },
  },
  data() {
    return {
      pose: null,
      connected: false,
      speed: 0.10,
      posStep: 10,
      rotStep: 5,
      waypoints: [],
      wpName: '',
      saveName: '',
      msg: null,
      jogTimer: null,
      jogAxis: null,
      jogInFlight: false,  // 上一发 jog 未回 OK 期间为 true：此期间新按下直接丢，不排队（避免松手后机器人继续动）
      pollTimer: null,
      // 手动位姿（XYZ mm / RPY 度）
      manualPose: { x: 0, y: 0, z: 0, rx: 0, ry: 0, rz: 0 },
      linear: false,  // false=movej（默认），true=movel
      // 软限幅（与 AppConfig 同源，改完即存并落 .env）
      limits: { z_lower_m: 0, xy_radius_m: 0.85 },
      limitsSaved: null,  // 上次成功保存的快照，用于跳过重复提交（enter 后 blur 双触发）
      // 命令终端
      cmdInput: '',
      cmdLog: [],
      quickCmds: QUICK_CMDS,
      // 拍照预览
      previewFilename: '',
      previewTs: 0,      // src 加时间戳强制 <img> 重新请求（ETag 语义保证内容没变时 304）
      previewZoom: false,
      snapshotting: false,
    }
  },
  computed: {
    previewUrl() {
      return `/api/images/${this.previewFilename}?t=${this.previewTs}`
    },
  },
  mounted() {
    this.poll()
    this.pollTimer = setInterval(this.poll, POLL_MS)
    window.addEventListener('keydown', this.onKeydown)
    window.addEventListener('keyup', this.onKeyup)
    window.addEventListener('blur', this.stopJog)
    document.addEventListener('visibilitychange', this.onVisibility)
    if (!this.compact) {
      this.loadWaypoints()
      this.loadLimits()
    }
  },
  beforeUnmount() {
    clearInterval(this.pollTimer)
    this.stopJog()
    window.removeEventListener('keydown', this.onKeydown)
    window.removeEventListener('keyup', this.onKeyup)
    window.removeEventListener('blur', this.stopJog)
    document.removeEventListener('visibilitychange', this.onVisibility)
  },
  methods: {
    show(ok, text) { this.msg = { kind: ok ? 'ok' : 'fail', text } },
    showWarn(text) { this.msg = { kind: 'warn', text } },
    async poll() {
      try {
        const [p, s] = await Promise.all([api.debugArmPose(), api.debugArmStatus()])
        this.pose = p
        this.connected = !!s.connected
      } catch (e) {
        this.connected = false
      }
    },
    async loadWaypoints() {
      try {
        const res = await api.getWaypoints()
        this.waypoints = Object.entries(res).map(([k, v]) => ({ key: k, note: v.note || k }))
        if (this.waypoints.length && !this.wpName) this.wpName = this.waypoints[0].key
      } catch (e) { /* 忽略 */ }
    },
    async setSpeed() {
      try { await api.debugArmSpeed(this.speed) }
      catch (e) { this.show(false, String(e)) }
    },
    // 软限幅：挂载时读当前值（与设置页同一份 AppConfig）
    async loadLimits() {
      try {
        const res = await api.debugArmGetLimits()
        this.limits = { z_lower_m: res.z_lower_m, xy_radius_m: res.xy_radius_m }
        this.limitsSaved = { ...this.limits }
      } catch (e) { /* 忽略：保留默认值显示 */ }
    },
    // 软限幅：回车/失焦即存（POST /limits 写 AppConfig + 落 .env，热加载）
    async saveLimits() {
      const payload = { z_lower_m: this.limits.z_lower_m, xy_radius_m: this.limits.xy_radius_m }
      if (payload.z_lower_m == null || payload.xy_radius_m == null) return
      if (this.limitsSaved && payload.z_lower_m === this.limitsSaved.z_lower_m
        && payload.xy_radius_m === this.limitsSaved.xy_radius_m) return
      try {
        const res = await api.debugArmSetLimits(payload)
        this.limits = { z_lower_m: res.z_lower_m, xy_radius_m: res.xy_radius_m }
        this.limitsSaved = { ...this.limits }
        // 保存已成功；矛盾组合用警示样式（琥珀色），不用错误红
        if (res.warnings && res.warnings.length) {
          this.showWarn(this.$t('debugView.arm.limitsSaved') + '；' + res.warnings.join('；'))
        } else {
          this.show(true, this.$t('debugView.arm.limitsSaved'))
        }
      } catch (e) { this.show(false, String(e)) }
    },
    stepFor(axis) { return ['x', 'y', 'z'].includes(axis) ? this.posStep : this.rotStep },
    async jog(axis, dir) {
      this.jogInFlight = true
      try { await api.debugArmJog(axis, dir, this.stepFor(axis)) }
      catch (e) { this.show(false, String(e)); this.stopJog() }
      finally { this.jogInFlight = false }
    },
    startJog(axis, dir) {
      // 正在按住（jogAxis）或上一发未回 OK（jogInFlight）时，新按下直接丢弃，不进队列
      if (this.jogAxis || this.jogInFlight) return
      this.jogAxis = axis
      // 递归 setTimeout：等上一次 jog 完成才排下一次，避免命令堆积（松手即停更可靠）
      const loop = async () => {
        if (!this.jogAxis) return
        await this.jog(axis, dir)
        if (this.jogAxis) this.jogTimer = setTimeout(loop, JOG_INTERVAL_MS)
      }
      loop()
    },
    stopJog() {
      if (this.jogTimer) { clearTimeout(this.jogTimer); this.jogTimer = null }
      this.jogAxis = null
    },
    onKeydown(e) {
      if (e.repeat) return
      if (isEditableTarget(e.target)) return
      const m = KBD_MAP[e.code]
      if (!m) return
      e.preventDefault()
      this.startJog(m[0], m[1])
    },
    onKeyup(e) {
      if (!KBD_MAP[e.code]) return
      this.stopJog()
    },
    onVisibility() { if (document.hidden) this.stopJog() },
    async goto() {
      try { await api.debugArmGoto(this.wpName); this.show(true, this.$t('debugView.arm.gotoOk', { name: this.wpName })) }
      catch (e) { this.show(false, String(e)) }
    },
    async save() {
      if (!this.saveName) return
      try { await api.debugArmSave(this.saveName); this.show(true, this.$t('debugView.arm.saveOk', { name: this.saveName })); this.loadWaypoints() }
      catch (e) { this.show(false, String(e)) }
    },
    // 拍照预览：纯拍一张看视野，不触发任何标定流程（后端覆写固定名 _preview.jpeg）
    async onSnapshot() {
      this.snapshotting = true
      try {
        const res = await api.cameraSnapshot()
        this.previewFilename = res.image_filename
        this.previewTs = Date.now()
      } catch (e) { this.show(false, String(e)) }
      finally { this.snapshotting = false }
    },
    // 手动位姿：读取当前位姿填入输入框（mm / 度）
    readCurrentPose() {
      if (!this.pose) return
      this.manualPose = {
        x: +(this.pose.x * 1000).toFixed(1),
        y: +(this.pose.y * 1000).toFixed(1),
        z: +(this.pose.z * 1000).toFixed(1),
        rx: +this.pose.rx_deg.toFixed(1),
        ry: +this.pose.ry_deg.toFixed(1),
        rz: +this.pose.rz_deg.toFixed(1),
      }
      this.show(true, this.$t('debugView.arm.readOk'))
    },
    // 手动位姿：应用 -> /goto_pose（默认 movej，linear=true 走 movel）
    async applyPose() {
      try {
        await api.debugArmGotoPose({ ...this.manualPose, linear: this.linear })
        this.show(true, this.$t('debugView.arm.applyOk'))
      } catch (e) { this.show(false, String(e)) }
    },
    // 命令终端：发送自由命令 -> /command
    async sendCmd() {
      const cmd = this.cmdInput.trim()
      if (!cmd) return
      await this.runCommand(cmd)
      this.cmdInput = ''
    },
    // 快捷命令：预填命令串 -> /command
    async quickCmd(cmd) {
      await this.runCommand(cmd)
    },
    async runCommand(cmd) {
      try {
        const data = await api.debugArmCommand(cmd)
        const resp = String(data.response)
        const isErr = resp.startsWith('ERROR')
        this.appendLog(cmd, resp, isErr)
        if (isErr) this.show(false, resp)
      } catch (e) {
        this.appendLog(cmd, String(e), true)
        this.show(false, String(e))
      }
    },
    appendLog(cmd, resp, err) {
      this.cmdLog.push({ cmd, resp, err })
      if (this.cmdLog.length > 50) this.cmdLog.shift()
      this.$nextTick(() => {
        const el = this.$refs.termLog
        if (el) el.scrollTop = el.scrollHeight
      })
    },
  },
}
</script>

<style scoped>
.arm-panel { background: #fff; border-radius: 8px; padding: 12px 16px; box-shadow: 0 1px 3px rgba(0,0,0,.1); }
h3 { font-size: 14px; margin-bottom: 10px; display: flex; align-items: center; gap: 12px; }
.badge { font-size: 12px; padding: 2px 8px; border-radius: 999px; font-weight: normal; background: #f3f4f6; color: #6b7280; }
.badge.ok { background: #dcfce7; color: #166534; }
.badge.fail { background: #fee2e2; color: #991b1b; }
.arm-cols { display: flex; gap: 16px; flex-wrap: wrap; }
.arm-left { flex: 1; min-width: 320px; }
.arm-right { flex: 1; min-width: 300px; display: flex; flex-direction: column; gap: 12px; }
.pose-grid { display: grid; grid-template-columns: repeat(6, 1fr); gap: 8px; margin-bottom: 12px; }
.pose-grid div { background: #f9fafb; border-radius: 4px; padding: 6px 8px; text-align: center; }
.pose-grid span { display: block; font-size: 11px; color: #6b7280; }
.pose-grid b { font-size: 15px; font-family: monospace; }
.pose-grid i { font-size: 11px; color: #9ca3af; font-style: normal; margin-left: 2px; }
.sliders { display: flex; flex-direction: column; gap: 6px; margin-bottom: 12px; }
.sliders label { font-size: 13px; display: flex; align-items: center; gap: 6px; }
.sliders input[type=range] { flex: 1; max-width: 200px; }
.sliders b { font-family: monospace; min-width: 40px; }
.jog-area { display: flex; gap: 24px; margin-bottom: 12px; flex-wrap: wrap; }
.limits-bar { display: flex; gap: 16px; align-items: center; margin-bottom: 10px; padding: 6px 10px; background: #fffbeb; border: 1px solid #fde68a; border-radius: 6px; flex-wrap: wrap; }
.limits-bar .limits-title { font-size: 12px; color: #92400e; font-weight: 600; }
.limits-bar label { font-size: 12px; color: #6b7280; display: flex; align-items: center; gap: 4px; }
.limits-bar input { width: 72px; padding: 3px 6px; border: 1px solid #d1d5db; border-radius: 4px; font-size: 13px; font-family: monospace; }
.limits-bar i { font-size: 11px; color: #9ca3af; font-style: normal; }
.key-group .group-title { font-size: 12px; color: #6b7280; margin-bottom: 6px; }
.pad { display: grid; grid-template-columns: repeat(3, 64px); gap: 6px; }
.pad button { position: relative; height: 40px; background: #3b82f6; color: #fff; border: none; border-radius: 4px; cursor: pointer; font-size: 13px; user-select: none; }
.pad button:hover { background: #2563eb; }
.pad button:active { background: #1d4ed8; }
.pad button small { position: absolute; top: 2px; right: 4px; font-size: 10px; opacity: .7; }
.kbd-help { margin-bottom: 12px; font-size: 13px; }
.kbd-help summary { cursor: pointer; color: #2563eb; }
.kbd-hint { color: #6b7280; font-size: 12px; margin: 6px 0; }
.kbd-list { list-style: none; padding: 0; display: grid; grid-template-columns: repeat(3, 1fr); gap: 4px; }
.kbd-list kbd { background: #f3f4f6; border: 1px solid #d1d5db; border-radius: 3px; padding: 1px 5px; font-size: 11px; font-family: monospace; }
.waypoints { display: flex; gap: 6px; align-items: center; margin-bottom: 10px; flex-wrap: wrap; }
.waypoints select, .waypoints input { padding: 4px 8px; border: 1px solid #d1d5db; border-radius: 4px; font-size: 13px; }
.waypoints input { flex: 1; min-width: 120px; }
.waypoints button { padding: 4px 12px; background: #3b82f6; color: #fff; border: none; border-radius: 4px; cursor: pointer; font-size: 13px; }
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
.card { background: #f9fafb; border: 1px solid #e5e7eb; border-radius: 6px; padding: 10px 12px; }
.card-title { font-size: 13px; color: #374151; margin-bottom: 8px; font-weight: 600; }
.card-row { display: flex; gap: 8px; align-items: center; margin-top: 8px; flex-wrap: wrap; }
.card-row button { padding: 4px 12px; background: #6b7280; color: #fff; border: none; border-radius: 4px; cursor: pointer; font-size: 13px; }
.card-row button.primary { background: #3b82f6; }
.card-row button:hover { background: #4b5563; }
.card-row button.primary:hover { background: #2563eb; }
.linear-toggle { font-size: 12px; color: #6b7280; display: flex; align-items: center; gap: 4px; }
.pose-inputs { display: grid; grid-template-columns: repeat(3, 1fr); gap: 6px; }
.pose-inputs label { display: flex; flex-direction: column; font-size: 11px; color: #6b7280; gap: 2px; }
.pose-inputs input { padding: 4px 6px; border: 1px solid #d1d5db; border-radius: 4px; font-size: 13px; font-family: monospace; }
.pose-inputs i { font-size: 10px; color: #9ca3af; font-style: normal; }
.terminal-input { display: flex; gap: 6px; }
.terminal-input input { flex: 1; padding: 4px 8px; border: 1px solid #d1d5db; border-radius: 4px; font-size: 13px; font-family: monospace; }
.terminal-input button { padding: 4px 12px; background: #3b82f6; color: #fff; border: none; border-radius: 4px; cursor: pointer; font-size: 13px; }
.terminal-log { margin-top: 8px; max-height: 160px; overflow-y: auto; background: #111827; border-radius: 4px; padding: 6px 8px; font-family: monospace; font-size: 12px; }
.log-line { display: flex; flex-direction: column; gap: 1px; }
.log-cmd { color: #93c5fd; }
.log-resp.ok { color: #86efac; }
.log-resp.err { color: #fca5a5; }
.quick-cmds { display: flex; gap: 6px; flex-wrap: wrap; }
.quick-cmds button { padding: 5px 10px; background: #6b7280; color: #fff; border: none; border-radius: 4px; cursor: pointer; font-size: 12px; font-family: monospace; }
.quick-cmds button:hover { background: #4b5563; }
.msg { font-size: 13px; margin-top: 8px; }
.msg.ok { color: #166534; }
.msg.fail { color: #991b1b; }
.msg.warn { color: #b45309; }
</style>
