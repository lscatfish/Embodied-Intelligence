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
  eaiBoxDeployStatus: () => request('GET', '/eai_box/deploy-status'),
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
  // 任务二观测站位（issue #550）：主观察位 + 补充观察点子点位
  getObservationStations: () => request('GET', '/observation-stations'),
  addSubStation: (area) => request('POST', '/observation-stations/sub', { area }),
  removeSubStation: (name) => request('DELETE', `/observation-stations/sub/${name}`),
  calibDetect: (waypoint, color, layer = null, purpose = null) => request('POST', '/calibration/detect', { waypoint, color, layer, purpose }),
  placementCorrectionStatus: () => request('GET', '/placement-correction'),
  placementCorrectionSession: () => request('GET', '/placement-correction/session'),
  placementCorrectionSettings: (approachMarginMm) => request('PUT', '/placement-correction/settings', { approach_margin_mm: approachMarginMm }),
  placementCorrectionStart: (blockColor, trayColor, sceneConfirmed) => request('POST', '/placement-correction/session/start', {
    block_color: blockColor,
    tray_color: trayColor,
    scene_confirmed: sceneConfirmed,
  }),
  placementCorrectionJog: (axis, direction, translationStepMm, rotationStepDeg) => request('POST', '/placement-correction/session/jog', {
    axis,
    direction,
    translation_step_mm: translationStepMm,
    rotation_step_deg: rotationStepDeg,
  }),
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
  // 吸盘垂直度标定（issue #268/#254；#672 期 3 序列引擎形态）
  verticalityStatus: () => request('GET', '/verticality'),
  verticalitySession: () => request('GET', '/verticality/session'),
  verticalityStart: (sceneConfirmed) => request('POST', '/verticality/session/start', { scene_confirmed: sceneConfirmed }),
  verticalityJog: (axis, direction, rotationStepDeg) => request('POST', '/verticality/session/jog', {
    axis, direction, rotation_step_deg: rotationStepDeg,
  }),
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
  debugArmJog: (axis, dir, step) => request('POST', '/debug/arm/jog', { axis, dir, step }),
  debugArmGoto: (name) => request('POST', '/debug/arm/goto', { name }),
  debugArmSave: (name) => request('POST', '/debug/arm/save', { name }),
  debugArmGetLimits: () => request('GET', '/debug/arm/limits'),
  debugArmSetLimits: (data) => request('POST', '/debug/arm/limits', data),
  debugArmGotoPose: (data) => request('POST', '/debug/arm/goto_pose', data),
  debugArmCommand: (command) => request('POST', '/debug/arm/command', { command }),
  // 统一运动控制（issue #667 期 4a）：模块激活互斥与统一点动；
  // 带 module 的面板 jog 走统一点动，无 module 的旧用法仍走 /debug/arm/jog（4b/4c 切）
  motionActive: (options = {}) => request('GET', '/motion/active', null, options),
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
  // 九点标定（Homography，全局相机模型）
  homographyStatus: () => request('GET', '/calibration/homography/status'),
  homographySession: () => request('GET', '/calibration/homography/session'),
  homographyShapes: () => request('GET', '/calibration/homography/shapes'),
  homographyStart: ({ waypoint = 'target_area_obs', color = 'RED', gridStepMm = 40, gridStepYm = null, shape = 'grid3x3', force = false }) =>
    request('POST', '/calibration/homography/start', {
      waypoint,
      color,
      grid_step_mm: gridStepMm,
      grid_step_y_mm: gridStepYm,
      shape,
      force,
    }),
  // 通用序列步骤端点（issue #672 期 3）：payload 按步骤语义（tip {"side"}、sweep/review {"index"}）
  homographyStepPrepare: (stepId, payload = {}) =>
    request('POST', `/calibration/homography/step/${stepId}/prepare`, payload),
  homographyStepConfirm: (stepId, payload = {}) =>
    request('POST', `/calibration/homography/step/${stepId}/confirm`, payload),
  homographyStepSkip: (stepId) => request('POST', `/calibration/homography/step/${stepId}/skip`),
  homographyJog: (axis, direction, translationStepMm) =>
    request('POST', '/calibration/homography/jog', { axis, direction, translation_step_mm: translationStepMm }),
  homographyJogSteps: () => request('GET', '/calibration/homography/jog_steps'),
  homographyCancel: () => request('POST', '/calibration/homography/cancel'),
  homographyExclude: (index) => request('POST', '/calibration/homography/exclude', { index }),
  homographyDeleteModel: () => request('DELETE', '/calibration/homography/model'),
  // 平面标定（模块 2，issue #649；#672 期 3 序列引擎形态：slot 盘面步 → table 台面步）
  planeSession: () => request('GET', '/calibration/plane/session'),
  planeStart: ({ color = 'RED', gridStepMm = 40, shape = 'grid3x3', force = false }) =>
    request('POST', '/calibration/plane/start', {
      color,
      grid_step_mm: gridStepMm,
      shape,
      force,
    }),
  // 通用序列步骤端点（issue #672 期 3）：载荷按子动作语义（touch/capture/grid_sweep，
  // grid_sweep 可带 index；缺省载荷 = 阶段完成确认）
  planeStepPrepare: (stepId, payload = {}) =>
    request('POST', `/calibration/plane/step/${stepId}/prepare`, payload),
  planeStepConfirm: (stepId, payload = {}) =>
    request('POST', `/calibration/plane/step/${stepId}/confirm`, payload),
  planeStepSkip: (stepId) => request('POST', `/calibration/plane/step/${stepId}/skip`),
  planeJog: (axis, direction, translationStepMm) =>
    request('POST', '/calibration/plane/jog', { axis, direction, translation_step_mm: translationStepMm }),
  planeJogSteps: () => request('GET', '/calibration/plane/jog_steps'),
  planeCancel: () => request('POST', '/calibration/plane/cancel'),
  // 颜色标定（按观察位 HSV 档案）
  colorCalibCapture: (waypoint) => request('POST', '/calibration/color/capture', { waypoint }),
  colorCalibSample: (data) => request('POST', '/calibration/color/sample', data),
  colorCalibProfile: (waypoint) => request('GET', `/calibration/color/profile/${encodeURIComponent(waypoint)}`),
  colorCalibDeleteSample: (waypoint, color, index) => request('DELETE', '/calibration/color/sample', { waypoint, color, index }),
}
