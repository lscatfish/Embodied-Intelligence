<template>
  <div class="homo-page">
    <h2>{{ $t('homography.title') }}</h2>

    <!-- 机械臂移动（精简模式，issue #107）：就地 jog + 拍照确认视野，免于切调试页 -->
    <!-- 机械臂移动（精简模式，issue #107）：就地 jog + 拍照确认视野，免于切调试页；
         module="debug" 挂统一运动控制（issue #667 期 4a：调试语义面板，4b/4c 换各自模块） -->
    <ArmMovePanel compact module="debug" />

    <!-- 全局模型状态 -->
    <div class="panel">
      <h3>{{ $t('homography.modelTitle') }}</h3>
      <template v-if="model.calibrated">
        <div class="row">
          <span class="ok-tag">✓ {{ $t('homography.calibrated') }}</span>
          <span class="dim mono">{{ model.calibrated_at || '—' }}</span>
        </div>
        <div class="row">
          <span class="dim">{{ $t('homography.avgError') }}:</span>
          <span class="mono">{{ model.reprojection_error_px.toFixed(3) }}px</span>
          <span class="dim">{{ $t('homography.tierConsistency') }}:</span>
          <span class="mono">{{ model.tier_consistency_px.toFixed(3) }}px</span>
          <span class="dim">{{ $t('homography.points') }}:</span>
          <span class="mono">{{ model.point_count }}</span>
        </div>
        <div class="row">
          <span class="dim">{{ $t('homography.distortion') }}:</span>
          <span class="mono">k1={{ model.distortion[0].toFixed(4) }}, k2={{ model.distortion[1].toFixed(4) }}, p1={{ model.distortion[2].toFixed(5) }}, p2={{ model.distortion[3].toFixed(5) }}</span>
          <span v-if="model.distortion_active === false" class="warn">{{ $t('homography.distortionDisabled') }}</span>
        </div>
        <div class="row">
          <span class="dim">{{ $t('homography.planeStatus') }}:</span>
          <span v-if="model.plane_calibrated" class="ok-tag">✓ {{ $t('homography.planeCalibrated') }}</span>
          <span v-else class="warn">{{ $t('homography.planeNotCalibrated') }}</span>
          <template v-if="model.plane_archives">
            <span class="dim">{{ $t('homography.slotFloorZ') }}:</span>
            <span class="mono">{{ (model.plane_archives.slot_floor_touch_z * 1000).toFixed(1) }}mm</span>
            <span class="dim">{{ $t('homography.tableZ') }}:</span>
            <span class="mono">{{ (model.plane_archives.table_touch_z * 1000).toFixed(1) }}mm</span>
          </template>
        </div>
        <div class="row">
          <button class="danger" :disabled="busy" @click="onDeleteModel">{{ $t('homography.deleteModel') }}</button>
        </div>
      </template>
      <div v-else class="dim">{{ $t('homography.notCalibrated') }}</div>
    </div>

    <!-- 相机模型标定（模块 1：finish 求解并直接发布，平面标定见下方卡） -->
    <div class="panel">
      <h3>{{ $t('homography.controlTitle') }}</h3>

      <!-- 未开始：标定表单（全场一份模型） -->
      <template v-if="!homoActive">
        <div class="row">
          <span class="dim">{{ $t('homography.color') }}:</span>
          <select v-model="homoColor">
            <option v-for="c in colors" :key="c.en" :value="c.en">{{ c.zh }}</option>
          </select>
          <span class="dim">{{ $t('homography.gridShape') }}:</span>
          <select v-model="gridShape">
            <option v-for="s in shapes" :key="s.name" :value="s.name">{{ s.label }}（{{ s.total_points }}{{ $t('homography.points') }}）</option>
            <option value="custom">{{ $t('homography.customShape') }}</option>
          </select>
          <template v-if="gridShape === 'custom'">
            <span class="dim">{{ $t('homography.gridCols') }}:</span>
            <input v-model.number="gridCols" type="number" class="num-input" min="2" max="6" step="1" />
            <span class="dim">{{ $t('homography.gridRows') }}:</span>
            <input v-model.number="gridRows" type="number" class="num-input" min="2" max="6" step="1" />
          </template>
          <span class="dim">{{ $t('homography.gridStepMm') }}:</span>
          <input v-model.number="gridStepMm" type="number" class="num-input" min="10" max="200" step="5" />
          <span class="dim">{{ $t('homography.gridStepYMm') }}:</span>
          <input v-model.number="gridStepYMm" type="number" class="num-input" min="10" max="200" step="5" :placeholder="$t('homography.gridStepYSame')" />
        </div>
        <div class="row dim hint">{{ $t('homography.startHint') }}</div>
        <div class="row dim hint">{{ $t('homography.wideSweepHint') }}</div>
        <div class="row">
          <button class="primary" :disabled="busy" @click="onHomoStart">
            {{ model.calibrated ? $t('homography.startNew') : $t('homography.start') }}
          </button>
        </div>
      </template>

      <!-- 进行中：步骤条 + 通用步骤卡片（issue #672 期 3；anchor → tip（可选）→ sweep → review） -->
      <div v-else class="homo-progress">
        <CalibrationStepBar :sequence="homoSequence" :current="homoCurrent" />
        <div class="row">
          <span>{{ $t('homography.progress') }}: {{ homoCollected }}/{{ totalPoints }}</span>
          <div class="progress-bar"><div class="progress-fill" :style="{ width: (homoCollected / totalPoints * 100) + '%' }"></div></div>
          <span class="dim mono">{{ $t('homography.tierProgress', { tier: tierIndex + 1, total: tierCount }) }}</span>
          <span class="phase-tag">{{ $t('homography.phase_' + phase) }}</span>
        </div>

        <CalibrationStepCard
          :step="currentStep || { id: phase, label: phase, state: 'active' }"
          :skippable="stepSkippable"
          :confirm-text="confirmText"
          :skip-text="stepSkippable ? skipText : ''"
          :busy="busy || sweeping"
          @confirm="onStepPrimary"
          @skip="onTipSkip"
        >
          <template #controls>
            <!-- anchor 步骤：等待用户确认对齐 -->
            <template v-if="phase === 'anchor'">
              <div class="pending"><span>{{ $t('homography.hintAnchor') }}</span></div>
              <!-- 会话内 jog（issue #668）：anchor 预备位手动 z 向点动贴块顶 -->
              <div class="row">
                <span class="dim">{{ $t('plane.jog') }}:</span>
                <select v-model="homoJogAxis">
                  <option value="x">X</option>
                  <option value="y">Y</option>
                  <option value="z">Z</option>
                </select>
                <select v-model="homoJogStep">
                  <option v-for="s in homoJogSteps" :key="s" :value="s">{{ s }}mm</option>
                </select>
                <button :disabled="busy" @click="onHomoJog(-1)">−</button>
                <button :disabled="busy" @click="onHomoJog(1)">+</button>
                <span class="dim">{{ $t('plane.jogHint') }}</span>
              </div>
            </template>

            <!-- tip 步骤：杯尖偏心双触（可选，issue #658）；就位 = 通用 prepare 端点 -->
            <template v-else-if="phase === 'tip'">
              <div class="pending"><span>{{ $t('homography.tipHint') }}</span></div>
              <!-- 会话内 jog（issue #668）：就位后 z 向点动下降接触标定块顶面（#658 不再只能 skip） -->
              <div class="row">
                <span class="dim">{{ $t('plane.jog') }}:</span>
                <select v-model="homoJogAxis">
                  <option value="x">X</option>
                  <option value="y">Y</option>
                  <option value="z">Z</option>
                </select>
                <select v-model="homoJogStep">
                  <option v-for="s in homoJogSteps" :key="s" :value="s">{{ s }}mm</option>
                </select>
                <button :disabled="busy" @click="onHomoJog(-1)">−</button>
                <button :disabled="busy" @click="onHomoJog(1)">+</button>
                <span class="dim">{{ $t('plane.jogHint') }}</span>
              </div>
              <div class="row">
                <button :disabled="busy" @click="onTipPrepare('pos')">{{ $t('homography.tipPreparePos') }}</button>
                <button :disabled="busy" @click="onTipConfirm('pos')">{{ $t('homography.tipConfirmPos') }}</button>
                <span v-if="tipTouches.includes('pos')" class="ok-tag">✓</span>
              </div>
              <div class="row">
                <button :disabled="busy" @click="onTipPrepare('neg')">{{ $t('homography.tipPrepareNeg') }}</button>
                <button :disabled="busy" @click="onTipConfirm('neg')">{{ $t('homography.tipConfirmNeg') }}</button>
                <span v-if="tipTouches.includes('neg')" class="ok-tag">✓</span>
              </div>
              <div v-if="tipEccentricity" class="row">
                <span class="ok-tag">✓ {{ $t('homography.tipSolved', { mm: tipEccentricityMag }) }}</span>
              </div>
            </template>

            <!-- sweep 步骤：自动逐点扫点中（confirm 逐点推进） -->
            <template v-else-if="phase === 'sweep'">
              <div v-if="sweeping" class="pending">
                <span>{{ $t('homography.sweeping', { n: homoCollected, total: totalPoints }) }}</span>
                <span v-if="homoColorProfile" class="dim">{{ $t(homoColorProfile === 'calibrated' ? 'homography.profileCalibrated' : 'homography.profileDefault') }}</span>
              </div>
            </template>

            <!-- review 步骤：复核（重扫失败点；逐点重扫/剔除在历史表格） -->
            <template v-else-if="phase === 'review'">
              <div class="pending"><span>{{ $t('homography.reviewHint') }}</span></div>
              <div class="row">
                <button :disabled="busy || sweeping || !hasSweepFailures" @click="onResweepFailed">
                  {{ $t('homography.resweepFailed') }}
                </button>
              </div>
            </template>
          </template>
          <template #actions>
            <button class="danger" :disabled="busy || cancelling" @click="onCancel">
              {{ cancelling ? $t('homography.cancelling') : $t('homography.cancel') }}
            </button>
          </template>
        </CalibrationStepCard>
        <div class="row">
          <span class="dim">{{ $t('homography.color') }}: {{ homoColor }}</span>
          <span class="dim">{{ $t('homography.gridShape') }}: {{ gridShapeLabel }}</span>
        </div>
      </div>
    </div>

    <!-- 平面标定（模块 2：槽底 + 台面多拍聚合） -->
    <div class="panel">
      <h3>{{ $t('plane.title') }}</h3>

      <!-- 未开始：需要相机模型已发布 -->
      <template v-if="!planeActive">
        <div v-if="!model.calibrated" class="dim">{{ $t('plane.needModel') }}</div>
        <div v-else>
          <div class="row">
            <span v-if="model.plane_calibrated" class="ok-tag">✓ {{ $t('plane.calibrated') }}</span>
            <span v-else class="warn">{{ $t('plane.notCalibrated') }}</span>
            <template v-if="model.plane_archives">
              <span class="dim">{{ $t('homography.slotFloorZ') }}:</span>
              <span class="mono">{{ (model.plane_archives.slot_floor_touch_z * 1000).toFixed(1) }}mm</span>
              <span class="dim">{{ $t('homography.tableZ') }}:</span>
              <span class="mono">{{ (model.plane_archives.table_touch_z * 1000).toFixed(1) }}mm</span>
            </template>
          </div>
          <div class="row">
            <span class="dim">{{ $t('plane.color') }}:</span>
            <select v-model="planeColor">
              <option v-for="c in colors" :key="c.en" :value="c.en">{{ c.zh }}</option>
            </select>
            <span class="dim">{{ $t('plane.gridShape') }}:</span>
            <select v-model="planeShape">
              <option v-for="s in shapes" :key="s.name" :value="s.name">{{ s.label }}（{{ s.total_points }}{{ $t('homography.points') }}）</option>
            </select>
            <span class="dim">{{ $t('plane.gridStepMm') }}:</span>
            <input v-model.number="planeGridStepMm" type="number" class="num-input" min="10" max="200" step="5" />
            <button class="primary" :disabled="busy" @click="onPlaneStart">
              {{ model.plane_calibrated ? $t('plane.retry') : $t('plane.start') }}
            </button>
          </div>
          <div class="row dim hint">{{ $t('plane.startHint') }}</div>
        </div>
      </template>

      <!-- 进行中：步骤条 + 通用步骤卡片（issue #672 期 3；slot 盘面步 → table 台面步） -->
      <div v-else class="plane-progress">
        <CalibrationStepBar :sequence="planeSequence" :current="planeCurrent" />
        <div class="row">
          <span class="phase-tag">{{ $t('plane.phase_' + planePhase) }}</span>
          <span class="dim">{{ planePhase === 'slot' ? $t('plane.hintSlot') : $t('plane.hintTable') }}</span>
        </div>

        <CalibrationStepCard
          :step="planeCurrentStep || { id: planePhase, label: planePhase, state: 'active' }"
          :confirm-text="planePhase === 'slot' ? $t('plane.confirmSlots') : $t('plane.confirmTable')"
          :busy="busy || planeGridSweeping"
          @confirm="onPlaneStepFinish"
        >
          <template #controls>
            <!-- 触摸入账（全触摸链，issue #660/#661）：高度只信触摸，面积估高仅交叉校验 -->
            <div class="row">
              <button class="primary" :disabled="busy || planeGridSweeping" @click="onPlaneTouch">
                {{ planePhase === 'slot' ? $t('plane.touchSlot') : $t('plane.touchTable') }}
              </button>
              <span class="dim">{{ $t('plane.touchCount') }}:</span>
              <span class="mono">{{ planePhase === 'slot' ? planeSlotTouchCount : planeTableTouchCount }}</span>
            </div>
            <!-- 拍照（可选交叉校验：面积估高与触摸中位对账，偏差点名警告） -->
            <div class="row">
              <button :disabled="busy || planeGridSweeping" @click="planeRunGridSweep">{{ $t('plane.gridSweep') }}</button>
              <button :disabled="busy || planeGridSweeping" @click="onPlaneCapture">{{ $t('plane.capture') }}</button>
            </div>
            <div class="row">
              <span class="dim">{{ $t('plane.jog') }}:</span>
              <select v-model="planeJogAxis">
                <option value="x">X</option>
                <option value="y">Y</option>
                <option value="z">Z</option>
              </select>
              <select v-model="planeJogStep">
                <option v-for="s in planeJogSteps" :key="s" :value="s">{{ s }}mm</option>
              </select>
              <button :disabled="busy || planeGridSweeping" @click="onPlaneJog(-1)">−</button>
              <button :disabled="busy || planeGridSweeping" @click="onPlaneJog(1)">+</button>
              <span class="dim">{{ $t('plane.jogHint') }}</span>
            </div>

            <!-- slot 步：每槽入账计数（交叉校验参考） -->
            <div v-if="planePhase === 'slot'" class="row">
              <table class="slot-count">
                <thead>
                  <tr>
                    <th>{{ $t('plane.color') }}</th>
                    <th>{{ $t('plane.accounted') }}</th>
                    <th>{{ $t('plane.skipped') }}</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="c in colors" :key="c.en">
                    <td>{{ c.zh }}</td>
                    <td class="mono">{{ planeSlotCounts[c.en] || 0 }}</td>
                    <td class="mono">{{ planeSlotSkipped[c.en] || 0 }}</td>
                  </tr>
                </tbody>
              </table>
            </div>

            <!-- table 步：块顶触摸计数 + 盘面确认结果 -->
            <div v-else class="row">
              <span class="dim">{{ $t('plane.tableSamples') }}:</span>
              <span class="mono">{{ planeTableTouchCount }}</span>
              <span class="dim">{{ $t('homography.slotFloorZ') }}:</span>
              <span class="mono">{{ planeSlotFloorMm }}mm</span>
              <span class="dim">{{ $t('homography.blockHeight') }}:</span>
              <span class="mono">{{ planeBlockHeightMm }}mm</span>
            </div>
          </template>
          <template #actions>
            <button class="danger" :disabled="busy || planeGridSweeping" @click="onPlaneCancel">{{ $t('plane.cancel') }}</button>
          </template>
        </CalibrationStepCard>

        <!-- 警告列表（数据卫生/覆盖不足/sanity，不阻断） -->
        <div v-if="planeWarnings.length" class="error-alert">
          <div v-for="(w, i) in planeWarnings" :key="i">⚠️ {{ w }}</div>
        </div>
      </div>
    </div>

    <!-- 图像区 -->
    <div class="panel image-panel">
      <h3>{{ $t('homography.imageTitle') }}</h3>
      <div class="image-container" ref="imageContainer">
        <template v-if="currentImageFilename">
          <img
            ref="imgEl"
            :src="imageUrl"
            @load="onImageLoad"
            class="capture-img"
          />
          <canvas ref="canvasEl" class="overlay-canvas"></canvas>
        </template>
        <div v-else class="image-placeholder">{{ $t('homography.noImage') }}</div>
      </div>
      <div v-if="currentDetection" class="detection-info">
        <span class="dim">{{ $t('homography.pixelCoord') }}:</span>
        <span class="mono">({{ currentDetection.center_u.toFixed(1) }}, {{ currentDetection.center_v.toFixed(1) }})</span>
        <span class="dim">{{ $t('homography.area') }}:</span>
        <span class="mono">{{ currentDetection.area.toFixed(0) }}px²</span>
        <span class="dim">{{ $t('homography.angle') }}:</span>
        <span class="mono">{{ currentDetection.angle_deg.toFixed(1) }}°</span>
        <span class="dim">{{ $t('homography.color') }}:</span>
        <span class="mono">{{ currentDetection.color }}</span>
      </div>
    </div>

    <!-- 采集点复核表格（点击行预览该点图像与识别框） -->
    <div v-if="history.length && homoActive" class="panel">
      <h3>{{ $t('homography.historyTitle') }}</h3>
      <table>
        <thead>
          <tr>
            <th>{{ $t('homography.tierColumn') }}</th>
            <th>#</th>
            <th>{{ $t('homography.pixelCoord') }}</th>
            <th>{{ $t('homography.worldCoord') }} (mm)</th>
            <th>{{ $t('homography.status') }}</th>
            <th></th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="(h, i) in history"
            :key="i"
            :class="{ skipped: h.status === 'skipped', clickable: !!h.image_filename }"
            @click="onPreview(i)"
          >
            <td class="dim">{{ tierOf(i) }}</td>
            <td>{{ pointOf(i) }}</td>
            <td class="mono" v-if="h.pixel_xy">({{ h.pixel_xy[0].toFixed(1) }}, {{ h.pixel_xy[1].toFixed(1) }})</td>
            <td class="mono dim" v-else>—</td>
            <td class="mono" v-if="h.world_xy">({{ h.world_xy[0].toFixed(1) }}, {{ h.world_xy[1].toFixed(1) }})</td>
            <td class="mono dim" v-else>—</td>
            <td>
              <span v-if="h.status === 'confirmed'">✅ {{ $t('homography.confirmed') }}</span>
              <span v-else-if="h.status === 'skipped'">⏭ {{ h.fail_reason || $t('homography.skipped') }}</span>
              <span v-else class="dim">⏳ {{ $t('homography.pending') }}</span>
            </td>
            <td>
              <button
                v-if="h.status === 'confirmed' && phase === 'review'"
                class="danger"
                :disabled="busy || sweeping"
                @click.stop="onExclude(i)"
                >{{ $t('homography.exclude') }}</button>
              <button
                v-if="h.status === 'skipped' && phase === 'review'"
                :disabled="busy || sweeping"
                @click.stop="onResweep(i)"
                >{{ $t('homography.resweep') }}</button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <!-- 求解结果 -->
    <div v-if="finishResult && !homoActive" class="panel">
      <h3>{{ $t('homography.errorTitle') }}</h3>
      <div class="row">
        <span>{{ $t('homography.avgError') }}:</span>
        <span class="mono">{{ finishResult.reprojection_error_px.toFixed(3) }}px</span>
        <span class="dim">({{ finishResult.point_count }} {{ $t('homography.points') }})</span>
      </div>
      <div v-if="finishResult.warnings && finishResult.warnings.length" class="error-alert">
        <div v-for="(w, i) in finishResult.warnings" :key="i">⚠️ {{ w }}</div>
      </div>
      <div class="row dim hint">{{ $t('homography.finishNext') }}</div>
    </div>

    <div v-if="message" class="toast" :class="{ error: messageIsError }">{{ message }}</div>
  </div>
</template>

<script>
import { api } from '../api.js'
import ArmMovePanel from '../components/ArmMovePanel.vue'
import CalibrationStepBar from '../components/CalibrationStepBar.vue'
import CalibrationStepCard from '../components/CalibrationStepCard.vue'

const COLORS = [
  { zh: '红', en: 'RED', hex: '#ef4444' },
  { zh: '橙', en: 'ORANGE', hex: '#f97316' },
  { zh: '黄', en: 'YELLOW', hex: '#eab308' },
  { zh: '绿', en: 'GREEN', hex: '#22c55e' },
  { zh: '蓝', en: 'BLUE', hex: '#3b82f6' },
  { zh: '紫', en: 'PURPLE', hex: '#a855f7' },
]

const COLOR_HEX = {
  RED: '#ef4444',
  ORANGE: '#f97316',
  YELLOW: '#eab308',
  GREEN: '#22c55e',
  BLUE: '#3b82f6',
  PURPLE: '#a855f7',
}

function emptyRecords(n) {
  return Array.from({ length: n }, () => ({
    pixel_xy: null,
    world_xy: null,
    status: 'pending',
    image_filename: null,
    detection: null,
    fail_reason: null,
    excluded: false,
  }))
}

export default {
  name: 'HomographyView',
  components: { ArmMovePanel, CalibrationStepBar, CalibrationStepCard },
  data() {
    return {
      colors: COLORS,
      model: { calibrated: false, plane_calibrated: false },
      // 相机模型标定表单（模块 1：#590 全场一份模型）
      homoColor: 'RED',
      gridStepMm: 40,
      gridStepYMm: '',  // Y 步长（issue #670 期 2 可变长宽比）：空 = 与 X 同
      gridShape: 'grid3x3',  // 网格形状（issue #128）：注册名或 custom，选项由后端 /shapes 下发
      gridCols: 5,     // 自定义行列（issue #670 期 2）：2~6，拼参数化名 grid{cols}x{rows}
      gridRows: 3,
      shapes: [],
      // 相机模型会话（序列引擎形态，issue #672 期 3：anchor → tip（杯尖双触，可选，#658） → sweep（多档） → review 复核发布）
      homoActive: false,
      phase: '',
      homoSequence: [],     // 步骤条数据 [{id, label, state}]（后端 sequence 聚合）
      homoCurrent: '',      // 当前步骤 id（游标派生 phase 同源）
      stepView: {},         // 当前步骤 view（步骤卡片驱动：jog_allowed / skippable / 计数等）
      sessionAnchor: null,  // {x, y, z}：anchor 时刻法兰位姿，xy=标定块世界坐标，z=块顶接触高度
      tipTouches: [],       // 杯尖双触已记录侧（"pos"/"neg"）
      tipEccentricity: null, // 双触解算结果 [wx, wy]（mm），未测量为 null
      totalPoints: 27,
      pointsPerTier: 9,
      tierCount: 3,
      tierIndex: 0,
      homoCollected: 0,
      homoColorProfile: '',  // 最近一次扫点的档案状态："calibrated" | "default"
      sweeping: false,       // 自动扫点循环进行中
      cancelRequested: false, // 协作式取消：在途单点完成后不再发下一次 sweep
      history: [],
      finishResult: null,
      // 会话内 jog（issue #668）：anchor/tip 相位 z 向点动下降接触标定块顶面
      homoJogSteps: [],
      homoJogAxis: 'z',
      homoJogStep: 1.0,
      // 平面标定（模块 2，issue #649；#672 期 3 序列引擎形态：slot 盘面步 → table 台面步）
      planeActive: false,
      planePhase: '',        // "slot" | "table"（游标派生 = 当前步骤 id，完成即 done）
      planeSequence: [],     // 步骤条数据 [{id, label, state}]（后端 sequence 聚合）
      planeCurrent: '',      // 当前步骤 id（游标派生 phase 同源）
      planeStepView: {},     // 当前步骤 view（步骤卡片驱动）
      planeColor: 'RED',
      planeGridStepMm: 40,
      planeShape: 'grid3x3',
      planeSlotCounts: {},   // 每槽入账帧数（颜色 → 计数）
      planeSlotSkipped: {},  // 每槽因同色多检跳过的帧数
      planeTableCount: 0,
      planeSlotTouchCount: 0,  // 阶段 A 盘面触摸次数（存档来源，issue #660）
      planeTableTouchCount: 0, // 阶段 B 块顶触摸次数
      planeWarnings: [],
      planeResult: null,
      planeGridIndex: 0,
      planeGridTotal: 9,
      planeGridDone: false,
      planeGridSweeping: false,
      planeCancelRequested: false, // 协作式取消：在途网格点完成后不再发下一点（对齐 homography 卡模式）
      planeJogSteps: [],
      planeJogAxis: 'x',
      planeJogStep: 1.0,
      planeSlotFloorMm: null,   // confirm_slots 后的槽底（mm）
      planeBlockHeightMm: null, // confirm_slots 后的块高（mm）
      // 图像与检测
      currentImageFilename: '',
      currentDetection: null,
      imageTimestamp: 0,
      // UI
      busy: false,
      cancelling: false,
      message: '',
      messageIsError: false,
    }
  },
  computed: {
    imageUrl() {
      if (!this.currentImageFilename) return ''
      return `/api/images/${this.currentImageFilename}?t=${this.imageTimestamp}`
    },
    hasSweepFailures() {
      return this.history.some((h) => h.status === 'skipped' && !h.excluded)
    },
    gridShapeLabel() {
      if (this.gridShape === 'custom') return `${this.gridCols}×${this.gridRows}`
      const s = this.shapes.find((x) => x.name === this.gridShape)
      return s ? s.label : this.gridShape
    },
    // start 提交的形状名（issue #670 期 2）：custom 拼参数化 grid{cols}x{rows}
    startShapeName() {
      if (this.gridShape !== 'custom') return this.gridShape
      const cols = Math.min(6, Math.max(2, Math.round(this.gridCols || 3)))
      const rows = Math.min(6, Math.max(2, Math.round(this.gridRows || 3)))
      return `grid${cols}x${rows}`
    },
    tipEccentricityMag() {
      if (!this.tipEccentricity) return '0.00'
      return Math.hypot(this.tipEccentricity[0], this.tipEccentricity[1]).toFixed(2)
    },
    // 序列步骤（issue #672 期 3）：当前步 / 卡片按钮语义
    currentStep() {
      return this.homoSequence.find((s) => s.state === 'active') || null
    },
    planeCurrentStep() {
      return this.planeSequence.find((s) => s.state === 'active') || null
    },
    stepSkippable() {
      return this.stepView ? this.stepView.skippable === true : false
    },
    confirmText() {
      if (this.phase === 'anchor') return this.$t('homography.anchorConfirm')
      if (this.phase === 'sweep') return this.$t('homography.sweepContinue')
      if (this.phase === 'review') return this.$t('homography.finish')
      return ''  // tip：确认走控件（双触逐侧），卡片只渲染跳过
    },
    skipText() {
      // 双触解算成功即自动推进，tip 卡随即消失（tipGotoSweep 分支是死路径）
      return this.$t('homography.tipSkip')
    },
  },
  async mounted() {
    await Promise.all([this.loadStatus(), this.loadShapes(), this.loadPlaneJogSteps(), this.loadHomoJogSteps()])
    await this.restoreSession()
  },
  methods: {
    tierOf(i) {
      return Math.floor(i / this.pointsPerTier) + 1
    },
    pointOf(i) {
      return (i % this.pointsPerTier) + 1
    },
    async loadShapes() {
      try {
        const res = await api.homographyShapes()
        this.shapes = res.shapes || []
      } catch { this.shapes = [] }
      if (!this.shapes.length) this.shapes = [{ name: 'grid3x3', label: '九点', total_points: 9 }]
    },
    async loadPlaneJogSteps() {
      try {
        const res = await api.planeJogSteps()
        this.planeJogSteps = res.translation_steps_mm || [0.5, 1, 2, 5, 10]
      } catch { this.planeJogSteps = [0.5, 1, 2, 5, 10] }
      this.planeJogStep = this.planeJogSteps[1] || 1.0
    },
    async loadHomoJogSteps() {
      try {
        const res = await api.homographyJogSteps()
        this.homoJogSteps = res.translation_steps_mm || [0.5, 1, 2, 5, 10]
      } catch { this.homoJogSteps = [0.5, 1, 2, 5, 10] }
      this.homoJogStep = this.homoJogSteps[1] || 1.0
    },
    async loadStatus() {
      try {
        const res = await api.homographyStatus()
        this.model = res.model || { calibrated: false, plane_calibrated: false }
      } catch { this.model = { calibrated: false, plane_calibrated: false } }
    },
    async run(fn) {
      this.busy = true
      this.message = ''
      try {
        await fn()
      } catch (e) {
        this.notify(String(e.message || e), true)
      } finally {
        this.busy = false
      }
    },
    notify(msg, isError = false) {
      this.message = msg
      this.messageIsError = isError
      setTimeout(() => { this.message = '' }, 4000)
    },

    // ─── 会话恢复 ───
    async restoreSession() {
      try {
        const s = await api.homographySession()
        if (s.active) {
          this.homoActive = true
          this.homoColor = s.color || 'RED'
          this.gridStepMm = s.grid_step_mm || 40
          this.gridStepYMm = s.grid_step_y_mm != null ? s.grid_step_y_mm : ''
          this.gridShape = s.shape || 'grid3x3'
          // 参数化形状名（grid5x3 等非具名）恢复为自定义行列模式（issue #670 期 2）
          const parametric = /^grid(\d+)x(\d+)$/.exec(this.gridShape)
          if (parametric && !this.shapes.some((x) => x.name === this.gridShape)) {
            this.gridShape = 'custom'
            this.gridCols = Number(parametric[1])
            this.gridRows = Number(parametric[2])
          }
          this.phase = s.phase
          this.homoSequence = s.sequence || []
          this.homoCurrent = s.current || ''
          this.stepView = s.view || {}
          this.sessionAnchor = s.anchor
          this.tipTouches = s.tip_touches || []
          this.tipEccentricity = s.tip_eccentricity_xy || null
          this.pointsPerTier = s.points_per_tier || 9
          this.tierCount = (s.raises_m || [0, 0.05, 0.10]).length
          this.totalPoints = s.total_points || this.pointsPerTier * this.tierCount
          this.tierIndex = s.tier_index || 0
          this.homoCollected = (s.tier_index || 0) * this.pointsPerTier + (s.point_index || 0)
          this.history = s.records.map((r) => ({
            pixel_xy: r.pixel_xy,
            world_xy: r.world_xy,
            status: r.status,
            image_filename: r.image_filename,
            detection: r.detection,
            fail_reason: r.fail_reason,
            excluded: !!r.excluded,
          }))
        }
      } catch { /* 无会话或后端不支持——按未开始处理 */ }
      try {
        const p = await api.planeSession()
        if (p.active) {
          this.planeActive = true
          this.planePhase = p.phase
          this.planeSequence = p.sequence || []
          this.planeCurrent = p.current || ''
          this.planeStepView = p.view || {}
          this.planeColor = p.color || 'RED'
          this.planeGridStepMm = p.grid_step_mm || 40
          this.planeShape = p.shape || 'grid3x3'
          this.planeSlotCounts = p.slot_counts || {}
          this.planeSlotSkipped = p.slot_skipped || {}
          this.planeTableCount = p.table_sample_count || 0
          this.planeSlotTouchCount = p.slot_touch_count || 0
          this.planeTableTouchCount = p.table_touch_count || 0
          this.planeWarnings = p.warnings || []
          this.planeGridIndex = p.grid_index || 0
          this.planeGridTotal = p.grid_total || 9
          this.planeGridDone = !!p.grid_done
          this.planeSlotFloorMm = p.slot_floor_touch_z != null ? (p.slot_floor_touch_z * 1000).toFixed(1) : null
          this.planeBlockHeightMm = p.block_height_m != null ? (p.block_height_m * 1000).toFixed(1) : null
          this.planeResult = null
        }
      } catch { /* 平面标定不支持——按未开始处理 */ }
    },

    // ─── 模型管理 ───
    async onDeleteModel() {
      if (!window.confirm(this.$t('homography.confirmDeleteModel'))) return
      await this.run(async () => {
        await api.homographyDeleteModel()
        this.notify(this.$t('homography.deleted'))
        await this.loadStatus()
      })
    },

    // ─── 相机模型标定操作 ───
    async onHomoStart() {
      // 开始前用户已用示教器把吸盘对准托盘槽内标定块顶面中心（anchor 预备位）
      if (!window.confirm(this.$t('homography.anchorPreconfirm'))) return
      this.cancelRequested = false
      let startRes = null
      try {
        this.busy = true
        this.message = ''
        startRes = await api.homographyStart({
          color: this.homoColor,
          gridStepMm: this.gridStepMm,
          gridStepYm: this.gridStepYMm === '' ? null : this.gridStepYMm,
          shape: this.startShapeName,
        })
      } catch (e) {
        if (e.status === 409 && e.detail && e.detail.session) {
          const s = e.detail.session
          const ok = window.confirm(
            this.$t('homography.conflictConfirm', { n: s.tier_index * (s.points_per_tier || 9) + s.point_index, total: s.total_points })
          )
          if (!ok) { this.busy = false; return }
          startRes = await api.homographyStart({
            color: this.homoColor,
            gridStepMm: this.gridStepMm,
            gridStepYm: this.gridStepYMm === '' ? null : this.gridStepYMm,
            shape: this.startShapeName,
            force: true,
          })
        } else {
          this.notify(String(e.message || e), true)
          this.busy = false
          return
        }
      } finally {
        this.busy = false
      }
      this.homoActive = true
      this.phase = 'anchor'
      this.homoSequence = []
      this.homoCurrent = 'anchor'
      this.stepView = {}
      this.sessionAnchor = null
      this.tipTouches = []
      this.tipEccentricity = null
      this.pointsPerTier = (startRes && startRes.points_per_tier) || 9
      this.tierCount = (startRes && startRes.raises_m && startRes.raises_m.length) || 3
      this.totalPoints = (startRes && startRes.total_points) || this.pointsPerTier * this.tierCount
      this.tierIndex = 0
      this.homoCollected = 0
      this.homoColorProfile = ''
      this.currentImageFilename = ''
      this.currentDetection = null
      this.history = emptyRecords(this.totalPoints)
      this.finishResult = null
      // start 已在弹窗中确认过对齐，直接 anchor（记录标定块位置并自动回观察位扫点）
      await this.onAnchorConfirm()
    },
    // 步骤操作结果统一回填（issue #672 期 3）：游标派生 phase + 序列聚合 + 步骤视图
    applyStepResult(res) {
      if (res.phase) this.phase = res.phase
      if (res.sequence) this.homoSequence = res.sequence
      if (res.current !== undefined) this.homoCurrent = res.current || ''
      if (res.view) this.stepView = res.view
    },
    // 通用步骤卡片的确认按钮（issue #672 期 3）：按当前步骤分派
    async onStepPrimary() {
      if (this.phase === 'anchor') return this.onAnchorConfirm()
      if (this.phase === 'sweep') return this.onSweepContinue()
      if (this.phase === 'review') return this.onHomoFinish()
    },
    async onAnchorConfirm() {
      try {
        this.busy = true
        this.message = ''
        const res = await api.homographyStepConfirm('anchor')
        this.applyStepResult(res)
        this.sessionAnchor = res.anchor
        this.notify(this.$t('homography.anchorDone', {
          x: (res.anchor.x * 1000).toFixed(0),
          y: (res.anchor.y * 1000).toFixed(0),
        }))
      } catch (e) {
        this.notify(String(e.message || e), true)
      } finally {
        this.busy = false
      }
    },
    async onTipPrepare(side) {
      // 杯尖双触就位（issue #658，通用 prepare 端点）：臂移到 anchor 点上方、rz 偏 ±45° 的 ΔR 校正姿态
      try {
        this.busy = true
        this.message = ''
        await api.homographyStepPrepare('tip', { side })
        this.notify(this.$t('homography.tipReady'))
      } catch (e) {
        this.notify(String(e.message || e), true)
      } finally {
        this.busy = false
      }
    },
    async onTipConfirm(side) {
      try {
        this.busy = true
        this.message = ''
        const res = await api.homographyStepConfirm('tip', { side })
        this.applyStepResult(res)
        this.tipTouches = res.tip_touches || []
        this.tipEccentricity = res.tip_eccentricity_xy || null
      } catch (e) {
        this.notify(String(e.message || e), true)
        // 解算拒收时后端已清空触摸记录——刷新会话视图同步显示
        await this.restoreSession()
        return
      } finally {
        this.busy = false
      }
      // 双触齐自动推进到 sweep（confirm done=True）：直接进入自动扫点
      if (this.phase === 'sweep' && !this.cancelRequested) await this.runSweepLoop()
    },
    async onTipSkip() {
      try {
        this.busy = true
        this.message = ''
        const res = await api.homographyStepSkip('tip')
        this.applyStepResult(res)
      } catch (e) {
        this.notify(String(e.message || e), true)
        this.busy = false
        return
      } finally {
        this.busy = false
      }
      if (this.phase === 'sweep' && !this.cancelRequested) await this.runSweepLoop()
    },
    async onHomoJog(direction) {
      await this.run(async () => {
        await api.homographyJog(this.homoJogAxis, direction, this.homoJogStep)
      })
    },
    onSweepContinue() {
      if (!this.cancelRequested) return this.runSweepLoop()
    },
    runSweepLoop() {
      // 全自动多档扫点：逐点 confirm sweep 步骤（臂移动+拍照+检测在后端串行完成）；
      // 系统级错误（CAPTURE 失败等）中断循环，可从「继续扫点」断点恢复
      return (async () => {
        this.sweeping = true
        try {
          while (this.phase === 'sweep' && !this.cancelRequested) {
            const res = await api.homographyStepConfirm('sweep')
            this.applySweepResult(res)
          }
        } catch (e) {
          this.notify(this.$t('homography.sweepInterrupted', { msg: String(e.message || e) }), true)
        } finally {
          this.sweeping = false
        }
      })()
    },
    applySweepResult(res) {
      this.applyStepResult(res)
      const slot = this.history[res.index]
      if (slot) {
        slot.status = res.status
        slot.pixel_xy = res.pixel_xy
        slot.world_xy = res.world_xy
        slot.image_filename = res.image_filename
        slot.detection = res.detection
        slot.fail_reason = res.fail_reason
        slot.excluded = false  // 重扫复位人工剔除标记（与后端一致）
      }
      this.homoCollected = res.collected
      this.tierIndex = res.tier_index
      this.homoColorProfile = res.color_profile || ''
      if (res.image_filename) {
        this.currentImageFilename = res.image_filename
        this.currentDetection = res.detection || null
        this.imageTimestamp = Date.now()
      }
    },
    async onResweep(i) {
      // 复核期单点重扫（issue #672 期 3）：经 review 步骤 confirm 带 index
      await this.run(async () => {
        const res = await api.homographyStepConfirm('review', { index: i })
        this.applySweepResult(res)
      })
    },
    async onResweepFailed() {
      this.sweeping = true
      try {
        for (let i = 0; i < this.history.length && !this.cancelRequested; i++) {
          const h = this.history[i]
          if (h.status === 'skipped' && !h.excluded) {
            const res = await api.homographyStepConfirm('review', { index: i })
            this.applySweepResult(res)
          }
        }
      } catch (e) {
        this.notify(String(e.message || e), true)
      } finally {
        this.sweeping = false
      }
    },
    async onExclude(i) {
      await this.run(async () => {
        await api.homographyExclude(i)
        const slot = this.history[i]
        if (slot) {
          slot.status = 'skipped'
          slot.fail_reason = this.$t('homography.excludedReason')
          slot.excluded = true
        }
        this.notify(this.$t('homography.excluded'))
      })
    },
    onPreview(i) {
      const h = this.history[i]
      if (!h || !h.image_filename) return
      this.currentImageFilename = h.image_filename
      this.currentDetection = h.detection || null
      this.imageTimestamp = Date.now()
    },
    async onHomoFinish() {
      // review 步骤 confirm 缺省载荷 = finish（求解 + 质量闸 + 直接发布，issue #672 期 3）
      await this.run(async () => {
        const res = await api.homographyStepConfirm('review')
        if (!res.published) throw new Error(res.detail || '求解发布失败')
        this.finishResult = res
        this.homoActive = false
        this.phase = ''
        this.homoSequence = []
        this.homoCurrent = ''
        this.stepView = {}
        if (res.warnings && res.warnings.length) {
          this.notify(res.warnings[0], true)
        } else {
          this.notify(this.$t('homography.solved', { error: res.reprojection_error_px }))
        }
        await this.loadStatus()
      })
    },
    async onCancel() {
      if (!window.confirm(this.$t('homography.cancelConfirm'))) return
      this.cancelRequested = true
      this.cancelling = true
      try {
        await api.homographyCancel()
        this.homoActive = false
        this.phase = ''
        this.homoSequence = []
        this.homoCurrent = ''
        this.stepView = {}
        this.notify(this.$t('homography.cancelled'))
      } catch (e) {
        this.cancelRequested = false
        this.notify(String(e.message || e), true)
      } finally {
        this.cancelling = false
      }
    },

    // ─── 平面标定操作（模块 2，issue #672 期 3 序列引擎形态） ───
    async onPlaneStart() {
      await this.run(async () => {
        const res = await api.planeStart({
          color: this.planeColor,
          gridStepMm: this.planeGridStepMm,
          shape: this.planeShape,
        })
        this.planeActive = true
        this.planePhase = res.phase || 'slot'
        this.planeCurrent = res.phase || 'slot'
        this.planeSequence = []
        this.planeStepView = {}
        this.planeCancelRequested = false
        this.planeSlotCounts = {}
        this.planeSlotSkipped = {}
        this.planeTableCount = 0
        this.planeSlotTouchCount = 0
        this.planeTableTouchCount = 0
        this.planeWarnings = []
        this.planeResult = null
        this.planeGridIndex = 0
        this.planeGridDone = false
        this.planeSlotFloorMm = null
        this.planeBlockHeightMm = null
        this.notify(this.$t('plane.started'))
      })
    },
    // plane 步骤操作结果统一回填（issue #672 期 3）：游标派生 phase + 序列聚合 +
    // 步骤视图 + 采样计数（触摸/拍照/网格扫/阶段确认共用）
    applyPlaneStepResult(res) {
      if (res.phase) this.planePhase = res.phase
      if (res.sequence) this.planeSequence = res.sequence
      if (res.current !== undefined) this.planeCurrent = res.current || ''
      if (res.view) this.planeStepView = res.view
      if (res.slot_touch_count != null) this.planeSlotTouchCount = res.slot_touch_count
      if (res.table_touch_count != null) this.planeTableTouchCount = res.table_touch_count
      if (res.last_capture && res.last_capture.image_filename) {
        this.currentImageFilename = res.last_capture.image_filename
        this.currentDetection = null
        this.imageTimestamp = Date.now()
      }
      if (res.slot_counts) this.planeSlotCounts = res.slot_counts
      if (res.slot_skipped) this.planeSlotSkipped = res.slot_skipped
      if (res.table_sample_count != null) this.planeTableCount = res.table_sample_count
      if (res.warnings && res.warnings.length) this.planeWarnings = res.warnings
      if (res.grid_index != null) this.planeGridIndex = res.grid_index
      if (res.grid_done != null) this.planeGridDone = res.grid_done
      if (res.slot_floor_touch_z != null) {
        this.planeSlotFloorMm = (res.slot_floor_touch_z * 1000).toFixed(1)
      }
      if (res.block_height_m != null) {
        this.planeBlockHeightMm = (res.block_height_m * 1000).toFixed(1)
      }
    },
    async onPlaneTouch() {
      // 记录一次触摸（issue #660/#661 全触摸链）：slot 步盘面任意空位 / table 步标定块顶面
      await this.run(async () => {
        const res = await api.planeStepConfirm(this.planeCurrent, { action: 'touch' })
        this.applyPlaneStepResult(res)
        const n = this.planePhase === 'slot' ? res.slot_touch_count : res.table_touch_count
        this.notify(this.$t('plane.touchRecorded', { z: (res.touch_z * 1000).toFixed(1), n }))
      })
    },
    async onPlaneCapture() {
      await this.run(async () => {
        const res = await api.planeStepConfirm(this.planeCurrent, { action: 'capture' })
        this.applyPlaneStepResult(res)
        this.notify(this.$t('plane.captured'))
      })
    },
    planeRunGridSweep() {
      // 自动网格扫：逐点 confirm 当前步骤 grid_sweep 子动作（移动+拍照+入账在后端串行完成）；
      // 取消置 planeCancelRequested 后本点在途完成即停，消除与后端清会话的竞态窗口
      return (async () => {
        this.planeGridSweeping = true
        try {
          while (this.planeActive && !this.planeGridDone && !this.planeCancelRequested) {
            const res = await api.planeStepConfirm(this.planeCurrent, { action: 'grid_sweep' })
            this.applyPlaneStepResult(res)
          }
        } catch (e) {
          this.notify(String(e.message || e), true)
        } finally {
          this.planeGridSweeping = false
        }
      })()
    },
    async onPlaneStepFinish() {
      // 卡片确认按钮（issue #672 期 3）：缺省载荷 confirm——slot 步=确认盘面进 table 步、
      // table 步=确认台面并发布（写平面存档）
      await this.run(async () => {
        const res = await api.planeStepConfirm(this.planeCurrent)
        this.applyPlaneStepResult(res)
        if (res.published) {
          this.planeResult = res
          this.planeActive = false
          this.planePhase = ''
          this.planeCurrent = ''
          this.planeSequence = []
          this.planeStepView = {}
          if (res.warnings && res.warnings.length) {
            this.notify(res.warnings[res.warnings.length - 1], true)
          } else {
            this.notify(this.$t('plane.done'))
          }
          await this.loadStatus()
        } else if (res.warnings && res.warnings.length) {
          this.notify(res.warnings[res.warnings.length - 1], true)
        } else {
          this.notify(this.$t('plane.slotsConfirmed'))
        }
      })
    },
    async onPlaneJog(direction) {
      await this.run(async () => {
        await api.planeJog(this.planeJogAxis, direction, this.planeJogStep)
      })
    },
    async onPlaneCancel() {
      if (!window.confirm(this.$t('plane.cancelConfirm'))) return
      // 先置协作标志（在途网格点完成后即停），再等后端清会话（后端锁会等原子操作结束）
      this.planeCancelRequested = true
      this.busy = true
      try {
        await api.planeCancel()
        this.planeActive = false
        this.planePhase = ''
        this.notify(this.$t('plane.cancelled'))
      } catch (e) {
        this.planeCancelRequested = false
        this.notify(String(e.message || e), true)
      } finally {
        this.busy = false
      }
    },
    onImageLoad() {
      this.$nextTick(() => { this.drawOverlay() })
    },
    drawOverlay() {
      const img = this.$refs.imgEl
      const canvas = this.$refs.canvasEl
      if (!img || !canvas) return

      // 尺寸同步 + 清空先于检测判空（#669）：新图无检测（如平面标定拍照）时
      // 上一阶段的定位框不留残——先清空再决定是否重绘
      const rect = img.getBoundingClientRect()
      canvas.width = rect.width
      canvas.height = rect.height
      canvas.style.width = rect.width + 'px'
      canvas.style.height = rect.height + 'px'

      const ctx = canvas.getContext('2d')
      ctx.clearRect(0, 0, canvas.width, canvas.height)
      if (!this.currentDetection) return

      const scaleX = rect.width / img.naturalWidth
      const scaleY = rect.height / img.naturalHeight
      const det = this.currentDetection
      const color = COLOR_HEX[det.color] || '#ff0000'

      const corners = det.corners_px
      if (corners && corners.length === 4) {
        ctx.beginPath()
        ctx.moveTo(corners[0][0] * scaleX, corners[0][1] * scaleY)
        for (let i = 1; i < 4; i++) {
          ctx.lineTo(corners[i][0] * scaleX, corners[i][1] * scaleY)
        }
        ctx.closePath()
        ctx.strokeStyle = color
        ctx.lineWidth = 2
        ctx.stroke()
        ctx.fillStyle = color + '33'
        ctx.fill()
      }

      const cx = det.center_u * scaleX
      const cy = det.center_v * scaleY
      const crossSize = 12
      ctx.strokeStyle = '#ffffff'
      ctx.lineWidth = 3
      ctx.beginPath()
      ctx.moveTo(cx - crossSize, cy)
      ctx.lineTo(cx + crossSize, cy)
      ctx.moveTo(cx, cy - crossSize)
      ctx.lineTo(cx, cy + crossSize)
      ctx.stroke()
      ctx.strokeStyle = '#000000'
      ctx.lineWidth = 1
      ctx.beginPath()
      ctx.moveTo(cx - crossSize, cy)
      ctx.lineTo(cx + crossSize, cy)
      ctx.moveTo(cx, cy - crossSize)
      ctx.lineTo(cx, cy + crossSize)
      ctx.stroke()

      const label = `${det.color} (${det.center_u.toFixed(0)}, ${det.center_v.toFixed(0)})`
      ctx.font = '14px monospace'
      const textWidth = ctx.measureText(label).width
      const labelX = Math.min(cx + 15, canvas.width - textWidth - 10)
      const labelY = Math.max(cy - 15, 20)
      ctx.fillStyle = 'rgba(0,0,0,0.7)'
      ctx.fillRect(labelX - 4, labelY - 14, textWidth + 8, 20)
      ctx.fillStyle = color
      ctx.fillText(label, labelX, labelY)
    },
  },
}
</script>

<style scoped>
.homo-page { max-width: 1000px; margin: 0 auto; }
h2 { font-size: 18px; margin-bottom: 12px; }
h3 { font-size: 14px; margin-bottom: 8px; }
.panel { background: #fff; border-radius: 8px; padding: 12px 16px; margin-bottom: 16px; box-shadow: 0 1px 3px rgba(0,0,0,.1); }
table { width: 100%; border-collapse: collapse; font-size: 13px; margin-top: 8px; }
th, td { padding: 4px 8px; border-bottom: 1px solid #eee; text-align: left; }
.mono { font-family: monospace; }
.dim { color: #9ca3af; font-size: 13px; }
.warn { color: #b45309; font-size: 13px; }
.hint { margin: 2px 0 6px; }
.row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin: 8px 0; }
button { padding: 4px 12px; font-size: 13px; border: none; border-radius: 4px; background: #e5e7eb; cursor: pointer; }
button:hover { background: #d1d5db; }
button:disabled { opacity: .5; cursor: not-allowed; }
button.primary { background: #2563eb; color: #fff; }
button.primary:hover { background: #1d4ed8; }
button.danger { background: #fee2e2; color: #b91c1c; padding: 2px 8px; }
select { padding: 4px 8px; font-size: 13px; }
.num-input { padding: 4px 8px; font-size: 13px; border: 1px solid #d1d5db; border-radius: 4px; width: 90px; }
.pending { display: flex; align-items: center; gap: 12px; margin-top: 8px; padding: 8px; background: #fef9c3; border-radius: 6px; }
.toast { position: fixed; bottom: 24px; right: 24px; padding: 10px 18px; border-radius: 6px; background: #dcfce7; color: #166534; box-shadow: 0 2px 8px rgba(0,0,0,.15); }
.toast.error { background: #fee2e2; color: #b91c1c; }
.homo-progress, .plane-progress { margin-top: 12px; padding: 12px; background: #f0f9ff; border-radius: 6px; }
.progress-bar { flex: 1; height: 8px; background: #e5e7eb; border-radius: 4px; overflow: hidden; }
.progress-fill { height: 100%; background: #2563eb; transition: width 0.3s; }
.ok-tag { color: #166534; font-size: 13px; }
.phase-tag { padding: 2px 8px; background: #dbeafe; color: #1e40af; border-radius: 10px; font-size: 12px; }
.slot-count { width: auto; min-width: 260px; }
.slot-count th, .slot-count td { padding: 2px 12px 2px 4px; }

/* 图像区 */
.image-container {
  position: relative;
  display: inline-block;
  max-width: 100%;
  min-height: 200px;
  background: #f9fafb;
  border: 1px solid #e5e7eb;
  border-radius: 6px;
  overflow: hidden;
}
.capture-img {
  display: block;
  max-width: 100%;
  height: auto;
}
.overlay-canvas {
  position: absolute;
  top: 0;
  left: 0;
  pointer-events: none;
}
.image-placeholder {
  display: flex;
  align-items: center;
  justify-content: center;
  min-height: 200px;
  color: #9ca3af;
  font-size: 14px;
}
.detection-info {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  margin-top: 8px;
  padding: 8px;
  background: #f8fafc;
  border-radius: 4px;
  font-size: 13px;
}
tr.skipped { opacity: 0.5; }
tr.clickable { cursor: pointer; }
tr.clickable:hover { background: #f0f9ff; }
.error-alert {
  margin-top: 8px;
  padding: 8px 12px;
  background: #fef2f2;
  color: #b91c1c;
  border-radius: 6px;
  font-size: 13px;
}
</style>
