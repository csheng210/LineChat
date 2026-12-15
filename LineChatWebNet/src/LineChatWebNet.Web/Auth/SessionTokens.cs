// SessionTokens.cs - 移植自 LineChatWeb/auth-plugin.js 的 token 簽章/驗證。
//   格式: base64url(username.exp) + "." + base64url(HMAC-SHA256(payload, secret))
//   與 Node 版互通: 同一份 auth.secret 簽出的 token 兩邊都認。
using System.Security.Cryptography;
using System.Text;

namespace LineChatWebNet.Web.Auth;

public static class SessionTokens
{
    public const string CookieName = "linechat_session";
    public const long TtlMs = 1000L * 60 * 60 * 24 * 365; // 一年(對齊 auth-plugin)

    public static string MakeToken(string username, byte[] secret)
    {
        var exp = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() + TtlMs;
        var payload = username + "." + exp;
        return Base64Url(Encoding.UTF8.GetBytes(payload)) + "." + Sign(payload, secret);
    }

    public static string? ParseToken(string? token, byte[] secret)
    {
        if (string.IsNullOrEmpty(token)) return null;
        var dot = token.LastIndexOf('.');
        if (dot < 0) return null;
        var b64 = token[..dot];
        var sig = token[(dot + 1)..];
        string payload;
        try
        {
            var s = b64.Replace('-', '+').Replace('_', '/');
            switch (s.Length % 4)
            {
                case 2: s += "=="; break;
                case 3: s += "="; break;
            }
            payload = Encoding.UTF8.GetString(Convert.FromBase64String(s));
        }
        catch { return null; }

        var expected = Sign(payload, secret);
        if (!FixedTimeEqualsAscii(expected, sig)) return null;

        var dot2 = payload.LastIndexOf('.');
        if (dot2 < 0) return null;
        var username = payload[..dot2];
        if (username.Length == 0) return null;
        if (!long.TryParse(payload[(dot2 + 1)..], out var exp)) return null;
        if (exp < DateTimeOffset.UtcNow.ToUnixTimeMilliseconds()) return null;
        return username;
    }

    private static string Sign(string payload, byte[] secret)
    {
        using var h = new HMACSHA256(secret);
        return Base64Url(h.ComputeHash(Encoding.UTF8.GetBytes(payload)));
    }

    private static string Base64Url(byte[] bytes) =>
        Convert.ToBase64String(bytes).TrimEnd('=').Replace('+', '-').Replace('/', '_');

    private static bool FixedTimeEqualsAscii(string a, string b)
    {
        if (a.Length != b.Length) return false;
        return CryptographicOperations.FixedTimeEquals(Encoding.ASCII.GetBytes(a), Encoding.ASCII.GetBytes(b));
    }
}
