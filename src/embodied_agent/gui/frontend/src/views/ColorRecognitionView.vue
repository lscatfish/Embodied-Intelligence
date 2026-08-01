<template>
  <div class="page">
    <header>
      <div>
        <h2>任务二颜色识别调试</h2>
        <p>实验性流程：复用正式任务二的单步定位、同色消歧、抓取和放置业务。</p>
      </div>
      <span class="state" :class="session.state">{{ stateText }}</span>
    </header>

    <section v-if="canCreate" class="panel">
      <h3>1. 配置调试步骤</h3>
      <p class="hint">方块颜色和目标托盘颜色在各自列表内不可重复；同一步允许同色。</p>
      <div v-for="(step, index) in draftSteps" :key="index" class="step-editor">
        <strong>第 {{ index + 1 }} 步</strong>
        <label>方块
          <select v-model="step.block_color">
            <option v-for="color in colors" :key="color.value" :value="color.value">{{ color.label }}</option>
          </select>
        </label>
        <span>→</span>
        <label>托盘
          <select v-model="step.target_color">
            <option v-for="color in colors" :key="color.value" :value="color.value">{{ color.label }}</option>
          </select>
        </label>
        <button v-if="draftSteps.length > 1" class="ghost danger" @click="removeStep(index)">删除</button>
      </div>
      <button v-if="draftSteps.length < 6" class="ghost" @click="addStep">+ 添加步骤</button>
      <label class="reset-confirm">
        <input v-model="sceneResetConfirmed" type="checkbox" />
        我已确认真机或冒烟场景中的物块、托盘已恢复到初始状态
      </label>
      <button :disabled="busy || !sceneResetConfirmed" @click="createSession">严格预检并创建会话</button>
    </section>

    <section v-if="session.precheck && session.precheck.length" class="panel">
      <h3>2. 运行前预检</h3>
      <div class="checks">
        <div v-for="(item, index) in session.precheck" :key="index" :class="{ failed: !item.ok }">
          <span>{{ item.ok ? '✓' : '×' }}</span>
          <span>{{ checkText(item) }}</span>
        </div>
      </div>
    </section>

    <section v-if="session.steps && session.steps.length" class="panel">
      <div class="run-head">
        <div>
          <h3>3. 逐步执行真实抓放</h3>
          <p class="hint">每次只执行一条。任何预期或未预期失败都会立即终止，并保留已有证据。</p>
        </div>
        <div class="actions">
          <button v-if="session.state === 'ready'" :disabled="busy" @click="runNext">执行下一步</button>
          <button v-if="session.state === 'ready'" :disabled="busy" @click="resetSession">复位会话</button>
          <!-- ready 态保留中止作重兜底：reset 遇 task_busy 409 时仍能经 /task/abort 取消会话（停任务+机器人复位） -->
          <button v-if="session.state === 'ready' || session.state === 'running'" class="danger" @click="abort">
            中止会话
          </button>
        </div>
      </div>
      <table class="steps">
        <thead><tr><th>步骤</th><th>指令</th><th>状态</th><th>放置确认</th></tr></thead>
        <tbody>
          <tr v-for="step in session.steps" :key="step.seq">
            <td>{{ step.seq }}</td>
            <td>{{ step.block_color }}方块 → {{ step.target_color }}托盘</td>
            <td><span class="status" :class="step.status">{{ stepStatusText(step.status) }}</span></td>
            <td>{{ confirmationText(step.result && step.result.confirmation) }}</td>
          </tr>
        </tbody>
      </table>
      <div v-if="session.error" class="error">{{ session.error }}</div>
    </section>

    <section v-if="latestResult" class="panel">
      <h3>4. 最近一步业务证据</h3>
      <SelectionEvidencePanel title="源区方块定位" :selection="latestResult.block_selection" />
      <SelectionEvidencePanel title="托盘区定位与同色消歧" :selection="latestResult.tray_selection" />
    </section>

    <div v-if="message" class="toast">{{ message }}</div>
  </div>
</template>

<script>
import { api } from '../api.js'
import SelectionEvidencePanel from '../components/SelectionEvidencePanel.vue'

const COLORS = [
  { label: '红', value: '红' }, { label: '橙', value: '橙' }, { label: '黄', value: '黄' },
  { label: '绿', value: '绿' }, { label: '蓝', value: '蓝' }, { label: '紫', value: '紫' },
]

export default {
  name: 'ColorRecognitionView',
  components: { SelectionEvidencePanel },
  data() {
    return {
      colors: COLORS,
      draftSteps: [
        { block_color: '红', target_color: '黄' },
        { block_color: '绿', target_color: '红' },
      ],
      sceneResetConfirmed: false,
      session: { state: 'inactive', steps: [], precheck: [] },
      busy: false,
      message: '',
    }
  },
  computed: {
    canCreate() {
      return ['inactive', 'completed', 'failed', 'cancelled'].includes(this.session.state)
    },
    stateText() {
      return {
        inactive: '未创建', ready: '等待下一步', running: '执行中',
        completed: '已完成', failed: '已失败', cancelled: '已中止',
      }[this.session.state] || this.session.state
    },
    latestResult() {
      const steps = (this.session.steps || []).filter((step) => step.result)
      return steps.length ? steps[steps.length - 1].result : null
    },
  },
  async mounted() {
    await this.refresh()
  },
  methods: {
    addStep() {
      const index = this.draftSteps.length
      this.draftSteps.push({
        block_color: COLORS[index % COLORS.length].value,
        target_color: COLORS[(index + 2) % COLORS.length].value,
      })
    },
    removeStep(index) { this.draftSteps.splice(index, 1) },
    async refresh() {
      try { this.session = await api.getColorRecognitionSession() }
      catch (error) { this.showError(error) }
    },
    async createSession() {
      this.busy = true
      this.message = ''
      try {
        this.session = await api.createColorRecognitionSession(this.draftSteps, this.sceneResetConfirmed)
      } catch (error) {
        if (error.detail && error.detail.items) {
          this.session = { ...this.session, precheck: error.detail.items }
        }
        this.showError(error)
      } finally {
        this.busy = false
      }
    },
    async runNext() {
      this.busy = true
      this.message = ''
      this.session = { ...this.session, state: 'running' }
      try { this.session = await api.runNextColorRecognitionStep() }
      catch (error) {
        this.showError(error)
        await this.refresh()
      } finally {
        this.busy = false
      }
    },
    async abort() {
      this.busy = true
      try {
        await api.abortTask()
        for (let index = 0; index < 10; index += 1) {
          await new Promise((resolve) => setTimeout(resolve, 100))
          await this.refresh()
          if (!['ready', 'running'].includes(this.session.state)) break
        }
      } catch (error) { this.showError(error) }
      finally { this.busy = false }
    },
    async resetSession() {
      // 复位 ready 态会话（issue #131）：清空会话数据回到初始态，旧"对话"从界面消失；
      // 中止（/task/abort）是会停任务+复位机器人的重出口，复位是不碰机器人的轻量出口
      this.busy = true
      this.message = ''
      try { this.session = await api.resetColorRecognitionSession() }
      catch (error) {
        this.showError(error)
        await this.refresh()
      } finally {
        this.busy = false
      }
    },
    showError(error) { this.message = String(error.message || error) },
    checkText(item) {
      if (item.kind === 'vision_backend') return `OpenCV 后端：${item.value}`
      if (item.kind === 'robot') return '机械臂业务连接'
      if (item.kind === 'vision') return '视觉 CAPTURE 连接'
      if (item.kind === 'waypoint') return `示教点位：${item.waypoint}`
      if (item.kind === 'homography') {
        // 用途文件夹作用域（issue #159）：target_area_obs@tray_floor/01 形式标明是哪个用途层
        const scope = item.purpose ? `${item.waypoint}@${item.purpose}` : item.waypoint
        return `默认 Homography：${scope}/${item.layer || '—'}`
      }
      if (item.kind === 'color_profile') return `颜色档案：${item.waypoint}/${item.color}`
      return item.kind
    },
    stepStatusText(status) {
      return { pending: '待执行', running: '执行中', completed: '完成', failed: '失败', cancelled: '已中止' }[status] || status
    },
    confirmationText(value) {
      return { confirmed: '异色复测通过', failed: '复测异常', indeterminate: '同色不可视觉判定' }[value] || '—'
    },
  },
}
</script>

<style scoped>
.page { max-width: 1280px; margin: 0 auto; }
header, .run-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 16px; }
h2 { margin: 0 0 4px; font-size: 20px; }
h3 { margin: 0 0 10px; font-size: 15px; }
header p, .hint { margin: 0 0 12px; color: #6b7280; font-size: 13px; }
.panel { background: #fff; border-radius: 8px; padding: 16px; margin: 14px 0; box-shadow: 0 1px 3px rgba(0,0,0,.1); }
.state, .status { border-radius: 999px; padding: 4px 9px; font-size: 12px; background: #e5e7eb; white-space: nowrap; }
.state.ready, .status.completed { color: #166534; background: #dcfce7; }
.state.running, .status.running { color: #1d4ed8; background: #dbeafe; }
.state.failed, .status.failed, .state.cancelled, .status.cancelled { color: #991b1b; background: #fee2e2; }
.step-editor { display: flex; align-items: center; gap: 10px; margin-bottom: 9px; flex-wrap: wrap; }
.step-editor strong { width: 62px; }
label { font-size: 12px; color: #6b7280; }
select { margin-left: 5px; padding: 6px 26px 6px 8px; border: 1px solid #d1d5db; border-radius: 5px; background: #fff; }
button { border: 0; border-radius: 5px; padding: 8px 13px; background: #2563eb; color: #fff; cursor: pointer; }
button:disabled { opacity: .45; cursor: not-allowed; }
button.ghost { background: #f3f4f6; color: #374151; }
button.danger, .ghost.danger { background: #fee2e2; color: #991b1b; }
.reset-confirm { display: block; margin: 16px 0 10px; color: #374151; }
.checks { display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); gap: 7px; }
.checks > div { display: flex; gap: 7px; padding: 7px 9px; color: #166534; background: #f0fdf4; border-radius: 5px; font-size: 12px; }
.checks > div.failed { color: #991b1b; background: #fef2f2; }
.actions { display: flex; gap: 8px; }
table.steps { width: 100%; border-collapse: collapse; font-size: 13px; }
.steps th, .steps td { padding: 9px; text-align: left; border-bottom: 1px solid #e5e7eb; }
.error { margin-top: 12px; color: #991b1b; background: #fef2f2; padding: 9px; border-radius: 5px; }
.toast { position: fixed; right: 20px; bottom: 20px; max-width: 480px; background: #991b1b; color: #fff; padding: 10px 14px; border-radius: 6px; z-index: 20; }
@media (max-width: 640px) {
  header, .run-head { flex-direction: column; }
  .step-editor strong { width: 100%; }
}
</style>
