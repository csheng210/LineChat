// AuthGateMiddleware.cs - 移植自 auth-plugin.js 中間件的非 vite 部分。
//   1) 敏感檔 (/auth.json /auth.secret /auth.example.json) 一律 404
//   2) /api* 與 /actions* 前綴: 未授權 -> 401 JSON (頁面不擋, 由前端 AuthGate 導向登入)
//   token 來源: linechat_session cookie(瀏覽器自動帶) / x-auth-token header / Bearer header
using LineChatWebNet.Web.Auth;

namespace LineChatWebNet.Web.Auth;

public sealed class AuthGateMiddleware
{
    private readonly RequestDelegate _next;
    private readonly AuthSecret _secret;

    public AuthGateMiddleware(RequestDelegate next, AuthSecret secret)
    {
        _next = next;
        _secret = secret;
    }

    public async Task Invoke(HttpContext ctx)
    {
        var path = ctx.Request.Path.Value ?? "";

        // 敏感檔案不經 web 提供 (對齊 auth-plugin)
        if (path == "/auth.json" || path == "/auth.secret" || path == "/auth.example.json")
        {
            ctx.Response.StatusCode = StatusCodes.Status404NotFound;
            return;
        }

        // 保護後端端點: /api 與 /actions 前綴, 未授權一律 401 (對齊 auth-plugin 的 startsWith 語意)
        if (path.StartsWith("/api", StringComparison.Ordinal) || path.StartsWith("/actions", StringComparison.Ordinal))
        {
            if (ResolveUser(ctx, _secret) == null)
            {
                ctx.Response.StatusCode = StatusCodes.Status401Unauthorized;
                ctx.Response.ContentType = "application/json; charset=utf-8";
                await ctx.Response.WriteAsync("{\"ok\":false,\"error\":\"unauthorized\"}");
                return;
            }
        }

        await _next(ctx);
    }

    public static string? ResolveUser(HttpContext ctx, AuthSecret secret)
    {
        string? token = null;
        if (ctx.Request.Cookies.TryGetValue(SessionTokens.CookieName, out var c) && !string.IsNullOrEmpty(c))
            token = c;
        if (string.IsNullOrEmpty(token))
        {
            var hdr = ctx.Request.Headers["x-auth-token"].FirstOrDefault();
            if (string.IsNullOrEmpty(hdr))
            {
                var auth = ctx.Request.Headers.Authorization.FirstOrDefault();
                if (!string.IsNullOrEmpty(auth) && auth.StartsWith("Bearer ", StringComparison.Ordinal))
                    hdr = auth[7..];
            }
            token = hdr;
        }
        return SessionTokens.ParseToken(token, secret.Key);
    }
}
