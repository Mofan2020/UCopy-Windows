## UCopy v1.8.1 - Beta

> v1.8.0 的服务器产物构建失败，没有上传到 Release。请使用本版本，它包含完整的客户端与两个平台的服务器。

### 本次更新中做出了下列优化：

- 设置面板改为 U 盘认证：插入认证 U 盘后，在屏幕右上角连点三次即可打开，不再输入密码
- 右上角删除紫色小圆点，且不显示任何替代内容
- UCopy Server 支持 Windows（x64），Windows 上没有 openssl 时自动以 HTTP 启动
- Windows 上通过 Web GUI 切换协议并重启时，服务会在 2 秒后自动拉起
- Web GUI 在非 macOS 平台隐藏 launchd 自启动卡片

### 本次更新中添加了下列功能：

- 首次启动与旧配置升级都会引导创建认证 U 盘，不索取密码
- 严格模式：认证文件必须与创建时的 U 盘识别号一致
- 为其他已插入 U 盘安装认证（需要同时插入一只有效认证 U 盘和目标 U 盘）
- 32 位备份码：认证 U 盘全部丢失时解除认证并重设，只在创建后显示一次
- 认证状态写入多个冗余位置（家目录、APPDATA、LOCALAPPDATA、PROGRAMDATA、注册表），删除配置文件不会解除认证
- UCopy Server 新增 Windows x64 构建产物，CI 同时构建 macOS arm64 与 Windows x64

### 本次更新中修复了下列问题：

- 服务器收到 SIGTERM 后进程卡住不退出（shutdown 与 serve_forever 死锁）
- Windows 上 watchdog 引用不存在的 SIGKILL 会报错
- Windows 上检测进程存活时未声明 Win32 句柄参数类型
- 从服务器拉取配置可能覆盖本地认证状态
- U 盘认证文件会被复制进备份目录
- 修复发布流程：macOS 构建改用 macos-15 runner，Windows 改用 build_windows.py
