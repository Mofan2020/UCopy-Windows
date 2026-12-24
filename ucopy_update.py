"""静默自动更新。

只检查 GitHub Releases 的正式版本（draft / prerelease 一律忽略），下载
UCopy.exe 到本地更新目录；等主程序空闲（设置面板关闭、没有复制任务）后，
用隐藏的 PowerShell 进程在旧进程退出后替换 exe 并重新启动。
目标目录没有写权限（例如装在 Program Files）时，用 UAC 提权子进程只做复制，
重启仍由普通权限的安装脚本发起。

整个流程不弹任何窗口、不写托盘通知，只在日志里留一行。检查间隔来自配置
auto_update_interval（分钟），上次检查时间记在更新目录的 state.json。
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request

RELEASES_URL = "https://api.github.com/repos/Mofan2020/UCopy-Windows/releases/latest"
ASSET_NAME = "UCopy.exe"
USER_AGENT = "UCopy-AutoUpdater"
DEFAULT_INTERVAL = 6 * 60 * 60
DEFAULT_INTERVAL_MINUTES = 6 * 60
MIN_INTERVAL_MINUTES = 5
MAX_INTERVAL_MINUTES = 7 * 24 * 60
DEFAULT_INITIAL_DELAY = 30
UPDATE_DIR_ENV = "UCOPY_UPDATE_DIR"

# Windows CreateProcess 标志：不显示控制台窗口，独立进程组。
CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_PROCESS_GROUP = 0x00000200
STARTF_USESHOWWINDOW = 0x00000001
SW_HIDE = 0


def parse_version(value):
    """把 v1.9.0 / 1.9 / 1.9.0-beta 解析为整数元组；解析不了返回 None。"""
    if not isinstance(value, str):
        return None
    match = re.match(r"\s*[vV]?(\d+(?:\.\d+)*)", value)
    if not match:
        return None
    return tuple(int(part) for part in match.group(1).split("."))


def is_newer(remote, current):
    """remote 版本是否严格高于 current。"""
    remote_tuple = parse_version(remote) if isinstance(remote, str) else remote
    current_tuple = parse_version(current) if isinstance(current, str) else current
    if not remote_tuple or not current_tuple:
        return False
    length = max(len(remote_tuple), len(current_tuple))
    padded_remote = remote_tuple + (0,) * (length - len(remote_tuple))
    padded_current = current_tuple + (0,) * (length - len(current_tuple))
    return padded_remote > padded_current


def select_update(release, current_version):
    """从 release JSON 里选出可用的正式版更新；没有则返回 None。"""
    if not isinstance(release, dict):
        return None
    if release.get("draft") or release.get("prerelease"):
        return None
    tag = release.get("tag_name")
    if not is_newer(tag, current_version):
        return None
    asset = None
    for item in release.get("assets") or []:
        if not isinstance(item, dict):
            continue
        if item.get("name") == ASSET_NAME and item.get("browser_download_url"):
            asset = item
            break
    if asset is None:
        return None
    return {
        "tag": tag,
        "version": parse_version(tag),
        "url": asset["browser_download_url"],
        "size": asset.get("size"),
        "digest": asset.get("digest") or "",
    }


def _open_url(opener, request, timeout):
    if opener is None:
        return urllib.request.urlopen(request, timeout=timeout)
    return opener(request, timeout=timeout)


def fetch_latest_release(opener=None, url=None, timeout=20,
                         user_agent=USER_AGENT):
    """读取 GitHub releases/latest JSON。解析结果不是 dict 时返回 None。"""
    req = urllib.request.Request(url or RELEASES_URL, headers={
        "User-Agent": user_agent,
        "Accept": "application/vnd.github+json",
    })
    with _open_url(opener, req, timeout) as resp:
        raw = resp.read()
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    data = json.loads(raw)
    return data if isinstance(data, dict) else None


def check_for_update(current_version, opener=None, releases_url=None):
    """检查更新。返回 select_update 的结果，没有可用更新返回 None。"""
    release = fetch_latest_release(opener=opener, url=releases_url)
    return select_update(release, current_version)


def update_dir():
    override = os.environ.get(UPDATE_DIR_ENV)
    if override:
        return override
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        return os.path.join(base, "UCopy", "update")
    return os.path.join(os.path.expanduser("~"), ".ucopy_update")


def update_file_path():
    return os.path.join(update_dir(), ASSET_NAME)


def update_state_path():
    return os.path.join(update_dir(), "state.json")


def normalize_interval_minutes(value):
    """把检查间隔（分钟）收敛到合法范围；非法值回退默认 360 分钟。"""
    try:
        minutes = int(float(value))
    except (TypeError, ValueError):
        return DEFAULT_INTERVAL_MINUTES
    if minutes < MIN_INTERVAL_MINUTES:
        return MIN_INTERVAL_MINUTES
    if minutes > MAX_INTERVAL_MINUTES:
        return MAX_INTERVAL_MINUTES
    return minutes


def parse_interval_minutes(value):
    """校验界面输入的检查间隔（分钟）；不合法时抛 ValueError（消息可直接显示）。"""
    try:
        minutes = int(str(value).strip())
    except (TypeError, ValueError):
        raise ValueError("检查间隔必须是整数（分钟）")
    if not (MIN_INTERVAL_MINUTES <= minutes <= MAX_INTERVAL_MINUTES):
        raise ValueError(
            f"检查间隔需在 {MIN_INTERVAL_MINUTES} ~ "
            f"{MAX_INTERVAL_MINUTES} 分钟之间")
    return minutes


def get_last_check_time():
    """上次检查更新时间（YYYY-MM-DD HH:MM:SS）；没有记录返回空串。"""
    try:
        with open(update_state_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            value = data.get("last_check_at")
            if isinstance(value, str):
                return value
    except Exception:
        pass
    return ""


def save_last_check_time(timestamp=None):
    """记录上次检查时间到更新目录的 state.json；失败静默，返回写入的时间串。"""
    ts = timestamp or time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        directory = update_dir()
        os.makedirs(directory, exist_ok=True)
        path = update_state_path()
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"last_check_at": ts}, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except Exception:
        pass
    return ts


def cleanup_update_artifacts():
    """清理上次中断留下的 .part 临时文件；失败静默。"""
    try:
        directory = update_dir()
        for name in os.listdir(directory):
            if name.endswith(".part"):
                try:
                    os.remove(os.path.join(directory, name))
                except OSError:
                    pass
    except OSError:
        pass


def download_update(url, dest_path, expected_size=None, digest=None,
                    opener=None, timeout=60):
    """下载 exe 到 dest_path。校验大小、sha256（若 release 提供）、PE 头。

    任一步失败都会删掉 .part 并抛异常，由调用方静默记日志。
    """
    parent = os.path.dirname(dest_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    part_path = dest_path + ".part"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    hasher = hashlib.sha256()
    written = 0
    try:
        with _open_url(opener, req, timeout) as resp:
            with open(part_path, "wb") as f:
                while True:
                    chunk = resp.read(64 * 1024)
                    if not chunk:
                        break
                    f.write(chunk)
                    hasher.update(chunk)
                    written += len(chunk)
                f.flush()
                os.fsync(f.fileno())
        if expected_size is not None and int(expected_size) != written:
            raise ValueError(
                f"更新包大小不符：期望 {expected_size}，实际 {written}")
        if digest:
            expected = str(digest)
            if expected.lower().startswith("sha256:"):
                expected = expected.split(":", 1)[1]
            if hasher.hexdigest() != expected.lower():
                raise ValueError("更新包 sha256 不匹配")
        with open(part_path, "rb") as f:
            if f.read(2) != b"MZ":
                raise ValueError("更新包不是有效的 Windows 可执行文件")
        os.replace(part_path, dest_path)
        return dest_path
    except Exception:
        try:
            os.remove(part_path)
        except OSError:
            pass
        raise


def _ps_quote(value):
    return "'" + str(value).replace("'", "''") + "'"


def _encode_powershell(script):
    return base64.b64encode(script.encode("utf-16-le")).decode("ascii")


def build_elevated_copy_script(target_exe, new_exe):
    """提权子进程脚本：只负责把新 exe 覆盖到目标路径，成功退出码 0，失败 1。"""
    return "\n".join([
        "$ErrorActionPreference = 'SilentlyContinue'",
        f"$target = {_ps_quote(os.path.abspath(target_exe))}",
        f"$new = {_ps_quote(os.path.abspath(new_exe))}",
        "for ($i = 0; $i -lt 20; $i++) {",
        "    try {",
        "        Copy-Item -LiteralPath $new -Destination $target -Force -ErrorAction Stop",
        "        exit 0",
        "    } catch {",
        "        Start-Sleep -Milliseconds 500",
        "    }",
        "}",
        "exit 1",
    ])


def build_install_script(target_exe, new_exe, old_pid):
    """生成替换并重启的 PowerShell 脚本（全部以隐藏窗口方式运行）。

    先用当前权限替换；遇到无权限（例如装在 Program Files）时，用
    Start-Process -Verb RunAs 拉起提权子进程只做复制（系统弹一次 UAC），
    复制完成后仍由当前普通权限脚本重启目标程序，重启后的进程不带管理员权限。
    """
    elevated_b64 = _encode_powershell(
        build_elevated_copy_script(target_exe, new_exe))
    return "\n".join([
        "$ErrorActionPreference = 'SilentlyContinue'",
        f"$target = {_ps_quote(os.path.abspath(target_exe))}",
        f"$new = {_ps_quote(os.path.abspath(new_exe))}",
        f"$oldPid = {int(old_pid)}",
        "$deadline = (Get-Date).AddSeconds(60)",
        "while ((Get-Date) -lt $deadline) {",
        "    if (-not (Get-Process -Id $oldPid -ErrorAction SilentlyContinue)) { break }",
        "    Start-Sleep -Milliseconds 500",
        "}",
        "$installed = $false",
        "for ($i = 0; $i -lt 12; $i++) {",
        "    try {",
        "        Copy-Item -LiteralPath $new -Destination $target -Force -ErrorAction Stop",
        "        $installed = $true",
        "        break",
        "    } catch {",
        "        if ($_.Exception -is [System.UnauthorizedAccessException]) { break }",
        "        Start-Sleep -Milliseconds 500",
        "    }",
        "}",
        "if (-not $installed) {",
        "    try {",
        "        $elevatedArgs = @('-NoProfile', '-NonInteractive', "
        "'-ExecutionPolicy', 'Bypass', '-WindowStyle', 'Hidden', "
        f"'-EncodedCommand', '{elevated_b64}')",
        "        $elevated = Start-Process -FilePath 'powershell.exe' "
        "-ArgumentList $elevatedArgs -Verb RunAs -WindowStyle Hidden "
        "-PassThru -ErrorAction Stop",
        "        $elevated.WaitForExit(120000) | Out-Null",
        "        if ($elevated.HasExited -and $elevated.ExitCode -eq 0) { "
        "$installed = $true }",
        "    } catch {}",
        "}",
        "Start-Process -FilePath $target",
        "Remove-Item -LiteralPath $new -Force -ErrorAction SilentlyContinue",
    ])


def launch_install_helper(target_exe, new_exe, old_pid, popen=None):
    """用隐藏的 PowerShell 进程等待旧进程退出、替换 exe 并重启。"""
    script = build_install_script(target_exe, new_exe, old_pid)
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    cmd = [
        "powershell.exe",
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy", "Bypass",
        "-WindowStyle", "Hidden",
        "-EncodedCommand", encoded,
    ]
    kwargs = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
        "creationflags": CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP,
    }
    startupinfo_cls = getattr(subprocess, "STARTUPINFO", None)
    if startupinfo_cls is not None:
        startupinfo = startupinfo_cls()
        startupinfo.dwFlags |= STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = SW_HIDE
        kwargs["startupinfo"] = startupinfo
    runner = popen or subprocess.Popen
    return runner(cmd, **kwargs)  # type: ignore[call-overload]


class AutoUpdater:
    """后台线程：定期检查更新并下载好，等主线程调用 take_pending 安装。"""

    def __init__(self, app, current_version, interval=None,
                 initial_delay=DEFAULT_INITIAL_DELAY, releases_url=None,
                 opener=None, logger=None):
        self.app = app
        self.current_version = current_version
        # interval 非 None 时固定按秒数（测试用）；默认从 app.config 的分钟数动态读取
        self.interval = interval
        self.initial_delay = initial_delay
        self.releases_url = releases_url
        self.opener = opener
        self.logger = logger if logger is not None else getattr(app, "logger", None)
        self.pending = None
        self.last_check_at = ""
        self._check_lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread = None

    def _current_interval(self):
        if self.interval is not None:
            try:
                return max(0.05, float(self.interval))
            except (TypeError, ValueError):
                pass
        try:
            config = getattr(self.app, "config", None) or {}
            minutes = normalize_interval_minutes(
                config.get("auto_update_interval", DEFAULT_INTERVAL_MINUTES))
        except Exception:
            minutes = DEFAULT_INTERVAL_MINUTES
        return float(minutes) * 60.0

    def notify_config_changed(self):
        """设置里的自动更新开关或检查间隔变了：唤醒后台线程按新配置重新计时。"""
        self._wake.set()

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, daemon=True, name="UCopyAutoUpdate")
        self._thread.start()

    def stop(self, timeout=1.0):
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)

    def _log(self, level, message):
        try:
            if self.logger is not None:
                getattr(self.logger, level, self.logger.info)(message)
        except Exception:
            pass

    def _enabled(self):
        try:
            config = getattr(self.app, "config", None) or {}
            return bool(config.get("auto_update", True))
        except Exception:
            return False

    def check_once(self):
        try:
            info = check_for_update(self.current_version, opener=self.opener,
                                    releases_url=self.releases_url)
            if not info:
                return None
            dest = update_file_path()
            download_update(info["url"], dest, expected_size=info.get("size"),
                            digest=info.get("digest"), opener=self.opener)
            result = dict(info)
            result["path"] = dest
            self.pending = result
            self._log("info", f"自动更新：发现 {result['tag']}，已下载到 {dest}")
            return result
        finally:
            # 不管找到版本、没有更新还是网络失败，都算完成了一次检查
            self.last_check_at = save_last_check_time()

    def check_now(self):
        """立即检查一次（设置面板「立即检查」用），可在任意线程调用。"""
        try:
            with self._check_lock:
                if self.pending is not None:
                    return self.pending
                return self.check_once()
        finally:
            # 手动检查完成后，让后台线程按当前间隔重新计时
            self._wake.set()

    def take_pending(self):
        info = self.pending
        self.pending = None
        return info

    def _wait_next_interval(self):
        self._wake.clear()
        next_at = time.monotonic() + self._current_interval()
        while not self._stop.is_set():
            if self._wake.is_set():
                self._wake.clear()
                next_at = time.monotonic() + self._current_interval()
            remaining = next_at - time.monotonic()
            if remaining <= 0:
                break
            self._wake.wait(min(remaining, 1.0))

    def _run(self):
        self._stop.wait(self.initial_delay)
        while not self._stop.is_set():
            if not self._enabled():
                wait_for = min(60.0, self._current_interval())
                if self._wake.wait(wait_for):
                    self._wake.clear()
                continue
            if self.pending is None:
                try:
                    with self._check_lock:
                        if self.pending is None:
                            self.check_once()
                except Exception as e:
                    self._log("debug", f"自动更新检查失败: {e}")
            self._wait_next_interval()
