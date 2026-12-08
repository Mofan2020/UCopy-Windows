## UCopy v1.8.3 - Beta

> 新增 --help / -h 与单实例运行。备份码恢复入口仍为 --recovery。

### 本次更新中做出了下列优化：

- 设置面板改为 U 盘认证：插入认证 U 盘后，在屏幕右上角连点三次即可打开，不再输入密码
- 右上角删除紫色小圆点，且不显示任何替代内容
- UCopy Server 支持 Windows（x64），Windows 上没有 openssl 时自动以 HTTP 启动
- Windows 上通过 Web GUI 切换协议并重启时，服务会在 2 秒后自动拉起
- Web GUI 在非 macOS 平台隐藏 launchd 自启动卡片
- 备份码恢复改为命令行 `UCopy.exe --recovery "备份码"`，右上角不再弹出备份码输入框

### 本次更新中添加了下列功能：

- 首次启动与旧配置升级都会引导创建认证 U 盘，不索取密码
- 严格模式：认证文件必须与创建时的 U 盘识别号一致
- 为其他已插入 U 盘安装认证（需要同时插入一只有效认证 U 盘和目标 U 盘）
- 32 位备份码：认证 U 盘全部丢失时解除认证并重设，只在创建后显示一次
- 认证状态写入多个冗余位置（家目录、APPDATA、LOCALAPPDATA、PROGRAMDATA、注册表），删除配置文件不会解除认证
- UCopy Server 新增 Windows x64 构建产物，CI 同时构建 macOS arm64 与 Windows x64
- 新增 `-h` / `--help`，打包后的窗口程序用帮助窗口显示用法
- 单实例运行：`~/ucopy.pid` 记录实例，重复启动直接退出，退出时清理
- 实例识别不依赖 exe 文件名：互斥体、可执行文件路径与内容摘要三重判断

### 本次更新中修复了下列问题：

- 服务器收到 SIGTERM 后进程卡住不退出（shutdown 与 serve_forever 死锁）
- Windows 上 watchdog 引用不存在的 SIGKILL 会报错
- Windows 上检测进程存活时未声明 Win32 句柄参数类型
- 从服务器拉取配置可能覆盖本地认证状态
- U 盘认证文件会被复制进备份目录
- 修复发布流程：macOS 构建改用 macos-15 runner，Windows 改用 build_windows.py
- 恢复认证前自动关闭仍在运行的 UCopy 实例，避免旧实例把认证状态写回来
