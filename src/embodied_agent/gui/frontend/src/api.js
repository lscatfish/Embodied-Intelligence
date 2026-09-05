// SPDX-License-Identifier: Apache-2.0
const BASE = '/api'

async function request(method, path, body = null, { signal = null, timeoutMs = null } = {}) {
  const opts = { method, headers: { 'Content-Type': 'application/json' } }
  if (body) opts.body = JSON.stringify(body)
  let timeoutId = null
  let requestController = null
  let abortHandler = null
  if (signal || timeoutMs != null) {
    requestController = new AbortController()
    abortHandler = () => requestController.abort()
    if (signal) {
      if (signal.aborted) abortHandler()
      else signal.addEventListener('abort', abortHandler, { once: true })
    }
    if (timeoutMs != null) timeoutId = setTimeout(abortHandler, timeoutMs)
    opts.signal = requestController.signal
  }
  try {
    const res = await fetch(`${BASE}${path}`, opts)
    const text = await res.text()
    let data
    try { data = JSON.parse(text) } catch { data = { detail: text } }
    if (!res.ok) {
      // detail 可能是结构化对象（如标定未就绪的 reason/waypoint），保留给调用方判断
      const msg = typeof data.detail === 'object' && data.detail !== null
        ? (data.detail.message || JSON.stringify(data.detail))
        : (data.detail || `HTTP ${res.status}`)
      const err = new Error(msg)
      err.status = res.status
      err.detail = data.detail
      throw err
    }
    return data
  } finally {
    if (timeoutId !== null) clearTimeout(timeoutId)
    if (signal && abortHandler) signal.removeEventListener('abort', abortHandler)
  }
}

export const api = {
  getConfig: () => request('GET', '/config'),
  updateConfig: (data) => request('POST', '/config', { data }),
  getWaypoints: () => request('GET', '/waypoints'),
  captureWaypoint: (name, note) => request('POST', '/waypoints/capture', { name, note }),
  createWaypoint: (name, note) => request('POST', '/waypoints/create', { name, note }),
  gotoWaypoint: (name) => request('POST', '/waypoints/goto', { name }),
  deleteWaypoint: (name) => request('DELETE', `/waypoints/${name}`),
  // 内设点位清除示教坐标（issue #550）：不可删但可清后重示教
  clearWaypoint: (name) => request('POST', '/waypoints/clear', { name }),
  updateWaypointNote: (name, note) => request('POST', '/waypoints/note', { name, note }),
  pinWaypoint: (name, pinned) => request('POST', '/waypoints/pin', { name, pinned }),
  textCommand: (text) => request('POST', '/text_command', { text }),
  abortTask: () => request('POST', '/task/abort'),
  precheck: () => request('POST', '/precheck'),
  getServiceStatus: (options = {}) => request('GET', '/service_status', null, options),
  getMotionConfiguration: () => request('GET', '/motion/configuration'),
  updateMotionConfiguration: (expectedRevision, assignments, confirmations = []) => request('PUT', '/motion/configuration', {
    expected_revision: expectedRevision,
    assignments,
    confirmations,
  }),
  getMotionProfiles: () => request('GET', '/motion/profiles'),
  getImages: () => request('GET', '/images'),
  getTaskImagePreview: () => request('GET', '/task-image-preview'),
  cameraSnapshot: () => request('POST', '/camera/snapshot'),
  health: () => request('GET', '/health'),
  eaiBoxTest: (ip, user, password) => request('POST', '/eai_box/test', { ip, user, password }),
  eaiBoxDeploy: (ip, user, password, pkg = 'bridge', forceModels = false) => request('POST', '/eai_box/deploy', { ip, user, password, package: pkg, force_models: forceModels }),
  eaiBoxDeployStatus: (options = {}) => request('GET', '/eai_box/deploy-status', null, options),
  eaiBoxStart: (ip, user, password, pkg = 'bridge') => request('POST', '/eai_box/start', { ip, user, password, package: pkg }),
  eaiBoxStop: (ip, user, password, pkg = 'bridge') => request('POST', '/eai_box/stop', { ip, user, password, package: pkg }),
  eaiBoxStatus: (ip, user, password, pkg = 'bridge') => request('POST', '/eai_box/status', { ip, user, password, package: pkg }),
  getEaiBoxEnv: () => request('GET', '/eai_box/env'),
  getSpeechBoxEnv: () => request('GET', '/eai_box/speech_env'),
  updateSpeechBoxEnv: (data) => request('POST', '/eai_box/speech_env', { data }),
  updateEaiBoxEnv: (data) => request('POST', '/eai_box/env', { data }),
  getHostIps: () => request('GET', '/host/ips'),
  speechStatus: () => request('GET', '/speech/status'),
  speechStart: () => request('POST', '/speech/start'),
  speechStop: () => request('POST', '/speech/stop'),
  getSpeechEnv: () => request('GET', '/speech/env'),
  getInferenceLocation: () => request('GET', '/speech/inference-location'),
  updateInferenceLocation: (location, boxIp) => request('POST', '/speech/inference-location', { location, box_ip: boxIp }),
  updateSpeechEnv: (wakeupEngine) => request('POST', '/speech/env', { wakeup_engine: wakeupEngine }),
  getLogFiles: (source) => request('GET', '/logs/files' + (source ? '?source=' + encodeURIComponent(source) : '')),
  readLogTail: (source, file, tail) => request('GET', '/logs/read?source=' + encodeURIComponent(source) + (file ? '&file=' + encodeURIComponent(file) : '') + '&tail=' + (tail || 500)),
  readLogBefore: (source, file, beforeTime, limit) => request('GET', '/logs/read_before?source=' + encodeURIComponent(source) + '&file=' + encodeURIComponent(file) + '&before_time=' + encodeURIComponent(beforeTime) + '&limit=' + (limit || 500)),
  getZones: () => request('GET', '/zones'),
  saveZone: (key) => request('POST', '/zones/save', { key }),
  gotoZone: (key) => request('POST', '/zones/goto', { key }),
  // 任务二观察点（issue #1333 sites 口径）：主观察位 + 补充观察位子点位
  getObservationSites: () => request('GET', '/observation-sites'),
  addSubSite: (siteId) => request('POST', '/observation-sites/sub', { site_id: siteId }),
  removeSubSite: (name) => request('DELETE', `/observation-sites/sub/${name}`),
  // 人工高度档案（issue #1364 手填入口）：九色 mm 数值读写，PUT 必传完整九色
  getAssemblyHeights: () => request('GET', '/assembly/heights'),
  updateAssemblyHeights: (expectedRevision, heightsMm) => request('PUT', '/assembly/heights', {
    expected_revision: expectedRevision,
    heights_mm: heightsMm,
  }),
  // 静态托盘构型档案受控建档（issue #1401）：仅调试阶段，commit 产生新 revision
  // 不覆盖旧档案；字段名以后端 api/tray_profile.py Pydantic 模型为准
  getTrayProfile: (options = {}) => request('GET', '/tray-profile', null, options),
  trayProfileStart: () => request('POST', '/tray-profile/session/start'),
  trayProfileCapture: (waypoint) => request('POST', '/tray-profile/session/capture', { waypoint }),
  trayProfileCommit: (modelId) => request('POST', '/tray-profile/session/commit', { model_id: modelId }),
  trayProfileCancel: () => request('POST', '/tray-profile/session/cancel'),
  placementCorrectionStatus: (options = {}) => request('GET', '/placement-correction', null, options),
  placementCorrectionSession: (options = {}) => request('GET', '/placement-correction/session', null, options),
  placementCorrectionSettings: (approachMarginMm) => request('PUT', '/placement-correction/settings', { approach_margin_mm: approachMarginMm }),
  placementCorrectionStart: (blockColor, trayColor, sceneConfirmed) => request('POST', '/placement-correction/session/start', {
    block_color: blockColor,
    tray_color: trayColor,
    scene_confirmed: sceneConfirmed,
  }),
  // 旧 session/jog 旁路封装已删（issue #667 期 4c）：manual 步点动走统一端点 motionJog
  // 通用序列步骤端点（issue #672 期 3）：manual 步无载荷 confirm 即落样本完成
  placementCorrectionStepPrepare: (stepId, payload = {}) =>
    request('POST', `/placement-correction/session/step/${stepId}/prepare`, payload),
  placementCorrectionStepConfirm: (stepId, payload = {}) =>
    request('POST', `/placement-correction/session/step/${stepId}/confirm`, payload),
  placementCorrectionStepSkip: (stepId) => request('POST', `/placement-correction/session/step/${stepId}/skip`),
  placementCorrectionCancel: () => request('POST', '/placement-correction/session/cancel'),
  placementCorrectionContinue: () => request('POST', '/placement-correction/session/continue'),
  placementCorrectionEnd: (recoveryConfirmed = false) => request('POST', '/placement-correction/session/end', { recovery_confirmed: recoveryConfirmed }),
  placementCorrectionActivate: (id, active) => request('POST', `/placement-correction/samples/${id}/activation`, { active }),
  placementCorrectionDelete: (id) => request('DELETE', `/placement-correction/samples/${id}?confirmed=true`),
  // 放置自动补偿校正（issue #265）
  placementCompensationStatus: (options = {}) => request('GET', '/placement-compensation', null, options),
  placementCompensationPrecheck: (options = {}) => request('GET', '/placement-compensation/precheck', null, options),
  placementCompensationStart: (mode, rounds, blockColors = null, trayColors = null) => request('POST', '/placement-compensation/session/start', {
    mode, rounds, block_colors: blockColors, tray_colors: trayColors,
  }),
  placementCompensationConfirmReset: () => request('POST', '/placement-compensation/session/confirm-reset'),
  placementCompensationCancel: () => request('POST', '/placement-compensation/session/cancel'),
  placementCompensationResolveRecovery: () => request('POST', '/placement-compensation/session/resolve-recovery'),
  placementCompensationDismiss: () => request('POST', '/placement-compensation/session/dismiss'),
  // flags: { xy_active?, yaw_active? }（issue #272 通道级启停；v6 起单层共享 yaw，ADR 0013）
  placementCompensationLayers: (flags) => request('PUT', '/placement-compensation/layers', flags),
  placementCompensationResetExperience: () => request('POST', '/placement-compensation/experience/reset'),
  // 吸盘工具标定（issue #735：杯尖偏心双触从相机标定序列拆出为独立模块；单步 tip 序列）
  toolStatus: (options = {}) => request('GET', '/tool', null, options),
  toolSession: (options = {}) => request('GET', '/tool/session', null, options),
  toolStart: (waypoint = 'target_area_obs') => request('POST', '/tool/session/start', { waypoint }),
  // 通用序列步骤端点（issue #672 期 3）：tip 双触 prepare/confirm 带 {"side": "pos"|"neg"}，
  // confirm 双触齐自动完成落盘发布；skip 无载荷即显式置零发布
  toolStepPrepare: (stepId, payload = {}) =>
    request('POST', `/tool/session/step/${stepId}/prepare`, payload),
  toolStepConfirm: (stepId, payload = {}) =>
    request('POST', `/tool/session/step/${stepId}/confirm`, payload),
  toolStepSkip: (stepId) => request('POST', `/tool/session/step/${stepId}/skip`),
  // 会话点动走统一端点 motionJog {module: "tool"}（仅平移，z 向贴合修正）
  toolDeleteEccentricity: () => request('DELETE', '/tool/eccentricity?confirmed=true'),
  toolCancel: () => request('POST', '/tool/session/cancel'),
  toolEnd: () => request('POST', '/tool/session/end'),
  // 吸盘垂直度标定（issue #268/#254；#672 期 3 序列引擎形态）
  verticalityStatus: (options = {}) => request('GET', '/verticality', null, options),
  verticalitySession: (options = {}) => request('GET', '/verticality/session', null, options),
  verticalityStart: (sceneConfirmed) => request('POST', '/verticality/session/start', { scene_confirmed: sceneConfirmed }),
  // 旧 session/jog 旁路封装已删（issue #667 期 4c）：jogging 步点动走统一端点 motionJog
  // 通用序列步骤端点（issue #672 期 3）：jogging 步无载荷 confirm 即解算落盘
  verticalityStepPrepare: (stepId, payload = {}) =>
    request('POST', `/verticality/session/step/${stepId}/prepare`, payload),
  verticalityStepConfirm: (stepId, payload = {}) =>
    request('POST', `/verticality/session/step/${stepId}/confirm`, payload),
  verticalityStepSkip: (stepId) => request('POST', `/verticality/session/step/${stepId}/skip`),
  verticalityDeleteCorrection: () => request('DELETE', '/verticality/correction?confirmed=true'),
  verticalityCancel: () => request('POST', '/verticality/session/cancel'),
  verticalityEnd: () => request('POST', '/verticality/session/end'),
  verticalityResolveRecovery: () => request('POST', '/verticality/session/resolve-recovery'),
  // 机械臂手动调试（issue #67）
  debugArmPose: (options = {}) => request('GET', '/debug/arm/pose', null, options),
  debugArmStatus: (options = {}) => request('GET', '/debug/arm/status', null, options),
  debugArmGoto: (name) => request('POST', '/debug/arm/goto', { name }),
  debugArmSave: (name) => request('POST', '/debug/arm/save', { name }),
  debugArmGetLimits: () => request('GET', '/debug/arm/limits'),
  debugArmSetLimits: (data) => request('POST', '/debug/arm/limits', data),
  debugArmGotoPose: (data) => request('POST', '/debug/arm/goto_pose', data),
  debugArmCommand: (command) => request('POST', '/debug/arm/command', { command }),
  // 统一运动控制（issue #667 期 4 终态）：模块激活互斥与统一点动——全部面板
  // （debug 页 + 各会话页）带 module 走统一点动；旧 /debug/arm/jog 已删（4c）
  // holder = 轮询者模块 ID（心跳带身份，issue #667 期 4c 评审修复）：仅轮询者
  // = debug 且 debug 为当前持有者时后端续租；其他模块轮询只读不续
  motionActive: (holder, options = {}) =>
    request('GET', `/motion/active?holder=${encodeURIComponent(holder)}`, null, options),
  // 离散步长档位表（issue #704 单源）：后端 *_STEPS_* 常量唯一事实来源，
  // 面板步长下拉经此获取（改档不再双端同步）
  motionStepOptions: () => request('GET', '/motion/step-options'),
  motionActivate: (module, force = false) => request('POST', '/motion/activate', { module, force }),
  motionDeactivate: (module) => request('POST', '/motion/deactivate', { module }),
  motionJog: (module, axis, direction, translationStepMm, rotationStepDeg) =>
    request('POST', '/motion/jog', {
      module,
      axis,
      direction,
      translation_step_mm: translationStepMm,
      rotation_step_deg: rotationStepDeg,
    }),
  // 九点标定（Homography，全局相机模型）；gridStepMm=null = 步长自动反算铺满视野（issue #734）
  homographyStatus: () => request('GET', '/calibration/homography/status'),
  homographySession: () => request('GET', '/calibration/homography/session'),
  homographyShapes: () => request('GET', '/calibration/homography/shapes'),
  homographyStart: ({ waypoint = 'target_area_obs', color = 'RED', gridStepMm = null, gridStepYm = null, shape = 'grid3x3', force = false }) =>
    request('POST', '/calibration/homography/start', {
      waypoint,
      color,
      grid_step_mm: gridStepMm,
      grid_step_y_mm: gridStepYm,
      shape,
      force,
    }),
  // 通用序列步骤端点（issue #672 期 3；#734 序列 = tip/locate/sweep/review）：
  // payload 按步骤语义（tip {"side"}、sweep/review {"index"}、locate 无载荷）
  homographyStepPrepare: (stepId, payload = {}) =>
    request('POST', `/calibration/homography/step/${stepId}/prepare`, payload),
  homographyStepConfirm: (stepId, payload = {}) =>
    request('POST', `/calibration/homography/step/${stepId}/confirm`, payload),
  homographyStepSkip: (stepId) => request('POST', `/calibration/homography/step/${stepId}/skip`),
  // 旧会话内 jog 封装（homographyJog/homographyJogSteps）已随内嵌 jog 排退役删除
  // （issue #667 期 4b：jog 走统一端点 motionJog；后端旁路端点保留至 4c 删除）
  homographyCancel: () => request('POST', '/calibration/homography/cancel'),
  homographyExclude: (index) => request('POST', '/calibration/homography/exclude', { index }),
  homographyDeleteModel: () => request('DELETE', '/calibration/homography/model'),
  // 平面标定（模块 2，issue #649；#672 期 3 序列引擎形态：slot 盘面步 → table 台面步）
  planeSession: () => request('GET', '/calibration/plane/session'),
  planeStart: ({ force = false }) =>
    request('POST', '/calibration/plane/start', {
      force,
    }),
  // 通用序列步骤端点（issue #672 期 3）：载荷按子动作语义（touch/capture/grid_sweep，
  // grid_sweep 可带 index；缺省载荷 = 阶段完成确认）
  planeStepPrepare: (stepId, payload = {}) =>
    request('POST', `/calibration/plane/step/${stepId}/prepare`, payload),
  planeStepConfirm: (stepId, payload = {}) =>
    request('POST', `/calibration/plane/step/${stepId}/confirm`, payload),
  planeStepSkip: (stepId) => request('POST', `/calibration/plane/step/${stepId}/skip`),
  // 旧会话内 jog 封装（planeJog/planeJogSteps）已随内嵌 jog 排退役删除
  // （issue #667 期 4b：jog 走统一端点 motionJog；后端旁路端点保留至 4c 删除）
  planeCancel: () => request('POST', '/calibration/plane/cancel'),
  // 颜色标定（按观察位 HSV 档案）
  colorCalibCapture: (waypoint) => request('POST', '/calibration/color/capture', { waypoint }),
  colorCalibSample: (data) => request('POST', '/calibration/color/sample', data),
  colorCalibProfile: (waypoint) => request('GET', `/calibration/color/profile/${encodeURIComponent(waypoint)}`),
  colorCalibDeleteSample: (waypoint, color, index) => request('DELETE', '/calibration/color/sample', { waypoint, color, index }),
}
