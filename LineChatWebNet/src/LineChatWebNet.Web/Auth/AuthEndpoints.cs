// AuthEndpoints.cs - 移植自 auth-plugin.js 的 /auth/* 端點。
//   POST /auth/login            帳密 -> session cookie + token
//   POST /auth/logout           清 cookie
//   POST /auth/change-password  本人舊密碼驗證後寫回 auth.json + 重發 token
//   GET  /auth/me               查詢授權狀態
using System.Text.Json;

namespace LineChatWebNet.Web.Auth;

public record LoginReq(string? Username, string? Password);
public record ChangePwdReq(string? Username, string? OldPassword, string? NewPassword);

public static class AuthEndpoints
{
    public static void MapAuthEndpoints(this WebApplication app)
    {
        var secret = app.Services.GetRequiredService<AuthSecret>();
        var users = app.Services.GetRequiredService<UserStore>();

        static void SetSession(HttpResponse res, string token)
        {
            res.Cookies.Append(SessionTokens.CookieName, token, new CookieOptions
            {
                HttpOnly = true,
                SameSite = SameSiteMode.Lax,
                Path = "/",
                MaxAge = TimeSpan.FromMilliseconds(SessionTokens.TtlMs),
            });
        }

        app.MapPost("/auth/login", async (HttpContext ctx) =>
        {
            LoginReq? req = null;
            try { req = await ctx.Request.ReadFromJsonAsync<LoginReq>(); } catch { /* 空 body */ }
            var username = req?.Username ?? "";
            var password = req?.Password ?? "";
            if (users.Verify(username, password))
            {
                var token = SessionTokens.MakeToken(username, secret.Key);
                SetSession(ctx.Response, token);
                return Results.Json(new { ok = true, user = username, token });
            }
            return Results.Json(new { ok = false, error = "帳號或密碼錯誤" }, statusCode: 401);
        });

        app.MapPost("/auth/logout", (HttpContext ctx) =>
        {
            ctx.Response.Cookies.Delete(SessionTokens.CookieName, new CookieOptions { Path = "/" });
            return Results.Json(new { ok = true });
        });

        app.MapPost("/auth/change-password", async (HttpContext ctx) =>
        {
            var authedUser = AuthGateMiddleware.ResolveUser(ctx, secret);
            if (authedUser == null)
                return Results.Json(new { ok = false, error = "unauthorized" }, statusCode: 401);

            ChangePwdReq? req = null;
            try { req = await ctx.Request.ReadFromJsonAsync<ChangePwdReq>(); } catch { }
            var username = req?.Username ?? "";
            var oldPassword = req?.OldPassword ?? "";
            var newPassword = req?.NewPassword ?? "";

            if (username != authedUser)
                return Results.Json(new { ok = false, error = "僅可更改自己的密碼" }, statusCode: 403);
            if (newPassword.Length < 4)
                return Results.Json(new { ok = false, error = "新密碼至少 4 字元" }, statusCode: 400);
            var user = users.Find(username);
            if (user == null)
                return Results.Json(new { ok = false, error = "帳號不存在" }, statusCode: 404);
            if (!users.Verify(username, oldPassword))
                return Results.Json(new { ok = false, error = "舊密碼錯誤" }, statusCode: 401);

            user.Password = newPassword;
            try { users.Save(); }
            catch { return Results.Json(new { ok = false, error = "無法寫入帳密檔" }, statusCode: 500); }

            // 密碼已變, 重發有效 token(簽章不變, 僅刷新到期時間)
            var token = SessionTokens.MakeToken(username, secret.Key);
            SetSession(ctx.Response, token);
            return Results.Json(new { ok = true, user = username, token });
        });

        app.MapGet("/auth/me", (HttpContext ctx) =>
        {
            var user = AuthGateMiddleware.ResolveUser(ctx, secret);
            return Results.Json(new { authed = user != null, user });
        });
    }
}
