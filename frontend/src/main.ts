import { createApp } from 'vue'
import { createRouter, createWebHistory } from 'vue-router'
import { createPinia } from 'pinia'
import './styles/main.css'
import App from './App.vue'
import { i18n } from './i18n'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    {
      path: '/',
      name: 'Home',
      component: () => import('./views/PlannerHomeView.vue')
    },
    {
      path: '/knowledge',
      name: 'Knowledge',
      component: () => import('./views/KnowledgeView.vue')
    },
    {
      path: '/result',
      name: 'Result',
      component: () => import('./views/TripWorkbenchView.vue')
    }
  ]
})

const app = createApp(App)

app.use(createPinia())
app.use(router)
app.use(i18n)

app.mount('#app')

