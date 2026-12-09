# Windows 窗口、电源和通知区验收

宿主复用正式侧栏、详情预览和设置页。窗口使用正式版的 1600 × 1000 初始逻辑尺寸及 800 × 600 最小值。图库窗口和原图预览的控制按钮都调用原有的 window.control 方法。桌面任务每秒读取一次正式服务的任务快照，原有的任务防休眠规则判断是否需要执行请求，原有的配置类处理并发写入和错误恢复。Rust 持有 Windows PowerRequestExecutionRequired 句柄；任务结束、禁用选项及程序退出均会释放句柄。用户设置保存在测试配置目录的 task-power.json。

Tauri 的 Windows 托盘使用 Shell_NotifyIconW、正式图标和原生菜单，可恢复窗口、导航后台任务或设置、切换防休眠、暂停符合原有条件的任务和退出。菜单采用原有的 trayPauseActions，条件变化时才更新对应菜单项。

使用四图合成种子、私有 Windows 桌面、独立浏览器配置和解包的 x64 程序做两组验收。第一组触发正式页面按钮并核对 HWND 的最大化、还原和最小化状态，验证设置持久化、重启读回、订阅任务和电源事件，以及保存失败后的关闭与恢复。向独立图库加入临时运行任务时 Windows 执行请求成功，移除后释放。最后一次通过正式关闭按钮正常退出。第二组向真实托盘窗口发送原生菜单选择消息，复测恢复、任务页、设置页、防休眠、将合成 Pixiv 批次休息队列暂停，以及从托盘正常退出。

```powershell
python desktop_check.py --exe C:\test\unpacked\image-finder-tauri-probe.exe --seed C:\test\fixture --out C:\test\desktop
python tray_check.py --exe C:\test\unpacked\image-finder-tauri-probe.exe --seed C:\test\fixture --out C:\test\tray
```

独立桌面没有 Explorer 通知区域。另一次无窗口、无 WebView 的专项调用相同的托盘注册代码，在本机 Explorer 读到 48 × 72 物理像素的图标区域，复核了原生菜单初始状态，随后移除图标。前台窗口相同，未发送键鼠输入。需要复测真实 Explorer 注册时可显式运行以下用例。

```powershell
cargo test --release --locked tray::tests::explorer_registers_product_icon -- --ignored --exact --nocapture
```
