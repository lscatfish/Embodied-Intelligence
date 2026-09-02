// SPDX-License-Identifier: Apache-2.0
export const makeTaskRecord = (overrides = {}) => ({
  record_id: 'record-1',
  sequence: 1,
  revision: 1,
  captured_at: '2026-08-10T10:00:00+08:00',
  image_url: '/api/images/task-1.jpg',
  stage: { code: 'task_card', label: '任务卡' },
  status: 'raw_only',
  backend: 'opencv',
  overlay_available: false,
  detection_count: 0,
  detections: [],
  notice: null,
  ...overrides,
})

export const makeTaskSession = (overrides = {}) => ({
  session_id: 'session-1',
  task_kind: 'task2',
  revision: 1,
  started_at: '2026-08-10T10:00:00+08:00',
  activity: {
    code: 'waiting',
    params: {},
    step: null,
    total: null,
    last_result: null,
    updated_at: '2026-08-10T10:00:00+08:00',
  },
  records: [makeTaskRecord()],
  ...overrides,
})
