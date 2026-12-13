// 开发模式仍使用同源路径；部署时由 Caddy 或本地 FastAPI 提供静态资源。
import { defineConfig } from 'vite'

export default defineConfig({
  server: { strictPort: true, proxy: { '/api': 'http://127.0.0.1:8010' } },
})
