# UCopy 开发笔记

## 现状速览

- **是什么**：Windows 的 U 盘复制工具。复制文件 + 用一枚小圆点提示摄像头/麦克风
  是否被别的程序占用 + 可选把文件同步到自建服务器。
- **状态**：2026-10-31 起长期不维护，除非出严重问题。
- **UI 硬规则**：除启动时右上角那枚 6px 小圆点及其变色外，**不得做任何主动性反馈**
  ——不弹窗、不托盘通知、不主动弹日志。改 `device_indicator.py` 后必须
  `python3 device_indicator.py --selftest`（48/48）与 `python3 .selftest.py` 双绿。

### 三块功能

**复制**（`ucopy.py`）
智能 diff：目标存在且大小相同、mtime 差在 1 秒容差内就跳过；目标里有而 U 盘里没有的
文件**不删**。用 `os.replace` 做原子覆盖（Windows 上 `os.rename` 遇已存在的目标会抛
`FileExistsError`）。每次复制前清掉上次中断留下的 `.ucopy` 临时文件。

**占用指示灯**（`device_indicator.py`）
摄像头按 5 个 GUID 枚举（`GUID_DEVCLASS_CAMERA`、`GUID_DEVINTERFACE_VIDEO_DEVICE`、
`KSCATEGORY_VIDEO_CAMERA`、`KSCATEGORY_CAPTURE`、`KSCATEGORY_VIDEO`），× 3 种共享模式
× 2 种设备路径共 6 种打开策略；麦克风 waveIn 与 WASAPI 双源判定，任一为 True 即占用。
探测失败返 `None`（未知）而不是 False——宁可漏检不误亮。
1Hz 轮询，空闲自动降到 5s；未知状态期间绝不降频。

**远程模式**（`remote_client.py` + `ucopy_server/`）
服务器是独立包，纯标准库（`http.server` + `sqlite3` + `ssl`），不引第三方依赖；
PBKDF2-SHA256 × 200k 密码哈希，会话用 sha256 token。客户端密码**绝不存盘**，
只留在会话里。启用远程模式要过强制确认弹窗，三项 checkbox 全部勾选才行。
服务器在 macOS 上只支持 arm64（Python 3.13 + PyInstaller 6.x 无法交叉构建 x86_64）。

### 下面这些版本记录是逐版的

v1.7.7 → v1.7.1 是远程模式这条线（最近修的几个坑）。v1.4.2 / v1.4.3 / v1.5.0
在 [notes-history.md](notes-history.md)。

---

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

