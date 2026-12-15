// UserStore.cs - 移植自 auth-plugin.js 的 loadUsers/saveUsers。
//   帳密存 auth.json ({users:[{username,password}]}); 缺失時退回環境變數 AUTH_USERS (user:pass,user:pass)。
//   change-password 後寫回同一檔案 -> 與 LineChatWeb dev server 共用同一份帳密。
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.Json.Serialization;

namespace LineChatWebNet.Web.Auth;

public sealed class UserRec
{
    [JsonPropertyName("username")] public string Username { get; set; } = "";
    [JsonPropertyName("password")] public string Password { get; set; } = "";
}

public sealed class UserStore
{
    private readonly string _path;
    private readonly object _gate = new();
    public List<UserRec> Users { get; private set; } = new();

    public UserStore(string path)
    {
        _path = path;
        Load();
    }

    private void Load()
    {
        try
        {
            if (File.Exists(_path))
            {
                using var doc = JsonDocument.Parse(File.ReadAllText(_path));
                if (doc.RootElement.TryGetProperty("users", out var arr) && arr.ValueKind == JsonValueKind.Array)
                {
                    foreach (var el in arr.EnumerateArray())
                    {
                        var u = el.Deserialize<UserRec>();
                        if (u != null && !string.IsNullOrEmpty(u.Username) && !string.IsNullOrEmpty(u.Password))
                            Users.Add(u);
                    }
                }
            }
        }
        catch { /* 格式錯 -> 走 env 退回 */ }

        if (Users.Count == 0)
        {
            var env = (Environment.GetEnvironmentVariable("AUTH_USERS") ?? "").Trim();
            if (env.Length > 0)
            {
                foreach (var pair in env.Split(','))
                {
                    var i = pair.IndexOf(':');
                    if (i > 0) Users.Add(new UserRec { Username = pair[..i], Password = pair[(i + 1)..] });
                }
            }
        }
    }

    public UserRec? Find(string username)
    {
        lock (_gate) return Users.Find(u => u.Username == username);
    }

    public bool Verify(string username, string password)
    {
        var u = Find(username);
        if (u == null) return false;
        var a = Encoding.UTF8.GetBytes(u.Password);
        var b = Encoding.UTF8.GetBytes(password ?? "");
        return a.Length == b.Length && CryptographicOperations.FixedTimeEquals(a, b);
    }

    public void Save()
    {
        lock (_gate)
        {
            var json = JsonSerializer.Serialize(new { users = Users }, new JsonSerializerOptions { WriteIndented = true });
            File.WriteAllText(_path, json + "\n");
        }
    }
}
