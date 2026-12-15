import react from '@vitejs/plugin-react'
import { authPlugin } from './auth-plugin.js'
import { reqLogPlugin } from './reqlog-plugin.mjs'
import { defineConfig, loadEnv } from 'vite'
import fs from 'node:fs'
import { X509Certificate } from 'node:crypto'

// https://vite.dev/config/
// proxy target 由 .env 讀取(VITE_API_TARGET / VITE_ACTIONS_TARGET / VITE_COMFY_TARGET), 未設則沿用預設本機端點。
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '')
  const apiTarget = env.VITE_API_TARGET || 'http://127.0.0.1:8201'
  const actionsTarget = env.VITE_ACTIONS_TARGET || 'http://127.0.0.1:8202'
  const comfyTarget = env.VITE_COMFY_TARGET || 'http://127.0.0.1:8204'
  const flightsTarget = env.VITE_FLIGHTS_TARGET || 'http://127.0.0.1:8205'
  // 外部網域存取: VITE_DEV_ALLOWED_HOSTS 逗號分隔(例: a.example.com,b.example.com); 設 true 允許全部(不建議)。
  const allowedHostsRaw = (env.VITE_DEV_ALLOWED_HOSTS || '').trim()
  const allowedHosts = allowedHostsRaw === 'true' ? true : allowedHostsRaw ? allowedHostsRaw.split(',').map((h) => h.trim()).filter(Boolean) : undefined

  // HTTPS: VITE_DEV_HTTPS=true 且憑證檔存在時啟用 TLS(憑證路徑由 .env 讀取, 指到機器本地憑證目錄, 不入庫)。
  const httpsEnabled = String(env.VITE_DEV_HTTPS || '').trim().toLowerCase() === 'true'
  const httpsKeyPath = String(env.VITE_DEV_HTTPS_KEY || '').trim()
  const httpsCertPath = String(env.VITE_DEV_HTTPS_CERT || '').trim()
  let https
  if (httpsEnabled && httpsKeyPath && httpsCertPath) {
    try {
      https = { key: fs.readFileSync(httpsKeyPath), cert: fs.readFileSync(httpsCertPath) }
      const httpsCaPath = String(env.VITE_DEV_HTTPS_CA || '').trim()
      if (httpsCaPath && fs.existsSync(httpsCaPath)) https.ca = fs.readFileSync(httpsCaPath)
      // 開機時檢查憑證效期; 剩 30 天以內警告, 避免過期憑證默默失效。
      const x = new X509Certificate(https.cert)
      const daysLeft = Math.floor((new Date(x.validTo).getTime() - Date.now()) / 86400000)
      console.log(`[vite] HTTPS 憑證到期日: ${x.validTo} (剩 ${daysLeft} 天)`)
      if (daysLeft < 30) console.warn('[vite] ⚠ HTTPS 憑證剩 ${daysLeft} 天到期, 請更新憑證!')
    } catch (e) {
      console.warn('[vite] HTTPS 憑證讀取失敗, 改用 HTTP:', e.message)
    }
  }

  return {
    plugins: [react(), authPlugin(), reqLogPlugin()],
    server: {
      // dev server 監聽位址由 .env 讀取(VITE_DEV_HOST / VITE_DEV_PORT), 未設則用 Vite 預設
      host: env.VITE_DEV_HOST || "127.0.0.1",
      port: Number(env.VITE_DEV_PORT) || 8200,
      // 敏感設定檔不經 dev server 提供
      fs: {
        deny: ['.env', '.env.*', '*.{crt,pem}', '**/*.key', '**/*.cer', 'certs/**', '**/auth.json', '**/auth.secret', '**/auth.example.json'],
      },
      // 排除輸出媒體檔的檔案監聽: Windows 上 mp4/音訊常被佔用, chokidar watch 到會拋 EBUSY 讓 dev server 崩潰。
      // 這些是生圖/生影片的輸出, 非原始碼, HMR 不需要監聽。
      watch: {
        ignored: [
          '**/Resources/**',
          '**/*.mp4',
          '**/*.mov',
          '**/*.webm',
          '**/*.avi',
          '**/*.mkv',
          '**/*.mp3',
          '**/*.wav',
          '**/*.m4a',
        ],
      },
      // 用外部網域(非 localhost)存取 dev server 時需放行該 Host; 未設則沿用 Vite 預設(僅 localhost)。
      ...(allowedHosts ? { allowedHosts } : {}),
      ...(https ? { https } : {}),
      proxy: {
        // 讀: /api/* -> 後端 LineChatAPI (Python, 讀 chat_history JSON)
        '/api': {
          target: apiTarget,
          changeOrigin: true,
        },
        // 動作: /actions/* -> 後端 LineChatActions (Node + Playwright, 送訊息等)
        // 去掉 /actions 前綴後轉給服務(其路由為 /send, /health, /status)。
        '/actions': {
          target: actionsTarget,
          changeOrigin: true,
          rewrite: (p) => p.replace(/^\/actions/, ''),
        },
        // 生圖: /comfy/* -> ComfyAPI (FastAPI, 包裝 ComfyUI 生圖腳本)
        // 去掉 /comfy 前綴後轉給服務(其路由為 /text2img, /image1/edit, /image2/edit, /health)。
        '/comfy': {
          target: comfyTarget,
          changeOrigin: true,
          rewrite: (p) => p.replace(/^\/comfy/, ''),
        },
        // 航班: /flights-api/* -> FlyTicketAPI (Node, 立榮/華信航班空位)
        '/flights-api': {
          target: flightsTarget,
          changeOrigin: true,
          rewrite: (p) => p.replace(/^\/flights-api/, ''),
        },
      },
    },
    preview: {
      host: env.VITE_DEV_HOST || "127.0.0.1",
      port: Number(env.VITE_PREVIEW_PORT) || 8203,
      ...(allowedHosts ? { allowedHosts } : {}),
      ...(https ? { https } : {}),
      proxy: {
        '/api': { target: apiTarget, changeOrigin: true },
        '/actions': { target: actionsTarget, changeOrigin: true, rewrite: (p) => p.replace(/^\/actions/, '') },
        '/comfy': { target: comfyTarget, changeOrigin: true, rewrite: (p) => p.replace(/^\/comfy/, '') },
        '/flights-api': { target: flightsTarget, changeOrigin: true, rewrite: (p) => p.replace(/^\/flights-api/, '') },
      },
    },
  }
})