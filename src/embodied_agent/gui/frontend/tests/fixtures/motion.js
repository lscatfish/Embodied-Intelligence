// SPDX-License-Identifier: Apache-2.0
const PROFILES = ['VERY_SLOW', 'SLOW', 'MEDIUM', 'FAST', 'VERY_FAST']

export const makeMotionConfiguration = (overrides = {}) => ({
  revision: 7,
  profiles: PROFILES,
  assignments: {
    approach_source: 'SLOW',
    release_block: 'MEDIUM',
  },
  actions: [
    {
      id: 'approach_source',
      flow: 'pick',
      label: '接近物块',
      default_profile: 'SLOW',
      recommended_max: 'SLOW',
      risk_level: 'high',
      over_recommended: false,
      override_confirmed: false,
    },
    {
      id: 'release_block',
      flow: 'place',
      label: '释放物块',
      default_profile: 'MEDIUM',
      recommended_max: 'MEDIUM',
      risk_level: 'medium',
      over_recommended: false,
      override_confirmed: false,
    },
  ],
  ...overrides,
})
