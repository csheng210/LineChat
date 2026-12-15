# LineChatWebNet 迁移计划（ASP.NET Core 发送层）

> 状态：**Phase 0-4 完成，Kestrel 8210 并行验证中**（2026-12-15）
> 背景：2026-12-14 vite dev server 对外暴露遭 glob-eval RCE 扫描，token 被收走。
> 根因处置已完成（砍 port-forward + Tailscale + auth-plugin 滤波 + token rotation）。
> 本计划是 defense-in-depth：把发送层从 vite dev server 换成 Kestrel + 静态档 + YARP。

## 目标架构

```
LineChatWebNet/
├── LineChatWebNet.sln
├── src/LineChatWebNet.Web/          <- ASP.NET Core 主项目 (Kestrel, port 8200)
│   ├── Program.cs                    <- 静态文件 + SPA fallback + auth middleware + YARP
│   ├── appsettings.json              <- proxy targets / 凭证路径 / auth 文件路径
│   ├── Auth/SessionAuthMiddleware.cs <- 移植 auth-plugin.js 的 token 验证
│   ├── wwwroot/                      <- React build 产物 (gitignore)
│   └── ClientApp/                    <- React 源码 (从 LineChatWeb/src 迁入)
│       ├── src/ (17 个 jsx/js + assets)
│       ├── index.html, package.json, vite.config.js (仅 dev 用)
│       └── .env (VITE_VTP_MODELS 等)
└── build.ps1                          <- npm build -> 拷 dist 到 wwwroot -> dotnet publish
```

单项目 + ClientApp 子目录（经典 ASP.NET SPA 模式）：一个进程、一个 port、build 脚本串起来。

## 关键事实（2026-12-15 查）

1. 机器**没装 .NET SDK**（`dotnet` 不存在）— Phase 0 要装
2. React 代码只有一处吃 vite 变量：`ImageGen.jsx:32` 读 `VITE_VTP_MODELS`
   — vite build 会内联，**React 代码几乎零修改**
3. auth-plugin token 是简单 HMAC：`base64url(username.exp).base64url(HMAC-SHA256(payload, secret))`
   secret 存 `auth.secret`（hex 32B）、users 存 `auth.json`（皆 gitignore）、cookie 名 `linechat_session`、TTL 1 年
   — ASP.NET middleware 可**共用同一套文件**，登入态互通
4. 凭证：`LineChatWeb/certs/`（PEM：www.summer-blue.com_KEY.key + .cer + CA.cer，到期 2027-04-13，无 IP SAN）
5. 现有 proxy 表：/api->8201（无 rewrite）、/actions->8202（去前缀）、/comfy->8204（去前缀）、/flights-api->8205（去前缀）
6. 现有 proxy targets 读 .env：VITE_API_TARGET / VITE_ACTIONS_TARGET / VITE_COMFY_TARGET / VITE_FLIGHTS_TARGET

## Phase 0 — 环境准备（~15 分钟）

- 装 .NET SDK：`winget install Microsoft.DotNet.SDK.10`（10 LTS；或 8 LTS）
- 验证 `dotnet --version`；Node/npm 已有

## Phase 1 — 骨架（~30 分钟）

- `dotnet new sln` + `dotnet new web`（空模板）
- `dotnet add package Yarp.ReverseProxy`
- .gitignore：bin/obj/node_modules/wwwroot 产物

## Phase 2 — React 迁移（~1–2 小时）

- `LineChatWeb/src/*` + index.html + package.json + vite.config.js -> `ClientApp/`
- `.env` 的 VITE_VTP_MODELS 跟过去
- `npm ci && npm run build` 验证 dist 产出
- **决策点 A**：迁后 React 源码 truth = LineChatWebNet/ClientApp；LineChatWeb 原封留作 dev 沙箱

## Phase 3 — Kestrel 主机（~2–4 小时，核心）

Program.cs 四件事（顺序固定）：

1. **HTTPS 8200**：`X509Certificate2.CreateFromPemFile` 吃 PEM（cert+CA 合成）；
   启动印到期日，<30 天警告（对齐 vite 行为）
2. **Auth middleware**：移植 auth-plugin — 读同一 auth.json + auth.secret，验
   `linechat_session` cookie / `x-auth-token` / `Bearer`；未授权页面导 AuthGate、/api + /actions 回 401
3. **YARP 反向代理**（镜像 vite proxy 表，含 3 条 rewrite）
4. **静态文件 + SPA fallback**：`UseStaticFiles` + `MapFallbackToFile("index.html")`

敏感文件（auth.json/auth.secret/certs/.env）不在 wwwroot -> 天然不经 web 提供，
vite 的 fs.deny 清单自动满足。

**决策点 B**：运行身份 — 先 Administrator 跑通，之后可换低权限账号（本次事件 vite=Administrator 是放大器）。

## Phase 4 — Build pipeline（~1 小时）

- `build.ps1`：ClientApp npm build -> 拷 dist/* -> wwwroot/ -> `dotnet publish -c Release`
- 日常开发仍用 vite dev（HMR）；Kestrel 用于正式/手机存取

## Phase 5 — 切换与验证（~1–2 小时）

- 并行：Kestrel 先 listen **8210**，vite 8200 不动
- 验证清单：首页 200 / auth 登入登出 / 4 条 proxy 各打一次
  （/api/...、/actions/status、/flights-api/routes、/comfy/health）/
  手机 Tailscale https://100.90.6.72:8210 / 凭证到期警告
- 全绿 -> 停 vite、Kestrel 切 8200
- 回滚：LineChatWeb 未动，重开 vite 即回

## Phase 6 — 收尾

- LineChatWeb 的 reqlog-plugin / auth-plugin 滤波留作 dev 防护（无害）
- incident-20261214.md 补「架构收敛」结论

## 决策汇总（待拍板）

| # | 决策 | 建议 |
|---|---|---|
| A | React 源码 truth | LineChatWebNet/ClientApp（旧留沙箱） |
| B | 运行身份 | 先 Administrator，之后低权限账号 |
| C | 凭证 PEM vs PFX | PEM（CreateFromPemFile） |
| D | .NET 版本 | 10 LTS |
| E | 切换策略 | 8210 并行验证 -> 切 8200 |
| F | 服务化 | 先隐藏 console，之后包 Windows Service |

**总工时约一天**（可分天：Phase 0-2 一天、3-4 一天、5 收尾）。

## 为什么值得做（攻击面对比）

| 攻击面 | vite dev server 对外 | Kestrel + 静态档 |
|---|---|---|
| /@id/ transform + evalValue（本次 RCE） | 有 | 整类消失 |
| HMR websocket、fs bypass、glob eval | 有 | 没有 |
| 进程权限 | Administrator | 可低权限 |
| 安全基设 | 自写 auth-plugin | 现成 middleware/antiforgery/rate limit |
| 补丁节奏 | vite dev RCE 2025 连环出 | .NET 补丁快 |

注意：这是 defense-in-depth，不是补「对外暴露」的洞（已用 Tailscale + 砍 forward 修）；
自己 App 的 XSS / API auth 缺陷谁发送都一样。


## 進度記錄

### 2026-12-15 Phase 3（Kestrel 主機）+ Phase 4（build 管線）完成

**Phase 3 — Kestrel 8210 并行驗證全綠**
- 静态档 / SPA fallback / 敏感檔 404 ✓
- auth：login 對/錯密碼、cookie、x-auth-token header、logout、`/auth/me` ✓
- **session 互通**：8210 token 過 8200 auth-plugin、8200 token 過 8210 gate（共用 auth.secret）✓
- YARP 4 路由：/api（不 rewrite）、/actions、/comfy、/flights-api（PathRemovePrefix）✓
- gate：/api*、/actions* 未授權 401 JSON；/flights-api、/comfy 無 gate（parity）✓

**兩個踩到的坑（日後重踩備忘）**
1. **SChannel 不收 ephemeral 私鑰**：`CreateFromPem` 的 key 是純記憶體，Kestrel/SslStream 握手直接失敗
   （curl 只看到 "failed to receive handshake"，err log 空白）。Node/vite 用 OpenSSL 故無感。
   解法：PFX 往返 + `PersistKeySet` 持久化到 CurrentUser\My，並依指紋跨重啟重用（見 Program.cs `LoadPersistedCert`）。
2. **YARP 2.3 transform 設定格式**：鍵名是 `Transforms`（陣列），元素為平面物件
   `{ "PathRemovePrefix": "/actions" }`；不是 `Transform: { Path: "/{rest}" }`（會被 binder 默默忽略）。
   合法鍵：PathSet / PathPrefix / PathRemovePrefix / PathPattern（見 nupkg 內 ConfigurationSchema.json）。

**Phase 4 — build.ps1**
- `npm run build`（ClientApp）→ dist → 拷 wwwroot（保 .gitkeep）→ `dotnet publish -c Release` → `publish\`
- csproj 加 `Content Remove="ClientApp\**"`：React 原始碼（含 auth.json/secret 副本）不混入建置輸出
- publish 產物獨立冒煙測試（8211）：/ 、/flights-api/health 、/auth/me 全 200 ✓
- .gitignore 補 `publish/`

**下一步（Phase 5）**：手機 Tailscale 試 `https://100.90.6.72:8210` → 全綠後停 vite、Kestrel 切 8200。

### 2026-12-15 Phase 5 — 切换完成

- 手机 Tailscale `https://100.90.6.72:8210` 打开 OK（使用者确认）
- appsettings Port 8210 -> 8200，重跑 build.ps1 重新 publish
- 停 vite（含 12412/13900/15524/14852 四个相关进程）+ 停 8210 实例
- 启动 publish 产物：`LineChatWebNet\publish\LineChatWebNet.Web.exe`（隐藏 console，log -> `LineChatWebNet\kestrel-8200.*.log`）
- 8200 验证全绿：首页/SPA fallback/auth.json 404/匿名 401/登入/cookie 打 /api /actions + 无 gate /comfy /flights-api 全 200
- err log 0 bytes、无 vite 残留
- **回滚方法**：杀 Kestrel（8200 的 PID）后重开 vite 即可
  `Start-Process cmd.exe -ArgumentList '/c','node node_modules\vite\bin\vite.js --port 8200 --strictPort >> vite-dev.out.log 2>> vite-dev.err.log' -WorkingDirectory ...\LineChatWeb -WindowStyle Hidden`
- LineChatWeb 原封不动留作 dev 沙箱（决策 A）；日常改 React 源码在 ClientApp/，`build.ps1` 后重启 exe 即生效
