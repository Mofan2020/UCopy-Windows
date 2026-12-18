# UCopy - Windows 后台 U 盘自动复制工具

> **[English README](./README.md)** | 中文

![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11-blue.svg)
![Python](https://img.shields.io/badge/Python-3.11%2B-yellow.svg)
![License](https://img.shields.io/badge/License-MIT-yellow.svg)

UCopy 是一个轻量级的 Windows 后台程序，检测到 U 盘插入时自动把文件复制到指定文件夹，并支持灵活的过滤规则。程序没有任务栏图标，也不使用系统托盘；设置面板通过「认证 U 盘 + 右上角连点三次」打开。

**注意**：请谨慎使用本项目，未经他人允许私自复制/修改他人存储设备内文件属于违法行为。使用本项目造成的任何后果请自行承担，与本项目开发者无关。

---

## 功能特性

- **自动检测**：基于 Windows 设备消息，实时感知 U 盘插入，无需轮询。
- **后台静默复制**：保持原有目录结构，在目标文件夹中创建 `<卷标>_<序列号>` 子目录。
- **可配置规则**：
  - 目标目录必填
  - 可限制 U 盘总文件数 / 总大小，超出阈值整盘不复制
  - 可限制单文件大小（MB），超过则跳过
  - 可设置目标磁盘剩余空间不足（MB）时不复制
  - 支持文件扩展名过滤（如 `.jpg,.png`）
  - 支持文件名正则过滤
- **黑名单 / 白名单双模式**：二选一。黑名单模式下名单内的 U 盘不复制；白名单模式下只有名单内的 U 盘才复制。
- **开机自启动**（可选）：通过注册表实现，可随时开关。
- **U 盘认证**：设置面板必须插着认证 U 盘才能打开；支持严格模式、多只认证 U 盘、一次性备份码。密码与密保问题已移除。没有有效认证 U 盘时不创建右上角点击窗口，不会挡住其它窗口的关闭按钮。
- **静默自动更新**：定期检查 GitHub Releases 的正式版，空闲时替换并重启，不弹任何提示；可在设置面板关闭。
- **智能 diff 复制**：第二次插入同一 U 盘时，按大小 + 修改时间比对；相同跳过，不同覆盖。不会删除目标里已有的其它文件。
- **单文件打包**：可用 PyInstaller 打包成单个 EXE，无需 Python 环境。

## 安装与运行

### 方式一：直接运行 Python 脚本

```bash
pip install pywin32
python ucopy.py
```

首次启动会引导创建认证 U 盘：插入一只 U 盘，选严格模式（可选），点「创建认证 U 盘」。U 盘根目录会写入 `ucprotect.key`，随后显示一次 32 位备份码。创建完成后进入设置面板，配置目标目录并点「保存并隐藏」。

### 方式二：使用预打包的 EXE

从 [Releases](https://github.com/Mofan2020/UCopy-Windows/releases) 下载 `UCopy.exe`，双击运行即可。

> 打包文件基于 AMD64 架构。当前版本为预发布，正式版要等实测确认。

## 命令行参数

| 参数 | 作用 |
|------|------|
| 无参数 | 正常启动，后台运行 |
| `-h` / `--help` | 显示帮助 |
| `--recovery <备份码>` | 用备份码解除认证并重新设置 |
| `autostart`（旧版） | 旧启动项参数，静默忽略并正常启动 |

无法识别的参数一律静默忽略，按正常启动处理；参数解析不弹任何错误提示窗口。

程序是单实例运行的：每次启动会检查 `%USERPROFILE%\ucopy.pid`。文件里的 PID 还活着、并且确认是 UCopy 时，新的启动直接退出;PID 已死、文件损坏或不是 UCopy 时视为残留，覆盖后继续。退出时会删除该文件（只删自己写的那一份）。识别不依赖 exe 文件名：优先看程序创建的互斥体，其次比较可执行文件路径或文件内容摘要，所以改了 exe 名字也能认出来。

打包后的 EXE 是窗口程序，`--help` 会弹一个帮助窗口；从带控制台的构建运行时也会直接打印。

## 使用说明

### 第一次使用

1. 双击 `UCopy.exe`（或运行 `python ucopy.py`）。程序没有主窗口，启动后会弹出「创建认证 U 盘」。
2. 插入一只 U 盘，点「刷新」，在列表里选中它。需要更严格时可以勾选严格模式。
3. 点「创建认证 U 盘」。U 盘根目录会写入 `ucprotect.key`，接着显示一次 32 位备份码。抄写或复制后勾选「我已抄写或复制备份码」，再点「完成」。
4. 自动进入设置面板：选择目标目录，按需设置文件数/大小/扩展名/名单模式，点「保存并隐藏」。
5. 之后程序在后台运行，右上角没有任何图标。

### 日常使用

- 插入 U 盘后自动开始复制，文件落在 `<目标目录>\<卷标>_<序列号>\` 下，保留原来的目录结构。
- 同一只 U 盘再次插入时只处理新增或变化的文件：大小和修改时间都相同就跳过，不同则覆盖。目标目录里多出来的文件不会被删除。
- 目标磁盘剩余空间低于设置的下限时，这次插入不会复制，日志里会写原因。
- 复制期间可以正常拔插其他 U 盘，互不影响。

### 退出程序

打开设置面板，点底部的「退出程序」。退出时会删除 `%USERPROFILE%\ucopy.pid`。如果程序被任务管理器强制结束，PID 文件可能残留，下次启动会自动识别并接管。

### 升级

打包后的版本会在后台检查 GitHub Releases 的正式版，把新的 `UCopy.exe` 下载到 `%LOCALAPPDATA%\UCopy\update`，等设置面板关闭、没有复制任务时自动替换并重启。整个过程静默，不弹窗、不写托盘通知。设置面板里取消勾选「自动更新」可以关掉，改为手动升级。

手动升级：先退出正在运行的 UCopy，再用新版本替换 `UCopy.exe`，重新启动即可。配置、认证状态和已认证的 U 盘都会保留。不要同时保留两个不同位置的 UCopy 在运行；单实例锁只保证用户目录下这一个 PID 文件对应的实例。

### 卸载

1. 打开设置面板，点「退出程序」。
2. 删除 `UCopy.exe` 和 `%USERPROFILE%\.ucopy_settings.json`、`%USERPROFILE%\ucopy.pid`、`%USERPROFILE%\.ucopy_ucprotect.state`。
3. 如果开过开机自启，在设置里取消，或删除注册表 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` 下的 `UCopy`。
4. 需要的话再删除 `%APPDATA%\UCopy`、`%LOCALAPPDATA%\UCopy` 下的状态文件，以及注册表 `HKCU\Software\Skyc8266\UCopy`。删除这些等于解除认证，之后重新安装会重新引导创建认证 U 盘。

## 打开设置面板

1. 插入认证 U 盘（根目录有本机认可的 `ucprotect.key`）。
2. 把鼠标移到屏幕右上角，在约 40×40 像素的范围内连点三次（间隔不超过 1.2 秒）。

右上角**不显示任何东西**：没有圆点、没有颜色、没有提示文字。右上角点击窗口只在插着有效认证 U 盘时创建，没有有效认证 U 盘时不会创建任何窗口，所以不会挡住最大化窗口的关闭按钮。没有有效认证 U 盘时，三击不会出现任何窗口；恢复认证请用命令行参数 `--recovery`。

## U 盘认证

### 首次使用

程序引导你选一只 U 盘创建认证。U 盘根目录写入的 `ucprotect.key` 只对本机有效，包含实例 ID、密钥 ID、U 盘识别号和 HMAC 签名，不含可用于解密的密钥。

### 严格模式

开启后，认证 U 盘必须与创建认证时的 U 盘识别号（卷 GUID，取不到时退回序列号）一致。把 `ucprotect.key` 复制到另一只 U 盘不会通过验证。重新格式化 U 盘会改变识别号，旧认证随即失效，需要重新安装认证。

### 为其他 U 盘安装认证

插入一只有效认证 U 盘，再插入目标 U 盘，在设置面板「U 盘认证」里点「为其他 U 盘安装认证」。安装不会改变备份码，也不会影响已有的认证 U 盘。

### 备份码

创建认证后显示一次，32 位十六进制，分为 8 位一组。它只保存 PBKDF2-SHA256 哈希，无法再查看第二次。

认证 U 盘全部丢失时，退出正在运行的 UCopy，然后在命令行运行：

```powershell
UCopy.exe --recovery "你的备份码"
```

备份码正确时，UCopy 会解除认证并自动引导创建新的认证 U 盘，重设后给出新的备份码。如果还有实例在运行，命令会先询问是否关闭它。备份码会出现在命令行历史里，用完可以清理历史。

**备份码丢了、认证 U 盘也全丢了，就没有恢复手段。** 这是设计上的取舍：能绕过认证的后门同时也能被别人用来绕过认证。

### 防删除

认证状态同时保存在多处：

- `%USERPROFILE%\.ucopy_settings.json` 的 `ucprotect` 段
- `%USERPROFILE%\.ucopy_ucprotect.state`
- `%APPDATA%\UCopy\ucprotect.state`
- `%LOCALAPPDATA%\UCopy\ucprotect.state`
- `%PROGRAMDATA%\UCopy\ucprotect.state`（可写时）
- 注册表 `HKCU\Software\Skyc8266\UCopy` 的 `ProtectState`

除配置文件外，副本都用 DPAPI 加密（绑定当前 Windows 用户）。删掉配置文件、删掉其中某一份副本，启动时都会从其余位置恢复并补回配置，认证不会因此解除。配置文件本身写入后设为隐藏，写入使用临时文件 + 原子替换。

要彻底移除认证，只有两条路：用命令行 `--recovery` 重置，或者同时删除上述全部位置（需要刻意操作）。程序界面里不提供「忘记认证」按钮。

## 配置说明

所有设置保存在 `%USERPROFILE%\.ucopy_settings.json`：

| 设置项 | 说明 |
|--------|------|
| 目标目录 | 文件复制的根目录，**必填** |
| 最大文件数 | U 盘文件总数超过此值则不复制，0 表示不限制 |
| 最大总大小(MB) | U 盘文件总大小超过此值则不复制，0 表示不限制 |
| 跳过单文件大于(MB) | 单个文件大小超过此值则跳过，0 表示不限制 |
| 目标空间不足(MB) | 目标磁盘剩余空间小于此值时不复制，0 表示不限制 |
| 扩展名 | 以逗号分隔，如 `.jpg,.png,.pdf`，空表示不过滤 |
| 文件名正则 | 符合正则表达式的文件才复制，空表示不过滤 |
| 开机自动启动 | 勾选后写入注册表，随系统启动 |
| 自动更新 | 后台静默检查并安装正式版更新，默认开启 |
| 名单模式 | `blacklist` 黑名单模式 / `whitelist` 白名单模式，二选一 |
| ucprotect | U 盘认证状态，不要在文件里手改 |

## U 盘名单（黑名单 / 白名单）

| 模式 | 含义 | 名单内的 U 盘 | 名单外的 U 盘 |
|------|------|----------------|----------------|
| **黑名单模式**（默认） | 名单内的不复制 | 不复制 | 复制 |
| **白名单模式** | 只有名单内的才复制 | 复制 | 不复制 |

在设置面板切换模式后立即生效并自动保存。白名单模式下新插入的 U 盘默认不在名单里，因此不会被复制。从旧版本升级时，原黑名单中的 U 盘会按当前模式做语义转换。

## 目录结构示例

目标目录为 `D:\Backup`，U 盘卷标 `MyDrive`，序列号 `1234ABCD`：

```
D:\Backup\MyDrive_1234ABCD\
├── 文档\
│   └── 报告.docx
├── 照片\
│   └── 风景.jpg
└── ...
```

## 自行打包

```bash
pip install pyinstaller pywin32
pyinstaller --onefile --windowed --name UCopy --icon assets/blank.ico ucopy.py
```

生成 `dist\UCopy.exe`。`assets/blank.ico` 是完全透明的图标，用于避免 EXE 使用 PyInstaller 默认图标。

仓库包含 `.github/workflows/build.yml`，每次推送会在 Windows runner 上构建，tag 推送时生成预发布 Release。

## 常见问题

**Q: 程序启动后没有界面？**
A: 正常现象。程序常驻后台，右上角没有任何可见内容。插着认证 U 盘时，右上角才存在点击区域，连点三次打开设置面板；没有有效认证 U 盘时不创建该区域，不会挡住其它窗口的关闭按钮。

**Q: 三击右上角没反应？**
A: 确认插入的是认证 U 盘，且没有开严格模式后用错 U 盘。没有有效认证时三击不会打开任何窗口；恢复认证请用 `UCopy.exe --recovery "备份码"`，失败原因会写进日志。

**Q: 怎么退出 UCopy？**
A: 打开设置面板，点底部的「退出程序」。

**Q: 复制的文件覆盖了原有文件？**
A: 不会无脑覆盖。每次插入 U 盘时按「文件大小 + 修改时间」比对：相同跳过，不同才覆盖。目标里有但 U 盘里没有的文件会保留。

**Q: 开机自启无效？**
A: 请以**非管理员**权限运行程序，注册表写入路径为 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`。程序每次启动都会校验 `UCopy` 启动项，发现路径过期、带旧参数或被任务管理器禁用时会自动改写为当前 EXE 并重新启用。

**Q: 删掉配置文件后认证还在吗？**
A: 还在。认证状态有多份冗余副本，删掉配置文件或其中一份副本都不会解除认证。要解除只能运行 `UCopy.exe --recovery "备份码"`，或手动删除所有副本与注册表值。

## UCopy Server

服务器独立 Python 项目（纯标准库，可单文件打包），提供 HTTPS/HTTP + 多用户 + Web GUI，给 UCopy 客户端上传文件、同步配置。源码在 `ucopy_server/`。

### 平台与产物

| 平台 | 产物 | HTTPS | 自启动托管 |
|---|---|---|---|
| macOS arm64 | `UCopy-Server-macos-arm64` | 系统自带 openssl | launchd |
| Windows x64 | `UCopy-Server-Windows-x64.exe` | 需要 OpenSSL 或 Git for Windows；找不到时自动以 HTTP 启动并在日志里提示 | 无（用 `--detach` 后台运行） |
| Linux | 源码运行 | 系统 openssl | 无 |

Windows 上安装 [Git for Windows](https://git-scm.com/download/win)（自带 `openssl.exe`）或 OpenSSL 后，HTTPS 会自动可用；也可以用 `--disable-https` 明确走 HTTP（仅建议在内网使用）。

### 默认数据路径

| 平台 | 默认数据目录 |
|---|---|
| macOS / Linux | `~/UCopyServer/` |
| Windows | `%USERPROFILE%\UCopyServer\` |

目录内容：`server.json`（端口/绑定地址/admin 初始密码）、`server.db`（SQLite）、`server.log` / `server.pid`（`--detach` 模式）、`cert.pem` / `key.pem`（自签证书）、`files/<username>/`（上传文件）。

### 命令行参数

```bash
UCopy-Server-macos-arm64 [选项]
UCopy-Server-windows-x64.exe [选项]
```

| 参数 | 默认 | 说明 |
|---|---|---|
| `--port PORT` | 8443 | 监听端口 |
| `--bind-host HOST` | `::`（IPv6 双栈） | `0.0.0.0` 仅 IPv4；`127.0.0.1` 仅本机；具体 IPv6 直接写 |
| `--data-dir DIR` | `~/UCopyServer/` | 数据目录 |
| `--detach` | — | 后台运行；macOS/Linux fork，Windows 用 DETACHED_PROCESS；日志写 `<data-dir>/server.log` |
| `--stop` | — | 停止 `--detach` 的后台进程（macOS/Linux SIGTERM→SIGKILL；Windows taskkill） |
| `--log-file PATH` | `<data-dir>/server.log` | 自定义日志路径 |
| `--pid-file PATH` | `<data-dir>/server.pid` | 自定义 PID 文件 |
| `--init-only` | — | 只初始化（证书 + admin 密码），不启动服务 |
| `--print-admin-password` | — | 打印当前 admin 密码 |
| `--no-autostart` | — | 不注册 macOS launchd 自启动 |
| `--disable-https` | — | 强制 HTTP；持久化到 `server.json`，重启生效 |

### 后台运行

macOS / Linux：

```bash
./UCopy-Server-macos-arm64 --data-dir ~/UCopyServer --detach
./UCopy-Server-macos-arm64 --data-dir ~/UCopyServer --stop
```

Windows（PowerShell / cmd）：

```powershell
.\UCopy-Server-Windows-x64.exe --data-dir "$env:USERPROFILE\UCopyServer" --detach
.\UCopy-Server-Windows-x64.exe --data-dir "$env:USERPROFILE\UCopyServer" --stop
```

Windows 的 Web GUI「应用并重启」会在 2 秒后自动拉起新进程；macOS 由 launchd 接管重启。

### 构建

macOS：

```bash
bash build_macos.sh
```

Windows：

```powershell
python build_windows.py
```

CI：`.github/workflows/build-server.yml` 在 macos-15 与 windows-latest 上分别构建，tag 推送时两个产物一起上传到同一次 Release。

## 远程模式

UCopy 可连接远程服务器，把本地拷贝到的文件自动上传，并在多台机器之间同步配置。

**认证方式为 API Key**：服务器账号密码只在 Web GUI 里用，客户端只持有 key。key 可以随时吊销。

### 启用步骤

1. 启动 `ucopy_server`（源码或单文件产物）。首次启动生成自签证书 + 初始管理员密码（打印到终端）。
2. 在服务器 Web GUI 创建 API Key：`https://服务器地址:8443/` → 「API Keys」→ 创建 → 复制完整 key（只显示一次）。
3. UCopy 设置面板「远程模式」：填服务器地址、API Key、本机名称 → 「测试连接」→ 首次连接确认证书指纹。
4. 勾选「启用远程模式」，完成三项强制确认。启用前会先验证一次连接，失败会复位勾选框。
5. 之后复制完成的文件会按 sha256 比对后自动上传。

### Key 独占锁与心跳

- 每个 key 同一时间只能被一台客户端使用
- 客户端每 40 秒发一次心跳；2 分钟没心跳自动释放锁
- 新客户端用同一个 key 登录会接管连接，原客户端收到锁丢失提示
- Web GUI 可以「踢下线」或删除 key

### 安全说明

- 服务器账号密码从不发给客户端，客户端只用 API Key
- 数据库只存 key 的 token hash 与 PBKDF2-SHA256（200k 次迭代）secret hash
- 客户端 key 存储：Windows DPAPI；macOS Keychain；Linux machine-id 派生密钥；不支持时拒绝保存
- HTTPS 自签证书，首次信任后按 fingerprint pinning 校验
- 配置同步会剥除 `security.*` 与整个 `ucprotect` 段（U 盘认证状态绝不上传）
- HTTP 明文模式首次启用会弹安全警告

### 协议契约

完整 API 契约见 [`ucopy_server/PROTOCOL.md`](ucopy_server/PROTOCOL.md)。

## 技术栈

- Python 3.11+
- `pywin32` – Windows API 调用
- `tkinter` – 设置界面与右上角点击区域
- `hashlib` / `hmac` / `secrets` – U 盘认证与备份码
- `http.server` + `sqlite3` + `ssl`（stdlib）– 远程模式服务器
- `PyInstaller` – 打包
