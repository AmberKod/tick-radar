import { createApp } from 'vue'
import { createPinia } from 'pinia'
import App from './app/App.vue'
import { router } from './app/router'
import './app/style.css'
import './shared/styles/business.css'
import './shared/styles/market.css'
import './shared/styles/terminal.css'

createApp(App).use(createPinia()).use(router).mount('#app')
