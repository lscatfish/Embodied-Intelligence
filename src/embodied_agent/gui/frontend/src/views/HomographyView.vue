<!-- SPDX-License-Identifier: Apache-2.0 -->
<template>
  <div class="homo-page">
    <h2>{{ $t('homography.title') }}</h2>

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
        <!-- 世界偏移校正（issue #1863 斜角自检）：非零才显示——锚定对心偏差的自动消偏量 -->
        <div v-if="model.world_offset_mm && (model.world_offset_mm[0] || model.world_offset_mm[1])" class="row">
          <span class="dim">{{ $t('homography.worldOffset') }}:</span>
          <span class="mono">({{ model.world_offset_mm[0].toFixed(2) }}, {{ model.world_offset_mm[1].toFixed(2) }})mm</span>
          <span class="ok-tag">✓ {{ $t('homography.worldOffsetApplied') }}</span>
        </div>
        <!-- 有效焦距估计诊断（issue #1811）：旧模型无存档诊断时显示 not_estimated -->
        <div v-if="model.intrinsics_estimate" class="row">
          <span class="dim">{{ $t('homography.intrinsicsEstimate') }}:</span>
          <span class="mono">{{ $t('homography.intrinsicsStatus_' + model.intrinsics_estimate.status) }}</span>
          <template v-if="model.intrinsics_estimate.estimated_focal_px != null">
            <span class="dim">{{ $t('homography.estimatedFocal') }}:</span>
            <span class="mono">{{ model.intrinsics_estimate.estimated_focal_px.toFixed(1) }}px</span>
          </template>
          <template v-if="model.intrinsics_estimate.subset_focal_spread != null">
            <span class="dim">{{ $t('homography.focalSpread') }}:</span>
            <span class="mono">{{ (model.intrinsics_estimate.subset_focal_spread * 100).toFixed(1) }}%</span>
          </template>
          <template v-if="model.intrinsics_estimate.heldout_rms_px != null">
            <span class="dim">{{ $t('homography.heldoutError') }}:</span>
            <span class="mono">{{ model.intrinsics_estimate.heldout_rms_px.toFixed(3) }}px</span>
          </template>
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
          <span class="dim">{{ $t('homography.autoStep') }}:</span>
          <input v-model="autoStep" type="checkbox" />
          <template v-if="!autoStep">
            <span class="dim">{{ $t('homography.gridStepMm') }}:</span>
            <input v-model.number="gridStepMm" type="number" class="num-input" min="10" max="200" step="5" />
            <span class="dim">{{ $t('homography.gridStepYMm') }}:</span>
            <input v-model.number="gridStepYMm" type="number" class="num-input" min="10" max="200" step="5" :placeholder="$t('homography.gridStepYSame')" />
          </template>
        </div>
        <div class="row dim hint">{{ $t('homography.startHint') }}</div>
        <div class="row dim hint">{{ $t('homography.wideSweepHint') }}</div>
        <div class="row">
          <button class="primary" :disabled="busy" @click="onHomoStart">
            {{ model.calibrated ? $t('homography.startNew') : $t('homography.start') }}
          </button>
        </div>
      </template>

      <!-- 进行中：步骤条 + 通用步骤卡片（issue #672 期 3；#734 anchor 前置 start；#735
           杯尖双触拆出为独立「工具标定」页后，相机标定序列 = locate → sweep → review） -->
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
          :confirm-text="confirmText"
          :busy="busy || sweeping || locating || selfcheckRunning"
          @confirm="onStepPrimary"
        >
          <template #controls>
            <!-- locate 步骤：归中定位自动推进中（issue #734：粗定位→归中→复检迭代）；
                 接管续跑按钮（#1872）：首帧照不到时到调试页强制接管点动找到块，
                 再从这里从当前位姿重启归中（不回示教观察位） -->
            <template v-if="phase === 'locate'">
              <div class="pending">
                <span>{{ $t('homography.locating', { stage: locateStageLabel, rounds: locateRounds }) }}</span>
                <div v-if="!locating && (stepView && stepView.resume_available)" class="row">
                  <button :disabled="busy" @click="onLocateResume">{{ $t('homography.locateResume') }}</button>
                </div>
                <div v-if="!locating && (stepView && stepView.resume_available)" class="row dim hint">
                  {{ $t('homography.locateResumeHint') }}
                </div>
              </div>
            </template>

            <!-- sweep 步骤：自动逐点扫点中（confirm 逐点推进） -->
            <template v-else-if="phase === 'sweep'">
              <div v-if="sweeping" class="pending">
                <span>{{ $t('homography.sweeping', { n: homoCollected, total: totalPoints }) }}</span>
                <span v-if="homoColorProfile" class="dim">{{ $t(homoColorProfile === 'calibrated' ? 'homography.profileCalibrated' : 'homography.profileDefault') }}</span>
              </div>
            </template>

            <!-- selfcheck 步骤：斜角自检（issue #1863）——一键触发完整抓放舞步 -->
            <template v-else-if="phase === 'selfcheck'">
              <div class="pending">
                <span v-if="selfcheckRunning">{{ $t('homography.selfcheckRunning') }}</span>
                <span v-else>{{ $t('homography.selfcheckHint') }}</span>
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
        <!-- 斜角自检结果（issue #1863）：自检完成后展示（review 阶段及未通过阻断时） -->
        <div v-if="selfcheckResult" class="selfcheck-result" :class="{ blocked: !selfcheckResult.passed }">
          <div class="row">
            <span v-if="selfcheckResult.passed" class="ok-tag">✓ {{ $t('homography.selfcheckPassed') }}</span>
            <span v-else class="warn">✗ {{ $t('homography.selfcheckFailed') }}</span>
            <span v-if="selfcheckResult.corrected" class="ok-tag">✓ {{ $t('homography.selfcheckCorrected') }}</span>
            <span v-if="selfcheckResult.pre_rotated" class="dim">{{ $t('homography.selfcheckPreRotated') }}</span>
          </div>
          <div class="row">
            <span class="dim">{{ $t('homography.selfcheckAlpha') }}:</span>
            <span class="mono">{{ selfcheckResult.alpha_deg.toFixed(1) }}°</span>
            <span class="dim">{{ $t('homography.selfcheckLever') }}:</span>
            <span class="mono">{{ selfcheckResult.lever.toFixed(2) }}</span>
            <span class="dim">{{ $t('homography.selfcheckResidual') }}:</span>
            <span class="mono">({{ selfcheckResult.residual_mm[0].toFixed(2) }}, {{ selfcheckResult.residual_mm[1].toFixed(2) }})mm</span>
            <span class="dim">{{ $t('homography.selfcheckE') }}:</span>
            <span class="mono">({{ selfcheckResult.solved_e_mm[0].toFixed(2) }}, {{ selfcheckResult.solved_e_mm[1].toFixed(2) }})mm</span>
          </div>
          <div v-if="!selfcheckResult.passed" class="row warn">{{ $t('homography.selfcheckBlockedHint') }}</div>
        </div>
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
        <!-- 会话运动面板（issue #667 期 4b）：内嵌 jog 排退役，ArmMovePanel 以会话模块接管——
             slot/table 两步触摸就位点动（x/y 换位、z 下降），位姿/拍照预览一并就地可用 -->
        <ArmMovePanel compact module="plane" />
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
            <!-- 拍照（可选交叉校验：面积估高与触摸中位对账，偏差点名警告）；
                 触摸/换位点动经上方会话运动面板（issue #667 期 4b） -->
            <div class="row">
              <button :disabled="busy || planeGridSweeping" @click="planeRunGridSweep">{{ $t('plane.gridSweep') }}</button>
              <button :disabled="busy || planeGridSweeping" @click="onPlaneCapture">{{ $t('plane.capture') }}</button>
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
      <!-- 有效焦距估计（issue #1811）：finish 成功路径必为 estimated，估计不稳/
           不可辨识的失败原因经会话错误提示（模型不发布，本面板不出现） -->
      <div v-if="finishResult.intrinsics_estimate" class="row">
        <span class="dim">{{ $t('homography.intrinsicsEstimate') }}:</span>
        <span class="mono">{{ $t('homography.intrinsicsStatus_' + finishResult.intrinsics_estimate.status) }}</span>
        <span v-if="finishResult.intrinsics_estimate.estimated_focal_px != null" class="dim">{{ $t('homography.estimatedFocal') }}:</span>
        <span v-if="finishResult.intrinsics_estimate.estimated_focal_px != null" class="mono">{{ finishResult.intrinsics_estimate.estimated_focal_px.toFixed(1) }}px</span>
        <span v-if="finishResult.intrinsics_estimate.subset_focal_spread != null" class="dim">{{ $t('homography.focalSpread') }}:</span>
        <span v-if="finishResult.intrinsics_estimate.subset_focal_spread != null" class="mono">{{ (finishResult.intrinsics_estimate.subset_focal_spread * 100).toFixed(1) }}%</span>
        <span v-if="finishResult.intrinsics_estimate.heldout_rms_px != null" class="dim">{{ $t('homography.heldoutError') }}:</span>
        <span v-if="finishResult.intrinsics_estimate.heldout_rms_px != null" class="mono">{{ finishResult.intrinsics_estimate.heldout_rms_px.toFixed(3) }}px</span>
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
import { colorCatalogState, displayHexByEn, loadColorCatalog } from '../stores/colorCatalog.js'

// 标定块选色六色子集（#1812 规格豁免）：本页只保留子集口径，en/zh/hex 均取自
// 颜色目录 store（/calibration/color/catalog），不自持第二套 hex 表（#1824）
const HOMOGRAPHY_COLORS_EN = new Set(['RED', 'ORANGE', 'YELLOW', 'GREEN', 'BLUE', 'PURPLE'])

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
      model: { calibrated: false, plane_calibrated: false },
      // 相机模型标定表单（模块 1：#590 全场一份模型）
      homoColor: 'RED',
      autoStep: true,  // 步长自动反算铺满视野（issue #734）；取消勾选 = 手动覆盖（高级）
      gridStepMm: 40,
      gridStepYMm: '',  // Y 步长（issue #670 期 2 可变长宽比）：空 = 与 X 同
      gridShape: 'grid3x3',  // 网格形状（issue #128）：注册名或 custom，选项由后端 /shapes 下发
      gridCols: 5,     // 自定义行列（issue #670 期 2）：2~6，拼参数化名 grid{cols}x{rows}
      gridRows: 3,
      shapes: [],
      // 相机模型会话（序列引擎形态，issue #672 期 3；#734 anchor 前置 start 记录；#735
      // 杯尖双触拆出为独立「工具标定」页后，序列 = locate（归中定位，#734） → sweep（多档） → review 复核发布）
      homoActive: false,
      phase: '',
      homoSequence: [],     // 步骤条数据 [{id, label, state}]（后端 sequence 聚合）
      homoCurrent: '',      // 当前步骤 id（游标派生 phase 同源）
      stepView: {},         // 当前步骤 view（步骤卡片驱动：jog_allowed / skippable / 计数等）
      sessionAnchor: null,  // {x, y, z}：start 记录的法兰位姿，xy=标定块世界坐标，z=块顶接触高度
      locating: false,      // 归中定位自动循环进行中（issue #734）
      totalPoints: 27,
      pointsPerTier: 9,
      tierCount: 3,
      tierIndex: 0,
      homoCollected: 0,
      homoColorProfile: '',  // 最近一次扫点的档案状态："calibrated" | "default"
      sweeping: false,       // 自动扫点循环进行中
      selfcheckRunning: false, // 斜角自检舞步进行中（issue #1863）
      selfcheckResult: null,  // 斜角自检结果（issue #1863）：{passed, state, alpha_deg, lever, residual_mm, solved_e_mm, corrected, world_offset_mm, pre_rotated}
      cancelRequested: false, // 协作式取消：在途单点完成后不再发下一次 sweep
      history: [],
      finishResult: null,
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
    // 六色子集（目录九色按 en 过滤，保持服务端有序）：选色下拉与槽位计数表共用；
    // 目录未加载/加载失败时为空数组（store 契约：不回退手写色表）
    colors() {
      return colorCatalogState().colors.filter((c) => HOMOGRAPHY_COLORS_EN.has(c.en))
    },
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
    // 自定义行列钳制到合法范围（issue #670 期 2：2~6）——startShapeName 与点数校验共用
    customGridDims() {
      return {
        cols: Math.min(6, Math.max(2, Math.round(this.gridCols || 3))),
        rows: Math.min(6, Math.max(2, Math.round(this.gridRows || 3))),
      }
    },
    // start 提交的形状名（issue #670 期 2）：custom 拼参数化 grid{cols}x{rows}
    startShapeName() {
      if (this.gridShape !== 'custom') return this.gridShape
      const { cols, rows } = this.customGridDims
      return `grid${cols}x${rows}`
    },
    // 序列步骤（issue #672 期 3）：当前步 / 卡片按钮语义
    currentStep() {
      return this.homoSequence.find((s) => s.state === 'active') || null
    },
    planeCurrentStep() {
      return this.planeSequence.find((s) => s.state === 'active') || null
    },
    locateRounds() {
      return this.stepView ? this.stepView.locate_rounds || 0 : 0
    },
    locateStageLabel() {
      return this.$t('homography.locateStage_' + ((this.stepView && this.stepView.locate_stage) || 'obs'))
    },
    confirmText() {
      if (this.phase === 'locate') return this.$t('homography.locateContinue')
      if (this.phase === 'sweep') return this.$t('homography.sweepContinue')
      if (this.phase === 'selfcheck') return this.$t('homography.selfcheckRun')
      if (this.phase === 'review') return this.$t('homography.finish')
      return ''
    },
  },
  async mounted() {
    await Promise.all([this.loadStatus(), this.loadShapes(), loadColorCatalog()])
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
          this.autoStep = s.grid_step_mm == null  // 步长自动（issue #734）：后端 null = 自动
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
          this.pointsPerTier = s.points_per_tier || 9
          this.tierCount = (s.raises_m || [0, 0.05, 0.10]).length
          this.totalPoints = s.total_points || this.pointsPerTier * this.tierCount
          this.tierIndex = s.tier_index || 0
          this.homoCollected = (s.tier_index || 0) * this.pointsPerTier + (s.point_index || 0)
          this.selfcheckResult = s.selfcheck || null  // 自检结果存档恢复（issue #1863）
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
      // 开始前用户已用示教器把吸盘贴到标定块顶面任意位置（无需对心，issue #1863——
      // 对心偏差由斜角自检自动消除）；点开始即记录该位置为 anchor
      // （issue #734：不再有 start 后的 anchor 确认步，后端 z 校验不过会直接拒绝）
      // issue #1820：标定选项只保留每档 ≥8 点——自定义行列乘积 <8 前端即拦
      // （后端 resolve_shape 亦拒，双端一致）
      if (this.gridShape === 'custom') {
        const { cols, rows } = this.customGridDims
        if (cols * rows < 8) {
          this.notify(this.$t('homography.gridMinPoints', { cols, rows, points: cols * rows }), true)
          return
        }
      }
      if (!window.confirm(this.$t('homography.anchorPreconfirm'))) return
      this.cancelRequested = false
      let startRes = null
      const startPayload = () => ({
        color: this.homoColor,
        gridStepMm: this.autoStep ? null : this.gridStepMm,
        gridStepYm: this.autoStep ? null : (this.gridStepYMm === '' ? null : this.gridStepYMm),
        shape: this.startShapeName,
      })
      try {
        this.busy = true
        this.message = ''
        startRes = await api.homographyStart(startPayload())
      } catch (e) {
        if (e.status === 409 && e.detail && e.detail.session) {
          const s = e.detail.session
          const ok = window.confirm(
            this.$t('homography.conflictConfirm', { n: s.tier_index * (s.points_per_tier || 9) + s.point_index, total: s.total_points })
          )
          if (!ok) { this.busy = false; return }
          // issue #1076：409 二次确认后的 force 重试独立成方法，失败走统一 notify 通道
          startRes = await this.startWithConflictRetry(startPayload())
        } else {
          this.notify(String(e.message || e), true)
          this.busy = false
          return
        }
      } finally {
        this.busy = false
      }
      // 冲突重试失败（startWithConflictRetry 返回 null 并已提示）：不进入会话态
      if (startRes === null) return
      this.homoActive = true
      // #735 杯尖双触拆出后，start 首步即 locate（归中定位自动跑）
      this.phase = (startRes && startRes.phase) || 'locate'
      this.homoSequence = []
      this.homoCurrent = this.phase
      this.stepView = {}
      this.sessionAnchor = (startRes && startRes.anchor) || null
      this.pointsPerTier = (startRes && startRes.points_per_tier) || 9
      this.tierCount = (startRes && startRes.raises_m && startRes.raises_m.length) || 3
      this.totalPoints = (startRes && startRes.total_points) || this.pointsPerTier * this.tierCount
      this.tierIndex = 0
      this.homoCollected = 0
      this.homoColorProfile = ''
      this.currentImageFilename = ''
      this.currentDetection = null
      this.selfcheckResult = null
      this.history = emptyRecords(this.totalPoints)
      this.finishResult = null
    },
    // 会话互斥重试（issue #1076）：start 409 二次确认后以 force 单次重试；重试失败
    // （仍 409 / 503 运动会话建立失败 / 400 anchor 拒绝 / 网络错误）走统一 notify
    // 通道显式提示，避免此前静默吞错——UI 零反馈、操作工误以为接管成功
    async startWithConflictRetry(payload) {
      try {
        return await api.homographyStart({ ...payload, force: true })
      } catch (e) {
        this.notify(String(e.message || e), true)
        return null
      }
    },
    // 步骤操作结果统一回填（issue #672 期 3）：游标派生 phase + 序列聚合 + 步骤视图
    applyStepResult(res) {
      if (res.phase) this.phase = res.phase
      if (res.sequence) this.homoSequence = res.sequence
      if (res.current !== undefined) this.homoCurrent = res.current || ''
      if (res.view) this.stepView = res.view
    },
    // 通用步骤卡片的确认按钮（issue #672 期 3）：按当前步骤分派
    onStepPrimary() {
      if (this.phase === 'locate') return this.runLocateLoop()
      if (this.phase === 'sweep') return this.onSweepContinue()
      if (this.phase === 'selfcheck') return this.onSelfCheck()
      if (this.phase === 'review') return this.onHomoFinish()
    },
    // 斜角自检（issue #1863）：一键触发完整抓放舞步——观察拍 → 斜角抓放 → 复检；
    // 通过自动进 review；未通过停在 review 展示结果，finish 会被后端拒绝发布
    async onSelfCheck() {
      this.selfcheckRunning = true
      this.message = ''
      try {
        const res = await api.homographyStepConfirm('selfcheck')
        this.applyStepResult(res)
        this.selfcheckResult = {
          passed: res.passed,
          state: res.state,
          alpha_deg: res.alpha_deg,
          lever: res.lever,
          residual_mm: res.residual_mm,
          solved_e_mm: res.solved_e_mm,
          corrected: res.corrected,
          world_offset_mm: res.world_offset_mm,
          pre_rotated: res.pre_rotated,
        }
        if (res.passed) {
          this.notify(this.$t('homography.selfcheckPassedNotice'))
        } else {
          this.notify(this.$t('homography.selfcheckBlockedHint'), true)
        }
      } catch (e) {
        this.notify(String(e.message || e), true)
      } finally {
        this.selfcheckRunning = false
      }
    },
    // 相位推进后的自动接力（issue #734）：start 后首步 locate 自动归中定位；
    // locate 完成 → 扫点自动跑（每段出错中断后可从卡片按钮断点恢复）
    async continueAutoFlow() {
      if (this.cancelRequested) return
      if (this.phase === 'locate') await this.runLocateLoop()
      if (this.phase === 'sweep' && !this.cancelRequested) await this.runSweepLoop()
    },
    runLocateLoop() {
      // 归中定位（issue #734）：逐子阶段 confirm locate（移动+拍照+复检在后端串行完成）；
      // 系统级错误（未检测到色块/复检不收敛/可达性不过闸）中断循环，可点卡片按钮重试
      return (async () => {
        this.locating = true
        try {
          while (this.phase === 'locate' && !this.cancelRequested) {
            const res = await api.homographyStepConfirm('locate')
            this.applyStepResult(res)
            if (res.image_filename) {
              this.currentImageFilename = res.image_filename
              this.currentDetection = res.detection || null
              this.imageTimestamp = Date.now()
            }
          }
        } catch (e) {
          this.notify(String(e.message || e), true)
        } finally {
          this.locating = false
        }
      })()
    },
    onSweepContinue() {
      if (!this.cancelRequested) return this.runSweepLoop()
    },
    async onLocateResume() {
      // 接管续跑（#1872）：首帧照不到时到调试页强制接管点动找到块，再从这里
      // confirm 带 resume_at_current——从当前位姿重启粗定位（不回示教观察位），
      // 成功后接力自动归中循环
      this.message = ''
      try {
        const res = await api.homographyStepConfirm('locate', { resume_at_current: true })
        this.applyStepResult(res)
        if (res.image_filename) {
          this.currentImageFilename = res.image_filename
          this.currentDetection = res.detection || null
          this.imageTimestamp = Date.now()
        }
        await this.runLocateLoop()
      } catch (e) {
        this.notify(String(e.message || e), true)
      }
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
        this.selfcheckResult = null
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
      const color = displayHexByEn()[det.color] || '#ff0000'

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
/* 斜角自检结果框（issue #1863）：通过态浅绿、未通过阻断态浅红 */
.selfcheck-result {
  margin-top: 8px;
  padding: 10px;
  background: #f0fdf4;
  border: 1px solid #bbf7d0;
  border-radius: 6px;
  font-size: 13px;
}
.selfcheck-result.blocked {
  background: #fef2f2;
  border-color: #fecaca;
}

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
