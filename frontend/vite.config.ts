import { defineConfig, loadEnv } from 'vite'
import vue from '@vitejs/plugin-vue'
import tailwindcss from '@tailwindcss/vite'
import { resolve } from 'path'

// https://vite.dev/config/
export default defineConfig(({ mode }) => {
  // 以空前缀加载全部变量，兼容 Docker/CI 直接注入的 VITE_* 环境变量。
  const env = loadEnv(mode, process.cwd(), '')
  const amapSecurityJsCode = env.VITE_AMAP_SECURITY_JS_CODE || ''

  const vuePlugin = vue()
  if (mode === 'test' && typeof vuePlugin.transform === 'function') {
    const originalTransform = vuePlugin.transform
    vuePlugin.transform = function (code, id, options) {
      return originalTransform.call(this, code, id, options ? { ...options, ssr: false } : options)
    }
  }

  return {
    test: { pool: 'threads' },
    plugins: [
      vuePlugin,
      tailwindcss(),
      {
        // Vite 的 %VAR% 替换在变量未定义时会保留占位符原文。
        // 高德安全密钥未配置时应注入空串，而不是 "%VITE_AMAP_SECURITY_JS_CODE%"。
        name: 'tripstar-inject-amap-security-code',
        transformIndexHtml(html: string) {
          return html.replaceAll('%VITE_AMAP_SECURITY_JS_CODE%', amapSecurityJsCode)
        },
      },
    ],
    resolve: {
      alias: {
        '@': resolve(__dirname, 'src')
      }
    },
    build: {
      rollupOptions: {
        output: {
          manualChunks(id: string) {
            if (!id.includes('node_modules')) return
            if (id.includes('echarts') || id.includes('zrender')) return 'echarts'
            if (id.includes('amap-jsapi-loader')) return 'maps'
          },
        },
      },
    },
    server: {
      port: 5173,
      proxy: {
        '/api': {
          target: 'http://localhost:8000',
          ws: true,
          changeOrigin: true
        }
      }
    }
  }
})
