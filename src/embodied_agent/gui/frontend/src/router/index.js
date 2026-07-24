import { createRouter, createWebHashHistory } from 'vue-router'
import HomeView from '../views/HomeView.vue'
import LogsView from '../views/LogsView.vue'

const routes = [
  { path: '/', component: HomeView },
  { path: '/logs', component: LogsView },
]

export const router = createRouter({
  history: createWebHashHistory(),
  routes,
})
