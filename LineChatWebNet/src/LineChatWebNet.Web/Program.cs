// Program.cs - LineChatWebNet Kestrel 主機: 靜態檔 + auth 門禁 + YARP 反向代理 + SPA fallback。
//   管線順序(固定): 敏感檔404/門禁 -> 靜態檔 -> auth 端點 -> YARP -> SPA fallback。
//   對齊 LineChatWeb 的 vite dev server 行為(port 8200 版), 供正式/手機存取。
using System.Security.Cryptography.X509Certificates;
using LineChatWebNet.Web;
using LineChatWebNet.Web.Auth;

var builder = WebApplication.CreateBuilder(args);
var cfg = builder.Configuration;

// ---- HTTPS 憑證 (PEM: cert + CA 合成 chain, key 分開; 路徑見 appsettings Certs) ----
var keyFile = cfg["Certs:KeyFile"] ?? "";
var certFile = cfg["Certs:CertFile"] ?? "";
var caFile = cfg["Certs:CaFile"] ?? "";
X509Certificate2? cert = null;
try
{
    var certPem = File.ReadAllText(certFile);
    if (!string.IsNullOrEmpty(caFile) && File.Exists(caFile))
        certPem += "\n" + File.ReadAllText(caFile);
    cert = LoadPersistedCert(certPem, File.ReadAllText(keyFile));
    if (cert != null)
    {
        var days = (cert.NotAfter - DateTime.Now).Days;
        Console.WriteLine($"[kestrel] HTTPS 憑證到期日: {cert.NotAfter:yyyy-MM-dd} (剩 {days} 天)");
        if (days < 30) Console.WriteLine($"[kestrel] ⚠ HTTPS 憑證剩 {days} 天到期, 請更新憑證!");
    }
}
catch (Exception ex)
{
    Console.WriteLine($"[kestrel] HTTPS 憑證讀取失敗, 改用 HTTP: {ex.Message}");
}

// Windows SChannel 不接受 ephemeral(純記憶體) 私鑰: CreateFromPem 的 key 是 ephemeral -> SslStream 握手直接失敗。
//   解法: PFX 往返 + PersistKeySet 持久化到 CurrentUser\My; 並依指紋跨重啟重用, 避免重複寫入。
static X509Certificate2? LoadPersistedCert(string certPem, string keyPem)
{
    var ephemeral = X509Certificate2.CreateFromPem(certPem, keyPem);
    try
    {
        using var store = new X509Store(StoreName.My, StoreLocation.CurrentUser);
        store.Open(OpenFlags.ReadWrite);
        var existing = store.Certificates.Find(X509FindType.FindByThumbprint, ephemeral.Thumbprint, validOnly: false);
        if (existing.Count > 0 && existing[0].HasPrivateKey)
            return existing[0];
        var pfx = ephemeral.Export(X509ContentType.Pkcs12);
        var persisted = X509CertificateLoader.LoadPkcs12(pfx, "", X509KeyStorageFlags.Exportable | X509KeyStorageFlags.PersistKeySet);
        store.Add(persisted);
        return persisted;
    }
    catch (Exception ex)
    {
        Console.WriteLine($"[kestrel] ⚠ 私鑰持久化失敗: {ex.Message} — 改用 ephemeral key (Windows SChannel 可能拒絕握手)");
        return ephemeral;
    }
}

var port = int.TryParse(cfg["Port"], out var p) ? p : 8210;
builder.WebHost.ConfigureKestrel(k =>
{
    if (cert != null) k.ListenAnyIP(port, lo => lo.UseHttps(cert));
    else k.ListenAnyIP(port);
});

// ---- Auth (與 LineChatWeb 共用 auth.json / auth.secret -> session 互通) ----
builder.Services.AddSingleton(new AuthSecret(cfg["Auth:SecretFile"] ?? "auth.secret"));
builder.Services.AddSingleton(sp => new UserStore(cfg["Auth:UsersFile"] ?? "auth.json"));

// ---- YARP 反向代理 (路由表見 appsettings ReverseProxy 節) ----
builder.Services.AddReverseProxy().LoadFromConfig(cfg.GetSection("ReverseProxy"));

var app = builder.Build();

var userStore = app.Services.GetRequiredService<UserStore>();
if (userStore.Users.Count == 0)
    Console.WriteLine("[auth] 找不到帳密(auth.json 缺失且未設 AUTH_USERS), 將無法登入。請依 auth.example.json 建立 auth.json。");

// ---- 安全監控: 所有請求記到 web-reqlog.log(路徑可用 appsettings ReqLog:File 覆寫) ----
app.UseMiddleware<RequestLogMiddleware>(cfg["ReqLog:File"] ?? "web-reqlog.log");

// index.html / HTML 不快取: 前端更新後避免客戶端載到舊 bundle
app.Use(async (ctx, next) =>
{
    var p = ctx.Request.Path.Value ?? "";
    if (p == "/" || p.EndsWith(".html", StringComparison.OrdinalIgnoreCase))
    {
        ctx.Response.OnStarting(() =>
        {
            ctx.Response.Headers["Cache-Control"] = "no-cache";
            return System.Threading.Tasks.Task.CompletedTask;
        });
    }
    await next();
});

app.UseStaticFiles();
app.UseMiddleware<AuthGateMiddleware>();
app.MapAuthEndpoints();
app.MapReverseProxy();
app.MapFallbackToFile("index.html");

app.Run();
