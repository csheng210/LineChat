// reqlog-plugin.mjs - 安全監控: 記錄所有到達 dev server 的請求(method/url/UA/Host/来源 IP)
// 供事件調查與攻擊監控; log 檔 vite-reqlog.log 已被 .gitignore 忽略(*.log), 不入庫。
import fs from 'node:fs'
export function reqLogPlugin() {
  return {
    name: 'reqlog',
    configureServer(server) {
      server.middlewares.use((req, res, next) => {
        try {
          fs.appendFileSync('vite-reqlog.log',
            `${new Date().toISOString()} ${req.method} ${String(req.url).slice(0, 300)} UA=${String(req.headers['user-agent'] || '').slice(0, 90)} Host=${req.headers.host || ''} from=${req.socket.remoteAddress || ''}\n`)
        } catch { /* ignore */ }
        next()
      })
    },
  }
}
