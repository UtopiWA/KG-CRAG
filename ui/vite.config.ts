import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vite'

const api = process.env.KG_CRAG_UI_API_BASE_URL ?? 'http://127.0.0.1:8000'
const upstream = { target: api, changeOrigin: false }
const proxy = { '/v1': upstream, '/health': upstream, '/ready': upstream }

export default defineConfig({
  plugins: [vue()],
  server: { host: '127.0.0.1', proxy },
})
