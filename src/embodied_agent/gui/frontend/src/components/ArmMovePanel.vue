<!-- SPDX-License-Identifier: Apache-2.0 -->
<template>
  <div class="panel arm-panel">
    <h3>
      {{ compact ? $t('debugView.arm.moveTitle') : $t('debugView.arm.title') }}
      <span class="badge" :class="connected ? 'ok' : 'fail'">{{ connected ? $t('debugView.arm.online') : $t('debugView.arm.offline') }}</span>
      <!-- 统一运动控制三态（issue #667 期 4a/4b）：module 传入时渲染；本模块激活才可下发运动 -->
      <template v-if="module">
        <span v-if="motionOwns" class="badge active">{{ $t('motionControl.ownedBadge') }}</span>
        <span v-else-if="motionActive" class="badge fail">{{ $t('motionControl.occupiedBy', { module: motionActive }) }}</span>
        <span v-else class="badge">{{ $t('motionControl.idleBadge') }}</span>
        <button v-if="motionOwns" class="act-btn" @click="deactivateModule">{{ $t('motionControl.deactivate') }}</button>
        <!-- 空闲态激活开放全部模块（issue #667 期 4b：会话模块被 debug 强抢后释放需能自救重激活，
             空闲激活不传 force）；强制接管仅对 debug 语义开放（防误抢标定/任务会话） -->
        <button v-else-if="!motionActive" class="act-btn" @click="activateModule(false)">{{ $t('motionControl.activate') }}</button>
        <button v-else-if="module === 'debug'" class="act-btn warn" @click="activateModule(true)">{{ $t('motionControl.forceTakeover') }}</button>
      </template>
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

        <!-- 步长选择（速度已改五挡机制，在设置页"运动参数"组按动作段配置，issue #138）：
             离散档位模块（verticality，档位表非等距、服务端精确匹配）用下拉；
             闭区间校验模块（plane/tool 0.5~10mm）与 debug 保持滑块 -->
        <div class="sliders">
          <template v-if="stepOptions">
            <label v-if="stepOptions.translation">{{ $t('debugView.arm.posStep') }}:
              <select v-model.number="posStep"><option v-for="v in stepOptions.translation" :key="v" :value="v">{{ v }} mm</option></select></label>
            <label v-if="stepOptions.rotation">{{ $t('debugView.arm.rotStep') }}:
              <select v-model.number="rotStep"><option v-for="v in stepOptions.rotation" :key="v" :value="v">{{ v }} °</option></select></label>
          </template>
          <template v-else>
            <label v-if="!rotationOnly">{{ $t('debugView.arm.posStep') }}:
              <input type="range" :min="stepMinMm" :max="stepMaxMm" :step="stepSliderStep" v-model.number="posStep" />
              <b>{{ posStep }}</b> mm</label>
            <label v-if="!translationOnly">{{ $t('debugView.arm.rotStep') }}:
              <input type="range" min="1" max="30" step="1" v-model.number="rotStep" />
              <b>{{ rotStep }}</b> °</label>
          </template>
          <span v-if="translationOnly" class="dim translation-only-hint">{{ $t('motionControl.translationOnly') }}</span>
          <span v-if="rotationOnly" class="dim translation-only-hint">{{ $t('motionControl.rotationOnly') }}</span>
        </div>

        <!-- 软限幅（目标预检：Z 下限=极限层），回车/失焦即存，与设置页同一份配置 -->
        <div class="limits-bar" v-if="!compact">
          <span class="limits-title">{{ $t('debugView.arm.limits') }}</span>
          <label>{{ $t('debugView.arm.zLower') }}
            <input type="number" step="0.01" min="0" v-model.number="limits.z_lower_m" @keyup.enter="saveLimits" @blur="saveLimits" /><i>m</i></label>
        </div>

        <div class="jog-area">
          <!-- 平移键（仅旋转模块隐藏：verticality 会话不平移，服务端对平移轴一律拒绝） -->
          <div class="key-group" v-if="!rotationOnly">
            <div class="group-title">{{ $t('debugView.arm.translate') }}</div>
            <div class="pad">
              <button :disabled="!motionOwns" @mousedown.prevent="startJog('x', 1)" @mouseup="stopJog" @mouseleave="stopJog" @touchstart.prevent="startJog('x', 1)" @touchend="stopJog">X+<small>W</small></button>
              <button :disabled="!motionOwns" @mousedown.prevent="startJog('x', -1)" @mouseup="stopJog" @mouseleave="stopJog" @touchstart.prevent="startJog('x', -1)" @touchend="stopJog">X-<small>S</small></button>
              <button :disabled="!motionOwns" @mousedown.prevent="startJog('y', 1)" @mouseup="stopJog" @mouseleave="stopJog" @touchstart.prevent="startJog('y', 1)" @touchend="stopJog">Y+<small>D</small></button>
              <button :disabled="!motionOwns" @mousedown.prevent="startJog('y', -1)" @mouseup="stopJog" @mouseleave="stopJog" @touchstart.prevent="startJog('y', -1)" @touchend="stopJog">Y-<small>A</small></button>
              <button :disabled="!motionOwns" @mousedown.prevent="startJog('z', 1)" @mouseup="stopJog" @mouseleave="stopJog" @touchstart.prevent="startJog('z', 1)" @touchend="stopJog">Z+<small>Q</small></button>
              <button :disabled="!motionOwns" @mousedown.prevent="startJog('z', -1)" @mouseup="stopJog" @mouseleave="stopJog" @touchstart.prevent="startJog('z', -1)" @touchend="stopJog">Z-<small>E</small></button>
            </div>
          </div>

          <!-- 旋转键（会话模块隐藏：jog 仅平移，服务端对旋转轴一律拒绝——词表见 TRANSLATION_ONLY_MODULES） -->
          <div class="key-group" v-if="!translationOnly">
            <div class="group-title">{{ $t('debugView.arm.rotate') }}</div>
            <div class="pad">
              <button :disabled="!motionOwns" @mousedown.prevent="startJog('roll', 1)" @mouseup="stopJog" @mouseleave="stopJog" @touchstart.prevent="startJog('roll', 1)" @touchend="stopJog">Roll+<small>O</small></button>
              <button :disabled="!motionOwns" @mousedown.prevent="startJog('roll', -1)" @mouseup="stopJog" @mouseleave="stopJog" @touchstart.prevent="startJog('roll', -1)" @touchend="stopJog">Roll-<small>U</small></button>
              <button :disabled="!motionOwns" @mousedown.prevent="startJog('pitch', 1)" @mouseup="stopJog" @mouseleave="stopJog" @touchstart.prevent="startJog('pitch', 1)" @touchend="stopJog">Pitch+<small>I</small></button>
              <button :disabled="!motionOwns" @mousedown.prevent="startJog('pitch', -1)" @mouseup="stopJog" @mouseleave="stopJog" @touchstart.prevent="startJog('pitch', -1)" @touchend="stopJog">Pitch-<small>K</small></button>
              <button :disabled="!motionOwns" @mousedown.prevent="startJog('yaw', 1)" @mouseup="stopJog" @mouseleave="stopJog" @touchstart.prevent="startJog('yaw', 1)" @touchend="stopJog">Yaw+<small>L</small></button>
              <button :disabled="!motionOwns" @mousedown.prevent="startJog('yaw', -1)" @mouseup="stopJog" @mouseleave="stopJog" @touchstart.prevent="startJog('yaw', -1)" @touchend="stopJog">Yaw-<small>J</small></button>
            </div>
          </div>
        </div>

        <!-- 点位快捷 -->
        <div class="waypoints">
          <select v-model="wpName">
            <option v-for="w in waypoints" :key="w.key" :value="w.key">{{ w.pinned ? '★ ' : '' }}{{ w.note }}</option>
          </select>
          <button :disabled="!motionOwns" @click="goto">{{ $t('debugView.arm.goto') }}</button>
          <template v-if="!compact">
            <input v-model="saveName" :placeholder="$t('debugView.arm.saveName')" />
            <button :disabled="!motionOwns" @click="save">{{ $t('debugView.arm.save') }}</button>
          </template>
        </div>

        <!-- 拍照预览（全量模式放左栏底部；compact 模式放右栏，见下） -->
        <ArmSnapshot v-if="!compact" />
      </div>

      <!-- 拍照预览右栏（compact 模式：右侧空位放照片） -->
      <div class="arm-snap-col" v-if="compact">
        <ArmSnapshot />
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
            <button class="primary" :disabled="!motionOwns" @click="applyPose">{{ $t('debugView.arm.applyPose') }}</button>
          </div>
        </div>

        <!-- 命令终端 -->
        <div class="card">
          <div class="card-title">{{ $t('debugView.arm.terminal') }}</div>
          <div class="terminal-input">
            <input v-model="cmdInput" :placeholder="$t('debugView.arm.cmdPlaceholder')" @keyup.enter="sendCmd" />
            <button :disabled="!motionOwns" @click="sendCmd">{{ $t('debugView.arm.send') }}</button>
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
            <button v-for="q in quickCmds" :key="q.label" :disabled="!motionOwns" @click="quickCmd(q.cmd)">{{ q.label }}</button>
          </div>
        </div>
      </div>
    </div>

    <p v-if="msg" class="msg" :class="msg.kind">{{ msg.text }}</p>
  </div>
</template>

<script>
import { api } from '../api.js'
import ArmSnapshot from './ArmSnapshot.vue'
import { SerialPoller } from '../serial_poller.js'
import { motionBusyMessage } from '../utils/motionErrors.js'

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
  { label: 'GRIP', cmd: 'GRIP' },
  { label: 'RELEASE', cmd: 'RELEASE' },
  { label: 'LIGHT_ON', cmd: 'LIGHT_ON' },
  { label: 'LIGHT_OFF', cmd: 'LIGHT_OFF' },
  { label: 'DESCEND 5cm', cmd: 'DESCEND,0.05' },
  { label: 'ASCEND 5cm', cmd: 'ASCEND,0.05' },
]

const POLL_MS = 250
const JOG_INTERVAL_MS = 200

// 仅平移的会话模块（issue #667 期 4b 评审 major-1）：plane/tool 会话服务 jog 仅接受
// x/y/z（触摸/贴合就位流程锁定姿态），面板按同一词表隐藏旋转键组与键盘旋转映射；
// #735 homography 会话内 jog 随 tip 步一并退役（词表不再含 homography），tool
// 会话继承该语义（z 向贴合修正）；仅旋转的会话模块（期 4c）：verticality 垂直度
// 标定不平移——反向词表隐藏平移键组。轴限制是模块固有属性（与后端会话守卫词表
// 对齐），新模块接入时在此登记
const TRANSLATION_ONLY_MODULES = ['plane', 'tool']
const ROTATION_ONLY_MODULES = ['verticality']

// 离散步长档位（issue #667 期 4c；#704 单源化）：verticality 服务端对
// 步长精确匹配离散档位表（非等距，滑块无法表达），档位表后端 *_STEPS_* 常量
// 唯一拥有、经 GET /motion/step-options 获取（mounted 时拉取，见 loadStepOptions）；
// plane/tool（闭区间校验，tool 与 homography 同口径）与 debug 保持滑块
// （placement 随手动六自由度校正机制退役，issue #594）
// 焦点在可输入元素上时不响应键盘 jog（否则输入框打字 W/A/S/D 会误触机械臂）
function isEditableTarget(t) {
  if (!t || !t.tagName) return false
  return ['INPUT', 'TEXTAREA', 'SELECT'].includes(t.tagName) || t.isContentEditable
}

export default {
  name: 'ArmMovePanel',
  components: { ArmSnapshot },
  props: {
    // 精简模式（标定页嵌入）：保留位姿/滑块/jog/点位前往/拍照预览；
    // 软限幅、点位保存、手动位姿、终端、快捷命令留在调试页（全量模式）
    compact: { type: Boolean, default: false },
    // 统一运动控制模块 ID（issue #667 期 4 终态）：必填——渲染激活三态并禁用
    // 未激活时的全部写操作；面板即模块，不存在互斥体系外的运动面板
    module: { type: String, required: true },
  },
  data() {
    return {
      pose: null,
      connected: false,
      // 统一运动控制：当前激活模块 ID（null = 空闲）；无 module prop 时轮询不请求
      motionActive: null,
      // 离散步长档位表（issue #704 单源）：后端经 /motion/step-options 下发，
      // null = 未加载（滑块形态）
      stepOptionsMap: null,
      posStep: 10,
      rotStep: 5,
      waypoints: [],
      wpName: '',
      saveName: '',
      msg: null,
      jogTimer: null,
      jogAxis: null,
      jogInFlight: false,  // 上一发 jog 未回 OK 期间为 true：此期间新按下直接丢，不排队（避免松手后机器人继续动）
      poller: null,
      // 手动位姿（XYZ mm / RPY 度）
      manualPose: { x: 0, y: 0, z: 0, rx: 0, ry: 0, rz: 0 },
      linear: false,  // false=movej（默认），true=movel
      // 软限幅（与 AppConfig 同源，改完即存并落 .env）：唯一规则 = 目标 z ≥ z_lower_m
      limits: { z_lower_m: 0 },
      limitsSaved: null,  // 上次成功保存的快照，用于跳过重复提交（enter 后 blur 双触发）
      // 命令终端
      cmdInput: '',
      cmdLog: [],
      quickCmds: QUICK_CMDS,
    }
  },
  computed: {
    // 本面板是否持有运动控制（module 激活即持有）
    motionOwns() {
      return this.motionActive === this.module
    },
    // 会话模块仅平移（词表见 TRANSLATION_ONLY_MODULES）：隐藏旋转键组并过滤键盘旋转
    translationOnly() {
      return TRANSLATION_ONLY_MODULES.includes(this.module)
    },
    // 会话模块仅旋转（词表见 ROTATION_ONLY_MODULES）：隐藏平移键组并过滤键盘平移
    rotationOnly() {
      return ROTATION_ONLY_MODULES.includes(this.module)
    },
    // 离散步长档位（后端单源，issue #704）：有档位用下拉，无档位（含未加载）用滑块
    stepOptions() {
      return (this.stepOptionsMap || {})[this.module] || null
    },
    // 平移步长滑块边界（issue #667 期 4b 评审 major-2）：会话模块对齐后端闭区间
    // 0.5~10mm（服务端超上限拒绝，UI 不提供必然失败的值）；debug 保持既有 1~50 档
    stepMinMm() {
      return this.translationOnly ? 0.5 : 1
    },
    stepMaxMm() {
      return this.translationOnly ? 10 : 50
    },
    stepSliderStep() {
      return this.translationOnly ? 0.5 : 1
    },
  },
  mounted() {
    this.poller = new SerialPoller(
      (signal) => {
        const reqs = [api.debugArmPose({ signal }), api.debugArmStatus({ signal })]
        if (this.module) reqs.push(api.motionActive(this.module, { signal }))
        return Promise.all(reqs)
      },
      {
        intervalMs: POLL_MS,
        onResult: ([p, s, m]) => {
          this.pose = p
          this.connected = !!s.connected
          if (m !== undefined) this.motionActive = m.active
        },
        onError: () => { this.connected = false },
      },
    )
    this.poller.start()
    window.addEventListener('keydown', this.onKeydown)
    window.addEventListener('keyup', this.onKeyup)
    window.addEventListener('blur', this.stopJog)
    document.addEventListener('visibilitychange', this.onVisibility)
    this.loadWaypoints()
    this.loadStepOptions()
    if (!this.compact) {
      this.loadLimits()
    }
  },
  beforeUnmount() {
    this.poller?.stop()
    this.stopJog()
    window.removeEventListener('keydown', this.onKeydown)
    window.removeEventListener('keyup', this.onKeyup)
    window.removeEventListener('blur', this.stopJog)
    document.removeEventListener('visibilitychange', this.onVisibility)
  },
  methods: {
    show(ok, text) { this.msg = { kind: ok ? 'ok' : 'fail', text } },
    // 统一运动控制（issue #667 期 4a）：激活/接管（409 时用服务端 active 刷新三态）
    async activateModule(force = false) {
      try {
        const res = await api.motionActivate(this.module, force)
        this.motionActive = res.active
        this.show(true, this.$t('motionControl.activated'))
      } catch (e) {
        if (e.status === 409 && e.detail && e.detail.active !== undefined) this.motionActive = e.detail.active
        this.show(false, String(e))
      }
    },
    async deactivateModule() {
      try {
        const res = await api.motionDeactivate(this.module)
        this.motionActive = res.active
        this.show(true, this.$t('motionControl.deactivated'))
      } catch (e) { this.show(false, String(e)) }
    },
    async loadWaypoints() {
      try {
        const res = await api.getWaypoints()
        this.waypoints = Object.entries(res)
          .map(([k, v]) => ({ key: k, note: v.note || k, pinned: !!v.pinned }))
          .sort((a, b) => Number(b.pinned) - Number(a.pinned))
        if (this.waypoints.length && !this.wpName) this.wpName = this.waypoints[0].key
      } catch (e) { /* 忽略 */ }
    },
    // 离散步长档位表（issue #704 单源）：后端 *_STEPS_* 常量唯一事实来源；拉取失败
    // 保留滑块形态（此时后端不可达，jog 亦不可用，不另设兜底档位）
    async loadStepOptions() {
      try {
        this.stepOptionsMap = await api.motionStepOptions()
      } catch (e) { /* 忽略：保留滑块形态 */ }
    },
    // 软限幅：挂载时读当前值（与设置页同一份 AppConfig）
    async loadLimits() {
      try {
        const res = await api.debugArmGetLimits()
        this.limits = { z_lower_m: res.z_lower_m }
        this.limitsSaved = { ...this.limits }
      } catch (e) { /* 忽略：保留默认值显示 */ }
    },
    // 软限幅：回车/失焦即存（POST /limits 写 AppConfig + 落 .env，热加载）
    async saveLimits() {
      const payload = { z_lower_m: this.limits.z_lower_m }
      if (payload.z_lower_m == null) return
      if (this.limitsSaved && payload.z_lower_m === this.limitsSaved.z_lower_m) return
      try {
        const res = await api.debugArmSetLimits(payload)
        this.limits = { z_lower_m: res.z_lower_m }
        this.limitsSaved = { ...this.limits }
        this.show(true, this.$t('debugView.arm.limitsSaved'))
      } catch (e) { this.show(false, String(e)) }
    },
    async jog(axis, dir) {
      this.jogInFlight = true
      try {
        // 统一运动控制（issue #667 期 4 终态）：面板按模块走统一点动端点
        await api.motionJog(this.module, axis, dir, this.posStep, this.rotStep)
      }
      catch (e) { this.show(false, String(e)); this.stopJog() }
      finally { this.jogInFlight = false }
    },
    startJog(axis, dir) {
      // 未持有运动控制时不响应（键盘 jog 同按钮一样受三态约束）
      if (!this.motionOwns) return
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
      // 会话模块轴限制（与键组隐藏同一词表）：仅平移过滤旋转键、仅旋转过滤平移键
      if (this.translationOnly && !['x', 'y', 'z'].includes(m[0])) return
      if (this.rotationOnly && !['roll', 'pitch', 'yaw'].includes(m[0])) return
      e.preventDefault()
      this.startJog(m[0], m[1])
    },
    onKeyup(e) {
      if (!KBD_MAP[e.code]) return
      this.stopJog()
    },
    onVisibility() { if (document.hidden) this.stopJog() },
    async goto() {
      try { await api.gotoWaypoint(this.wpName); this.show(true, this.$t('debugView.arm.gotoOk', { name: this.wpName })) }
      // 前往被统一运动控制闸拒（409，issue #1062）：渲染占用/未激活本地化提示
      catch (e) { this.show(false, motionBusyMessage(e) || String(e)) }
    },
    async save() {
      if (!this.saveName) return
      try { await api.debugArmSave(this.saveName); this.show(true, this.$t('debugView.arm.saveOk', { name: this.saveName })); this.loadWaypoints() }
      catch (e) { this.show(false, String(e)) }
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
.badge.active { background: #dbeafe; color: #1e40af; }
.act-btn { font-size: 12px; padding: 2px 10px; border-radius: 999px; border: 1px solid #d1d5db; background: #fff; color: #374151; cursor: pointer; }
.act-btn:hover { background: #f9fafb; }
.act-btn.warn { border-color: #f59e0b; color: #b45309; }
.act-btn.warn:hover { background: #fffbeb; }
.pad button:disabled, .waypoints button:disabled, .card-row button:disabled,
.terminal-input button:disabled, .quick-cmds button:disabled {
  background: #9ca3af; cursor: not-allowed; opacity: .6;
}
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
.translation-only-hint { font-size: 12px; color: #9ca3af; }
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
.waypoints { display: flex; gap: 6px; align-items: center; margin-bottom: 10px; flex-wrap: wrap; }
.waypoints select, .waypoints input { padding: 4px 8px; border: 1px solid #d1d5db; border-radius: 4px; font-size: 13px; }
.waypoints input { flex: 1; min-width: 120px; }
.waypoints button { padding: 4px 12px; background: #3b82f6; color: #fff; border: none; border-radius: 4px; cursor: pointer; font-size: 13px; }
.arm-snap-col { flex: 0 0 auto; }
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
</style>
