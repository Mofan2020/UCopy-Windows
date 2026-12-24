# UCopy 开发笔记

## 现状速览

- **是什么**：Windows 的 U 盘复制工具。复制文件 + 设置面板需要「认证 U 盘 + 右上角
  不可见热区三击」才能打开 + 可选把文件同步到自建服务器。
- **状态**：2026-12-07 恢复开发（仓库取消归档）；v1.9.0 起支持静默自动更新；v1.9.1 修复开机自启动注册与参数提示；v1.9.2 修复设置面板 U 盘名单滚动；v1.9.3 自动更新支持手动检查、上次检查时间、检查间隔与提权替换。
- **UI 硬规则**：右上角不显示任何内容（没有圆点、颜色、提示），只保留一片不可见点击区域；
  该置顶窗口只在插着有效认证 U 盘时存在，没有有效认证 U 盘时不创建，不能遮挡屏幕右上角
  其它窗口的按钮；除认证与设置窗口外，程序不做主动性反馈（不弹窗、不托盘通知、不主动弹日志）；
  命令行参数解析不能弹任何提示窗口，旧启动项的 `autostart` 与无法识别的参数一律静默忽略。
- **测试**：`/usr/bin/python3 .selftest.py`（ServBay 的 Python 3.13 没编 `_tkinter`，
  `.selftest.py` 要 mock tkinter 导入链，只有系统 Python 能跑）。

### 三块功能

**复制**（`ucopy.py`）
智能 diff：目标存在且大小相同、mtime 差在 1 秒容差内就跳过；目标里有而 U 盘里没有的
文件**不删**。用 `os.replace` 做原子覆盖（Windows 上 `os.rename` 遇已存在的目标会抛
`FileExistsError`）。每次复制前清掉上次中断留下的 `.ucopy` 临时文件。U 盘认证文件
`ucprotect.key` 不参与复制。

**U 盘认证**（`ucprotect.py` + `ucopy_auth_ui.py`）
实例状态含随机 `instance_id` / `instance_secret`，每只认证 U 盘一份
`ucprotect.key`（instance_id + key_id + drive_id + HMAC-SHA256）。严格模式再校验
卷 GUID/序列号。备份码 32 位 hex，只存 PBKDF2-SHA256 哈希。状态同时写进配置 + 家目录
隐藏文件 + APPDATA + LOCALAPPDATA + PROGRAMDATA（可写时）+ 注册表，除配置外均用
DPAPI 加密；任一位置存在就能恢复，删单个文件不解除认证。

**远程模式**（`remote_client.py` + `ucopy_server/`）
服务器是独立包，纯标准库（`http.server` + `sqlite3` + `ssl`），不引第三方依赖；
PBKDF2-SHA256 × 200k 密码哈希，会话用 sha256 token。客户端只持 API key（DPAPI /
Keychain / 机器绑定）。配置文件同步会剥掉 `security.*` 与整个 `ucprotect` 段。
服务器支持 macOS arm64 与 Windows x64；Windows 没有 openssl 时自动以 HTTP 启动。

### 下面这些版本记录是逐版的

v1.9.3 自动更新支持手动检查与检查间隔、显示上次检查时间、提权替换。v1.9.2 修复设置面板 U 盘名单滚动。v1.9.1 修复开机自启动注册与参数错误弹窗。v1.9.0 增加热区门控、静默自动更新与复制失败静默。
v1.8.3 增加 --help 与单实例锁。v1.8.2 把备份码入口移到命令行。v1.8.1 只修发布流水线。
v1.8.0 是本次恢复开发的内容。v1.7.7 → v1.7.1 是远程模式那条线；
v1.4.2 / v1.4.3 / v1.5.0 在 [notes-history.md](notes-history.md)。

---

## v1.9.3 — 自动更新：手动检查、上次检查时间、检查间隔与提权替换

### 需求

1. 设置面板可以手动立即检查更新。
2. 显示上次检查更新时间。
3. 可以手动设置自动检查间隔。
4. 替换 exe 需要管理员权限时自动处理，不要求用户手动以管理员身份重启程序。

### 实现

- 配置新增 `auto_update_interval`（分钟，默认 360，范围 5 ~ 10080）；
  `get_config()` 归一化，设置面板用 `parse_interval_minutes` 校验，保存后
  `AutoUpdater.notify_config_changed()` 唤醒后台线程按新间隔重新计时；远程配置
  拉取保留本机开关与间隔。
- `AutoUpdater` 间隔改为动态从配置读取（构造参数 `interval` 只用于测试固定秒数），
  `check_now()` 供手动检查在后台线程调用（与自动检查共用锁，已有待安装更新时直接返回）；
  `notify_config_changed()` 用 Event 唤醒等待。
- 上次检查时间写入更新目录 `state.json`（`get_last_check_time` /
  `save_last_check_time`）：`check_once()` 的 `finally` 无论成功失败都会更新；
  设置面板「上次检查时间」一栏显示，没检查过显示「尚未检查」。
- 设置面板「基本设置」新增检查间隔输入框、上次检查时间标签、立即检查按钮和状态文字
  （跨线程结果用队列加 `after` 轮询回主线程；结果只显示文字，不弹窗）：
  检查中「正在检查更新...」，无更新「已是最新版本（当前 vX.Y.Z）」，
  有更新「发现新版本 vX，已下载；关闭设置面板后自动安装」，失败「检查失败：…」。
  开发模式（没有 updater）只检查不下载不安装。
- 替换脚本：先按当前权限重试复制；遇到 `UnauthorizedAccessException`（或重试失败）时，
  用 `Start-Process -Verb RunAs` 拉起提权子 PowerShell 只做复制（Base64 UTF-16LE
  嵌入），等待子进程退出并检查退出码；复制成功后仍由原普通权限安装脚本
  `Start-Process $target` 重启，避免重启后的程序带管理员权限。复制失败 / UAC 取消也
  重启旧版本，不把程序留成退出状态。
- 版本号升到 v1.9.3。

### 测试

- `.selftest.py` 第 24 节：间隔归一与校验（缺省、非法、边界、非数字）；配置读取
  保留 / 缺省 / 收敛；`AutoUpdater._current_interval` 动态读取配置与固定秒数覆盖；
  `notify_config_changed` 唤醒与等待中改间隔立即重新计时；`check_now` 下载并写
  state.json 时间（格式、与 `last_check_at` 一致、待安装时不再发请求）；检查失败与
  已是最新时也记录检查时间；提权子脚本转义、Base64 嵌入与退出码、普通权限重启、
  失败也重启；设置面板控件 / 保存校验 / 远程保留 / 不弹窗源码守卫。
- Linux Tk 8.6（Xvfb）真实窗口验证：设置面板显示间隔、上次检查时间；点击「立即检查」
  后经队列更新状态文字与按钮状态；接真实 `AutoUpdater` 与假 opener 验证找到更新后
  状态为「发现新版本 v9.9.9，已下载…」，state.json 与面板上次检查时间一致。

### 已知未验

- Windows 真机上的 UAC 提权复制流程（`Start-Process -Verb RunAs` 弹 UAC、子进程
  退出码、Program Files 覆盖后普通权限重启）没有实机点过，只验证了生成的 PowerShell
  脚本结构与子脚本 Base64 解码内容；需要装在受保护目录实测一次。
- Windows 实机上的「立即检查」按钮点击与状态文字显示没点过（Linux Xvfb 上验证了逻辑与布局）。

### 不动的边界

- 自动更新仍只接受正式版（draft / prerelease 忽略）、校验大小 / sha256 / PE 头；
  更新安装仍只在冻结的 exe 且设置面板关闭、无复制任务时进行；复制、认证、远程模式逻辑未改。

---

## v1.9.2 — 设置面板 U 盘名单滚动修复

### 症状

设置面板「U盘名单」的 Listbox 只显示 6 行，记忆的 U 盘较多时无法滚动查看后面的条目。
Windows 的 Tk 8.6 把 `<MouseWheel>` 发给有焦点的控件而不是指针下的控件，旧实现用
Canvas 的 `<Enter>`/`<Leave>` 安装 `bind_all("<MouseWheel>")` 只滚外层面板；即使焦点
在名单上，Listbox 的类绑定和外层 Canvas 也会各滚一次。同一区域的长提示与「工作模式」
同行，窄窗口下会把「工作模式」标签压到截断。

### 实现

- 名单 `Listbox` + 独立 `Scrollbar` 移入 `list_row` 子 frame；提示
  `mode_hint_label` 单独占一行并按 `frame_list` 宽度设置 `wraplength`。
- 去掉 Canvas `<Enter>`/`<Leave>` 的全局 `bind_all` 滚轮绑定，改为在设置窗口
  `Toplevel` 上绑定 `<MouseWheel>`，并在 `device_listbox` / `device_scrollbar`
  上绑定同一分派函数（widget bindtag 先于类绑定，返回 `break` 阻止 Listbox /
  TScrollbar 的类绑定重复滚动）。
- `SettingsWindow._dispatch_wheel()` 按 `win.winfo_containing(event.x_root,
  event.y_root)` 取指针所在控件：在名单或名单滚动条上滚 `device_listbox`
  （3 行/格）；在设置窗口其它位置滚外层 Canvas；指针不在设置窗口内不滚。
  `_wheel_steps()` 把 Windows 的 ±120 与触控板小步长统一成格数。
- `refresh_device_list()` 保留原来的 `yview` 位置，切换名单项后不跳回顶部。
- 版本号升到 v1.9.2。

### 测试

- `.selftest.py` 第 23 节：delta 归一（±120、±240、-30、0、None）；用假控件验证
  指针在名单 / 名单滚动条 / 面板其它位置 / 窗口外与焦点在名单但指针在外层时的滚动
  目标；外层未溢出时不滚；源码守卫断言 Toplevel 绑定、去掉 bind_all、Listbox 与
  Scrollbar 独立子 frame、两处 MouseWheel 拦截；`refresh_device_list` 刷新后保留
  20 条与滚动位置。
- 在 Linux 的 Tk 8.6（Xvfb）上用真实控件跑过：30 条名单时滚轮在名单上只滚名单、
  滚到末尾最后一项可见、滚动条完整显示在 480 宽窗口内；Windows 的焦点投递路径用
  「事件发给焦点控件、坐标指向指针位置」模拟验证。

### 已知未验

- Windows 真机 / PyInstaller 打包后的 Tk 8.6 窗口没有实机点过；滚轮按指针位置分派
  依赖 `winfo_containing(x_root, y_root)`，在真机与高 DPI 缩放下需要实际确认。

### 不动的边界

- 名单模式切换、名单项切换逻辑与配置存储未改；复制逻辑、U 盘认证、远程模式未改。

---

## v1.9.1 — 开机自启动修复与参数解析静默

### 需求

1. 开机自启动注册不稳定：启动项是旧的（旧路径、带旧的 `autostart` 参数）或被任务管理器禁用时，
   程序要自动更新注册表并重新启用该启动项。
2. 旧版启动项带 `autostart` 参数，新版参数解析不认识，反而主动弹出参数错误提示与详细用法。
   本项目禁止任何主动提示，删除这个弹窗。

### 实现

- **参数解析**：`parse_cli()` 静默忽略 `autostart` / `--autostart` / `-autostart` / `/autostart`
  （忽略大小写）；未知参数一律忽略并按正常启动继续，不完整的 `--recovery` 也按正常启动处理；
  `__main__` 里删除「参数错误」messagebox 与退出码 2 分支，只保留 `parse_cli` 的异常兜底为
  `("run", None)`。显式 `-h` / `--help` 的帮助输出保持不变（用户主动触发）。
- **开机自启动**：`set_auto_start()` 改用标准库 `winreg`。
  - `autostart_command()` 对冻结 exe 路径整体加引号（修复路径含空格时 Run 值失效），脚本模式
    继续用 `"python" "script.py"`。
  - 开启时每次启动都用当前命令覆盖
    `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` 的 `UCopy` 值，修复旧路径、旧
    `autostart` 参数和缺失值；同时删除 `StartupApproved\Run` 与 `StartupApproved\Run32` 的
    `UCopy` 值，清除任务管理器「已禁用」标记并恢复启用。
  - 关闭时同时删除 Run 值与 StartupApproved 标记；所有注册表异常静默忽略，不弹窗。
  - `startup_approved_is_disabled()` 记录 StartupApproved 首字节奇偶判定（0x03 为禁用）。
- 版本号升到 v1.9.1。

### 测试

- `.selftest.py` 第 8b 节：`parse_cli` 接受旧 `autostart` 与任意未知参数并返回 `("run", None)`，
  不完整 `--recovery` 不抛异常；源码断言不存在参数错误弹窗；冻结路径加引号，标准命令不含
  `autostart`。
- 第 8c 节：用假 `winreg` 验证旧 Run 值（旧路径 + `autostart`）被改写为当前标准命令、REG_SZ
  类型正确、两条 StartupApproved 禁用标记被清除、关闭自启动时 Run 值与标记一起删除、
  `startup_approved_is_disabled()` 对 0x02 / 0x03 / 空值判定正确。
- 其余既有自测与 Windows CI 构建通过（本地 macOS 无法实测真实注册表与开机启动）。

### 已知未验

- Windows 真机上的任务管理器「已禁用」标记清除、开机启动项实际启动流程需要实机确认。
- 若旧版启动项不在 `UCopy` 这个 Run 值名下（例如第三方工具另建的快捷方式），不会被此逻辑改写。

### 不动的边界

- 认证流程、静默自动更新、热区门控与复制逻辑未改。
- `-h` / `--help` 仍按用户要求显示帮助；仅删除参数解析失败时的主动错误弹窗。

---

## v1.9.0 — 热区门控、静默自动更新、复制失败静默

### 需求

1. 没有插入有效认证 U 盘时，右上角不能存在遮罩窗口：之前那块 40×40 的置顶窗口虽然
   看不见，但会吃掉屏幕右上角的鼠标事件，最大化窗口的关闭按钮点不到。没插有效认证
   U 盘时不要创建这块窗口。
2. 增加自动更新（可选开关）。检测到更新时不允许主动提示，安装更新时也不得出现任何
   主动提示。
3. 拷贝失败或被拷贝的文件损坏时不要弹出任何错误提示，Windows 系统提示也尽量关闭。

### 实现

- **热区门控**：`UCopyApp` 启动后台监控线程，每 1.5 秒用
  `ucprotect.find_keys()` 判定是否有有效认证 U 盘，状态变化经 `queue.Queue` 交给主线程
  `_apply_hot_corner_state()`；只有为真时才 `create_hot_corner()`，拔出后立即
  `destroy()`。`run()` 不再无条件创建热区，而是先 `_restore_auth_state()` 再
  `start_hot_corner_monitor()`。热区窗口只在主线程创建/销毁。
- **自动更新**：新增 `ucopy_update.py`。
  - 版本常量 `ucopy.APP_VERSION = "1.9.0"`。
  - `AutoUpdater` 后台线程启动 30 秒后首次检查，此后每 6 小时一次；只用
    `https://api.github.com/repos/Mofan2020/UCopy-Windows/releases/latest`，
    忽略 draft / prerelease，只接受 `tag_name` 高于当前版本、资产名 `UCopy.exe` 的
    正式版。请求带 `User-Agent` 与 `Accept: application/vnd.github+json`。
  - 下载到 `%LOCALAPPDATA%\UCopy\update\UCopy.exe`（可被 `UCOPY_UPDATE_DIR` 覆盖），
    校验资产 `size`、`digest`（`sha256:`）与 PE 头 `MZ`，失败删除 `.part`。
  - 主线程每秒轮询待安装任务；设置面板打开或复制任务运行中时延后，空闲后用隐藏的
    PowerShell（`-EncodedCommand`，`CREATE_NO_WINDOW` + `STARTF_USESHOWWINDOW` +
    `SW_HIDE`）等待旧 PID 退出、重试 `Copy-Item` 覆盖 exe 并 `Start-Process` 重启，
    当前进程调用 `quit_app()` 退出并清理 PID 文件。开发模式（`sys.frozen` 为假）跳过。
  - 配置新增 `auto_update`（默认 `True`），设置面板基本设置里增加复选框与当前版本号；
    `pull_remote_config()` 保留本机 `auto_update` 偏好。
  - 整个模块不引用 tkinter / messagebox，全程只写日志。
- **静默错误**：新增 `suppress_system_error_dialogs()`，在 `__main__` 入口、`copy_job`
  线程起始处调用，Win32 `SetErrorMode` / `SetThreadErrorMode` 设置
  `SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX | SEM_NOOPENFILEERRORBOX`，
  并声明 `argtypes/restype`；新增 `install_silent_exception_handlers()` 覆盖
  `sys.excepthook` 与 `threading.excepthook`，Tk 的 `root.report_callback_exception`
  指向 `_on_tk_exception`，都只记日志。`copy_drive()` 逐文件 try/except 只写日志并
  清理 `.ucopy` 临时文件，不调用任何 messagebox。

### 测试

- `.selftest.py` 第 20 节：`run()` 不再直接创建热区；`_apply_hot_corner_state()` 在
  false/true/false 切换下只创建一次、销毁后置空；`has_valid_auth_drive()` 在未认证、
  已认证无 U 盘、插着有效 U 盘三种情况下返回值；`auto_update` 默认值与显式 false。
- 第 21 节：版本号解析与比较、`select_update()` 忽略 draft/prerelease/同版本/非目标资产、
  `check_for_update()` 带非默认 UA、下载校验 size/sha256/PE 头并清理 `.part`、
  `AutoUpdater.check_once()` 与 `take_pending()`、配置关闭开关、模块与安装路径不含弹窗、
  PowerShell 编码命令与隐藏标志、脚本转义单引号。
- 第 22 节：错误模式常量、`SetErrorMode` / `SetThreadErrorMode` 与 argtypes 声明、
  `copy_drive`/`copy_job` 不含 messagebox、入口调用顺序、静默异常钩子可安装且不抛异常。

### 已知未验

- 本机是 macOS：Windows 真机上的热区置顶窗口按 U 盘插拔创建/销毁、PowerShell 隐藏
  替换 exe 并重启、`SetErrorMode` 对损坏 U 盘系统弹窗的抑制均未在 Windows 上实际点过；
  本机只验证了纯逻辑、文件下载校验与源码守卫。
- 自动更新需要 GitHub 能连通；不处理企业代理或需要认证的 GitHub 访问。
- 若 UCopy.exe 放在无写权限目录（如 Program Files），隐藏替换会失败并只写日志，不会
  尝试提权（提权会弹 UAC，与静默要求冲突）。

### 不动的边界

- 认证模型、冗余存储、备份码与 `--recovery` 流程未改。
- 远程模式与服务器端未改（只保留本机 `auto_update` 字段不被配置拉取覆盖）。
- 热区三击的计数与 40×40 尺寸、1% 不透明度保持不变。

---

## v1.8.3 — --help / -h 与单实例锁

2026-12-07 用户确认后转为正式版。

### 需求

1. 支持 `-h` / `--help` 显示帮助；有参数执行对应操作，无参数正常启动。
2. 同一时间只允许一个 UCopy 实例，用 `~/ucopy.pid` 判断。
3. 校验 PID 是否是 UCopy 时不能靠 exe 文件名，用户可能改过名字。
4. 退出时删除 PID 文件。

### 实现

- `parse_cli()` 返回 `("run" | "help" | "recovery", code)`；未知参数抛 `ValueError`，
  由启动流程弹参数错误窗口并以退出码 2 结束。
- `show_help()`：有终端（`stdout.isatty()`）直接打印；打包后的 windowed EXE 没有
  可用 stdout，改用消息框显示同一份 `HELP_TEXT`。
- `~/ucopy.pid` 生命周期：`claim_instance_pid()` 先检查旧内容，确认没有活着的
  UCopy 才写入自己的 PID；`release_instance_pid()` 只在文件内容等于自己 PID 时删除，
  退出按钮和 `atexit` 都会调用。
- 识别 PID 归属：
  1. 每个实例启动时创建互斥体 `Local\\UCopy-<pid>`，并持有到进程结束。
     其它实例用 `OpenMutexW` 查这个名字，能打开就说明该 PID 的进程是 UCopy。
  2. 老版本没有互斥体时，用 `QueryFullProcessImageNameW` 取路径，比较路径或
     SHA-256 文件摘要。改了 exe 名字但内容一样仍能认出来。
  3. POSIX 开发环境读 `/proc/<pid>/cmdline` 或 `ps -p <pid> -o command=`。
- `--recovery` 与单实例的配合：发现已有实例时先询问是否关闭，确认后
  `TerminateProcess` 并等待退出，再 claim PID 文件；普通启动发现已有实例时直接
  以退出码 0 结束，不创建第二个窗口。

### 测试

`.selftest.py` 第 8b 节：`-h` / `--help` / 无参数 / `--recovery` / 未知参数的解析，
PID 路径与文件名，已有实例时 claim 失败且不覆盖，PID 不是 UCopy 或已死时可以接管，
`release_instance_pid()` 删除自己的文件。

### 已知未验

- Windows 真机上的互斥体识别、`QueryFullProcessImageNameW`、TerminateProcess
  流程没有实际跑过；本机只验证了文件与解析逻辑，Windows API 分支靠 ctypes 声明。
- windowed EXE 的 `--help` 消息框没有在真机上看过。

---

## v1.8.2 — 备份码改为命令行 `--recovery`

### 需求

不再通过右上角三击弹出备份码输入框；改为启动时传参：

```powershell
UCopy.exe --recovery "<YourBackupCode>"
```

### 实现

- `parse_recovery_code(argv)`：取 `--recovery` 后面一项；缺值/空值抛 `ValueError`，
  由启动流程弹参数错误窗口并以退出码 2 结束。
- `UCopyApp.recover_with_backup_code()`：先读配置，配置里没有认证状态就尝试从冗余
  副本恢复；校验备份码失败则保持原状态并退出码 1；成功则 `clear_auth()`（清配置段 +
  全部副本），提示后继续 `run()`，因为没有认证而自动引导创建新认证 U 盘。
- 删除 `ucopy_auth_ui.BackupUnlockWindow` 与设置面板的「使用备份码重置认证」按钮。
  有认证但没有有效 U 盘时，三击保持静默，只在日志里写一行提示用 `--recovery`。
- 新增 `~/.ucopy_instance.pid`：启动时写入当前 PID，退出时删除。`--recovery` 启动时
  如果发现还有活着的旧实例，会先询问是否关闭它（确认后 `TerminateProcess`），
  等待退出后再解除认证。否则旧实例内存里的认证状态会在下一次 `save_config` 时
  把刚清掉的认证写回来。

### 测试

`.selftest.py` 第 8 节：`--recovery` 解析（正常/缺参数/空串）、备份码容错、源文件里
不再有 `BackupUnlockWindow`、设置面板移除重置按钮、PID 文件读写与 `is_pid_alive`。
第 7 节改为断言「有认证但没有有效 U 盘时不打开任何窗口、面板不占位」。

### 已知未验

- Windows 上真实运行 `UCopy.exe --recovery`：关掉旧实例、备份码校验、重设引导这三段
  没有在真机上点过；本机只验证了纯 Python 逻辑。
- 备份码会出现在命令行历史里，文档已提示。没有做 `--recovery-file` 之类的隐藏输入。

---

## v1.8.1 — 修复发布流水线，补齐 v1.8.0 缺失的服务器产物

### 症状

v1.8.0 的 release 里只有 `UCopy.exe`，`UCopy-Server-macos-arm64` 与
`UCopy-Server-Windows-x64.exe` 都没有上传。

### 根因

1. `macos-14` runner 标签已被 GitHub 下线（runner-images 现在只列 macOS 15 / 26）。
   任务创建后立即 `cancelled`，`runner_name` 为空、没有任何 step 执行。
2. `build_windows.ps1` 在 runner 上 `$bin` 为 null，`Move-Item` 报参数为空。
   同样代码在本机无法用 pwsh 复现（本机没装 PowerShell）。

### 改动

- `build-server.yml` 的 macOS matrix 改为 `macos-15`。
- Windows 构建改用 `build_windows.py`：subprocess 调 PyInstaller，路径用
  `os.path.join`，产物存在性自己断言；不再依赖 PowerShell 变量/续行行为。
- `release-notes.md` 版本更新为 v1.8.1，并注明 v1.8.0 服务器产物缺失。

### 验证

- workflow_dispatch 在 main 上跑通 Windows job：构建 + `--help` + HTTP `/api/v1/ping`。
- macOS job 上一次成功是 v1.8.1 tag 触发的构建（见 CI）。

### 不动的边界

- v1.8.0 的 release 保留，不删除；用户统一使用 v1.8.1。
- 客户端代码与服务器运行代码未改，只改构建脚本与 CI。

---

## v1.8.0 — U 盘认证、移除隐私监控、服务器支持 Windows

### 需求

1. 删除摄像头/麦克风占用指示灯（隐私监控）。
2. 删除右上角紫色圆点。设置面板改为：插入含 `ucprotect.key` 的 U 盘并通过本机校验后，
   在右上角不可见区域连点三次打开，不再索取密码；密保问题作废。
3. 严格模式：除密钥有效外，U 盘识别号也必须匹配。
4. 首次启动 / 旧配置没有认证能力时，不索取密码，直接引导创建认证 U 盘；成功后丢弃
   密码验证手段。
5. 认证成功后可给其他已插入 U 盘安装认证（需同时插两只）。
6. 全部认证丢失时用 32 位 hex 备份码解除认证并重设；备份码创建后只显示一次，
   追加认证 U 盘不改变备份码。
7. 配置文件要加固：删 `~/.ucopy_settings.json` 之类的操作不能让认证失效。

### 认证模型

- `create_instance()` 生成随机 32 字节 `instance_secret` 与 16 字节 `instance_id`。
- `ucprotect.key` 是 JSON：`format / instance_id / key_id / drive_id / created_at /
  proof`，`proof = HMAC-SHA256(instance_secret, canonical(fields))`。
- 校验顺序：格式 → instance_id 属于本机 → key_id 在 `keys[]` 里（撤销 = 从列表删除）
  → HMAC 一致 → 严格模式下 `drive_id` 与当前卷 GUID/序列号一致。
- 备份码：`secrets.token_hex(16).upper()`，PBKDF2-SHA256 200k 次存哈希，比较用
  `hmac.compare_digest`；输入时忽略空格、连字符与大小写。

### 防删除

`ucprotect.save_state_copies()` 写多个位置（配置段由调用方写）：

```
%USERPROFILE%\.ucopy_ucprotect.state
%APPDATA%\UCopy\ucprotect.state
%LOCALAPPDATA%\UCopy\ucprotect.state
%PROGRAMDATA%\UCopy\ucprotect.state   （权限不足时跳过）
HKCU\Software\Skyc8266\UCopy : ProtectState
```

非配置副本用 DPAPI 加密（`ucopy_credentials._win_dpapi_protect`，非 Windows 测试环境
退回 zlib+base64）。启动时 `load_state()` 先读配置；配置缺失/损坏就按顺序读副本，
找回来后重写全部副本并补回配置。配置文件写入用临时文件 + `os.replace`，写后设为隐藏
（Windows `FILE_ATTRIBUTE_HIDDEN` / POSIX `0600`）。

彻底解除只有两条路：备份码重置，或同时删除全部副本与注册表值。这是用户态程序的
上限；不再提供「忘记认证」入口。

### 界面

- `HotCorner`：40×40 的置顶窗口，1% 不透明度（`-alpha 0.01`）——不能用
  `-transparentcolor` 或 alpha=0，Windows 会把透明像素的鼠标事件穿透，三击永远收不到。
  不创建 label/图片。三击间隔 1.2 s；`show_settings()` 才去扫 U 盘并校验。
- 有效认证 → 直接 `SettingsWindow`；无认证 → `USBAuthSetupWindow`；有认证但无有效
  U 盘 → `BackupUnlockWindow`（列出插入的盘与失败原因，可输入备份码重置）。
- 设置面板「U 盘认证」：状态行、严格模式开关、为其他 U 盘安装认证、备份码重置。
- 首次启动 / 旧配置：启动 500 ms 后自动弹创建引导，不索取密码；`get_config()` 读取时
  直接丢弃旧 `security` 段。

### 远程同步

`remote_client.sanitize_config_for_remote()` 与 `ucopy_server/db.py::_redact()` 都整段
丢弃 `ucprotect`。客户端 `pull_remote_config()` 用本地 `ucprotect` 覆盖拉回来的值，
防止服务器配置把认证抹掉。

### 服务器：Windows 支持与顺手优化

- `cert.py`：`find_openssl()` 查 PATH + Windows 常见安装位置（Git for Windows /
  OpenSSL-Win64 等）；找不到抛 `CertUnavailable`，`make_server()` 捕获后本次以 HTTP
  启动并写 warning，不再 `sys.exit(1)`。
- `server.py`：`_harden_console_utf8()`（Windows 控制台 UTF-8 + `errors=replace`）；
  `_hard_exit()`（POSIX SIGKILL / Windows `os._exit`）替代 watchdog 里的
  `signal.SIGKILL`；`/api/v1/launchd*` 在非 macOS 返回 unsupported；`/api/v1/system`
  增加 `platform` 与 `autostart_supported`，Web GUI 在 Windows 隐藏 launchd 卡片。
- Windows「应用并重启」：`detach.restart_windows()` 用 `cmd /c ping` 等 2 秒再启动一个
  带 `--detach` 的新进程，旧进程随后 `os._exit`；否则 detach 启动的服务重启一次就消失。
- `detach.is_pid_alive` 的 Win32 调用补齐 `argtypes/restype`（HANDLE 不声明会被截断）。
- 修 `_shutdown` 死锁：信号处理函数在主线程里调 `httpd.shutdown()` 会等
  `serve_forever` 退出而永久卡住（实测 SIGTERM 后进程不退）。改为后台线程调 shutdown。
- CI：`build-server.yml` 改 matrix（macos-15 + windows-latest），Windows 用
  `build_windows.py`，两个产物在同一个 release 里上传。

### 测试

- `.selftest.py`：删除密码/密保、圆点、指示灯相关断言；新增 U 盘认证核心（HMAC、
  严格模式、备份码、追加 U 盘、实例隔离、真实写盘/读回）、冗余恢复（删配置 / 删一份
  副本 / `clear_state`）、完整流程（保存设置不丢认证、旧 password 段被丢弃、损坏配置
  仍能恢复）、热区三击计数、解锁分支（有效 U 盘 / 无认证 / 无有效 U 盘）、sanitize 剥
  `ucprotect`、watchdog `_hard_exit`。全部通过。
- 服务器真跑：源码模式 macOS HTTPS，`/api/v1/ping` 200，SIGTERM 后进程在 2 秒内退出。

### 已知未修 / 未验

- 真实 Windows 上的 U 盘枚举、DPAPI 副本、严格模式识别号未实测（本机是 macOS，
  `.selftest.py` 只覆盖纯逻辑与文件层）。需要星在 Windows 上手动验证创建 / 登录 /
  追加 U 盘 / 备份码重置。
- Windows 服务器产物的 CI 构建与 smoke test 依赖 GitHub Actions，本次未在本机交叉构建。
- 删除全部副本 + 注册表值仍可解除认证，用户态无法阻止；文档已明确。
- `device_indicator.py` 已删除，历史版本仍可从 git 历史取回。


## v1.7.7 — 修复远程模式开关未生效导致无法上传

### 症状

客户端勾选「启用远程模式」后，「测试连接」和「推送配置到服务器」都成功，
服务器日志里也有 key 登录记录，但 `files/check` / `files/upload` /
`auth/heartbeat` 一条都没有 —— 文件始终传不上来。

### 根因

设置面板里两个 checkbox 只绑了 `variable`，没绑 `command`：

```python
ttk.Checkbutton(parent, text="启用远程模式",
                variable=self.remote_enabled_var).grid(...)
```

`variable=` 只同步勾选状态与变量值，勾选动作本身不执行代码。负责落盘并
同步 uploader 的 `_persist_remote()`（`ucopy.py::SettingsWindow`）定义了但
没有调用点 —— 逐个 commit 查过 git 历史，从 v1.5.0 引入远程模式起就没人调过。

后果链：

1. `RemoteUploader.enabled` 恒为 `False`
2. `enqueue()` 首行 `if not self.enabled or not self.auto_upload: return` 丢弃全部任务
3. `_heartbeat_loop()` 里 `if not self.enabled: continue`，心跳一次都不发

连接路径（测试连接、推送配置）各自 new client，与上传队列的开关互不相干，
所以会出现「连得上但收不到文件」。

### 改动概述

| 改动 | 位置 |
|---|---|
| 两个 checkbox 补 `command=` 回调 | `ucopy.py::SettingsWindow._build_remote_frame` |
| 新增 `_on_remote_enable_toggle` / `_on_remote_auto_toggle` | `ucopy.py::SettingsWindow` |
| 启用前做一次连接校验，失败报错并复位 checkbox | `ucopy.py::SettingsWindow._persist_remote` |
| 心跳线程在 client 为空时先自行登录 | `ucopy.py::RemoteUploader._heartbeat_loop` |

启用前的连接校验是防再次静默失败：原先勾上即写 `enabled=True`，上传线程登录
失败会持续静默重试，界面无任何提示。心跳自行登录解决另一种情况：原先只在
上传任务里登录，开启远程模式但尚未复制文件时 client 始终为 None，心跳不会
发出，服务器上独占锁无人持有。

### 测试覆盖

- `.selftest.py` 新增 5 条回归断言（共 321 项全绿）：两个 checkbox 绑了 command、
  `_persist_remote` 有调用点、启用前做连接校验、心跳自行登录
- `device_indicator.py --selftest` 48/48 不受影响
- 真实 HTTP server 跑通完整链路：upload → 服务器列出文件 → sha256 一致 →
  下载内容字节一致 → 心跳写入独占锁 → 重复上传被 sha 短路

### 不动的边界

- 服务器端（`ucopy_server/`）未改动 —— 数据面协议本身正常，日志里
  `files/upload 200` / `files/check 404→200` / `files/download 200` 均正常
- 客户端仍无「浏览/下载服务器文件」的界面入口。`download_file` / `list_dir`
  只在 `remote_client.py` 提供，服务器 Web GUI 侧已有文件浏览与下载。

### 已知未修

- 客户端 UI 的桌面行为未在 Windows 上实测验证。`save_remote_key` 在非 Windows
  平台走系统钥匙串，客户端 UI 自动化测试需在 Windows 上跑。

## v1.7.5 — 关掉 WAL + watchdog 改 SIGKILL

### 根因线索（仍未到 sqlite3 源码级确诊）

long-running server 里 server 进程的 db handle 与磁盘 db 脱钩：API 返回
200 但 db 表里 0 行，并抛 `sqlite3.OperationalError: disk I/O error`。

两个稳定的观测点：
1. `lsof` 显示进程持有多个指向**不同 inode** 的 `server.db-wal`，其中若干
   已 unlinked 但 fd 未释放。
2. `diskutil verifyVolume /` 通过，`PRAGMA integrity_check` 返回 ok ——
   主库文件本身没坏，坏的是 WAL 与主库之间的同步关系。

复现实验排除了 PyInstaller：源码直跑启动后 60–120s 同样复现。所以这不是
打包产物的问题，是 SQLite 在 macOS 上长 fd 持有场景下的行为。

### 修复

**A. 关闭 WAL**

`open_db()` 从 `journal_mode=WAL` 改为 `journal_mode=TRUNCATE`，并加
`synchronous=FULL` + `busy_timeout=5000`。

理由：整条故障路径都指向 WAL 文件的 unlink + inode 重建。TRUNCATE 模式
每次事务结束把 journal 截断复用，不产生独立的 `-wal` / `-shm` 文件，也就
没有 WAL inode 被替换的问题。代价是读写不能完全并发；UCopy Server 是
单用户低频写入，代价可忽略。

`synchronous=FULL` 让每次提交都 fsync，避免进程被 kill 时丢掉已返回成功的
写入 —— 这一点在原 WAL + NORMAL 配置下是做不到的。

另外补了三处健壮性：

- 启动时删掉历史残留的 `-wal` / `-shm`。切到 TRUNCATE 后 SQLite 自己不再
  写这两个文件，但旧文件留在盘上会被当成有效数据合并回主库。
- 切 `journal_mode` 需要库级排它锁，`busy_timeout` 只管数据锁，所以显式
  重试最多 10s 再放弃（Web GUI 或残留进程同时开着 db 时会撞到）。
- `busy_timeout` 提升到 5s。

**B. watchdog 改 SIGKILL**

v1.7.3 的 watchdog 检测到三次连续失败后发 SIGTERM，走
`_shutdown()` → `ThreadingHTTPServer.shutdown()`。而 `shutdown()` 会阻塞等
`serve_forever` 循环退出；主线程此时就在 `serve_forever` 里，进程实际不
退出，fd 不释放，故障持续。

改用 `SIGKILL`：进程立即消失，内核回收所有 fd，靠 launchd `KeepAlive` 或
外部 supervisor 拉起新实例。同时把原先只累加 `fail_streak` 不动手的异常
分支也接上 SIGKILL —— 抛 `OperationalError` 和"RO 读不到 marker"是同一类
故障，不该区别对待。

watchdog 本身保留：它不修根因，但能在故障时快速止损，且现在真的会自杀。

### 验证

- `.selftest.py` 新增 13 项断言，含真实 sqlite3 行为验证（不是字符串匹配）：
  跑一次 `open_db()` 确认磁盘上不产生 `-wal` / `-shm`、写入立即被独立连接
  读到；再造一个 WAL 模式的 db 迁移到 TRUNCATE，确认 5 行数据不丢不重复、
  残留文件被清掉。
- 15 分钟压力测试：每 2 秒经 API 写一条 token + 一次配置写入，每次都立刻
  用独立 `sqlite3` 进程确认磁盘可见。0 次失败。
- 对照：同样时长下旧 WAL 版本在 60–120s 内就开始丢写。

### 已知未修

- sqlite3 在 macOS 长 fd 持有下的行为本身没查到底。若 TRUNCATE 也扛不住，
  下一步是换存储（Postgres / Turso），不是继续调 PRAGMA。
- 生产数据目录里现有 17 个测试 token 是调试残留，需要清掉。

## v1.7.4 — 现状记录 + 临时恢复工具（不声称修复）

### 事实（2026-10-20 22:30 ~ 23:50 复盘）

v1.7.3 加了 db handle watchdog 想"自动修"long-running server 出现的"server 内存有 key
但磁盘 db 文件里没记录"问题。**这次复盘证明 v1.7.3 没修这个问题**：

- 22:32:27 重启 server（v1.7.3 binary + watchdog 线程），login/POST /keys 立刻 200
- 22:35:21 admin 创建 key #3 REGRESSION_FINAL，server 返回 200，
  GET /api/v1/keys 也能看到 3 个
- 22:35:21 同一时刻，`sqlite3 server.db "SELECT * FROM api_keys"` 只看到 2 个（id=1, 2）
- lsof 显示 server 进程持有 **6 个指向不同 inode 的 server.db-wal 句柄**，
  其中 4 个已经 unlinked 但 fd 没释放
- 22:35:27 watchdog 抛 `OperationalError: disk I/O error`（捕获到未处理）

**结论**：v1.7.3 的 watchdog 捕获到了事故，但**当前设计无法自动恢复**——
SIGTERM 后 ThreadingHTTPServer.shutdown() 在主线程阻塞，daemon 线程不
真退出，server 还是不释放 fd，重启还是不会真发生。

### 真正暴露的事实
- long-running server 进磁盘 db 写入断流的 bug **仍在**
- 重启只是临时恢复手段，每次重启后大约 1-3 分钟内 bug 再现
- root cause 仍 100% 未确诊（高度怀疑 macOS APFS + PyInstaller onefile 抽 _MEI
  目录的 sqlite3 dylib + 长 fd 持有 的某些交互）
- v1.7.3 release assets 已经在用户手里，但 v1.7.3 binary 的"defensive fix"
  实际只在 server.log 里多了一段早期 warning，**没真正恢复持久化**

### 改动概述
1. **`docs/notes.md`**：明确 v1.7.3 = "早期检测器，未修问题"
2. **`restart-server.sh`**：临时恢复工具（不依赖 launchd 服务）——
   - 检测 server 进程是否在跑、能否响应 API
   - 如果 db 写入不可见（OperationalError），自动 `kill -TERM` 优雅停，
     等 10s → `kill -9`
   - 重新 launch detach 的 server
   - 在 `dist/UCopy-Server-macos-arm64` + `~/UCopyServer/` 路径假设下可用
3. **加 selftest 覆盖**：检查 restart 工具至少能 dry-run 通过检查。
4. **回退 v1.7.3 的 db.py 注释修改**：发现 v1.7.3 之前的 db.py 注释也合理

### 不动的边界
- **v1.7.3 binary 不撤回**：release 已经被下载；但 release notes 标成
  "experiment / early-detector"，commit aaae8ea 不变
- **不动 server.py / db.py**：任何"重启后 +1 分钟又能用"的 server 代码
  改动都是猜测性 fix，未在确诊 root cause 之前引入
- **不动 launchd plist**：launchd 服务在 v1.7.3 binary 路径之前，用户决定是否替换

### 当前可用状态（2026-10-20 22:48）
- production server (pid 85243) 在跑，监听 127.0.0.1:8443 (`--disable-https --detach`)
- 当前 GET /api/v1/ping = 200 + login 200 + GET keys 200
- bug 已再次发作：server 内存 3 keys，磁盘 db 实际只有 2 行
- 用户需在使用过程中观察；如再发生 disk I/O error，按 `restart-server.sh`
  临时恢复

### 关键 commit hash
- commit 3d88185 已 force-push amended; GitHub 上 main 的 hash 是 3d88185.
  notes.md 之前写的 1f8633a 是同 commit 的较早 hash (amend 改了 SHA).

## v1.7.3 — server 端 db handle watchdog（**未修问题，仅早期检测器**）

### 症状
- 2026-10-20 用户报告：服务器长时间跑后，「创建 token」返回 200，
  GET /api/v1/keys 也能看到，但 **SQLite 数据库里没有这条记录**。
  重启 server 后写入能恢复一段时间（约 1-3 分钟），但 bug 会再次发生。

### 排查关键观察
- GET /api/v1/keys（server 内存）= N 条
- 直接 `sqlite3 server.db "SELECT * FROM api_keys"` = 0 条
- 服务器进程的 fd 显示打开了 db + WAL（lsof 看到几 MB 的 WAL）
- 但 OS 层 ls -la 看 server.db-wal = 0 字节
- server.db mtime 间歇性更新，重启后 1-3 分钟内 mtime 不再前进
- lsof 显示 server 持有多个指向不同 inode 的 server.db-wal 句柄，
  部分 inode 已被 unlink 但 fd 未释放
- 同 db 文件外部 sqlite3 RO 读 OK；server 进程自己读 OperationalError

### 根因（仍未确诊）
**最可能假设**：macOS APFS + PyInstaller onefile 抽 _MEI 目录的 sqlite3 dylib
+ 长 fd 持有，在某些时序下 server 进程的 sqlite3 handle 跟磁盘 db 脱钩。

代码层未发现 bug —— 隔离环境（同步 sqlite3）行为正常，问题只在 PyInstaller
打包的 server 内部长跑后出现。

### 改动概述（实事求是的版本）
1. **加了 db handle watchdog**：30s 一次，独立连接测一次"写可见性"。
   失败时写 WARNING 日志 + 连续 3 次发 SIGTERM（**无法在生产环境优雅退出**，
   见 v1.7.4 复盘）。
2. 重打包 server binary

### 不动的边界
- launchd plist 不改：v1.7.3 binary 没真正解决问题，重启仍可能再次发作
- db.py 没改：未确诊 root cause 之前任何 PRAGMA 调整都是猜测

### 验证（实事求是的版本）
- 隔离环境（短跑 5 分钟）写入正常
- **生产 server 重启后 1-3 分钟内** bug 仍会复发（见 v1.7.4）

### 关键 commit hash
- `aaae8ea` — feat(server v1.7.3): db handle watchdog +事故复盘文档

## v1.7.2 — 远程模式 HTTP 协议适配（fingerprint 探测跳过）

### 症状
- v1.7.1 引入 HTTP 明文模式后，**客户端「测试连接」仍然报错「无法获取服务器
  指纹（地址错？HTTPS 端口错？）」**，虽然服务器 HTTP 端是通的
  （curl / 浏览器 200 OK）。这是因为 `test_remote` 调用了
  `RemoteClient.get_current_fingerprint()` —— 即便服务器是明文 HTTP，
  该方法仍试图用一个 SSL ctx 发 HTTPS 探测包，永远拿不到证书，返回 None，
  触发报错弹窗。

### 改动概述
1. **`RemoteClient.get_current_fingerprint()`（`remote_client.py`）**：当
   `self.is_http == True` 时**直接返回 `None`**，不发任何网络探测。HTTP 协议
   没有证书 —— 没有「指纹」概念。
2. **`SettingsWindow.test_remote`（`ucopy.py`）**：HTTP 明文模式下直接跳过
   整段 cert 探测与「信任此服务器？」弹窗，走 `login_with_key` + `me()` 流程。
   HTTP 路径写回 cfg 时 `trusted_fingerprint = ""`（与默认一致）。
3. **`RemoteClient.upload_file`（`remote_client.py`）**：原本无论 scheme 都
   走 `http.client.HTTPSConnection`。HTTP 路径会触发 TLS handshake 失败。
   改为按 `self.is_http` 分支：HTTP → `http.client.HTTPConnection`
   （端口默认 80、无 SSL ctx、跳过 `_pin_after_connect`）；HTTPS → 原路径。
4. **`.selftest.py`**：新增 v1.7.2 测试 8 条 —— `get_current_fingerprint` 对 HTTP
   返回 None、`test_remote` 走 `if not is_http_url:` 条件分支、`upload_file` 导入
   `HTTPConnection` 且按 scheme 选默认端口。

### 不动的边界
- v1.7.1 已加的 HTTP 明文警告弹窗保留 —— 测试连接 / 启用前仍弹一次。
- HTTPS 路径不变：自签 cert trust flow + fingerprint pin 逻辑全部保留。
- `TrustedServerStore` 不清空 —— 已存的旧 HTTPS 指纹保留；HTTP 模式下不读也不写。

### 关键 commit hash
- `dfa240f` — fix(remote): HTTP 明文模式跳过证书/指纹探测（test_remote + upload_file）

### 待办（用户 2026-10-20 反馈，未做改动，仅记录）
- **多 token / 多客户端文件区分**：当前 `file_index` 不存 `source_client_id` /
  `key_id`，`storage` 路径只到 `<data_dir>/files/<username>/<rel_path>`。
  后果：同一 U 盘在两台客户端上传 → `rel_path` 撞 → 后上传覆盖前者；
  list API 返回 `name / type / size / mtime / sha256`，无上传来源元数据；
  多 token 用户之间互相看不到对方上传记录。
- **config 多版本**：v1.5.0 设计就没存历史版本，`put_user_config` 只覆写
  `config_json` + `version`（单调递增但不 serve）+ `last_modified`，无法回溯。
  这两项今天暂不动，等用户提优先级时再议。
- **U 盘坏文件弹窗**：用户测 10 个 U 盘只 1 个复现，影响小，决定先观察不修。

## v1.7.1 — 自适应 UI + HTTP 明文模式警告 + 多客户端识别

### 改动概述

#### 1. 设置窗口自适应（小屏 / 高 DPI 完整显示）

- **症状**：v1.7.0 之前的 SettingsWindow 固定尺寸 (`resizable(False, False)`)、固定列宽
  (`Entry(width=45)` / `Listbox(width=60)` / `wraplength=380`)，在低分辨率（1024×768）
  或 Windows DPI 缩放（150% / 200%）下，内容超出窗口右边界或底部被截断。
- **修法**（`ucopy.py::SettingsWindow`）：
  - 外层 `Canvas + vertical Scrollbar`，内容超长时滚动显示
  - `self.win.resizable(True, True)` + `self.win.minsize(480, 420)` —— 可拖拽、最小尺寸
  - 列权重 `columnconfigure(1, weight=1)`，`Entry` 用 `sticky="ew"` —— 横向拉伸
  - 远程状态 Label 用 `bind("<Configure>")` 跟随窗口宽度调整 `wraplength`
  - 鼠标滚轮在 canvas 上自动滚动（仅内容超出时生效）
- **不动的边界**：`FloatingDot` / `LoginWindow` / `RemoteConsentWindow` 等其它窗口不动
  （用户没有反馈，且它们尺寸本身就小）

#### 2. HTTP 明文模式安全警告

- **场景**：v1.7.0 服务端新增 `--disable-https`（CLI + Web GUI 开关），让用户在内网
  部署时可以走明文 HTTP。客户端之前 **强制 https** —— 用户改服务端 HTTP 后，客户端
  一填 URL 就抛 `ValueError("远程模式仅支持 https")`，连不上。
- **设计选择**：用户原话「支持 http 服务器，但是弹出一个安全性警告，不完全阻止用户
  使用 http 服务器」。落地形态：
  - `normalize_server_address` 接受 `http://`（其它非法协议仍拒绝：ftp/ws/file）
  - `RemoteClient.scheme` / `is_http` 属性，UI 层用 `is_http` 决定是否弹警告
  - `_build_opener`：HTTP 走 urllib HTTPHandler（明文，不做证书校验）；HTTPS 走原
    fingerprint pin 路径
  - `_http_insecure_warning(parent, url)`：首次启用 / 测试连接时弹模态警告，含「不再
    提示此服务器」checkbox。已确认过的 URL 不重复弹。
  - 记忆文件：`~/.ucopy_http_acknowledged.json`，按 server_url 维度持久化（与
    `~/.ucopy_trusted_servers.json` 独立，互不影响）
  - 启用路径检查顺序：HTTP 警告 → RemoteConsentWindow 三项 → 写 cfg
- **不动的边界**：服务端没改 —— 用户保留启用 HTTP 的能力，客户端不强制 HTTPS 但要警告

#### 3. 多客户端 / 多 U 盘识别

- **场景**：v1.6.0 引入 `client_id = hostname`，服务器端用 client_id 做独占锁。但同
  hostname 的多台机器（如两台都叫 "DESKTOP-ABC123" 的机器）会互踢独占锁。
- **修法**（`ucopy.py::_default_client_id`）：
  - 默认值改为 `{hostname}-{6hex random}`，每次启动随机后缀不同
  - `SettingsWindow._build_remote_frame` 默认值改用 `_default_client_id()`
  - 已保存到 cfg 的 `client_name` 不变（用户主动改的保留）
- **多 U 盘区分**：`get_drive_info` 已有 GUID 优先 + serial+label fallback，不变。
  已覆盖 FAT32 / exFAT / NTFS 各文件系统唯一标识。
- **不动的边界**：`client_id` 没扩展成「每进程 / 每用户独立」——服务器端独占锁的语义
  不变（同 key 同时只服务一个 client_id）。

### 兼容性

- 旧配置（`client_name` 仍是 hostname）继续工作：默认值用 `_default_client_id()`，
  cfg 里有值就用 cfg 里的值，不主动覆盖用户设置
- `~/.ucopy_http_acknowledged.json` 是新文件，不存在就当全部未确认
- `normalize_server_address` 接受 `http://` 是行为变更：之前会抛错，现在接受
  + UI 弹警告。已存在的 https URL 行为完全不变。

### 测试覆盖（282+ 项全绿）

- `.selftest.py` 第 12 节远程模式测试扩充：
  - `normalize_server_address` 接受 http 多种格式（含 IPv6）
  - `normalize_server_address` 拒绝 ftp/ws/空
  - `RemoteClient.scheme / is_http` 属性正确
  - `TrustedServerStore` 与 HTTP 警告记忆文件独立持久化
  - `SettingsWindow` 源码层断言（`resizable(True, True)` / `minsize` /
    `columnconfigure` / `sticky="ew"` / 外层 Canvas + Scrollbar）
  - `_default_client_id` 两次调用结果不同（带随机后缀）
- `device_indicator.py --selftest` 48/48 项不受影响

### 关键 commit hash

- `03ed968` — feat(v1.7.1): 设置窗口自适应 + HTTP 明文模式警告 + 多客户端识别

