// AuthSecret.cs - 移植自 auth-plugin.js 的 loadSecret。
//   secret 存 auth.secret (hex 32B); 檔不存在 -> 產生随机 32B 並寫入(讓 token 跨重啟有效)。
using System.Security.Cryptography;

namespace LineChatWebNet.Web.Auth;

public sealed class AuthSecret
{
    public byte[] Key { get; }

    public AuthSecret(string path)
    {
        try
        {
            if (File.Exists(path))
            {
                var hex = File.ReadAllText(path).Trim();
                if (hex.Length == 64)
                {
                    Key = Convert.FromHexString(hex);
                    return;
                }
            }
        }
        catch { /* 讀取失敗 -> 產生新的 */ }

        Key = RandomNumberGenerator.GetBytes(32);
        try { File.WriteAllText(path, Convert.ToHexString(Key).ToLowerInvariant()); }
        catch { /* 唯讀環境退回記憶體 */ }
    }
}
