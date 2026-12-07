"""U 盘认证（UCPROTECT）核心逻辑。

认证模型
========

create_instance() 生成一份实例状态：
  - instance_id      随机 16 字节 hex，写入每个认证 U 盘
  - instance_secret  随机 32 字节，只存在本机（配置 + 冗余副本）
  - keys[]           每只认证 U 盘一条记录（key_id / drive_id / created_at）
  - backup           32 位 hex 备份码的 PBKDF2 哈希

U 盘根目录下的 ucprotect.key 是一个 JSON 文件，包含 instance_id、key_id、
drive_id 和用 instance_secret 算出的 HMAC-SHA256。校验时必须同时满足：

  1. 文件里的 instance_id 与本机一致
  2. key_id 在本机 keys[] 里（撤销一只 U 盘 = 从 keys[] 删掉）
  3. HMAC 一致（文件没被改过）
  4. 严格模式下，当前 U 盘的卷 GUID/序列号必须等于记录里的 drive_id

冗余存储
========

认证状态同时写入多个位置，删掉 ~/.ucopy_settings.json 不会解除认证：

  - 配置文件 ucprotect 段（由调用方写入）
  - 家目录 .ucopy_ucprotect.state
  - Windows: %APPDATA%\\UCopy\\ucprotect.state
  - Windows: %LOCALAPPDATA%\\UCopy\\ucprotect.state
  - Windows: %PROGRAMDATA%\\UCopy\\ucprotect.state（可写时）
  - Windows: 注册表 HKCU\\Software\\Skyc8266\\UCopy 的 ProtectState

除配置外，副本都用 DPAPI 加密（绑定当前 Windows 用户）。任一位置存在有效
状态就会在启动时恢复并把配置补回来，因此常规删除单个文件不会丢认证。

备份码
======

创建认证时显示一次 32 位 hex；只存 PBKDF2 哈希。输入正确备份码可以解除
认证并重新引导设置。为其他 U 盘安装认证不改变备份码。
"""

from __future__ import annotations

import base64
import binascii
import datetime
import hashlib
import hmac
import json
import os
import secrets
import sys
import zlib

KEY_FILENAME = "ucprotect.key"
KEY_FORMAT = "ucopy-ucprotect-1"
STATE_VERSION = 1
BACKUP_CODE_HEX_LEN = 32
BACKUP_PBKDF2_ITERATIONS = 200_000
REG_PATH = r"Software\Skyc8266\UCopy"
REG_VALUE = "ProtectState"
HOME_STATE_FILENAME = ".ucopy_ucprotect.state"

# 测试注入点：设置 UCPROTECT_STATE_DIR（多个目录用 os.pathsep 分隔）
STATE_DIR_ENV = "UCPROTECT_STATE_DIR"


# ---------------------------------------------------------------- 工具

def _now() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _canonical(record: dict) -> bytes:
    payload = {
        "format": record.get("format"),
        "instance_id": record.get("instance_id"),
        "key_id": record.get("key_id"),
        "drive_id": record.get("drive_id"),
        "created_at": record.get("created_at"),
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _is_hex(value: str, length: int) -> bool:
    if not isinstance(value, str) or len(value) != length:
        return False
    try:
        int(value, 16)
        return True
    except ValueError:
        return False


def state_is_configured(state) -> bool:
    """状态是否够完整、可以拿来校验 U 盘。"""
    if not isinstance(state, dict):
        return False
    if not _is_hex(state.get("instance_id", ""), 32):
        return False
    if not _is_hex(state.get("instance_secret", ""), 64):
        return False
    if not isinstance(state.get("keys"), list):
        return False
    return isinstance(state.get("backup"), dict)


def key_count(state) -> int:
    if not isinstance(state, dict):
        return 0
    keys = state.get("keys")
    return len(keys) if isinstance(keys, list) else 0


# ---------------------------------------------------------------- 实例与密钥文件

def create_instance(drive_id: str, strict: bool = False):
    """新建一份认证状态，返回 (state, backup_code, key_record)。

    不写任何文件，由调用方负责写 U 盘文件和持久化状态。
    """
    secret = secrets.token_bytes(32)
    state = {
        "version": STATE_VERSION,
        "instance_id": secrets.token_hex(16),
        "instance_secret": secret.hex(),
        "strict": bool(strict),
        "keys": [],
        "created_at": _now(),
    }
    backup_code = generate_backup_code()
    state["backup"] = make_backup_record(backup_code)
    record = build_key_record(state, drive_id)
    state["keys"].append({
        "key_id": record["key_id"],
        "drive_id": record["drive_id"],
        "created_at": record["created_at"],
    })
    return state, backup_code, record


def build_key_record(state: dict, drive_id: str) -> dict:
    """为指定 U 盘生成 ucprotect.key 的内容（不修改 state）。"""
    secret = bytes.fromhex(state["instance_secret"])
    record = {
        "format": KEY_FORMAT,
        "instance_id": state["instance_id"],
        "key_id": secrets.token_hex(8),
        "drive_id": drive_id or "",
        "created_at": _now(),
    }
    record["proof"] = hmac.new(secret, _canonical(record),
                               hashlib.sha256).hexdigest()
    return record


def add_key(state: dict, drive_id: str) -> dict:
    """往已有实例里加一只认证 U 盘。备份码不变。"""
    record = build_key_record(state, drive_id)
    state.setdefault("keys", []).append({
        "key_id": record["key_id"],
        "drive_id": record["drive_id"],
        "created_at": record["created_at"],
    })
    return record


def verify_key_text(text: str, state: dict, actual_drive_id: str | None = None):
    """校验一份 ucprotect.key 的内容。返回 (ok, reason, record)。

    reason: ok / bad_json / bad_format / instance_mismatch / key_revoked /
            bad_proof / drive_mismatch / no_state
    """
    if not state_is_configured(state):
        return False, "no_state", None
    try:
        record = json.loads(text)
    except (ValueError, TypeError):
        return False, "bad_json", None
    if not isinstance(record, dict) or record.get("format") != KEY_FORMAT:
        return False, "bad_format", record if isinstance(record, dict) else None

    key_id = record.get("key_id")
    known = {k.get("key_id"): k for k in state.get("keys", [])
             if isinstance(k, dict)}
    if record.get("instance_id") != state.get("instance_id") or key_id not in known:
        return False, "instance_mismatch" if record.get(
            "instance_id") != state.get("instance_id") else "key_revoked", record

    try:
        secret = bytes.fromhex(state["instance_secret"])
        expected = hmac.new(secret, _canonical(record),
                            hashlib.sha256).hexdigest()
    except (ValueError, KeyError):
        return False, "no_state", record
    if not isinstance(record.get("proof"), str) or not hmac.compare_digest(
            record["proof"].lower(), expected):
        return False, "bad_proof", record

    if state.get("strict"):
        bound = known.get(key_id, {}).get("drive_id") or record.get("drive_id")
        if actual_drive_id is None or not bound or bound != actual_drive_id:
            return False, "drive_mismatch", record
    return True, "ok", record


# ---------------------------------------------------------------- 备份码

def generate_backup_code() -> str:
    return secrets.token_hex(BACKUP_CODE_HEX_LEN // 2).upper()


def normalize_backup_code(raw: str) -> str:
    """去掉空格、连字符，统一大写；不是 32 位 hex 就返回空串。"""
    if not isinstance(raw, str):
        return ""
    cleaned = "".join(ch for ch in raw.strip() if ch not in " \t\r\n-")
    cleaned = cleaned.upper()
    return cleaned if _is_hex(cleaned, BACKUP_CODE_HEX_LEN) else ""


def make_backup_record(code: str) -> dict:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", code.encode("ascii"),
                                 bytes.fromhex(salt),
                                 BACKUP_PBKDF2_ITERATIONS)
    return {
        "salt": salt,
        "hash": digest.hex(),
        "iterations": BACKUP_PBKDF2_ITERATIONS,
        "algo": "pbkdf2-sha256",
    }


def verify_backup_code(state, raw_code: str) -> bool:
    code = normalize_backup_code(raw_code)
    if not code or not state_is_configured(state):
        return False
    backup = state.get("backup") or {}
    try:
        salt = bytes.fromhex(backup["salt"])
        expected = backup["hash"]
        iterations = int(backup.get("iterations", BACKUP_PBKDF2_ITERATIONS))
    except (KeyError, ValueError, TypeError):
        return False
    digest = hashlib.pbkdf2_hmac("sha256", code.encode("ascii"), salt,
                                 iterations).hex()
    return hmac.compare_digest(digest, expected)


# ---------------------------------------------------------------- 冗余存储

def _seal(raw: bytes) -> str:
    """DPAPI 加密（Windows）；其它平台退回压缩 + base64（仅开发/测试）。"""
    if sys.platform == "win32":
        try:
            import ucopy_credentials as _cred
            blob = _cred._win_dpapi_protect(raw)
            if blob:
                return "dpapi:" + base64.b64encode(blob).decode("ascii")
        except Exception:
            pass
    return "b64:" + base64.b64encode(zlib.compress(raw, 9)).decode("ascii")


def _unseal(sealed: str) -> bytes | None:
    if not isinstance(sealed, str):
        return None
    try:
        if sealed.startswith("dpapi:"):
            if sys.platform != "win32":
                return None
            import ucopy_credentials as _cred
            raw = base64.b64decode(sealed[len("dpapi:"):])
            return _cred._win_dpapi_unprotect(raw)
        if sealed.startswith("b64:"):
            return zlib.decompress(base64.b64decode(sealed[len("b64:"):]))
    except Exception:
        return None
    return None


def _store_dirs() -> list[str]:
    env = os.environ.get(STATE_DIR_ENV, "")
    if env:
        return [p for p in env.split(os.pathsep) if p]
    dirs = [os.path.expanduser("~")]
    if sys.platform == "win32":
        for var in ("APPDATA", "LOCALAPPDATA", "PROGRAMDATA"):
            base = os.environ.get(var)
            if base:
                dirs.append(os.path.join(base, "UCopy"))
        if getattr(sys, "frozen", False):
            dirs.append(os.path.dirname(sys.executable))
    else:
        dirs.append(os.path.join(os.path.expanduser("~"), ".config", "UCopy"))
    return dirs


def _store_paths() -> list[str]:
    paths = []
    for index, d in enumerate(_store_dirs()):
        # 家目录用隐藏文件名，子目录里用普通文件名（目录本身已经不在桌面）
        name = HOME_STATE_FILENAME if index == 0 else "ucprotect.state"
        paths.append(os.path.join(d, name))
    # 去重（家目录可能在列表里出现一次）
    seen, out = set(), []
    for p in paths:
        key = os.path.normcase(os.path.abspath(p))
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out


def _write_store_file(path: str, state: dict) -> bool:
    try:
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        payload = json.dumps({"format": "ucopy-ucprotect-store-1",
                              "payload": _seal(json.dumps(
                                  state, sort_keys=True).encode("utf-8"))},
                             ensure_ascii=False)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        try:
            if sys.platform == "win32":
                import ctypes
                ctypes.windll.kernel32.SetFileAttributesW(str(path), 0x2)
        except Exception:
            pass
        return True
    except Exception:
        return False


def _read_store_file(path: str) -> dict | None:
    try:
        with open(path, "r", encoding="utf-8") as f:
            outer = json.load(f)
        if not isinstance(outer, dict) or outer.get("format") != "ucopy-ucprotect-store-1":
            return None
        raw = _unseal(outer.get("payload", ""))
        if not raw:
            return None
        state = json.loads(raw.decode("utf-8"))
        return state if state_is_configured(state) else None
    except Exception:
        return None


def _read_registry() -> dict | None:
    if sys.platform != "win32":
        return None
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_PATH) as key:
            sealed, _ = winreg.QueryValueEx(key, REG_VALUE)
        raw = _unseal(sealed)
        if not raw:
            return None
        state = json.loads(raw.decode("utf-8"))
        return state if state_is_configured(state) else None
    except Exception:
        return None


def _write_registry(state: dict) -> bool:
    if sys.platform != "win32":
        return False
    try:
        import winreg
        sealed = _seal(json.dumps(state, sort_keys=True).encode("utf-8"))
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, REG_PATH, 0,
                                winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, REG_VALUE, 0, winreg.REG_SZ, sealed)
        return True
    except Exception:
        return False


def _delete_registry() -> None:
    if sys.platform != "win32":
        return
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_PATH, 0,
                            winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, REG_VALUE)
    except Exception:
        pass


def save_state_copies(state: dict, logger=None) -> list[str]:
    """把状态写进所有冗余位置，返回成功写入的路径列表。"""
    if not state_is_configured(state):
        return []
    written = []
    for path in _store_paths():
        if _write_store_file(path, state):
            written.append(path)
    if _write_registry(state):
        written.append("registry:HKCU/" + REG_PATH)
    if logger and not written:
        try:
            logger.warning("U 盘认证状态没有写入任何冗余位置（权限不足？）")
        except Exception:
            pass
    return written


def load_state(config_state, logger=None):
    """读取认证状态。返回 (state|None, restored, source)。

    config_state 是配置文件里的 ucprotect 段。配置缺失或损坏时从冗余副本
    恢复，并顺手把缺失的副本补回去。
    """
    if state_is_configured(config_state):
        save_state_copies(config_state, logger)
        return config_state, False, "config"
    for path in _store_paths():
        state = _read_store_file(path)
        if state:
            save_state_copies(state, logger)
            return state, True, path
    state = _read_registry()
    if state:
        save_state_copies(state, logger)
        return state, True, "registry"
    return None, False, ""


def clear_state() -> None:
    """删除所有冗余副本（配置文件里的 ucprotect 段由调用方清）。"""
    for path in _store_paths():
        try:
            os.remove(path)
        except OSError:
            pass
    _delete_registry()


# ---------------------------------------------------------------- U 盘枚举

def _drive_id_for(letter: str):
    """返回 (label, drive_id)，优先卷 GUID，失败退回序列号。"""
    import win32api
    import win32file
    try:
        label, _, serial, _, _ = win32api.GetVolumeInformation(letter + "\\")
        label = (label or "").strip() or "无卷标"
    except Exception:
        label, serial = "未知磁盘", 0
    guid = None
    try:
        vol_path = win32file.GetVolumeNameForVolumeMountPoint(letter + "\\")
        vol_guid = vol_path.strip("\\").split("\\")[-1]
        if vol_guid.startswith("Volume{") and vol_guid.endswith("}"):
            guid = vol_guid[7:-1]
    except Exception:
        guid = None
    return label, (guid or f"SN{serial:08X}")


def list_removable_drives() -> list[dict]:
    """枚举当前插入的可移动盘：drive / path / label / drive_id。"""
    if sys.platform != "win32":
        return []
    try:
        import win32con
        import win32file
    except Exception:
        return []
    drives = []
    for code in range(ord("A"), ord("Z") + 1):
        letter = chr(code) + ":"
        try:
            if win32file.GetDriveType(letter + "\\") != win32con.DRIVE_REMOVABLE:
                continue
            label, drive_id = _drive_id_for(letter)
        except Exception:
            continue
        drives.append({
            "drive": letter,
            "path": letter + "\\",
            "label": label,
            "drive_id": drive_id,
        })
    return drives


def key_path(drive_path: str) -> str:
    return os.path.join(drive_path, KEY_FILENAME)


def read_key_text(drive_path: str) -> str | None:
    path = key_path(drive_path)
    try:
        if not os.path.isfile(path):
            return None
        if os.path.getsize(path) > 16384:
            return None
        with open(path, "r", encoding="utf-8") as f:
            return f.read()
    except Exception:
        return None


def write_key_file(drive_path: str, record: dict) -> str:
    """把认证文件写到 U 盘根目录，返回写入路径。失败抛 OSError。"""
    path = key_path(drive_path)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(record, f, indent=2, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    try:
        if sys.platform == "win32":
            import ctypes
            ctypes.windll.kernel32.SetFileAttributesW(str(path), 0x2)
    except Exception:
        pass
    return path


def find_keys(state: dict, drives=None):
    """在当前插入的 U 盘里找有效认证。

    返回 (hits, failures)：
      hits     [{drive: {...}, record: {...}}]
      failures [{drive: {...}, reason: str}]
    """
    if drives is None:
        drives = list_removable_drives()
    hits, failures = [], []
    for drive in drives:
        text = read_key_text(drive.get("path", ""))
        if text is None:
            continue
        ok, reason, record = verify_key_text(text, state,
                                             drive.get("drive_id"))
        if ok:
            hits.append({"drive": drive, "record": record})
        else:
            failures.append({"drive": drive, "reason": reason})
    return hits, failures
