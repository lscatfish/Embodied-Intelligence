// SPDX-License-Identifier: Apache-2.0
import { createI18n } from 'vue-i18n'
import zh from '../locales/zh.json'
import en from '../locales/en.json'

const messages = { zh, en }
const saved = localStorage.getItem('locale')
const locale = saved === 'en' ? 'en' : 'zh'

export const i18n = createI18n({
  legacy: false,
  locale,
  fallbackLocale: 'zh',
  messages,
})

export function setLocale(lang) {
  i18n.global.locale.value = lang
  localStorage.setItem('locale', lang)
}
