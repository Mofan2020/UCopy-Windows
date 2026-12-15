"""静默自动更新。

只检查 GitHub Releases 的正式版本（draft / prerelease 一律忽略），下载
UCopy.exe 到本地更新目录；等主程序空闲（设置面板关闭、没有复制任务）后，
用隐藏的 PowerShell 进程在旧进程退出后替换 exe 并重新启动。

整个流程不弹任何窗口、不写托盘通知，只在日志里留一行。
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
import urllib.request

RELEASES_URL = "https://api.github.com/repos/Mofan2020/UCopy-Windows/releases/latest"
ASSET_NAME = "UCopy.exe"
USER_AGENT = "UCopy-AutoUpdater"
DEFAULT_INTERVAL = 6 * 60 * 60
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


def build_install_script(target_exe, new_exe, old_pid):
    """生成替换并重启的 PowerShell 脚本（全部以隐藏窗口方式运行）。"""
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
        "for ($i = 0; $i -lt 30; $i++) {",
        "    try {",
        "        Copy-Item -LiteralPath $new -Destination $target -Force -ErrorAction Stop",
        "        $installed = $true",
        "        break",
        "    } catch {",
        "        Start-Sleep -Milliseconds 500",
        "    }",
        "}",
        "if ($installed) {",
        "    Start-Process -FilePath $target",
        "}",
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

    def __init__(self, app, current_version, interval=DEFAULT_INTERVAL,
                 initial_delay=DEFAULT_INITIAL_DELAY, releases_url=None,
                 opener=None, logger=None):
        self.app = app
        self.current_version = current_version
        self.interval = interval
        self.initial_delay = initial_delay
        self.releases_url = releases_url
        self.opener = opener
        self.logger = logger if logger is not None else getattr(app, "logger", None)
        self.pending = None
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, daemon=True, name="UCopyAutoUpdate")
        self._thread.start()

    def stop(self, timeout=1.0):
        self._stop.set()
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

    def take_pending(self):
        info = self.pending
        self.pending = None
        return info

    def _run(self):
        self._stop.wait(self.initial_delay)
        while not self._stop.is_set():
            if not self._enabled():
                self._stop.wait(min(60, self.interval))
                continue
            if self.pending is None:
                try:
                    self.check_once()
                except Exception as e:
                    self._log("debug", f"自动更新检查失败: {e}")
            self._stop.wait(self.interval)
