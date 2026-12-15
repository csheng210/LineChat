// RequestLogMiddleware.cs - 安全監控: 記錄所有到達 Kestrel 的請求(時間/method/url/UA/Host/來源 IP)。
//   對應 LineChatWeb vite 版的 reqlog-plugin.mjs; log 檔 web-reqlog.log 走 *.log gitignore, 不入库。
using System.Globalization;
using System.Text;

namespace LineChatWebNet.Web;

public class RequestLogMiddleware
{
    private readonly RequestDelegate _next;
    private readonly string _logPath;
    private static readonly object Gate = new();

    public RequestLogMiddleware(RequestDelegate next, string logFile)
    {
        _next = next;
        _logPath = Path.IsPathRooted(logFile)
            ? logFile
            : Path.Combine(AppContext.BaseDirectory, logFile);
    }

    public async Task InvokeAsync(HttpContext ctx)
    {
        try
        {
            var req = ctx.Request;
            var line = string.Create(CultureInfo.InvariantCulture,
                $"{DateTime.Now:yyyy-MM-dd HH:mm:ss.fff} {req.Method} {Trunc(req.PathBase + req.Path + req.QueryString, 300)} " +
                $"UA={Trunc(req.Headers.UserAgent.ToString(), 90)} Host={req.Headers.Host} from={ctx.Connection.RemoteIpAddress?.ToString() ?? ""}");
            lock (Gate) File.AppendAllText(_logPath, line + Environment.NewLine, Encoding.UTF8);
        }
        catch { /* 日誌失敗不影響請求 */ }
        await _next(ctx);
    }

    private static string Trunc(string? s, int max) =>
        string.IsNullOrEmpty(s) ? "" : (s.Length <= max ? s : s[..max]);
}
