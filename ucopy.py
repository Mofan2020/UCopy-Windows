import os
import sys
import re
import json
import time
import atexit
import hashlib
import secrets
import datetime
import threading
import queue
import logging
import logging.handlers
import subprocess
from copy import deepcopy
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

try:
    import winreg
except ImportError:  # 非 Windows（本地自测在 macOS 上跑）
    winreg = None

import win32api
import win32con
import win32file
import win32gui
import win32gui_struct
import pythoncom

import ucprotect
import ucopy_update
remote_client = None
REMOTE_CLIENT_AVAILABLE = False
try:
    import remote_client as _rc
    remote_client = _rc
    REMOTE_CLIENT_AVAILABLE = True
except ImportError:
    pass

# ---------- 全局配置 ----------
APP_VERSION = "1.9.3"
CONFIG_PATH = os.path.join(os.path.expanduser("~"), ".ucopy_settings.json")

DEFAULT_CONFIG = {
    "target_folder": "",
    "max_total_files": 0,
    "max_total_size_mb": 0,
    "max_single_file_mb": 0,
    "min_free_space_mb": 100,
    "extensions": "",
    "regex_pattern": "",
    "auto_start": False,
    # 静默自动更新：定期检查 GitHub Releases 的正式版，下载后在空闲时替换并重启。
    # 不弹任何提示；设置面板里可以关掉。检查间隔单位是分钟（5 ~ 10080）。
    "auto_update": True,
    "auto_update_interval": 360,
    # 名单模式二选一：
    #   "blacklist"  黑名单模式 —— 只有在名单里的 U 盘才跳过复制
    #   "whitelist"  白名单模式 —— 只有在名单里的 U 盘才复制
    "device_list_mode": "blacklist",
    # known_devices[uid] = {"label": str, "first_seen": str, "listed": bool}
    # "listed" 的含义随模式变化：黑名单下 true=拉黑，白名单下 true=放行
    "known_devices": {},
    # U 盘认证状态（见 ucprotect 模块）。密码与密保问题已移除。
    "ucprotect": {},
    # 远程模式（v1.6.0）：用 API key 连接远程服务器上传拷贝到的文件 + 同步配置
    "remote": {
        "enabled": False,
        "server_url": "",
        # v1.6.0：本机名称（显示在服务器 Web GUI 的「使用中」状态，也是独占锁的 client_id）
        "client_name": "",
        # 自动上传拷贝到本地的文件（受 extensions/regex_pattern/max_single_file_mb 过滤）
        "auto_upload": True,
        # v1.6.0：API key 的加密存储串（DPAPI / Keychain / 机器绑定 AES）。
        # 不含明文 key —— 真正的值由 ucopy_credentials 模块管理
        "api_key_enc": "",
        # 远程服务器 TLS 证书指纹（SHA-256 DER hex），首次信任后由客户端持久化
        # 这里只保存一份"上次信任的指纹"用于 UI 显示；实际信任列表在 ~/.ucopy_trusted_servers.json
        "trusted_fingerprint": "",
        # 上次拉取/推送的时间戳与错误（UI 显示用）
        "last_error": "",
        "last_upload_at": "",
        "last_config_sync_at": "",
    },
}

# ---------- 名单模式（黑名单 / 白名单，二选一）----------
LIST_MODE_LABELS = {
    "blacklist": "黑名单模式",
    "whitelist": "白名单模式",
}

def normalize_list_mode(mode):
    """把任意输入收敛成合法的名单模式，非白名单一律按黑名单处理。"""
    return "whitelist" if mode == "whitelist" else "blacklist"

def list_mode_noun(mode):
    """当前模式下，把"被列入名单"称作什么（黑/白）。"""
    return "白名单" if normalize_list_mode(mode) == "whitelist" else "黑名单"

def is_device_allowed(info, mode):
    """
    判断设备在当前模式下是否允许复制。
    blacklist: 不在黑名单里 -> 允许
    whitelist: 在白名单里   -> 允许
    """
    listed = bool(info.get("listed", False))
    return listed if normalize_list_mode(mode) == "whitelist" else not listed


def parse_recovery_code(argv):
    """从命令行参数里取 --recovery <code>。

    没有该参数返回 None；有参数但缺值或为空时抛 ValueError。
    备份码本身由 ucprotect.normalize_backup_code 负责去掉空格/连字符。
    """
    args = list(argv or [])
    for item in args:
        if item.startswith("--recovery="):
            code = item.split("=", 1)[1].strip()
            if not code:
                raise ValueError(
                    '--recovery 的备份码不能为空，例如：UCopy.exe --recovery "你的备份码"')
            return code
    if "--recovery" not in args:
        return None
    index = args.index("--recovery")
    if index + 1 >= len(args):
        raise ValueError(
            '--recovery 需要一个备份码，例如：UCopy.exe --recovery "你的备份码"')
    code = args[index + 1].strip()
    if not code:
        raise ValueError(
            '--recovery 的备份码不能为空，例如：UCopy.exe --recovery "你的备份码"')
    return code


HELP_TEXT = """UCopy - Windows U 盘自动复制工具

用法:
  UCopy.exe                     正常启动并在后台运行
  UCopy.exe -h, --help          显示本帮助
  UCopy.exe --recovery <备份码>  认证 U 盘全部丢失时，用创建认证时显示的
                                32 位备份码解除认证并重新设置

说明:
  - 单实例运行：同一时间只允许一个 UCopy 进程。
  - 认证 U 盘插好后，在屏幕右上角连点三次打开设置面板。
"""


def parse_cli(argv):
    """解析命令行。返回 ("run" | "help" | "recovery", 备份码或 None)。

    旧版开机启动项带过 `autostart` 参数，新版本必须静默接受；其它无法识别的
    参数也一律忽略、按正常启动处理。这条路径不能弹任何提示窗口（开机自启时
    没有人在屏幕前看着），也不因为参数错误而阻止程序运行。
    """
    args = [str(a) for a in (argv or [])]
    legacy_noop = {"autostart", "--autostart", "-autostart", "/autostart"}
    args = [a for a in args if a.strip().lower() not in legacy_noop]
    if "-h" in args or "--help" in args:
        return "help", None
    try:
        code = parse_recovery_code(args)
    except ValueError:
        # 不完整的 --recovery 参数静默按正常启动处理，不弹参数错误窗口
        code = None
    if code is not None:
        return "recovery", code
    return "run", None


def show_help():
    """显示帮助。有终端就打印，否则（windowed exe）用消息框。"""
    printed = False
    try:
        if sys.stdout is not None and sys.stdout.isatty():
            print(HELP_TEXT)
            printed = True
    except Exception:
        pass
    if printed:
        return
    try:
        root = tk.Tk()
        root.withdraw()
        messagebox.showinfo("UCopy 帮助", HELP_TEXT)
        root.destroy()
    except Exception:
        pass


# ---------- 静默：抑制系统/未捕获异常弹窗 ----------
SEM_FAILCRITICALERRORS = 0x0001
SEM_NOGPFAULTERRORBOX = 0x0002
SEM_NOOPENFILEERRORBOX = 0x8000


def suppress_system_error_dialogs():
    """禁止 Windows 为 UCopy 弹出系统级 I/O / 严重错误对话框。

    访问损坏的 U 盘文件、设备掉线、读盘失败时，Windows 默认可能为进程弹出
    「驱动器有问题」「请插入磁盘」之类的系统模态框。SEM_FAILCRITICALERRORS
    让这些 I/O 失败直接返回错误码，SEM_NOGPFAULTERRORBOX 禁止崩溃对话框，
    SEM_NOOPENFILEERRORBOX 禁止找不到文件时的系统提示。
    """
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.SetErrorMode.argtypes = [ctypes.c_uint]
        k32.SetErrorMode.restype = ctypes.c_uint
        flags = (SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX
                 | SEM_NOOPENFILEERRORBOX)
        k32.SetErrorMode(flags)
        try:
            k32.SetThreadErrorMode.argtypes = [
                ctypes.c_uint, ctypes.POINTER(ctypes.c_uint)]
            k32.SetThreadErrorMode.restype = ctypes.c_bool
            previous = ctypes.c_uint(0)
            k32.SetThreadErrorMode(flags, ctypes.byref(previous))
        except Exception:
            pass
        return True
    except Exception:
        return False


def install_silent_exception_handlers():
    """未捕获异常只写日志，不让解释器/打包器弹错误框。"""
    def _log_exception(exc_type, exc, tb):
        try:
            logging.getLogger("UCopy").error(
                "未捕获异常", exc_info=(exc_type, exc, tb))
        except Exception:
            pass

    def _thread_excepthook(args):
        _log_exception(args.exc_type, args.exc_value, args.exc_traceback)

    sys.excepthook = _log_exception
    try:
        threading.excepthook = _thread_excepthook
    except Exception:
        pass


# 单实例锁：~/ucopy.pid 记录拥有者 PID。文件里 PID 存活且确认是 UCopy 时，
# 新实例不启动；否则视为残留，覆盖后继续。退出时只由拥有者删除。
INSTANCE_PID_PATH = os.path.join(os.path.expanduser("~"), "ucopy.pid")
_INSTANCE_MUTEX = None


def write_instance_pid(pid=None):
    try:
        with open(INSTANCE_PID_PATH, "w", encoding="utf-8") as f:
            f.write(str(pid if pid is not None else os.getpid()))
    except OSError:
        pass


def read_instance_pid():
    try:
        with open(INSTANCE_PID_PATH, "r", encoding="utf-8") as f:
            value = f.read().strip()
        return int(value) if value.isdigit() else None
    except (OSError, ValueError):
        return None


def release_instance_pid():
    """退出时清掉 PID 文件。只有内容是本进程 PID 时才删，避免误删别人的。"""
    try:
        if read_instance_pid() == os.getpid():
            os.remove(INSTANCE_PID_PATH)
    except OSError:
        pass


def is_pid_alive(pid):
    if not pid or pid <= 0:
        return False
    if sys.platform == "win32":
        try:
            handle = win32api.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED
            exit_code = win32api.GetExitCodeProcess(handle)
            win32api.CloseHandle(handle)
            return exit_code == 259  # STILL_ACTIVE
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def terminate_pid(pid):
    """结束指定进程（仅用于 --recovery 关闭旧实例）。"""
    if not pid or pid <= 0:
        return False
    if sys.platform == "win32":
        try:
            handle = win32api.OpenProcess(0x0001, False, pid)  # PROCESS_TERMINATE
            win32api.TerminateProcess(handle, 1)
            win32api.CloseHandle(handle)
            return True
        except Exception:
            return False
    try:
        os.kill(pid, 15)
        return True
    except OSError:
        return False


def _ucopy_mutex_name(pid):
    return f"Local\\UCopy-{pid}"


def create_instance_marker():
    """创建以本进程 PID 命名的互斥体。

    其它实例靠它判断「这个 PID 是不是 UCopy」，与 exe 文件名无关。
    """
    global _INSTANCE_MUTEX
    if sys.platform != "win32" or _INSTANCE_MUTEX:
        return
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL,
                                     wintypes.LPCWSTR]
        k32.CreateMutexW.restype = wintypes.HANDLE
        _INSTANCE_MUTEX = k32.CreateMutexW(
            None, False, _ucopy_mutex_name(os.getpid()))
    except Exception:
        _INSTANCE_MUTEX = None


def _mutex_exists(pid):
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenMutexW.argtypes = [wintypes.DWORD, wintypes.BOOL,
                                   wintypes.LPCWSTR]
        k32.OpenMutexW.restype = wintypes.HANDLE
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL
        handle = k32.OpenMutexW(0x00100000, False,  # SYNCHRONIZE
                                _ucopy_mutex_name(pid))
        if handle:
            k32.CloseHandle(handle)
            return True
    except Exception:
        pass
    return False


def _process_image_path(pid):
    """Windows：取目标进程的可执行文件绝对路径。失败返回空串。"""
    if sys.platform != "win32":
        return ""
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL,
                                    wintypes.DWORD]
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD)]
        k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL
        handle = k32.OpenProcess(0x1000, False, pid)
        if not handle:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(32768)
            size = wintypes.DWORD(len(buf))
            if k32.QueryFullProcessImageNameW(handle, 0, buf,
                                              ctypes.byref(size)):
                return buf.value
        finally:
            k32.CloseHandle(handle)
    except Exception:
        pass
    return ""


def _file_sha256(path):
    try:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return ""


def _process_cmdline(pid):
    """POSIX 开发环境用：读目标进程命令行。"""
    try:
        proc_path = f"/proc/{pid}/cmdline"
        if os.path.exists(proc_path):
            with open(proc_path, "rb") as f:
                return f.read().replace(b"\0", b" ").decode(errors="replace")
    except OSError:
        pass
    try:
        result = subprocess.run(
            ["ps", "-p", str(pid), "-o", "command="],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=2, encoding="utf-8", errors="replace")
        return result.stdout or ""
    except Exception:
        return ""


def process_is_ucopy(pid):
    """判断一个存活 PID 是否是 UCopy。

    Windows 不靠 exe 文件名：优先看本程序创建的互斥体
    （Local\\UCopy-<pid>），其次比较可执行文件路径或文件内容摘要。
    这样用户改 exe 名字也能认出来。
    """
    if not is_pid_alive(pid):
        return False
    if sys.platform == "win32":
        if _mutex_exists(pid):
            return True
        theirs = _process_image_path(pid)
        if not theirs:
            return False
        if getattr(sys, "frozen", False):
            ours = os.path.abspath(sys.executable)
            if os.path.normcase(os.path.abspath(theirs)) == \
                    os.path.normcase(ours):
                return True
            ours_hash = _file_sha256(ours)
            return bool(ours_hash) and ours_hash == _file_sha256(theirs)
        # 开发模式（python.exe）：只能看命令行
        return "ucopy" in _process_cmdline(pid).lower() or \
            "ucopy" in os.path.basename(theirs).lower()
    return "ucopy" in _process_cmdline(pid).lower()


def find_running_instance():
    """返回正在运行的 UCopy PID；没有则 None。PID 文件损坏/进程已死都算没有。"""
    pid = read_instance_pid()
    if pid and pid != os.getpid() and process_is_ucopy(pid):
        return pid
    return None


def claim_instance_pid():
    """尝试成为唯一实例。成功时写 PID 文件、创建互斥体并注册退出清理。"""
    pid = read_instance_pid()
    if pid and pid != os.getpid() and process_is_ucopy(pid):
        return False
    write_instance_pid()
    create_instance_marker()
    atexit.register(release_instance_pid)
    return True


def get_config():
    if not os.path.exists(CONFIG_PATH):
        return deepcopy(DEFAULT_CONFIG)
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        for k, v in DEFAULT_CONFIG.items():
            if k not in cfg:
                cfg[k] = v if not isinstance(v, (dict, list)) else (
                    {**v} if isinstance(v, dict) else list(v)
                )
        # 名单模式归一化
        cfg["device_list_mode"] = normalize_list_mode(cfg.get("device_list_mode"))
        # 自动更新开关：旧配置没有这个键时默认开启
        cfg["auto_update"] = bool(cfg.get("auto_update", True))
        # 自动更新检查间隔（分钟），非法值收敛到 5 ~ 10080
        cfg["auto_update_interval"] = ucopy_update.normalize_interval_minutes(
            cfg.get("auto_update_interval", ucopy_update.DEFAULT_INTERVAL_MINUTES))
        # 已移除的功能从旧配置里清掉：占用指示灯参数、密码/密保段
        for legacy_key in ("indicator_slowdown", "indicator_active_interval",
                           "indicator_idle_interval"):
            cfg.pop(legacy_key, None)
        cfg.pop("security", None)
        # U 盘认证段必须是 dict；空 dict 表示还没建立认证
        if not isinstance(cfg.get("ucprotect"), dict):
            cfg["ucprotect"] = {}
        # 远程模式段类型归一化
        rem = cfg.setdefault("remote", {})
        if not isinstance(rem, dict):
            rem = {}
            cfg["remote"] = rem
        for k, default in (
            ("enabled", False),
            ("server_url", ""),
            ("client_name", ""),
            ("auto_upload", True),
            ("api_key_enc", ""),
            ("trusted_fingerprint", ""),
            ("last_error", ""),
            ("last_upload_at", ""),
            ("last_config_sync_at", ""),
        ):
            if k not in rem or rem[k] is None:
                rem[k] = default
        rem["enabled"] = bool(rem.get("enabled"))
        rem["auto_upload"] = bool(rem.get("auto_upload"))
        rem["server_url"] = str(rem.get("server_url") or "")
        rem["client_name"] = str(rem.get("client_name") or "")
        rem["api_key_enc"] = str(rem.get("api_key_enc") or "")
        # v1.6.0: 移除已废弃的 username 字段（v1.5.x 用）
        rem.pop("username", None)
        rem.pop("password", None)
        # 旧版本用 blacklisted 字段表示"在黑名单里"，迁移成通用的 listed。
        # 迁移必须结合当前模式：白名单模式下 listed 的含义与 blacklisted 相反。
        mode = cfg["device_list_mode"]
        for info in cfg.get("known_devices", {}).values():
            if "listed" not in info and "blacklisted" in info:
                was_blacklisted = bool(info["blacklisted"])
                info["listed"] = (not was_blacklisted) if mode == "whitelist" else was_blacklisted
        for info in cfg.get("known_devices", {}).values():
            info.pop("blacklisted", None)
        return cfg
    except Exception as e:
        # 以前这里是无声 except，读失败就回退默认值——用户配置被悄悄清空，
        # 且没有任何线索可查。至少留一条日志。
        try:
            logging.getLogger("UCopy").error(f"读取配置失败，已回退默认配置: {e}")
        except Exception:
            pass
        return deepcopy(DEFAULT_CONFIG)

def save_config(cfg):
    """
    原子写入配置文件：先写临时文件再改名，避免中途崩溃/断电留下半截 JSON。
    半截 JSON 会让 get_config 解析失败；认证状态另有冗余副本，读失败也不会
    丢认证（见 ucprotect.load_state）。

    写完后把配置文件设为隐藏（Windows），减少误删、误改的机会。
    """
    tmp = CONFIG_PATH + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, CONFIG_PATH)
        try:
            if sys.platform == "win32":
                import ctypes
                ctypes.windll.kernel32.SetFileAttributesW(str(CONFIG_PATH), 0x2)
            else:
                os.chmod(CONFIG_PATH, 0o600)
        except Exception:
            pass
    except Exception as e:
        try:
            logging.getLogger("UCopy").error(f"保存配置失败: {e}")
        except Exception:
            pass
        raise


# ---------- v1.6.0: API key 加密存储（DPAPI / Keychain / machine-bound） ----------

def _default_client_id() -> str:
    """默认客户端标识：机器名 + 短随机后缀。

    v1.7.1：固定加 6 位 hex 随机后缀，避免同 hostname 的多台机器（或同名机器
    互踢时）撞 client_id 抢占独占锁。后缀以 "-" 与主机名分隔，仍然人眼可读。
    """
    try:
        import socket as _s
        host = (_s.gethostname() or "ucopy").strip() or "ucopy"
    except Exception:
        host = "ucopy"
    # 取 hostname 前 40 字符，去掉非法字符
    safe = "".join(ch for ch in host if ch.isalnum() or ch in "-_.")
    safe = (safe or "ucopy")[:40]
    suffix = secrets.token_hex(3)  # 6 hex chars
    cid = f"{safe}-{suffix}"
    return cid[:64]


def _remote_key_account(cfg) -> str:
    """Keychain/DPAPI 的 account 名：服务器地址 + 客户端名，避免多服务器混淆。"""
    rem = (cfg or {}).get("remote", {}) or {}
    url = (rem.get("server_url") or "").strip() or "default"
    name = (rem.get("client_name") or "").strip() or "ucopy"
    return f"{url}|{name}"


def load_remote_key(cfg) -> str:
    """从加密存储读 API key；失败返回空串。"""
    try:
        rem = (cfg or {}).get("remote", {}) or {}
        blob = rem.get("api_key_enc") or ""
        if not blob:
            return ""
        import ucopy_credentials as _cred
        return _cred.load_secret(_remote_key_account(cfg), blob) or ""
    except Exception:
        return ""


def save_remote_key(cfg, api_key: str) -> bool:
    """把 API key 加密后写进 cfg["remote"]["api_key_enc"]。

    返回 True 表示已安全保存；False 表示加密后端不可用（调用方**不应**明文存）。
    注意：这里只改内存 cfg，写盘由调用方 save_config。
    """
    if not api_key:
        return False
    try:
        import ucopy_credentials as _cred
        if not _cred.is_supported():
            return False
        blob = _cred.save_secret(_remote_key_account(cfg), api_key)
        if not blob:
            return False
        cfg.setdefault("remote", {})["api_key_enc"] = blob
        return True
    except Exception:
        return False


def clear_remote_key(cfg) -> None:
    """清掉存储的 key。"""
    try:
        import ucopy_credentials as _cred
        rem = (cfg or {}).get("remote", {}) or {}
        blob = rem.get("api_key_enc") or ""
        if blob:
            _cred.delete_secret(_remote_key_account(cfg), blob)
        rem.pop("api_key_enc", None)
    except Exception:
        pass


# ---------- v1.7.1: HTTP 明文模式安全警告 ----------
# 设计：用户用 http:// 服务器时（仅内网自托管场景），首次启用/测试连接要
# 弹「明文传输」警告。含「不再提示此服务器」勾选，勾选后存到独立记忆文件。
# 记忆文件按 server_url 维度，与 TrustedServerStore 无关 —— https 模式不写入。
HTTP_WARNING_FILE = os.path.join(os.path.expanduser("~"),
                                  ".ucopy_http_acknowledged.json")


def _load_http_warning_acks() -> dict:
    """读取 HTTP 警告已确认列表（{server_url: True}）。损坏文件返回空 dict。"""
    try:
        if os.path.exists(HTTP_WARNING_FILE):
            with open(HTTP_WARNING_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def _save_http_warning_acks(data: dict) -> None:
    """写 HTTP 警告记忆文件（原子写：tmp + os.replace）。"""
    try:
        tmp = HTTP_WARNING_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, HTTP_WARNING_FILE)
    except Exception:
        # 写失败 → 静默；下次再问用户（不要 raise 让弹窗路径崩）
        pass


def has_http_warning_ack(server_url: str) -> bool:
    """该 server_url 是否已被用户确认过 HTTP 明文警告？"""
    if not server_url:
        return False
    try:
        from remote_client import normalize_server_address
        key = normalize_server_address(server_url).lower()
    except Exception:
        key = (server_url or "").strip().lower()
    return bool(_load_http_warning_acks().get(key))


def acknowledge_http_insecure(server_url: str) -> None:
    """把 server_url 写入已确认列表。"""
    if not server_url:
        return
    try:
        from remote_client import normalize_server_address
        key = normalize_server_address(server_url).lower()
    except Exception:
        key = (server_url or "").strip().lower()
    data = _load_http_warning_acks()
    data[key] = True
    _save_http_warning_acks(data)


def _http_insecure_warning(parent, server_url: str) -> bool:
    """弹「HTTP 明文传输」安全警告（v1.7.1）。

    返回 True = 用户确认继续；False = 用户取消。
    仅在用户主动进入设置面板、点「测试连接」或勾选「启用远程模式」时调用。
    已确认过的 server_url 不重复弹（has_http_warning_ack 为 True 时直接返回 True）。

    「不再提示此服务器」勾选后调 acknowledge_http_insecure(url) 持久化记忆。
    """
    if not server_url:
        return False
    if has_http_warning_ack(server_url):
        return True
    # 主动弹警告：使用 askyesno + 自定义 checkbox 不可行（Tk 原生没有
    # 「带 checkbox 的 askyesno」），所以用 Toplevel 自定义弹窗。
    win = tk.Toplevel(parent)
    win.title("HTTP 明文传输警告")
    win.transient(parent)
    win.resizable(False, False)
    win.protocol("WM_DELETE_WINDOW", lambda: win.destroy())
    result = {"ok": False, "dont_ask": False}

    ttk.Label(win, text="服务器使用 HTTP 明文传输", font=("Helvetica", 11, "bold"),
              foreground="#b00020").grid(row=0, column=0, columnspan=2,
                                          padx=15, pady=(15, 5), sticky="w")
    ttk.Label(win,
              text=(
                  "目标服务器地址：\n"
                  f"  {server_url}\n\n"
                  "HTTP 模式下：\n"
                  "  • 数据在网络上以明文传输，可能被中间人窃听/篡改\n"
                  "  • API Key、文件内容、密码哈希都会被截获\n"
                  "  • 仅推荐在内网/完全可控的环境中使用\n\n"
                  "确定要继续吗？"),
              justify="left", wraplength=380).grid(
        row=1, column=0, columnspan=2, padx=15, pady=5, sticky="w")

    dont_ask_var = tk.BooleanVar(value=False)
    ttk.Checkbutton(win, text="不再提示此服务器",
                    variable=dont_ask_var).grid(
        row=2, column=0, columnspan=2, padx=15, pady=(5, 10), sticky="w")

    btns = ttk.Frame(win)
    btns.grid(row=3, column=0, columnspan=2, pady=(0, 15))

    def _ok():
        result["ok"] = True
        result["dont_ask"] = bool(dont_ask_var.get())
        win.destroy()

    def _cancel():
        result["ok"] = False
        result["dont_ask"] = False
        win.destroy()

    ttk.Button(btns, text="继续（明文传输）", command=_ok).pack(
        side="left", padx=8)
    ttk.Button(btns, text="取消", command=_cancel).pack(side="left", padx=8)

    try:
        win.attributes("-topmost", True)
    except Exception:
        pass
    try:
        win.grab_set()
        parent.wait_window(win)
    except Exception:
        pass

    if result["ok"] and result["dont_ask"]:
        acknowledge_http_insecure(server_url)
    return result["ok"]


AUTOSTART_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
AUTOSTART_APPROVED_KEYS = (
    r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run",
    r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run32",
)
AUTOSTART_VALUE_NAME = "UCopy"


def autostart_command(frozen=None, executable=None, script=None):
    """开机自启动命令。冻结的 exe 路径带空格时必须整体加引号。"""
    if frozen is None:
        frozen = bool(getattr(sys, "frozen", False))
    exe = executable or sys.executable
    if frozen:
        return f'"{os.path.abspath(exe)}"'
    script_path = script or os.path.abspath(sys.argv[0])
    return f'"{exe}" "{script_path}"'


def startup_approved_is_disabled(blob):
    """StartupApproved 二进制的首字节为奇数（0x03）表示被任务管理器禁用。"""
    if not blob:
        return False
    return (int(blob[0]) & 0x01) == 0x01


def _clear_startup_approved():
    """清掉任务管理器「已禁用」标记，恢复该启动项为启用状态。"""
    if winreg is None:
        return False
    cleared = False
    for path in AUTOSTART_APPROVED_KEYS:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0,
                                winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, AUTOSTART_VALUE_NAME)
                cleared = True
        except FileNotFoundError:
            pass
        except OSError:
            pass
    return cleared


def _delete_autostart_run_value():
    if winreg is None:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, AUTOSTART_RUN_KEY, 0,
                            winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, AUTOSTART_VALUE_NAME)
            return True
    except (FileNotFoundError, OSError):
        return False


def set_auto_start(enable):
    """写入/更新开机自启动项。

    开启时每次都把 Run 值改写成当前 exe 的标准命令（修复旧路径、旧的
    autostart 参数、缺失值），并删除 StartupApproved 的禁用标记让启动项
    重新启用；关闭时同时删除 Run 值与禁用标记。任何失败都静默忽略。
    """
    if winreg is None:
        return False
    if enable:
        try:
            with winreg.CreateKeyEx(
                    winreg.HKEY_CURRENT_USER, AUTOSTART_RUN_KEY, 0,
                    winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, AUTOSTART_VALUE_NAME, 0,
                                  winreg.REG_SZ, autostart_command())
        except OSError:
            pass
        _clear_startup_approved()
        return True
    _delete_autostart_run_value()
    _clear_startup_approved()
    return True

def get_drive_info(drive_letter):
    """
    获取U盘的卷标和唯一标识符
    返回 (label, unique_id)
    优先使用GUID，失败则使用序列号+卷标组合
    """
    try:
        label, _, serial, _, _ = win32api.GetVolumeInformation(drive_letter + "\\")
        label = label.strip() if label else "无卷标"
    except:
        label = "未知磁盘"
        serial = 0

    # 尝试获取GUID路径
    guid = None
    try:
        # 必须传入 "X:\" 格式，注意结尾反斜杠
        vol_path = win32file.GetVolumeNameForVolumeMountPoint(drive_letter + "\\")
        # vol_path 格式: \\?\Volume{xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx}\
        vol_guid = vol_path.strip("\\").strip("\\").split("\\")[-1]
        if vol_guid.startswith("Volume{") and vol_guid.endswith("}"):
            guid = vol_guid[7:-1]  # 提取纯GUID字符串
    except Exception as e:
        logging.getLogger("UCopy").debug(f"获取GUID失败: {e}")

    if guid:
        unique_id = guid
    else:
        # 回退：使用序列号+卷标，为避免碰撞加上卷标hash
        unique_id = f"{serial:08X}_{label.replace(' ', '_')}"

    return label, unique_id

def get_free_space_mb(path):
    if not os.path.exists(path):
        p = path
        while p and not os.path.exists(p):
            p = os.path.dirname(p)
        if not p:
            return 0
        path = p
    free = win32file.GetDiskFreeSpaceEx(path)[0]
    return free // (1024 * 1024)

def get_total_files_and_size(root):
    total_files = 0
    total_size = 0
    for dirpath, _, filenames in os.walk(root):
        for fn in filenames:
            fp = os.path.join(dirpath, fn)
            try:
                size = os.path.getsize(fp)
            except OSError:
                size = 0
            total_files += 1
            total_size += size
    return total_files, total_size

def should_copy_file(filename, extensions, pattern):
    # U 盘认证文件不参与复制，避免把密钥抄进备份目录
    if filename.lower() == ucprotect.KEY_FILENAME:
        return False
    if extensions.strip():
        exts = [e.strip().lower() for e in extensions.split(",") if e.strip()]
        if exts:
            _, ext = os.path.splitext(filename)
            if ext.lower() not in exts:
                return False
    if pattern.strip():
        try:
            if not re.search(pattern, filename):
                return False
        except re.error:
            return False
    return True


# ---------- 智能 diff：复制决策（mtime + size） ----------
# 用 FAT/NTFS 常见的时间戳精度 1 秒做容差：
#   - Windows FAT32/NTFS 文件系统对 mtime 的精度通常是 100ns，但很多 U 盘
#     控制器 / 跨设备拷贝会落到 1 秒甚至 2 秒；用 1 秒容差对真正"刚刚改过"
#     的文件（用户改完保存）几乎没有误判。
DEFAULT_MTIME_TOLERANCE = 1.0


def is_dest_same_as_src(src_stat, dst_stat, mtime_tolerance=DEFAULT_MTIME_TOLERANCE):
    """判断目标文件是否与源文件一致（大小 + 修改时间）。

    返回 True 表示目标已经和源相同，无需重新复制。
    """
    if src_stat is None or dst_stat is None:
        return False
    if src_stat.st_size != dst_stat.st_size:
        return False
    return abs(src_stat.st_mtime - dst_stat.st_mtime) <= mtime_tolerance


def should_skip_copy(src_file, dest_file, mtime_tolerance=DEFAULT_MTIME_TOLERANCE):
    """决定是否要跳过对 (src_file -> dest_file) 的复制。

    判定：
      - dest_file 不存在               -> 不跳过（要复制）
      - 存在 + 大小+mtime 一致（容差内） -> 跳过（视为同文件）
      - 存在 + 大小或 mtime 不同         -> 不跳过（要覆盖）

    任意一次 stat 异常（权限、临时占用、文件被删）都按「不跳过」处理，
    让复制流程自己负责报错，避免因为探测本身失败导致误跳过。
    """
    try:
        src_stat = os.stat(src_file)
    except OSError:
        return False
    try:
        dst_stat = os.stat(dest_file)
    except OSError:
        return False
    return is_dest_same_as_src(src_stat, dst_stat, mtime_tolerance)

def copy_drive(drive_letter, config, on_file_copied=None):
    """执行复制，返回 (success, message)。

    on_file_copied 可选回调：每成功复制一个文件调一次，参数 (dest_file, size, mtime)。
    用于在远程模式下入队上传（不阻塞复制主流程）。
    """
    logger = logging.getLogger("UCopy")
    target_base = config["target_folder"]
    if not target_base:
        return False, "未设置目标目录"

    label, unique_id = get_drive_info(drive_letter)
    dest_root = os.path.join(target_base, f"{label}_{unique_id}")
    src_root = drive_letter + "\\"

    logger.info(f"开始复制 U盘 [{label}] (ID: {unique_id})")
    logger.debug(f"源: {src_root}  目标: {dest_root}")

    # 目标空间检查
    min_free = config.get("min_free_space_mb", 0)
    if min_free > 0:
        check_path = target_base if os.path.exists(target_base) else os.path.dirname(target_base)
        free_mb = get_free_space_mb(check_path)
        if free_mb < min_free:
            msg = f"目标磁盘空间不足（剩余 {free_mb} MB，要求 {min_free} MB）"
            logger.error(msg)
            return False, msg

    # 总量检查
    total_files, total_size = get_total_files_and_size(src_root)
    logger.info(f"扫描完成：{total_files} 个文件，总大小 {total_size/(1024*1024):.2f} MB")
    max_files = config.get("max_total_files", 0)
    max_size_mb = config.get("max_total_size_mb", 0)

    if max_files > 0 and total_files > max_files:
        msg = f"文件数量超过限制（{total_files} > {max_files}）"
        logger.warning(msg)
        return False, msg
    if max_size_mb > 0 and total_size > max_size_mb * 1024 * 1024:
        msg = f"总大小超过限制（{total_size/(1024*1024):.1f} MB > {max_size_mb} MB）"
        logger.warning(msg)
        return False, msg

    max_single_mb = config.get("max_single_file_mb", 0)
    max_single_bytes = max_single_mb * 1024 * 1024 if max_single_mb > 0 else None
    ext_filter = config.get("extensions", "")
    regex_filter = config.get("regex_pattern", "")

    copied_count = 0
    skipped_count = 0

    try:
        for dirpath, _, filenames in os.walk(src_root):
            rel_dir = os.path.relpath(dirpath, src_root)
            dest_dir = os.path.join(dest_root, rel_dir) if rel_dir != "." else dest_root
            os.makedirs(dest_dir, exist_ok=True)

            for fn in filenames:
                src_file = os.path.join(dirpath, fn)
                try:
                    file_size = os.path.getsize(src_file)
                except OSError:
                    logger.warning(f"无法获取文件大小，跳过: {src_file}")
                    skipped_count += 1
                    continue

                # 单文件大小过滤
                if max_single_bytes and file_size > max_single_bytes:
                    logger.info(f"跳过(过大): {src_file} ({file_size/(1024*1024):.2f} MB)")
                    skipped_count += 1
                    continue

                # 扩展名/正则过滤
                if not should_copy_file(fn, ext_filter, regex_filter):
                    logger.info(f"跳过(过滤): {src_file}")
                    skipped_count += 1
                    continue

                dest_file = os.path.join(dest_dir, fn)
                temp_file = dest_file + ".ucopy"

                # 智能 diff：目标已经和源一致（同大小 + mtime 容差内）则跳过，
                # 避免每次插入 U 盘都把整盘重写一遍。
                # 任何决策异常都按「需要复制」处理，复制流程自己负责报错。
                if should_skip_copy(src_file, dest_file):
                    skipped_count += 1
                    logger.debug(f"跳过(无变化): {src_file}")
                    continue

                try:
                    # 清掉上一次中断可能留下的 .ucopy 残留，
                    # 否则 win32file.CopyFile(False) 会直接抛「文件已存在」，
                    # 导致本次复制白白失败。
                    if os.path.exists(temp_file):
                        try:
                            os.remove(temp_file)
                        except OSError:
                            pass
                    win32file.CopyFile(src_file, temp_file, False)
                    # 保留时间戳
                    try:
                        st = os.stat(src_file)
                        os.utime(temp_file, (st.st_atime, st.st_mtime))
                    except:
                        pass
                    # 用 os.replace 而非 os.rename：
                    # Windows 上 os.rename 遇到目标已存在会抛 FileExistsError，
                    # 导致「目标文件已存在 + 内容不同」时无法覆盖 —— 这正是用户
                    # 反馈的「复制功能工作不正常」的核心根因之一。
                    # os.replace 跨平台语义一致：原子覆盖目标。
                    os.replace(temp_file, dest_file)
                    logger.info(f"复制成功: {src_file} -> {dest_file}")
                    copied_count += 1
                    if on_file_copied is not None:
                        try:
                            st = os.stat(dest_file)
                            on_file_copied(dest_file, st.st_size, st.st_mtime)
                        except Exception as cb_err:
                            # 回调异常不能影响复制主流程
                            logger.debug(f"on_file_copied 回调异常: {cb_err}")
                except Exception as e:
                    if os.path.exists(temp_file):
                        try:
                            os.remove(temp_file)
                        except:
                            pass
                    logger.error(f"复制失败 ({e}): {src_file}")
                    skipped_count += 1
                    continue

        msg = f"复制完成：{copied_count} 个文件被复制，跳过 {skipped_count} 个（含无变化）"
        logger.info(msg)
        return True, msg
    except Exception as e:
        msg = f"复制过程异常: {str(e)}"
        logger.exception(msg)
        return False, msg

# ---------- 全局日志系统（每2小时轮转）----------
class TimedRotatingFileHandler(logging.handlers.TimedRotatingFileHandler):
    """自定义轮转规则：每2小时生成新日志文件"""
    pass

def setup_logger(target_folder):
    """在目标目录下设置日志，每2小时轮转"""
    logger = logging.getLogger("UCopy")
    logger.setLevel(logging.DEBUG)

    # 避免重复添加handler
    if logger.handlers:
        return logger

    log_dir = target_folder if target_folder else os.path.expanduser("~")
    os.makedirs(log_dir, exist_ok=True)
    log_file = os.path.join(log_dir, "UCopy.log")

    # 使用 TimedRotatingFileHandler，每2小时轮转，保留30天
    handler = logging.handlers.TimedRotatingFileHandler(
        log_file, when="h", interval=2, backupCount=360, encoding="utf-8"
    )
    handler.suffix = "%Y%m%d_%H%M%S"
    formatter = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S"
    )
    handler.setFormatter(formatter)
    logger.addHandler(handler)

    # 同时输出到控制台（可选）
    console = logging.StreamHandler()
    console.setLevel(logging.INFO)
    console.setFormatter(formatter)
    logger.addHandler(console)

    return logger

# ---------- 远程上传器（v1.5.0+）----------
class RemoteUploader:
    """
    后台守护线程：从 queue 拿任务，用 RemoteClient 上传文件到服务器。

    设计要点：
      - 单 daemon 线程（关窗即停）
      - 任务：{'src_file': str, 'size': int, 'mtime': float, 'rel_path': str}
      - 每次上传前调 client.check_sha256；相同跳过（节省带宽）
      - 上传失败重试 3 次（指数退避 1s / 2s / 4s）
      - 任何异常写 self.last_error + logger.warning；不弹窗（规则：自启动路径不弹）
      - v1.6.0: 用 API key 认证（不再用 username/password）
      - v1.6.0: 心跳线程每 40s 一次保独占锁；失败 5s 重试；410 = 被别人接管
    """

    def __init__(self, app):
        self.app = app
        self.queue = queue.Queue()
        self.stop_event = threading.Event()
        self.thread = None
        self.client = None
        self.api_key = ""          # v1.6.0 替代 username/password
        self.client_id = ""        # v1.6.0 本机标识（独占锁用）
        self.server_url = ""
        self.enabled = False  # 远程模式总开关
        self.auto_upload = True
        self.last_error = ""
        self.last_upload_at = ""
        self.uploaded_count = 0
        self.skipped_count = 0
        self.failed_count = 0
        # v1.6.0 心跳
        self._hb_thread = None
        self._hb_stop = threading.Event()
        self.key_lock_lost = False   # 被其他客户端接管
        self.key_owner_info = ""     # 当前 key 持有者（便于 UI 显示）

    def configure(self, server_url: str, api_key: str, client_id: str,
                  auto_upload: bool = True):
        """更新配置（UI 层调）。如果 server_url 变化，重建 client。"""
        new_url = (server_url or "").strip()
        if new_url != self.server_url:
            self.client = None  # 下次 _ensure_client 重建
        self.server_url = new_url
        self.api_key = api_key or ""
        self.client_id = client_id or ""
        self.auto_upload = bool(auto_upload)

    def set_enabled(self, enabled: bool):
        self.enabled = bool(enabled)
        if not enabled:
            self.last_error = ""
            self._stop_heartbeat()
            # 不清空 queue：下次启用时仍可尝试上传
        else:
            self.start()
            self._start_heartbeat()

    def start(self):
        if self.thread is None or not self.thread.is_alive():
            self.stop_event.clear()
            self.thread = threading.Thread(target=self._run, daemon=True)
            self.thread.start()

    def stop(self, join_timeout: float = 2.0):
        self.stop_event.set()
        self._stop_heartbeat()
        if self.thread:
            self.thread.join(timeout=join_timeout)

    # ---------- v1.6.0 心跳 ----------
    def _start_heartbeat(self):
        if self._hb_thread is not None and self._hb_thread.is_alive():
            return
        self._hb_stop.clear()
        self._hb_thread = threading.Thread(target=self._heartbeat_loop, daemon=True)
        self._hb_thread.start()

    def _stop_heartbeat(self):
        self._hb_stop.set()
        if self._hb_thread:
            try:
                self._hb_thread.join(timeout=1.0)
            except Exception:
                pass
            self._hb_thread = None

    def _heartbeat_loop(self):
        """每 40s 发一次心跳；失败等 5s 重试；410 停止重试并标记 lock_lost。

        v1.7.7：client 为空时先自行登录一次。原实现只在上传任务里登录，
        开启远程模式但尚未复制文件时 client 始终为 None，心跳不会发出，
        服务器上的独占锁无人持有。
        """
        while not self._hb_stop.is_set():
            if not self.enabled:
                self._hb_stop.wait(timeout=5.0)
                continue
            client = self.client
            if client is None:
                # 还没登录 —— 先登录一次（失败就等下一轮重试）
                try:
                    self._login()
                    client = self.client
                except Exception as e:
                    self.last_error = f"心跳登录失败: {e}"
                    self._hb_stop.wait(timeout=5.0)
                    continue
            if client is None or not self.api_key:
                # 还没登录，等登录先
                self._hb_stop.wait(timeout=5.0)
                continue
            try:
                client.heartbeat()
                if self.key_lock_lost:
                    # 之前丢失过锁，现在又成功了（重新登录后）
                    self.key_lock_lost = False
                    self.last_error = ""
                self._hb_stop.wait(timeout=client.heartbeat_interval)
            except Exception as e:
                code = getattr(e, "code", "")
                if code == "key_lock_lost":
                    self.key_lock_lost = True
                    self.last_error = "该 key 已被其他设备接管（本机已断开）"
                    try:
                        self.app.logger.warning(
                            "[remote] key 被其他客户端接管，停止心跳")
                    except Exception:
                        pass
                    self._hb_stop.wait(timeout=10.0)
                else:
                    self.last_error = f"心跳失败: {e}"
                    self._hb_stop.wait(timeout=5.0)

    def enqueue(self, dest_file: str, size: int, mtime: float,
                rel_path: str):
        """UI/copy_drive 钩子入队。"""
        if not self.enabled or not self.auto_upload:
            return
        self.queue.put({
            "src_file": dest_file,
            "size": size,
            "mtime": mtime,
            "rel_path": rel_path,
        })
        self.start()  # 线程可能因异常停了，重新启

    def _ensure_client(self):
        if self.client is not None:
            return self.client
        if not self.server_url:
            raise RuntimeError("未配置服务器地址")
        if not REMOTE_CLIENT_AVAILABLE:
            raise RuntimeError("remote_client 模块不可用")
        if not remote_client:
            raise RuntimeError("remote_client 模块不可用")
        store = remote_client.TrustedServerStore()
        self.client = remote_client.RemoteClient(self.server_url, store=store)
        return self.client

    def _login(self):
        """用 API key 登录；失败抛。"""
        client = self._ensure_client()
        if not self.api_key:
            raise RuntimeError("未配置 API key")
        if not self.client_id:
            raise RuntimeError("未配置客户端标识")
        client.login_with_key(self.api_key, self.client_id)

    def _upload_one(self, task: dict):
        """单文件上传：先 check，再 upload。"""
        client = self._ensure_client()
        rel_path = task["rel_path"]
        src = task["src_file"]
        size = task["size"]
        mtime = task["mtime"]
        # 算 sha256
        sha = hashlib.sha256()
        try:
            with open(src, "rb") as f:
                while True:
                    chunk = f.read(64 * 1024)
                    if not chunk:
                        break
                    sha.update(chunk)
            sha_hex = sha.hexdigest()
        except OSError as e:
            raise RuntimeError(f"读文件失败 {src}: {e}")

        # 检查服务端是否已存在相同内容
        try:
            if client.check_sha256(rel_path, sha_hex):
                self.skipped_count += 1
                return "skipped"
        except remote_client.RemoteError as e:
            # 401 / 网络错误 → 抛上去走重试逻辑
            if e.http_status == 401:
                raise
            # 其它 4xx 视为单文件问题，继续尝试上传
            self.app.logger.debug(f"check_sha256 失败（将继续尝试上传）: {e}")

        # 上传
        client.upload_file(rel_path, src, sha_hex, size, mtime)
        self.uploaded_count += 1
        self.last_upload_at = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        return "uploaded"

    def _run(self):
        logger = logging.getLogger("UCopy")
        backoff = [1, 2, 4]
        login_backoff_counter = 0
        while not self.stop_event.is_set():
            if not self.enabled:
                # 远程模式关闭 → 等 5s 再看
                self.stop_event.wait(timeout=5.0)
                continue
            try:
                task = self.queue.get(timeout=2.0)
            except queue.Empty:
                continue
            # 登录（如未登录）
            if self.client is None or not getattr(self.client, "_jar", None):
                try:
                    self._login()
                except Exception as e:
                    login_backoff_counter += 1
                    wait = min(backoff[min(login_backoff_counter - 1, 2)], 30)
                    self.last_error = f"登录失败: {e}"
                    logger.warning(f"[remote] 登录失败 ({login_backoff_counter}), {wait}s 后重试: {e}")
                    # 把任务放回队列头
                    self.queue.put(task)
                    self.stop_event.wait(timeout=wait)
                    continue
                login_backoff_counter = 0

            # 尝试上传（最多 3 次）
            ok = False
            for attempt in range(3):
                try:
                    result = self._upload_one(task)
                    logger.info(f"[remote] {task['rel_path']}: {result}")
                    ok = True
                    break
                except remote_client.RemoteError as e:
                    self.last_error = f"上传失败 ({e.code}): {e.message}"
                    logger.warning(f"[remote] 上传失败 attempt={attempt+1}: {e}")
                    if e.http_status == 401:
                        # session 过期 → 清 client，下次重新登录
                        self.client = None
                        break
                    if attempt < 2:
                        self.stop_event.wait(timeout=backoff[attempt])
                except Exception as e:
                    self.last_error = f"上传异常: {e}"
                    logger.exception(f"[remote] 上传异常 attempt={attempt+1}: {e}")
                    if attempt < 2:
                        self.stop_event.wait(timeout=backoff[attempt])
            if not ok:
                self.failed_count += 1


# ---------- 设备监控 ----------
class DeviceMonitor:
    def __init__(self, callback):
        self.callback = callback
        self.thread = None
        self.stop_event = threading.Event()

    def _wnd_proc(self, hwnd, msg, wparam, lparam):
        if msg == win32con.WM_DEVICECHANGE:
            if wparam == win32con.DBT_DEVICEARRIVAL:
                try:
                    dev = win32gui_struct.UnpackDEV_BROADCAST(lparam)
                    if dev.devicetype == win32con.DBT_DEVTYP_VOLUME:
                        mask = dev.unitmask
                        for i in range(26):
                            if mask & (1 << i):
                                drive = chr(ord('A') + i) + ":"
                                if win32file.GetDriveType(drive + "\\") == win32con.DRIVE_REMOVABLE:
                                    self.callback(drive)
                except:
                    pass
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

    def _run(self):
        pythoncom.CoInitialize()
        wc = win32gui.WNDCLASS()
        wc.lpfnWndProc = self._wnd_proc
        wc.lpszClassName = "UCopyMonitor"
        wc.hInstance = win32api.GetModuleHandle(None)
        atom = win32gui.RegisterClass(wc)
        hwnd = win32gui.CreateWindow(atom, "", 0, 0, 0, 0, 0, 0, 0, wc.hInstance, None)
        while not self.stop_event.is_set():
            if win32gui.PumpWaitingMessages() != 0:
                break
        win32gui.DestroyWindow(hwnd)
        win32gui.UnregisterClass(atom, wc.hInstance)
        pythoncom.CoUninitialize()

    def start(self):
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=2)

# ---------- 右上角不可见点击区域 ----------
class HotCorner:
    """屏幕右上角的一小片不可见区域。

    不绘制任何内容：窗口用 1% 不透明度（Windows 上完全看不到），没有 label、
    没有图片、没有颜色变化。不能用 -transparentcolor / alpha=0，Windows 会让
    透明像素的鼠标事件穿透，三击就永远收不到。

    连续点击 CLICKS_TO_OPEN 次才回调 on_activate（是否打开设置由调用方按
    U 盘认证结果决定）。
    """
    SIZE = 40          # 点击区域边长（像素）
    MARGIN = 4         # 距屏幕右边缘 / 上边缘的像素
    CLICKS_TO_OPEN = 3 # 需要连续点击的次数
    CLICK_INTERVAL = 1.2   # 相邻两次点击的最大间隔（秒），超时则重新计数
    BG_COLOR = "#000000"
    ALPHA = 0.01       # 1% 不透明度：看不见，但鼠标事件不会被穿透

    def __init__(self, master, on_activate):
        self.on_activate = on_activate
        self._clicks = 0
        self._last_click = 0.0
        self.win = tk.Toplevel(master)
        self.win.overrideredirect(True)
        self.win.title("UCopy")
        self.win.configure(bg=self.BG_COLOR)
        try:
            self.win.attributes("-topmost", True)
        except tk.TclError:
            pass
        try:
            self.win.attributes("-alpha", self.ALPHA)
        except tk.TclError:
            pass
        # 只在顶层窗口绑定单击：若子控件也绑，一次点击会因 Tk 的 bindtag
        # 传播被派发两次，导致计数翻倍
        self.win.bind("<Button-1>", self._on_click)
        self.win.bind("<Button-2>", self._on_click)
        self.win.bind("<Button-3>", self._on_click)
        self.place_top_right()

    def _on_click(self, event=None):
        """连续点击 CLICKS_TO_OPEN 次才触发，超时未达次数则重新计数"""
        now = time.time()
        if now - self._last_click > self.CLICK_INTERVAL:
            self._clicks = 0
        self._last_click = now
        self._clicks += 1
        if self._clicks < self.CLICKS_TO_OPEN:
            self.win.after(int(self.CLICK_INTERVAL * 1000),
                           self._reset_clicks_if_idle)
            return "break"
        self._clicks = 0
        self.on_activate()
        return "break"

    def _reset_clicks_if_idle(self):
        now = time.time()
        if self._clicks and now - self._last_click >= self.CLICK_INTERVAL:
            self._clicks = 0

    def place_top_right(self):
        self.win.update_idletasks()
        sw = self.win.winfo_screenwidth()
        x = max(0, sw - self.SIZE - self.MARGIN)
        self.win.geometry(f"{self.SIZE}x{self.SIZE}+{x}+{self.MARGIN}")

    def destroy(self):
        try:
            self.win.destroy()
        except Exception:
            pass

# ---------- 主应用 ----------
class UCopyApp:
    def __init__(self):
        self.config = get_config()
        self.logger = None
        self.monitor = None
        self.hot_corner = None
        self.panel_open = False   # 设置面板/认证窗口是否已打开（防重复创建）
        self.panel_win = None
        self._last_open_ts = 0.0  # 打开设置面板的防抖时间戳
        self.job_lock = threading.Lock()
        self.current_jobs = {}
        self._hot_corner_thread = None
        self._hot_corner_stop = threading.Event()
        self._hot_corner_state = queue.Queue()
        self.auto_updater = None
        # 远程模式（v1.5.0+）：后台线程从队列拿任务上传
        self.remote_uploader = RemoteUploader(self)
        self._init_remote_from_config()

        self.root = tk.Tk()
        self.root.withdraw()
        self.root.title("UCopy")
        self.root.report_callback_exception = self._on_tk_exception

        set_auto_start(self.config.get("auto_start", False))

    def _init_remote_from_config(self):
        """把 config.remote 同步到 RemoteUploader（v1.6.0：从加密存储读 key）。"""
        rem = self.config.get("remote", {}) or {}
        api_key = load_remote_key(self.config) or ""
        client_id = rem.get("client_name") or _default_client_id()
        self.remote_uploader.configure(
            server_url=rem.get("server_url", ""),
            api_key=api_key,
            client_id=client_id,
            auto_upload=rem.get("auto_upload", True),
        )
        self.remote_uploader.set_enabled(bool(rem.get("enabled", False)))

    def init_logger(self):
        target = self.config.get("target_folder", "")
        self.logger = setup_logger(target)
        self.logger.info(f"UCopy 启动 v{APP_VERSION}")
        self.logger.debug(f"配置文件路径: {CONFIG_PATH}")
        self.logger.debug(f"目标目录: {target if target else '未设置'}")

    def _on_tk_exception(self, exc, val, tb):
        """Tk 回调异常只写日志（PyInstaller windowed 下不弹任何框）。"""
        try:
            self.logger.error("界面回调异常", exc_info=(exc, val, tb))
        except Exception:
            pass

    # ---------- 自动更新（静默） ----------

    def start_auto_update(self):
        """启动后台更新检查；仅打包后的 exe 才真正替换自身。"""
        if not getattr(sys, "frozen", False):
            return
        try:
            ucopy_update.cleanup_update_artifacts()
            self.auto_updater = ucopy_update.AutoUpdater(
                self, APP_VERSION, logger=self.logger)
            self.auto_updater.start()
        except Exception as e:
            self.auto_updater = None
            try:
                self.logger.warning(f"自动更新启动失败: {e}")
            except Exception:
                pass
            return
        self._schedule_update_poll()

    def _schedule_update_poll(self):
        try:
            self.root.after(1000, self._poll_auto_update)
        except Exception:
            pass

    def _copy_jobs_running(self):
        try:
            with self.job_lock:
                return any(t.is_alive() for t in self.current_jobs.values())
        except Exception:
            return False

    def _poll_auto_update(self):
        try:
            updater = self.auto_updater
            if (updater is not None and updater.pending is not None
                    and not self.panel_open and not self._copy_jobs_running()):
                pending = updater.take_pending()
                if pending:
                    self._install_update_now(pending)
                    return
        except Exception as e:
            try:
                self.logger.warning(f"自动更新安装检查失败: {e}")
            except Exception:
                pass
        self._schedule_update_poll()

    def _install_update_now(self, pending):
        """静默安装：启动隐藏的替换脚本后退出当前进程。"""
        new_exe = pending.get("path")
        try:
            self.logger.info(f"自动更新：安装 {pending.get('tag')} 并重启")
        except Exception:
            pass
        try:
            ucopy_update.launch_install_helper(sys.executable, new_exe,
                                               os.getpid())
        except Exception as e:
            try:
                self.logger.warning(f"自动更新：启动安装进程失败: {e}")
            except Exception:
                pass
            return
        self.quit_app()

    # ---------- U 盘认证 ----------

    def auth_state(self):
        """当前认证状态（config 的 ucprotect 段）。"""
        state = self.config.get("ucprotect")
        return state if isinstance(state, dict) else {}

    def has_auth(self):
        return ucprotect.state_is_configured(self.auth_state())

    def _restore_auth_state(self):
        """启动时读认证状态。配置被删/损坏时从冗余副本恢复。"""
        state, restored, source = ucprotect.load_state(
            self.auth_state(), self.logger)
        if state:
            self.config["ucprotect"] = state
            if restored:
                try:
                    save_config(self.config)
                except Exception:
                    pass
                self.logger.warning(
                    f"U 盘认证状态从冗余副本恢复（{source}），配置文件已补回")
        # 旧配置里的密码/密保一律丢弃（get_config 已清，这里兜底并落盘）
        if self.config.get("security"):
            self.config.pop("security", None)
            try:
                save_config(self.config)
            except Exception:
                pass

    def persist_auth_state(self, state):
        """保存认证状态：配置 + 所有冗余副本。"""
        self.config["ucprotect"] = state
        self.config.pop("security", None)
        written = ucprotect.save_state_copies(state, self.logger)
        save_config(self.config)
        try:
            self.logger.info(
                f"U 盘认证状态已保存（冗余副本 {len(written)} 处，"
                f"认证 U 盘 {ucprotect.key_count(state)} 只）")
        except Exception:
            pass
        return written

    def clear_auth(self):
        """解除认证：清掉配置段与全部冗余副本。"""
        ucprotect.clear_state()
        self.config["ucprotect"] = {}
        self.config.pop("security", None)
        save_config(self.config)

    def start_auth_setup(self, on_success=None, on_close=None):
        import ucopy_auth_ui as auth_ui
        auth_ui.USBAuthSetupWindow(self.root, self, on_success=on_success,
                                   on_close=on_close)

    def open_settings_window(self):
        self.panel_open = True
        SettingsWindow(self.root, self, on_close=self._close_panel)

    # ---------- 设备与复制 ----------

    def on_drive_inserted(self, drive_letter):
        self.logger.info(f"检测到U盘插入: {drive_letter}")
        time.sleep(1.5)  # 等待系统完全识别

        label, unique_id = get_drive_info(drive_letter)
        self.logger.info(f"U盘信息: 卷标={label}, 唯一ID={unique_id}")

        # 更新已知设备列表
        mode = normalize_list_mode(self.config.get("device_list_mode"))
        known = self.config.setdefault("known_devices", {})
        if unique_id not in known:
            known[unique_id] = {
                "label": label,
                "first_seen": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                # 白名单模式下新设备默认不在名单里（不会被复制）；
                # 黑名单模式下默认不在名单里（会被复制），保持历史行为。
                "listed": False
            }
            self.logger.info(f"新设备已记录: {label} ({unique_id})")
            save_config(self.config)
        else:
            # 更新标签（可能发生了变化）
            known[unique_id]["label"] = label
            save_config(self.config)

        # 按当前名单模式决定是否复制
        if not is_device_allowed(known[unique_id], mode):
            verb = "不在白名单中，不复制" if mode == "whitelist" else "在黑名单中，跳过复制"
            self.logger.info(f"U盘 {label} {verb}")
            return

        # 启动复制线程
        with self.job_lock:
            if drive_letter in self.current_jobs and self.current_jobs[drive_letter].is_alive():
                self.logger.info(f"该U盘已有复制任务正在运行，忽略重复插入")
                return
            t = threading.Thread(target=self.copy_job, args=(drive_letter,), daemon=True)
            self.current_jobs[drive_letter] = t
            t.start()

    def copy_job(self, drive_letter):
        suppress_system_error_dialogs()
        logger = self.logger or logging.getLogger("UCopy")

        def _on_copied(dest_file, size, mtime):
            # dest_file 是本地的完整路径；rel_path 用相对 target_folder
            try:
                target_base = self.config.get("target_folder", "")
                if target_base and dest_file.lower().startswith(
                        target_base.lower()):
                    rel = os.path.relpath(dest_file, target_base)
                else:
                    rel = os.path.basename(dest_file)
                # Windows 路径分隔符统一为 /，与服务端约定
                rel = rel.replace(os.sep, "/")
                self.remote_uploader.enqueue(dest_file, size, mtime, rel)
            except Exception as e:
                logger.debug(f"远程入队失败: {e}")

        success, msg = copy_drive(drive_letter, self.config,
                                  on_file_copied=_on_copied)
        logger.info(f"复制任务结束 ({drive_letter}): {msg}")

    def start_monitor(self):
        if self.monitor is None:
            self.logger.info("设备监控已启动")
            self.monitor = DeviceMonitor(self.on_drive_inserted)
            self.monitor.start()

    def stop_monitor(self):
        if self.monitor:
            self.logger.info("设备监控已停止")
            self.monitor.stop()
            self.monitor = None

    def create_hot_corner(self):
        """在屏幕右上角放一小片不可见的点击区域（连续点击三次触发认证）。"""
        self.hot_corner = HotCorner(self.root, on_activate=self.show_settings)

    # ---------- 右上角热区：只在插着有效认证 U 盘时存在 ----------
    # 没有有效认证 U 盘时绝不创建那扇 40×40 的置顶窗口，否则它会挡住
    # 屏幕右上角（最大化窗口的关闭按钮所在位置）的鼠标点击。

    HOT_CORNER_POLL_SECONDS = 1.5

    def has_valid_auth_drive(self):
        """当前是否插着有效的认证 U 盘。"""
        try:
            if not self.has_auth():
                return False
            hits, _failures = ucprotect.find_keys(self.auth_state())
            return bool(hits)
        except Exception:
            return False

    def _apply_hot_corner_state(self, present):
        if present:
            if self.hot_corner is None:
                self.create_hot_corner()
        elif self.hot_corner is not None:
            self.hot_corner.destroy()
            self.hot_corner = None

    def _hot_corner_monitor_loop(self):
        """后台线程扫描 U 盘；结果排队给主线程，Tk 只在主线程操作。"""
        last = None
        while not self._hot_corner_stop.is_set():
            present = self.has_valid_auth_drive()
            if present != last:
                self._hot_corner_state.put(present)
                last = present
            self._hot_corner_stop.wait(self.HOT_CORNER_POLL_SECONDS)

    def _poll_hot_corner_state(self):
        try:
            while True:
                self._apply_hot_corner_state(self._hot_corner_state.get_nowait())
        except queue.Empty:
            pass
        if not self._hot_corner_stop.is_set():
            try:
                self.root.after(200, self._poll_hot_corner_state)
            except Exception:
                pass

    def start_hot_corner_monitor(self):
        if self._hot_corner_thread is not None and self._hot_corner_thread.is_alive():
            return
        self._hot_corner_stop.clear()
        self._hot_corner_thread = threading.Thread(
            target=self._hot_corner_monitor_loop, daemon=True,
            name="UCopyHotCornerMonitor")
        self._hot_corner_thread.start()
        self._poll_hot_corner_state()

    def stop_hot_corner_monitor(self):
        self._hot_corner_stop.set()

    # ---------- 打开设置 ----------

    def show_settings(self, event=None):
        """打开设置面板的统一入口（右上角连点三次触发）。

        - 还没有认证（首次启动 / 旧配置）：直接引导创建认证 U 盘，不要密码
        - 有认证且当前插着有效认证 U 盘：直接进设置
        - 有认证但没有有效 U 盘：保持静默（恢复入口在命令行 --recovery）

        面板占用标记从弹出认证窗口这一刻就置位，避免一次点击开出多个窗口。
        """
        now = time.time()
        # 事件可能因 Tk 的 bindtag 传播被派发多次，这里做 1 秒防抖兜底
        if now - self._last_open_ts < 1.0:
            return
        self._last_open_ts = now

        if self.panel_open:
            existing = self.panel_win
            try:
                if existing is not None and existing.winfo_exists():
                    existing.deiconify()
                    existing.lift()
                    existing.focus_force()
                    return
            except Exception:
                pass
            self.panel_open = False

        # 还没有认证：不索取密码，直接引导创建
        if not self.has_auth():
            self.panel_open = True
            self.start_auth_setup(on_success=self.open_settings_window,
                                  on_close=self._close_panel)
            return

        hits, failures = ucprotect.find_keys(self.auth_state())
        if hits:
            try:
                self.logger.info(
                    f"U 盘认证通过: {hits[0]['drive'].get('drive')} "
                    f"key_id={hits[0]['record'].get('key_id')}")
            except Exception:
                pass
            self.open_settings_window()
            return

        try:
            if failures:
                detail = ", ".join(
                    f"{f['drive'].get('drive')}:{f['reason']}"
                    for f in failures)
                self.logger.warning(
                    f"插入的 U 盘未通过认证（{detail}）；"
                    "如需用备份码恢复，请重新启动 UCopy.exe --recovery <备份码>")
            else:
                self.logger.warning(
                    "未检测到认证 U 盘；恢复认证请重新启动 "
                    "UCopy.exe --recovery <备份码>")
        except Exception:
            pass
        # 不再弹任何窗口：备份码入口已移到命令行参数 --recovery
        self.panel_open = False

    def recover_with_backup_code(self, code):
        """用命令行传入的备份码解除认证。返回是否成功。

        成功后会清掉认证状态与全部冗余副本；调用方继续 run()，启动流程会
        因为没有认证而自动引导创建新的认证 U 盘。
        """
        state = self.auth_state()
        if not ucprotect.state_is_configured(state):
            state, _restored, _source = ucprotect.load_state(state, self.logger)
            if state:
                self.config["ucprotect"] = state
        if not ucprotect.state_is_configured(state):
            messagebox.showerror(
                "没有认证状态",
                "本机没有 U 盘认证状态，不需要恢复。")
            return False
        if not ucprotect.verify_backup_code(state, code):
            messagebox.showerror(
                "备份码不正确",
                "备份码不正确，认证状态没有改变。")
            return False
        self.clear_auth()
        try:
            self.logger.warning("使用命令行备份码解除了 U 盘认证")
        except Exception:
            pass
        messagebox.showinfo(
            "认证已解除",
            "备份码正确，认证已解除。\n\n"
            "接下来会引导创建新的认证 U 盘。")
        return True

    def _close_panel(self):
        self.panel_open = False
        self.panel_win = None

    def quit_app(self, icon=None, item=None):
        self.logger.info("用户请求退出程序")
        try:
            self.remote_uploader.stop()
        except Exception:
            pass
        try:
            if self.auto_updater is not None:
                self.auto_updater.stop()
        except Exception:
            pass
        self.stop_hot_corner_monitor()
        self.stop_monitor()
        if self.hot_corner:
            self.hot_corner.destroy()
        release_instance_pid()
        self.root.quit()
        self.root.destroy()
        sys.exit(0)

    def run(self):
        self.init_logger()
        self._restore_auth_state()
        self.start_hot_corner_monitor()
        self.start_monitor()
        self.start_auto_update()
        # 没有认证就自动引导创建；已有认证不打扰，插入 U 盘后连点三次即可
        if not self.has_auth():
            self.root.after(500, self.show_settings)
        self.root.mainloop()

# ---------- 远程模式：强制确认弹窗 ----------
class RemoteConsentWindow:
    """
    开启远程模式前的强制确认弹窗。三项 checkbox 必须全部勾选才能启用。

    设计：作为 modal 子窗口（grab_set + wait_window），返回 True/False。
    """

    CONSENT_ITEMS = [
        "我仅将本工具用于合法用途，因滥用产生的全部责任由我本人承担。",
        "我没有受到欺骗或诱导而启用此模式。",
        "我已确认服务器地址正确，且服务器有足够空间存储上传的文件。",
    ]

    def __init__(self, master, server_url: str):
        self.win = tk.Toplevel(master)
        self.win.title("启用远程模式 — 重要确认")
        self.win.resizable(False, False)
        self.win.protocol("WM_DELETE_WINDOW", self._on_cancel)
        self.result = False

        frm = ttk.Frame(self.win, padding=14)
        frm.pack(fill="both", expand=True)

        ttk.Label(frm, text="⚠️  启用远程模式前请逐条确认以下事项：",
                  font=("", 11, "bold")).grid(row=0, column=0,
                                             columnspan=2, sticky="w",
                                             pady=(0, 8))

        info = ttk.Label(frm,
                         text=f"服务器地址：\n{server_url or '(未填写)'}",
                         foreground="#444", wraplength=420, justify="left")
        info.grid(row=1, column=0, columnspan=2, sticky="w", pady=(0, 12))

        self.checks = []
        for i, text in enumerate(self.CONSENT_ITEMS):
            var = tk.BooleanVar(value=False)
            cb = ttk.Checkbutton(frm, text=text, variable=var,
                                 command=self._refresh_state)
            cb.grid(row=2 + i, column=0, columnspan=2, sticky="w",
                    padx=4, pady=2)
            self.checks.append(var)

        # 按钮区
        btn = ttk.Frame(frm)
        btn.grid(row=2 + len(self.CONSENT_ITEMS), column=0,
                 columnspan=2, pady=(16, 0))
        self.ok_btn = ttk.Button(btn, text="启用（必须三项都勾选）",
                                 command=self._on_ok, state="disabled")
        self.ok_btn.pack(side="left", padx=6)
        ttk.Button(btn, text="取消", command=self._on_cancel).pack(
            side="left", padx=6)

        self.win.grab_set()
        self._refresh_state()

    def _all_checked(self) -> bool:
        return all(v.get() for v in self.checks)

    def _refresh_state(self):
        self.ok_btn.config(state=("normal" if self._all_checked()
                                  else "disabled"))

    def _on_ok(self):
        if not self._all_checked():
            return
        self.result = True
        self.win.destroy()

    def _on_cancel(self):
        self.result = False
        self.win.destroy()

    def show(self) -> bool:
        self.win.wait_window()
        return self.result


# ---------- 设置窗口 ----------
class SettingsWindow:
    # v1.7.1：自适应布局（外层 Canvas + 内部 frame + 垂直 scrollbar；窗口可调尺寸）
    MIN_WIDTH = 480
    MIN_HEIGHT = 420

    def __init__(self, master, app, on_close=None):
        self.app = app
        self.on_close_cb = on_close
        self._closed = False
        self._update_queue = queue.Queue()
        self._update_poll_id = None
        self._update_checking = False
        self.win = tk.Toplevel(master)
        self.win.title("UCopy 设置")
        # v1.7.1：允许拖拽改变尺寸（高 DPI / 小屏用户能调出完整 UI）
        self.win.resizable(True, True)
        self.win.minsize(self.MIN_WIDTH, self.MIN_HEIGHT)
        self.win.protocol("WM_DELETE_WINDOW", self.on_close)
        app.panel_win = self.win

        cfg = app.config

        # v1.7.1：外层结构 —— Canvas + vertical scrollbar + 内嵌 Frame，
        # 内容超出窗口高度时滚动显示（避免小屏上底部按钮看不到）。
        # Canvas 自身用 grid 占满窗口，columnconfigure 让 scrollbar 跟随拉伸。
        self._outer_canvas = tk.Canvas(self.win, highlightthickness=0, bd=0)
        self._outer_scroll = ttk.Scrollbar(
            self.win, orient="vertical", command=self._outer_canvas.yview)
        self._outer_canvas.configure(yscrollcommand=self._outer_scroll.set)
        self._outer_canvas.grid(row=0, column=0, sticky="nsew")
        self._outer_scroll.grid(row=0, column=1, sticky="ns")
        # 让 canvas 跟随窗口大小变化
        self.win.columnconfigure(0, weight=1)
        self.win.rowconfigure(0, weight=1)

        self._scroll_frame = ttk.Frame(self._outer_canvas)
        # window id 留着用于重新计算 scrollregion
        self._scroll_window = self._outer_canvas.create_window(
            (0, 0), window=self._scroll_frame, anchor="nw")

        # 内容超长时让 scrollregion 自动撑大
        def _on_inner_config(event):
            try:
                self._outer_canvas.configure(
                    scrollregion=self._outer_canvas.bbox("all"))
            except Exception:
                pass
        self._scroll_frame.bind("<Configure>", _on_inner_config, add="+")

        # canvas 大小变化时让内部 frame 同步宽
        def _on_canvas_config(event):
            try:
                self._outer_canvas.itemconfigure(
                    self._scroll_window, width=event.width)
            except Exception:
                pass
        self._outer_canvas.bind("<Configure>", _on_canvas_config, add="+")

        # 鼠标滚轮：绑定在设置窗口（Toplevel 的 bindtag 覆盖其全部子控件），
        # 按指针位置分派到 U 盘名单或外层面板，见 _dispatch_wheel。
        self.win.bind("<MouseWheel>",
                      self._on_window_mousewheel, add="+")

        # 真正承载子模块的 parent（从此处开始所有 grid 都进 _scroll_frame）
        parent = self._scroll_frame
        # 列权重：column 1（输入框）跟随窗口拉伸
        parent.columnconfigure(1, weight=1)

        # 基本设置
        frame_basic = ttk.LabelFrame(parent, text="基本设置", padding=5)
        frame_basic.grid(row=0, column=0, columnspan=2, padx=5, pady=5, sticky="ew")
        frame_basic.columnconfigure(1, weight=1)

        ttk.Label(frame_basic, text="目标目录 (必填):").grid(row=0, column=0, sticky="w", padx=5, pady=2)
        self.target_var = tk.StringVar(value=cfg["target_folder"])
        ttk.Entry(frame_basic, textvariable=self.target_var).grid(
            row=0, column=1, padx=5, pady=2, sticky="ew")
        ttk.Button(frame_basic, text="浏览", command=self.browse_target).grid(
            row=0, column=2, padx=5)

        ttk.Label(frame_basic, text="最大文件数 (0=不限):").grid(
            row=1, column=0, sticky="w", padx=5, pady=2)
        self.max_files_var = tk.IntVar(value=cfg["max_total_files"])
        ttk.Entry(frame_basic, textvariable=self.max_files_var, width=10).grid(
            row=1, column=1, sticky="w", padx=5)

        ttk.Label(frame_basic, text="最大总大小(MB) (0=不限):").grid(
            row=2, column=0, sticky="w", padx=5, pady=2)
        self.max_size_var = tk.IntVar(value=cfg["max_total_size_mb"])
        ttk.Entry(frame_basic, textvariable=self.max_size_var, width=10).grid(
            row=2, column=1, sticky="w", padx=5)

        ttk.Label(frame_basic, text="跳过单文件大于(MB) (0=不限):").grid(
            row=3, column=0, sticky="w", padx=5, pady=2)
        self.single_var = tk.IntVar(value=cfg["max_single_file_mb"])
        ttk.Entry(frame_basic, textvariable=self.single_var, width=10).grid(
            row=3, column=1, sticky="w", padx=5)

        ttk.Label(frame_basic, text="目标空间不足(MB)不复制:").grid(
            row=4, column=0, sticky="w", padx=5, pady=2)
        self.space_var = tk.IntVar(value=cfg["min_free_space_mb"])
        ttk.Entry(frame_basic, textvariable=self.space_var, width=10).grid(
            row=4, column=1, sticky="w", padx=5)

        ttk.Label(frame_basic, text="扩展名 (如 .jpg,.png):").grid(
            row=5, column=0, sticky="w", padx=5, pady=2)
        self.ext_var = tk.StringVar(value=cfg["extensions"])
        ttk.Entry(frame_basic, textvariable=self.ext_var, width=20).grid(
            row=5, column=1, sticky="w", padx=5)

        ttk.Label(frame_basic, text="文件名正则 (可空):").grid(
            row=6, column=0, sticky="w", padx=5, pady=2)
        self.regex_var = tk.StringVar(value=cfg["regex_pattern"])
        ttk.Entry(frame_basic, textvariable=self.regex_var, width=20).grid(
            row=6, column=1, sticky="w", padx=5)

        self.auto_var = tk.BooleanVar(value=cfg["auto_start"])
        ttk.Checkbutton(frame_basic, text="开机自动启动",
                        variable=self.auto_var).grid(
            row=7, column=0, columnspan=2, sticky="w", padx=5, pady=5)

        self.update_var = tk.BooleanVar(
            value=bool(cfg.get("auto_update", True)))
        ttk.Checkbutton(frame_basic, text="自动更新（静默安装，不提示）",
                        variable=self.update_var).grid(
            row=8, column=0, columnspan=2, sticky="w", padx=5, pady=(0, 5))
        ttk.Label(frame_basic, text=f"当前版本 v{APP_VERSION}",
                  foreground="#888").grid(
            row=8, column=2, sticky="e", padx=5)

        # v1.9.3: 自动检查间隔、上次检查时间与手动检查
        ttk.Label(
            frame_basic,
            text=(f"检查间隔 (分钟，{ucopy_update.MIN_INTERVAL_MINUTES}~"
                  f"{ucopy_update.MAX_INTERVAL_MINUTES}):"),
        ).grid(row=9, column=0, sticky="w", padx=5, pady=2)
        self.update_interval_var = tk.StringVar(
            value=str(cfg.get("auto_update_interval",
                              ucopy_update.DEFAULT_INTERVAL_MINUTES)))
        ttk.Entry(frame_basic, textvariable=self.update_interval_var,
                  width=8).grid(row=9, column=1, sticky="w", padx=5, pady=2)

        ttk.Label(frame_basic, text="上次检查时间:").grid(
            row=10, column=0, sticky="w", padx=5, pady=2)
        self.last_check_var = tk.StringVar(value=self._last_check_text())
        ttk.Label(frame_basic, textvariable=self.last_check_var,
                  foreground="#555").grid(
            row=10, column=1, sticky="w", padx=5, pady=2)
        self.check_update_btn = ttk.Button(
            frame_basic, text="立即检查", command=self.manual_check_update)
        self.check_update_btn.grid(row=10, column=2, sticky="e", padx=5, pady=2)

        self.update_status_var = tk.StringVar(value=self._initial_update_status())
        self.update_status_label = ttk.Label(
            frame_basic, textvariable=self.update_status_var,
            foreground="#555", justify="left", anchor="w")
        self.update_status_label.grid(
            row=11, column=0, columnspan=3, sticky="ew", padx=5, pady=(0, 5))

        def _adjust_update_status_wrap(event=None):
            try:
                w = frame_basic.winfo_width()
                if w > 60:
                    self.update_status_label.configure(wraplength=max(200, w - 20))
            except Exception:
                pass
        frame_basic.bind("<Configure>", _adjust_update_status_wrap, add="+")

        # ---- 名单模式（黑名单 / 白名单，二选一）----
        frame_list = ttk.LabelFrame(parent, text="U盘名单", padding=5)
        frame_list.grid(row=1, column=0, columnspan=2, padx=5, pady=5, sticky="ew")
        frame_list.columnconfigure(0, weight=1)

        self.list_mode_var = tk.StringVar(
            value=normalize_list_mode(cfg.get("device_list_mode"))
        )
        mode_row = ttk.Frame(frame_list)
        mode_row.grid(row=0, column=0, sticky="ew", padx=5, pady=2)
        ttk.Label(mode_row, text="工作模式:").pack(side=tk.LEFT)
        self.mode_combo = ttk.Combobox(
            mode_row, textvariable=self.list_mode_var,
            values=["blacklist", "whitelist"], state="readonly", width=12
        )
        self.mode_combo.pack(side=tk.LEFT, padx=5)
        self.mode_combo.bind("<<ComboboxSelected>>", self.on_mode_changed)

        # 提示单独一行并按面板宽度换行，避免长提示挤压同行控件
        self.mode_hint_var = tk.StringVar()
        self.mode_hint_label = ttk.Label(
            frame_list, textvariable=self.mode_hint_var,
            foreground="gray", justify="left", anchor="w")
        self.mode_hint_label.grid(row=1, column=0, sticky="ew", padx=5)

        # 名单列表：Listbox + Scrollbar 放进独立子 frame，
        # 记忆的 U 盘较多时用滚动条或鼠标滚轮查看全部条目
        list_row = ttk.Frame(frame_list)
        list_row.grid(row=2, column=0, sticky="nsew", padx=5, pady=5)
        list_row.columnconfigure(0, weight=1)
        list_row.rowconfigure(0, weight=1)
        frame_list.rowconfigure(2, weight=1)
        self.device_listbox = tk.Listbox(
            list_row, height=6, selectmode=tk.MULTIPLE,
            highlightthickness=1)
        self.device_listbox.grid(row=0, column=0, sticky="nsew")
        self.device_scrollbar = ttk.Scrollbar(
            list_row, orient=tk.VERTICAL, command=self.device_listbox.yview)
        self.device_scrollbar.grid(row=0, column=1, sticky="ns")
        self.device_listbox.config(yscrollcommand=self.device_scrollbar.set)
        self.device_listbox.bind("<MouseWheel>",
                                 self._on_device_list_mousewheel, add="+")
        self.device_scrollbar.bind("<MouseWheel>",
                                   self._on_device_list_mousewheel, add="+")

        btn_frame_black = ttk.Frame(frame_list)
        btn_frame_black.grid(row=3, column=0, pady=(2, 0))
        self.toggle_btn = ttk.Button(btn_frame_black, command=self.toggle_listed)
        self.toggle_btn.pack(side=tk.LEFT, padx=5)

        def _adjust_hint_wrap(event=None):
            try:
                w = frame_list.winfo_width()
                if w > 50:
                    self.mode_hint_label.configure(wraplength=max(200, w - 20))
            except Exception:
                pass
        frame_list.bind("<Configure>", _adjust_hint_wrap, add="+")

        self.on_mode_changed()   # 初始化按钮文字与提示

        # ---- U 盘认证 ----
        frame_auth = ttk.LabelFrame(parent, text="U 盘认证", padding=5)
        frame_auth.grid(row=2, column=0, columnspan=2, padx=5, pady=5,
                        sticky="ew")
        frame_auth.columnconfigure(1, weight=1)
        self._build_auth_frame(frame_auth)

        # ---- 远程模式 ----
        frame_remote = ttk.LabelFrame(parent, text="远程模式（v1.5.0+）",
                                       padding=5)
        frame_remote.grid(row=3, column=0, columnspan=2, padx=5, pady=5,
                          sticky="nsew")
        frame_remote.columnconfigure(1, weight=1)
        self._build_remote_frame(frame_remote)

        # 底部按钮
        btn_frame = ttk.Frame(parent)
        btn_frame.grid(row=4, column=0, columnspan=2, pady=10)
        ttk.Button(btn_frame, text="保存并隐藏", command=self.save_and_hide).pack(side=tk.LEFT, padx=5)
        ttk.Button(btn_frame, text="退出程序", command=self.app.quit_app).pack(side=tk.LEFT, padx=5)

        self._start_update_poll()
        self.win.grab_set()

    # ---------- 自动更新（手动检查 / 上次检查时间） ----------

    def _last_check_text(self):
        try:
            ts = ucopy_update.get_last_check_time()
        except Exception:
            ts = ""
        return ts if ts else "尚未检查"

    def _initial_update_status(self):
        try:
            updater = getattr(self.app, "auto_updater", None)
            pending = getattr(updater, "pending", None) if updater is not None else None
            if pending:
                return f"发现新版本 {pending.get('tag', '')}，已下载；关闭设置面板后自动安装"
        except Exception:
            pass
        return ""

    def _start_update_poll(self):
        try:
            self._update_poll_id = self.win.after(150, self._poll_update_queue)
        except Exception:
            self._update_poll_id = None

    def _poll_update_queue(self):
        if self._closed:
            return
        try:
            while True:
                message = self._update_queue.get_nowait()
                self._handle_update_check_result(message)
        except queue.Empty:
            pass
        except Exception:
            pass
        try:
            self._update_poll_id = self.win.after(150, self._poll_update_queue)
        except Exception:
            self._update_poll_id = None

    def manual_check_update(self):
        """「立即检查」：后台线程检查；结果回到设置面板状态文字，不弹窗。"""
        if self._update_checking:
            return
        self._update_checking = True
        try:
            self.check_update_btn.config(state="disabled")
        except Exception:
            pass
        self.update_status_var.set("正在检查更新...")
        updater = getattr(self.app, "auto_updater", None)

        def worker():
            try:
                if updater is not None:
                    result = updater.check_now()
                    self._update_queue.put(("checked", result))
                else:
                    info = ucopy_update.check_for_update(APP_VERSION)
                    ucopy_update.save_last_check_time()
                    self._update_queue.put(("checked_no_installer", info))
            except Exception as e:
                try:
                    if updater is None:
                        ucopy_update.save_last_check_time()
                    logger = getattr(self.app, "logger", None)
                    if logger is not None:
                        logger.warning(f"手动检查更新失败: {e}")
                except Exception:
                    pass
                self._update_queue.put(("error", str(e)))

        threading.Thread(target=worker, daemon=True,
                         name="UCopyManualUpdateCheck").start()

    def _handle_update_check_result(self, message):
        kind = message[0]
        updater = getattr(self.app, "auto_updater", None)
        try:
            self.check_update_btn.config(state="normal")
        except Exception:
            pass
        self._update_checking = False
        self.last_check_var.set(self._last_check_text())
        if kind == "checked":
            result = message[1]
            if result:
                tag = result.get("tag") or ""
                self.update_status_var.set(
                    f"发现新版本 {tag}，已下载；关闭设置面板后自动安装")
            else:
                self.update_status_var.set(f"已是最新版本（当前 v{APP_VERSION}）")
        elif kind == "checked_no_installer":
            info = message[1]
            if info:
                self.update_status_var.set(
                    f"发现新版本 {info.get('tag', '')}（未自动下载安装）")
            else:
                self.update_status_var.set(f"已是最新版本（当前 v{APP_VERSION}）")
        elif kind == "error":
            self.update_status_var.set(f"检查失败：{message[1]}")

    # ---------- U 盘认证面板 ----------

    def _build_auth_frame(self, parent):
        self.auth_status_var = tk.StringVar(value="")
        ttk.Label(parent, textvariable=self.auth_status_var,
                  justify="left", anchor="w").grid(
            row=0, column=0, columnspan=2, sticky="ew", padx=5, pady=2)

        self.strict_var = tk.BooleanVar(
            value=bool(self.app.auth_state().get("strict")))
        ttk.Checkbutton(
            parent, text="严格模式（认证 U 盘还必须与创建时的 U 盘识别号一致）",
            variable=self.strict_var,
            command=self._on_strict_toggle).grid(
            row=1, column=0, columnspan=2, sticky="w", padx=5, pady=2)

        btn_row = ttk.Frame(parent)
        btn_row.grid(row=2, column=0, columnspan=2, sticky="w", pady=(4, 0))
        ttk.Button(btn_row, text="为其他 U 盘安装认证",
                   command=self.install_auth_to_usb).pack(side=tk.LEFT, padx=4)

        ttk.Label(
            parent,
            text="打开设置：插入认证 U 盘，在屏幕右上角连点三次（那里不显示任何东西）。\n"
                 "备份码只在创建认证时显示一次；为其他 U 盘安装认证不会改变备份码。\n"
                 "认证 U 盘全部丢失时，关闭程序后运行：\n"
                 "UCopy.exe --recovery \"你的备份码\"",
            foreground="#666", justify="left").grid(
            row=3, column=0, columnspan=2, sticky="w", padx=5, pady=(6, 0))
        self._refresh_auth_status()

    def _refresh_auth_status(self):
        state = self.app.auth_state()
        if not ucprotect.state_is_configured(state):
            self.auth_status_var.set("尚未建立认证")
            try:
                self.strict_var.set(False)
            except Exception:
                pass
            return
        hits, _ = ucprotect.find_keys(state)
        self.auth_status_var.set(
            f"已启用 · 认证 U 盘 {ucprotect.key_count(state)} 只 · "
            f"当前插入有效认证 {len(hits)} 只 · "
            f"严格模式 {'已开启' if state.get('strict') else '未开启'}")
        try:
            self.strict_var.set(bool(state.get("strict")))
        except Exception:
            pass

    def _on_strict_toggle(self):
        state = self.app.auth_state()
        if not ucprotect.state_is_configured(state):
            return
        enable = bool(self.strict_var.get())
        if enable:
            ok = messagebox.askyesno(
                "开启严格模式",
                "严格模式下，认证 U 盘必须与创建认证时的 U 盘识别号一致。\n"
                "重新格式化 U 盘或换用别的 U 盘后，旧认证会失效，需要重新安装。\n\n"
                "确定开启吗？",
                parent=self.win)
            if not ok:
                self.strict_var.set(False)
                return
        state["strict"] = enable
        self.app.persist_auth_state(state)
        self._refresh_auth_status()
        try:
            self.app.logger.info(
                f"U 盘认证严格模式已{'开启' if enable else '关闭'}")
        except Exception:
            pass

    def install_auth_to_usb(self):
        if not ucprotect.state_is_configured(self.app.auth_state()):
            messagebox.showerror("尚未认证", "请先创建认证 U 盘。",
                                 parent=self.win)
            return
        import ucopy_auth_ui as auth_ui
        win = auth_ui.InstallKeyWindow(self.win, self.app)
        self.win.wait_window(win.win)
        self._refresh_auth_status()

    def _build_remote_frame(self, parent):
        """构造远程模式子面板（v1.6.0：API key 认证 + v1.7.1：自适应）。"""
        cfg_remote = (self.app.config.get("remote") or {})
        # v1.7.1：列权重已经在 SettingsWindow 设过（column 1 weight=1），
        # 这里给 frame 列再设一次，让远程面板内部也能横向拉伸。
        try:
            parent.columnconfigure(1, weight=1)
            parent.columnconfigure(2, weight=1)
        except Exception:
            pass
        # 服务器地址
        ttk.Label(parent, text="服务器地址 (https://host:8443):").grid(
            row=0, column=0, sticky="w", padx=5, pady=2)
        self.remote_url_var = tk.StringVar(value=cfg_remote.get("server_url", ""))
        ttk.Entry(parent, textvariable=self.remote_url_var).grid(
            row=0, column=1, columnspan=2, padx=5, pady=2, sticky="ew")

        # API Key（v1.6.0：替代用户名/密码）
        ttk.Label(parent, text="API Key:").grid(row=1, column=0, sticky="w",
                                               padx=5, pady=2)
        self.remote_key_var = tk.StringVar()
        self.remote_key_entry = ttk.Entry(parent, textvariable=self.remote_key_var,
                                         show="*")
        self.remote_key_entry.grid(row=1, column=1, columnspan=2, padx=5, pady=2,
                                   sticky="ew")
        saved_key_state = "已保存" if cfg_remote.get("api_key_enc") else "未设置"
        ttk.Label(parent, text=f"（{saved_key_state}；留空则用已保存的 key）",
                  foreground="#666", font=("Helvetica", 9)).grid(
            row=2, column=1, columnspan=2, sticky="w", padx=5)

        # 客户端名称（显示在服务器 Web GUI 的"使用中"状态里）
        ttk.Label(parent, text="本机名称:").grid(row=3, column=0, sticky="w",
                                               padx=5, pady=2)
        # v1.7.1：默认值带 6 位随机后缀，避免同 hostname 的多台机器互踢独占锁
        default_client_name = (cfg_remote.get("client_name")
                               or _default_client_id())
        self.remote_client_name_var = tk.StringVar(value=default_client_name)
        ttk.Entry(parent, textvariable=self.remote_client_name_var, width=30).grid(
            row=3, column=1, padx=5, pady=2, sticky="ew")
        ttk.Label(parent, text="（便于在服务器上区分设备）",
                  foreground="#666", font=("Helvetica", 9)).grid(
            row=3, column=2, sticky="w")

        # 启用 + 自动上传
        self.remote_enabled_var = tk.BooleanVar(value=bool(cfg_remote.get("enabled", False)))
        self.remote_auto_var = tk.BooleanVar(value=bool(cfg_remote.get("auto_upload", True)))
        # v1.7.7：这两个 checkbox 必须有 command 回调。只绑 variable 的话，
        # 勾选动作不执行任何代码，_persist_remote 无人调用，
        # RemoteUploader.enabled 恒为 False，enqueue 首行直接 return，
        # 文件不会上传。
        ttk.Checkbutton(parent, text="启用远程模式",
                        variable=self.remote_enabled_var,
                        command=self._on_remote_enable_toggle).grid(
            row=4, column=0, sticky="w", padx=5, pady=2)
        ttk.Checkbutton(parent, text="自动上传已拷贝文件",
                        variable=self.remote_auto_var,
                        command=self._on_remote_auto_toggle).grid(
            row=4, column=1, sticky="w", padx=5, pady=2)

        # 指纹 + 状态
        self.remote_fp_var = tk.StringVar(value=cfg_remote.get("trusted_fingerprint", ""))
        ttk.Label(parent, text="服务器证书指纹:").grid(
            row=5, column=0, sticky="w", padx=5, pady=2)
        ttk.Label(parent, textvariable=self.remote_fp_var, foreground="#555",
                  font=("Courier", 9)).grid(
            row=5, column=1, columnspan=2, sticky="ew", padx=5, pady=2)

        self.remote_status_var = tk.StringVar(value=self._status_text())
        # v1.7.1：wraplength 不再写死，跟随窗口宽度；用 width 字段失效就
        # 用 winfo_width 跟随。
        self.remote_status_label = ttk.Label(parent, textvariable=self.remote_status_var,
                                             foreground="#333",
                                             justify="left", anchor="w")
        self.remote_status_label.grid(
            row=6, column=0, columnspan=3, sticky="ew", padx=5, pady=2)
        # 跟随 canvas/frame 宽度调整 wraplength
        def _adjust_status_wrap(event=None):
            try:
                w = parent.winfo_width()
                if w > 50:
                    self.remote_status_label.configure(wraplength=max(200, w - 40))
            except Exception:
                pass
        parent.bind("<Configure>", _adjust_status_wrap, add="+")

        # 操作按钮
        btn_row = ttk.Frame(parent)
        btn_row.grid(row=7, column=0, columnspan=3, pady=(6, 0))
        ttk.Button(btn_row, text="测试连接", command=self.test_remote).pack(
            side="left", padx=4)
        ttk.Button(btn_row, text="从服务器拉取配置",
                   command=self.pull_remote_config).pack(side="left", padx=4)
        ttk.Button(btn_row, text="推送配置到服务器",
                   command=self.push_remote_config).pack(side="left", padx=4)

    def _get_remote_key(self):
        """取 API key：输入框优先，否则从加密存储读。"""
        typed = self.remote_key_var.get().strip()
        if typed:
            return typed, True  # (key, needs_save)
        stored = load_remote_key(self.app.config)
        if stored:
            return stored, False
        return "", False

    def _status_text(self):
        u = self.app.remote_uploader
        parts = []
        if u.last_upload_at:
            parts.append(f"上次上传: {u.last_upload_at}")
        if u.last_error:
            parts.append(f"错误: {u.last_error}")
        parts.append(f"已上传 {u.uploaded_count} / 跳过 {u.skipped_count} / 失败 {u.failed_count}")
        return " | ".join(parts)

    def _refresh_remote_status(self):
        self.remote_status_var.set(self._status_text())

    def _on_remote_enable_toggle(self):
        """「启用远程模式」checkbox 的 command 回调（v1.7.7）。

        只绑 variable 的话勾选不执行代码，_persist_remote 无人调用，
        RemoteUploader.enabled 恒为 False，文件不会上传。

        勾选/取消都要落盘并同步到 uploader。
        """
        try:
            self._persist_remote(self.remote_enabled_var.get())
        except Exception as e:
            try:
                self.app.logger.error(f"[remote] 启用状态切换失败: {e}")
            except Exception:
                pass

    def _on_remote_auto_toggle(self):
        """「自动上传已拷贝文件」checkbox 的 command 回调（v1.7.7）。"""
        auto = bool(self.remote_auto_var.get())
        rem = self.app.config.setdefault("remote", {})
        rem["auto_upload"] = auto
        try:
            save_config(self.app.config)
        except Exception:
            pass
        self.app.remote_uploader.auto_upload = auto
        try:
            self.app.logger.info(f"[remote] 自动上传已{'开启' if auto else '关闭'}")
        except Exception:
            pass
        self._refresh_remote_status()

    def _persist_remote(self, enabled_now: bool):
        """把 UI 的 remote 段写回 cfg + 同步到 RemoteUploader，启用时弹强制确认。

        v1.7.1：启用路径在 RemoteConsentWindow 之前先检查 HTTP 明文警告，
        用户取消 → 整个启用流程取消（与「未勾合法用途三项」同一处理）。
        """
        new_enabled = bool(self.remote_enabled_var.get())
        # 关闭路径：不弹确认，直接关
        if not new_enabled:
            self.app.config.setdefault("remote", {})
            self.app.config["remote"].update({
                "enabled": False,
                "server_url": self.remote_url_var.get().strip(),
                "client_name": self.remote_client_name_var.get().strip(),
                "auto_upload": bool(self.remote_auto_var.get()),
            })
            try:
                save_config(self.app.config)
            except Exception:
                pass
            rem = self.app.config["remote"]
            self.app.remote_uploader.configure(
                server_url=rem["server_url"],
                api_key=load_remote_key(self.app.config),
                client_id=rem.get("client_name") or _default_client_id(),
                auto_upload=rem["auto_upload"],
            )
            self.app.remote_uploader.set_enabled(False)
            try:
                self.app.logger.info("[remote] 远程模式已关闭")
            except Exception:
                pass
            return True

        # 启用路径（v1.6.0：API key）
        url = self.remote_url_var.get().strip()
        client_name = self.remote_client_name_var.get().strip()
        api_key, needs_save = self._get_remote_key()
        if not url:
            messagebox.showerror("错误", "请填写服务器地址", parent=self.win)
            return False
        if not client_name:
            messagebox.showerror("错误", "请填写本机名称", parent=self.win)
            return False
        if not api_key:
            messagebox.showerror(
                "错误",
                "请填写 API Key。\n\n"
                "在服务器 Web GUI 登录后 → 「API Keys」卡片 → 创建，\n"
                "复制生成的 key 粘贴到这里。",
                parent=self.win)
            return False
        # v1.7.1：HTTP 明文模式警告（在 RemoteConsentWindow 之前）。
        # 仅当 url 以 http:// 开头才弹；https 与无 scheme 都不弹（无 scheme
        # 默认按 https 处理）。
        if url.lower().startswith("http://"):
            if not _http_insecure_warning(self.win, url):
                # 用户取消 → 关闭启用 checkbox
                self.remote_enabled_var.set(False)
                return False
        # 强制确认（保留三项：合法用途 / 未受骗 / 服务器地址正确）
        if not RemoteConsentWindow(self.win, url).show():
            # 用户取消
            self.remote_enabled_var.set(False)
            return False

        # v1.7.7：启用前做一次连接校验。
        # 只写 enabled=True 的话，上传线程登录失败会持续静默重试，
        # 界面无任何提示。这里先验一次，失败就报错并把 checkbox 复位。
        if REMOTE_CLIENT_AVAILABLE and remote_client:
            try:
                _client = remote_client.RemoteClient(url)
                if not url.lower().startswith("http://"):
                    _store = _client.store
                    if not _store.get_fingerprint(url):
                        messagebox.showerror(
                            "尚未信任服务器",
                            "这台服务器的证书还没信任过。\n\n"
                            "请先点「测试连接」，在弹出的指纹确认框里确认信任，\n"
                            "然后再勾选「启用远程模式」。",
                            parent=self.win)
                        self.remote_enabled_var.set(False)
                        return False
                _client.login_with_key(api_key, client_name)
            except Exception as e:
                messagebox.showerror("启用失败", f"无法连接服务器：\n\n{e}",
                                     parent=self.win)
                self.remote_enabled_var.set(False)
                return False

        # 写回 + 启动
        self.app.config.setdefault("remote", {})
        self.app.config["remote"].update({
            "enabled": True,
            "server_url": url,
            "client_name": client_name,
            "auto_upload": bool(self.remote_auto_var.get()),
        })
        # v1.6.0：API key 加密存（DPAPI/Keychain/机器绑定）
        if needs_save:
            saved = save_remote_key(self.app.config, api_key)
            if not saved:
                messagebox.showwarning(
                    "API Key 无法安全保存",
                    "当前平台不支持安全凭据存储，key 只在本次会话内存中使用。\n"
                    "重启 UCopy 后需要重新输入 key。",
                    parent=self.win)
        try:
            save_config(self.app.config)
        except Exception:
            pass
        self.app.remote_uploader.configure(
            server_url=url,
            api_key=api_key,
            client_id=client_name,
            auto_upload=bool(self.remote_auto_var.get()),
        )
        self.app.remote_uploader.set_enabled(True)
        # 清掉 key 输入框（已加密存盘）
        if needs_save:
            self.remote_key_var.set("")
        try:
            self.app.logger.info(f"[remote] 远程模式已启用: {url} (client={client_name})")
        except Exception:
            pass
        self._refresh_remote_status()
        return True

    def test_remote(self):
        url = self.remote_url_var.get().strip()
        client_name = self.remote_client_name_var.get().strip()
        api_key, needs_save = self._get_remote_key()
        if not url:
            messagebox.showerror("错误", "请填写服务器地址", parent=self.win)
            return
        if not client_name:
            messagebox.showerror("错误", "请填写本机名称", parent=self.win)
            return
        if not api_key:
            messagebox.showerror(
                "错误",
                "请填写 API Key。\n\n"
                "在服务器 Web GUI 登录后 → 「API Keys」卡片 → 创建，\n"
                "复制生成的 key 粘贴到这里。",
                parent=self.win)
            return
        if not REMOTE_CLIENT_AVAILABLE:
            messagebox.showerror("错误", "remote_client 模块不可用",
                                 parent=self.win)
            return
        # v1.7.1：HTTP 明文模式警告（首次）
        if url.lower().startswith("http://"):
            if not _http_insecure_warning(self.win, url):
                return
        # v1.7.2：HTTP 明文协议没证书/指纹，**跳过**整段 cert 探测与首次信任弹窗。
        # 浏览器把 HTTPS-first 当常识，但 UCopy 不强制 TLS —— 内网用户用 HTTP 也得能
        # 测试连接，不能被「无法获取服务器证书指纹」的报错堵住。
        is_http_url = url.lower().startswith("http://")
        client = remote_client.RemoteClient(url)
        fp = None if is_http_url else client.get_current_fingerprint()
        if not is_http_url:
            # HTTPS 路径：第一次自签 cert 会抛 SSLCertVerificationError；先做一次
            # 「探测」拿 fingerprint
            try:
                fp = client.get_current_fingerprint()
            except Exception as e:
                messagebox.showerror("连接失败", str(e), parent=self.win)
                return
            if not fp:
                messagebox.showerror("连接失败", "无法获取服务器证书指纹（地址错？HTTPS 端口错？）",
                                     parent=self.win)
                return
            # 拿 store 里的已有 fingerprint
            store = client.store
            stored = store.get_fingerprint(url)
            if stored is None:
                # 未信任 → 弹窗让用户决定
                ok = messagebox.askyesno(
                    "信任此服务器？",
                    f"服务器证书指纹（SHA-256）：\n\n{fp}\n\n"
                    f"这是自签证书（首次连接）。\n"
                    f"确认信任后该指纹会保存到 ~/.ucopy_trusted_servers.json，\n"
                    f"以后只接受这个指纹（防 MITM）。\n\n"
                    f"是否信任？",
                    parent=self.win,
                )
                if not ok:
                    return
                store.trust(url, fp)
            elif stored != fp:
                # 已有信任但 fingerprint 不一致 → 拒绝
                messagebox.showerror(
                    "证书指纹不匹配",
                    f"当前服务器指纹与已信任的不一致：\n\n"
                    f"已信任: {stored[:32]}…\n"
                    f"现在  : {fp[:32]}…\n\n"
                    f"服务器可能换了证书，或者有人在中间人攻击。\n"
                    f"要信任新证书请先删除 ~/.ucopy_trusted_servers.json 中此 URL 的记录。",
                    parent=self.win,
                )
                return
            # 信任已建立，重新 new client 让它走 CERT_NONE 路径
            client = remote_client.RemoteClient(url, store=store)
        try:
            login_data = client.login_with_key(api_key, client_name)
            me = client.me()
            prev = login_data.get("previous_client_id")
            extra = ""
            if prev:
                extra = f"\n\n⚠️ 已接管原占用设备「{prev}」的连接\n（原设备会收到锁丢失，需要重新连接）"
            messagebox.showinfo(
                "成功",
                f"连接成功！\n"
                f"账号: {me['username']}\n"
                f"角色: {me['role']}\n"
                f"配额: {me['quota_mb']} MB\n"
                f"心跳: 每 {client.heartbeat_interval} 秒{extra}",
                parent=self.win)
            # 同步 UI 上的 fingerprint 显示（v1.7.2：HTTP 明文模式无指纹，写空）
            display_fp = fp or ""
            self.remote_fp_var.set(display_fp)
            # 写回配置
            self.app.config.setdefault("remote", {})
            self.app.config["remote"].update({
                "server_url": url,
                "client_name": client_name,
                "auto_upload": bool(self.remote_auto_var.get()),
                "trusted_fingerprint": display_fp,
            })
            # v1.6.0：API key 加密存储
            if needs_save:
                saved = save_remote_key(self.app.config, api_key)
                if not saved:
                    messagebox.showwarning(
                        "API Key 无法安全保存",
                        "当前平台不支持安全凭据存储，key 只在本次会话内存中使用。\n"
                        "重启 UCopy 后需要重新输入 key。",
                        parent=self.win)
                else:
                    self.remote_key_var.set("")  # 已存盘，清输入框
            try:
                save_config(self.app.config)
            except Exception:
                pass
            # 让 uploader 拿到 client + key
            self.app.remote_uploader.configure(
                server_url=url, api_key=api_key, client_id=client_name,
                auto_upload=bool(self.remote_auto_var.get()),
            )
            self.app.remote_uploader.client = client
            self.app.remote_uploader.key_lock_lost = False
            # 启动心跳（保持独占锁）
            self.app.remote_uploader._start_heartbeat()
        except remote_client.RemoteError as e:
            code = getattr(e, "code", "") or ""
            if code == "key_lock_lost":
                messagebox.showerror(
                    "Key 被占用",
                    "该 key 已被其他设备占用。\n\n"
                    "每个 key 同一时间只能被一台客户端使用。\n"
                    "要去占用其他设备，请在服务器 Web GUI 的「API Keys」里点「踢下线」，\n"
                    "或等对方 2 分钟无心跳后自动释放。",
                    parent=self.win)
            elif code in ("unauthenticated", "invalid_key"):
                messagebox.showerror(
                    "连接失败",
                    "API Key 无效。\n\n"
                    "请在服务器 Web GUI 的「API Keys」卡片重新创建 key，\n"
                    "并确认复制的是完整的 key（含中间的「.」）。",
                    parent=self.win)
            else:
                messagebox.showerror("连接失败",
                                     f"{f'[{code}] ' if code else ''}{e.message}",
                                     parent=self.win)
        except Exception as e:
            messagebox.showerror("连接失败", str(e), parent=self.win)

    def pull_remote_config(self):
        """从服务器拉取配置（覆盖本地除认证与远程段之外的所有字段）。"""
        url = self.remote_url_var.get().strip()
        client_name = self.remote_client_name_var.get().strip()
        api_key, _ = self._get_remote_key()
        if not (url and client_name and api_key):
            messagebox.showerror("错误", "请填写服务器地址 / 本机名称 / API Key",
                                 parent=self.win)
            return
        try:
            client = remote_client.RemoteClient(url)
            client.login_with_key(api_key, client_name)
            remote_cfg = client.fetch_config()
            if not remote_cfg:
                messagebox.showinfo("提示", "服务器上还没有保存任何配置",
                                    parent=self.win)
                return
            # 保留本地认证状态（服务器上不存实例密钥，也不能覆盖本地）
            local_auth = self.app.config.get("ucprotect", {}) or {}
            new_cfg = {**remote_cfg, "ucprotect": local_auth}
            # 不要覆盖 remote 段（server_url / enabled / 等是本地的）
            new_cfg["remote"] = self.app.config.get("remote", {})
            # 自动更新开关与检查间隔是本机偏好，不随服务器配置覆盖
            new_cfg["auto_update"] = bool(
                self.app.config.get("auto_update", True))
            new_cfg["auto_update_interval"] = (
                ucopy_update.normalize_interval_minutes(
                    self.app.config.get("auto_update_interval",
                                        ucopy_update.DEFAULT_INTERVAL_MINUTES)))
            self.app.config = new_cfg
            save_config(self.app.config)
            self.app.remote_uploader.configure(
                server_url=url, api_key=api_key, client_id=client_name,
                auto_upload=bool(self.remote_auto_var.get()),
            )
            self.app.remote_uploader.client = client
            messagebox.showinfo("成功", "已从服务器拉取配置（认证状态保留本地）",
                                parent=self.win)
            try:
                self.app.config["remote"]["last_config_sync_at"] = (
                    datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
                save_config(self.app.config)
            except Exception:
                pass
        except remote_client.RemoteError as e:
            messagebox.showerror("拉取失败",
                                 f"{f'[{e.code}] ' if e.code else ''}{e.message}",
                                 parent=self.win)

    def push_remote_config(self):
        """把本地配置推送到服务器。"""
        url = self.remote_url_var.get().strip()
        client_name = self.remote_client_name_var.get().strip()
        api_key, _ = self._get_remote_key()
        if not (url and client_name and api_key):
            messagebox.showerror("错误", "请填写服务器地址 / 本机名称 / API Key",
                                 parent=self.win)
            return
        if not messagebox.askyesno("确认推送",
                                    "推送会把当前本地配置写到服务器。\n"
                                    "服务器上的旧配置将被覆盖。\n"
                                    "确定吗？",
                                    parent=self.win):
            return
        try:
            client = remote_client.RemoteClient(url)
            client.login_with_key(api_key, client_name)
            info = client.push_config(self.app.config)
            self.app.remote_uploader.configure(
                server_url=url, api_key=api_key, client_id=client_name,
                auto_upload=bool(self.remote_auto_var.get()),
            )
            self.app.remote_uploader.client = client
            try:
                self.app.config["remote"]["last_config_sync_at"] = (
                    datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
                save_config(self.app.config)
            except Exception:
                pass
            messagebox.showinfo("成功",
                                f"已推送（version {info.get('version')}）",
                                parent=self.win)
        except remote_client.RemoteError as e:
            messagebox.showerror("推送失败",
                                 f"{f'[{e.code}] ' if e.code else ''}{e.message}",
                                 parent=self.win)

    def on_mode_changed(self, event=None):
        """
        切换黑/白名单模式时：
          1. 立刻把模式写回 app.config 并落盘
          2. 同步刷新按钮文字、列表状态标记和说明

        以前只改了 UI 文案，app.config 里的 device_list_mode 没变，
        而 U 盘插入的复制判定读的是 app.config —— 于是「切到白名单后
        不点保存就插 U 盘」仍然按黑名单执行，看起来就是白名单不工作。
        """
        mode = normalize_list_mode(self.list_mode_var.get())
        noun = list_mode_noun(mode)
        if mode == "blacklist":
            hint = "黑名单：名单内的 U 盘不复制，其余都复制；切换模式会立即生效"
            self.toggle_btn.config(text="加入/移出黑名单")
        else:
            hint = "白名单：只有名单内的 U 盘才复制，其余都不复制；切换模式会立即生效"
            self.toggle_btn.config(text="加入/移出白名单")
        self.mode_hint_var.set(hint)

        # 立即生效：写回配置并落盘，不依赖「保存并隐藏」
        if self.app.config.get("device_list_mode") != mode:
            self.app.config["device_list_mode"] = mode
            save_config(self.app.config)
            try:
                self.app.logger.info(f"名单模式已切换为{LIST_MODE_LABELS[mode]}，立即生效")
            except Exception:
                pass
        self.refresh_device_list()

    def browse_target(self):
        folder = filedialog.askdirectory(parent=self.win)
        if folder:
            self.target_var.set(folder)

    @staticmethod
    def _wheel_steps(delta):
        """把各平台滚轮 delta 归一成滚轮格数（正数向上，负数向下）。"""
        try:
            delta = float(delta)
        except (TypeError, ValueError):
            return 0
        if delta == 0:
            return 0
        if abs(delta) >= 120:
            steps = int(delta / 120)
            return steps if steps != 0 else (1 if delta > 0 else -1)
        return 1 if delta > 0 else -1

    def _widget_in_window(self, widget):
        try:
            while widget is not None:
                if widget is self.win:
                    return True
                widget = widget.master
        except Exception:
            pass
        return False

    def _is_in_device_list(self, widget):
        try:
            while widget is not None:
                if widget is self.device_listbox or widget is self.device_scrollbar:
                    return True
                widget = widget.master
        except Exception:
            pass
        return False

    def _pointer_widget(self, event):
        """取指针当前所在的控件（Windows 的 Tk 滚轮事件发给焦点控件而非指针控件）。"""
        try:
            widget = self.win.winfo_containing(event.x_root, event.y_root)
            if widget is not None:
                return widget
        except Exception:
            pass
        return None

    def _scroll_outer_canvas(self, units):
        try:
            if self._outer_canvas.winfo_height() < (
                    self._scroll_frame.winfo_height()):
                self._outer_canvas.yview_scroll(units, "units")
        except Exception:
            pass

    def _dispatch_wheel(self, event):
        """按指针位置分派滚轮：在名单区域内滚名单，其余位置滚外层面板。

        Windows 的 Tk 8.6 把 <MouseWheel> 发给有焦点的控件而不是指针下的控件，
        只靠 Listbox 自己的滚轮绑定会出现「鼠标放在名单上滚、动的是外层面板」
        或者名单完全不滚。这里统一按指针位置处理，返回 break 防止同一次滚轮
        被 Listbox 和 Canvas 各处理一次。
        """
        steps = self._wheel_steps(getattr(event, "delta", 0))
        if not steps:
            return "break"
        widget = self._pointer_widget(event)
        if widget is None:
            return "break"
        if self._is_in_device_list(widget):
            try:
                self.device_listbox.yview_scroll(-steps * 3, "units")
            except Exception:
                pass
        elif self._widget_in_window(widget):
            self._scroll_outer_canvas(-steps)
        return "break"

    def _on_device_list_mousewheel(self, event):
        return self._dispatch_wheel(event)

    def _on_window_mousewheel(self, event):
        return self._dispatch_wheel(event)

    def refresh_device_list(self):
        try:
            top = self.device_listbox.yview()[0]
        except Exception:
            top = 0.0
        self.device_listbox.delete(0, tk.END)
        mode = normalize_list_mode(self.list_mode_var.get())
        noun = list_mode_noun(mode)
        known = self.app.config.get("known_devices", {})
        for uid, info in known.items():
            label = info.get("label", "?")
            listed = bool(info.get("listed", False))
            if listed:
                tag = f"[在{noun}中]"
            else:
                tag = "[会复制]" if mode == "blacklist" else "[不复制]"
            self.device_listbox.insert(tk.END, f"{label}  [{uid}]  {tag}")
        try:
            if top:
                self.device_listbox.yview_moveto(top)
        except Exception:
            pass

    def toggle_listed(self):
        selected = self.device_listbox.curselection()
        if not selected:
            messagebox.showinfo("提示", "请先选择U盘", parent=self.win)
            return
        known = self.app.config.get("known_devices", {})
        items = list(known.items())
        for idx in selected:
            if idx < len(items):
                uid, info = items[idx]
                info["listed"] = not bool(info.get("listed", False))
        self.app.config["device_list_mode"] = normalize_list_mode(self.list_mode_var.get())
        save_config(self.app.config)
        self.refresh_device_list()

    def toggle_blacklist(self):
        """旧方法名，保留为 toggle_listed 的别名以兼容外部调用。"""
        return self.toggle_listed()

    def save_and_hide(self):
        target = self.target_var.get().strip()
        if not target:
            messagebox.showerror("错误", "目标目录不能为空", parent=self.win)
            return
        try:
            interval_minutes = ucopy_update.parse_interval_minutes(
                self.update_interval_var.get())
        except ValueError as e:
            messagebox.showerror("错误", str(e), parent=self.win)
            return
        # 如果目标目录变更，需要更新日志路径
        old_target = self.app.config.get("target_folder", "")
        if target != old_target:
            self.app.logger.info(f"目标目录已更改: {old_target} -> {target}")
            # 重新配置日志
            new_logger = setup_logger(target)
            for handler in self.app.logger.handlers[:]:
                self.app.logger.removeHandler(handler)
            for handler in new_logger.handlers:
                self.app.logger.addHandler(handler)

        # 保留 self.app.config 中 UI 未编辑的字段（ucprotect、known_devices 等），
        # 仅覆盖当前面板上修改过的字段。认证状态不在本面板编辑，必须原样带走。
        cfg = {
            **self.app.config,
            "target_folder": target,
            "max_total_files": self.max_files_var.get(),
            "max_total_size_mb": self.max_size_var.get(),
            "max_single_file_mb": self.single_var.get(),
            "min_free_space_mb": self.space_var.get(),
            "extensions": self.ext_var.get().strip(),
            "regex_pattern": self.regex_var.get().strip(),
            "auto_start": self.auto_var.get(),
            "auto_update": bool(self.update_var.get()),
            "auto_update_interval": interval_minutes,
            "device_list_mode": normalize_list_mode(self.list_mode_var.get()),
        }
        save_config(cfg)
        self.app.config = cfg
        try:
            updater = getattr(self.app, "auto_updater", None)
            if updater is not None:
                updater.notify_config_changed()
        except Exception:
            pass
        set_auto_start(cfg["auto_start"])
        mode = cfg["device_list_mode"]
        self.app.logger.info(f"设置已保存（{LIST_MODE_LABELS[mode]}）")
        self.on_close()

    def on_close(self):
        self._closed = True
        if self._update_poll_id is not None:
            try:
                self.win.after_cancel(self._update_poll_id)
            except Exception:
                pass
            self._update_poll_id = None
        try:
            self.win.destroy()
        finally:
            if self.on_close_cb:
                self.on_close_cb()

if __name__ == "__main__":
    suppress_system_error_dialogs()
    install_silent_exception_handlers()
    try:
        _action, _recovery_code = parse_cli(sys.argv[1:])
    except Exception:
        # 参数解析永不弹窗、永不阻止启动（旧启动项的 autostart 等参数会被忽略）
        _action, _recovery_code = "run", None

    if _action == "help":
        show_help()
        sys.exit(0)

    _running = find_running_instance()
    if _running:
        if _action == "recovery":
            # 恢复要先关掉旧实例，否则它会把内存里的认证状态重新写回磁盘
            _root = tk.Tk()
            _root.withdraw()
            _ok = messagebox.askyesno(
                "UCopy 正在运行",
                f"恢复认证需要先关闭正在运行的 UCopy（PID {_running}）。\n"
                "关闭后正在进行的上传会中断。\n\n继续吗？")
            _root.destroy()
            if not _ok:
                sys.exit(0)
            terminate_pid(_running)
            for _ in range(50):
                if not (is_pid_alive(_running) and process_is_ucopy(_running)):
                    break
                time.sleep(0.1)
            if is_pid_alive(_running) and process_is_ucopy(_running):
                _root = tk.Tk()
                _root.withdraw()
                messagebox.showerror(
                    "无法关闭 UCopy",
                    "旧的 UCopy 进程没有退出，请手动结束后重新运行本命令。")
                _root.destroy()
                sys.exit(1)
        else:
            # 单实例：已经有 UCopy 在运行，不再启动第二个
            sys.exit(0)

    if not claim_instance_pid():
        sys.exit(0)

    app = UCopyApp()
    if _recovery_code is not None:
        if not app.recover_with_backup_code(_recovery_code):
            try:
                app.root.destroy()
            finally:
                sys.exit(1)
    app.run()
