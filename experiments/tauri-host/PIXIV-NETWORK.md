# Pixiv 队列展示、会话状态与代理

正式前端展开 Pixiv 任务详情时会同时读取 jobs.list 和 network.status。Tauri 样机已接通这两项，能够显示原有任务、状态和缩略图。network.configure 使用原有的代理规则校验和图库配置文件 network.json。系统代理、直连及指定代理都由真实的 WebView2 浏览器环境应用；切换代理使用同一个专用 Pixiv 数据目录，浏览器进程退出后才重开。配置落盘采用同目录临时文件和重命名。

用户状态来自专用 WebView2 CookieManager。主页面只得到会话是否存在；一个有效期内的 PHPSESSID 标记本身不能验证账户，认证状态保持 unknown。读取状态的首次调用遇到从未创建的会话目录时无需启动浏览器；已读取的空会话按 Cookie 存储文件元数据缓存，文件变更时重新通过 WebView2 查询。浏览器读取结束后退出。专用目录位于当前实验 profile/pixiv-webview，与显示图库的浏览器配置分开。

独立 Windows 桌面测试对三种代理模式逐项读回实际 WebView2 进程的代理参数，核对配置文件，拒绝畸形代理。通过浏览器 Cookie API 向合成配置写入一枚无效的 HttpOnly 测试标记，浏览器重启并切换代理后仍能检测到它，返回对象不含标记值。最后在正式的后台任务页展开 Pixiv 任务详情，确认合成任务行显示，96 × 64 缩略图实际解码。测试未登录账户或连接 Pixiv。

```powershell
python network_check.py --exe C:\test\unpacked\image-finder-tauri-probe.exe --seed C:\test\fixture --out C:\test\network
```

当前专用浏览器仅用于读取本地会话和应用代理配置。旧 Electron 登录会话迁移、交互登录与退出、官方账户接口验证和后台队列的实际联网请求仍待接入。此时后台任务不能利用这项配置获取远端作品元数据。
