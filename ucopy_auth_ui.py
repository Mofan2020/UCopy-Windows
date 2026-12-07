"""U 盘认证相关的 Tk 窗口。

拆成独立模块，避免 ucopy.py 继续膨胀。所有窗口只依赖 app 上的这几个成员：

    app.root                 Tk 根窗口
    app.config               当前配置 dict
    app.logger               日志对象（可能为 None）
    app.has_auth()           是否已建立 U 盘认证
    app.auth_state()         取 config["ucprotect"]
    app.persist_auth_state() 保存状态（配置 + 冗余副本）
    app.clear_auth()         解除认证（配置 + 冗余副本）
    app.start_auth_setup()   打开创建认证引导
    app.open_settings_window() 打开设置面板
"""

from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, ttk

import ucprotect

REASON_TEXT = {
    "bad_json": "认证文件内容无法解析",
    "bad_format": "认证文件格式不正确",
    "instance_mismatch": "认证文件属于另一台电脑的 UCopy",
    "key_revoked": "这只 U 盘的认证已不在本机列表中",
    "bad_proof": "认证文件内容被修改过",
    "drive_mismatch": "严格模式下 U 盘识别号不匹配",
    "no_state": "本机还没有认证状态",
}


def _drive_label(d: dict) -> str:
    return f"{d.get('drive', '?')}  {d.get('label', '无卷标')}"


def _log(app, level: str, message: str) -> None:
    try:
        logger = getattr(app, "logger", None)
        if logger:
            getattr(logger, level, logger.info)(message)
    except Exception:
        pass


class BackupCodeWindow:
    """创建认证后显示一次备份码。必须勾选「已抄写」才能关。"""

    def __init__(self, master, code: str):
        self.code = code
        self.ack = tk.BooleanVar(value=False)
        self.win = tk.Toplevel(master)
        self.win.title("UCopy - 备份码（只显示这一次）")
        self.win.resizable(False, False)
        self.win.protocol("WM_DELETE_WINDOW", self._block_close)
        self.win.grab_set()

        frm = ttk.Frame(self.win, padding=16)
        frm.pack(fill="both", expand=True)

        ttk.Label(frm, text="请抄写下面的备份码并妥善保存",
                  font=("", 11, "bold")).grid(row=0, column=0, columnspan=2,
                                              sticky="w")
        ttk.Label(frm,
                  text="认证 U 盘全部丢失时，只有它能解除认证并重新设置。\n"
                       "它只显示这一次，重设认证后才会换新的。",
                  justify="left").grid(row=1, column=0, columnspan=2,
                                       sticky="w", pady=(4, 10))

        grouped = " ".join(code[i:i + 8] for i in range(0, len(code), 8))
        entry = ttk.Entry(frm, width=46, justify="center",
                          font=("Courier", 12))
        entry.insert(0, grouped)
        entry.configure(state="readonly")
        entry.grid(row=2, column=0, columnspan=2, pady=(0, 8))

        ttk.Button(frm, text="复制到剪贴板",
                   command=self.copy).grid(row=3, column=0, columnspan=2,
                                           pady=(0, 8))

        ttk.Checkbutton(frm,
                        text="我已抄写或复制备份码",
                        variable=self.ack,
                        command=self._refresh).grid(row=4, column=0,
                                                    columnspan=2, sticky="w")

        self.ok_btn = ttk.Button(frm, text="完成", state="disabled",
                                 command=self.close)
        self.ok_btn.grid(row=5, column=0, columnspan=2, pady=(10, 0))

    def _refresh(self):
        self.ok_btn.configure(state="normal" if self.ack.get() else "disabled")

    def _block_close(self):
        messagebox.showwarning(
            "备份码还没保存",
            "请先抄写备份码并勾选「我已抄写或复制备份码」。\n"
            "关闭窗口后这个码不会再显示。",
            parent=self.win)

    def copy(self):
        try:
            self.win.clipboard_clear()
            self.win.clipboard_append(self.code)
            messagebox.showinfo("已复制", "备份码已复制到剪贴板",
                                parent=self.win)
        except tk.TclError:
            pass

    def close(self):
        if not self.ack.get():
            return
        try:
            self.win.grab_release()
        except tk.TclError:
            pass
        self.win.destroy()

    def show(self):
        self.win.wait_window()


class USBAuthSetupWindow:
    """创建认证 U 盘（首次启动 / 旧配置迁移 / 备份码重置后）。"""

    def __init__(self, master, app, on_success=None, on_close=None,
                 legacy=False):
        self.app = app
        self.on_success = on_success
        self.on_close = on_close
        self._drives = []

        self.win = tk.Toplevel(master)
        self.win.title("UCopy - 创建认证 U 盘")
        self.win.resizable(False, False)
        self.win.protocol("WM_DELETE_WINDOW", self.cancel)
        self.win.grab_set()

        frm = ttk.Frame(self.win, padding=14)
        frm.pack(fill="both", expand=True)

        title = ("首次使用，先创建认证 U 盘" if not legacy
                 else "旧配置没有 U 盘认证，先创建认证 U 盘")
        ttk.Label(frm, text=title, font=("", 11, "bold")).grid(
            row=0, column=0, columnspan=3, sticky="w")

        note = ("认证通过后，打开设置面板只需插入认证 U 盘，\n"
                "再在屏幕右上角连点三次（那里不会显示任何东西）。\n"
                "原来的密码与密保问题不再使用。")
        if legacy:
            note = ("这台电脑上的旧配置还在用密码保护，密码方式将被丢弃。\n"
                    "插入一只 U 盘创建认证后，密码与密保问题立即失效。")
        ttk.Label(frm, text=note, justify="left").grid(
            row=1, column=0, columnspan=3, sticky="w", pady=(6, 10))

        ttk.Label(frm, text="目标 U 盘:").grid(row=2, column=0, sticky="w",
                                             pady=3)
        self.drive_var = tk.StringVar()
        self.combo = ttk.Combobox(frm, textvariable=self.drive_var,
                                  state="readonly", width=34)
        self.combo.grid(row=2, column=1, sticky="w", pady=3)
        ttk.Button(frm, text="刷新", command=self.refresh).grid(
            row=2, column=2, padx=(6, 0))

        self.strict_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            frm, text="严格模式（认证 U 盘还必须与创建时的 U 盘识别号一致）",
            variable=self.strict_var).grid(row=3, column=0, columnspan=3,
                                           sticky="w", pady=(6, 2))

        ttk.Label(frm,
                  text="严格模式下换 U 盘、格式化 U 盘后旧认证会失效，需要重新安装认证。",
                  foreground="#666").grid(row=4, column=0, columnspan=3,
                                          sticky="w")

        tt = ("U 盘根目录会写入 ucprotect.key。\n"
              "创建完成后会显示一次 32 位备份码，请务必保存。")
        ttk.Label(frm, text=tt, justify="left", foreground="#444").grid(
            row=5, column=0, columnspan=3, sticky="w", pady=(10, 0))

        btn = ttk.Frame(frm)
        btn.grid(row=6, column=0, columnspan=3, pady=(14, 0))
        ttk.Button(btn, text="创建认证 U 盘", command=self.create).pack(
            side=tk.LEFT, padx=6)
        ttk.Button(btn, text="稍后再说", command=self.cancel).pack(
            side=tk.LEFT, padx=6)

        self.refresh()

    def refresh(self):
        self._drives = ucprotect.list_removable_drives()
        self.combo.configure(values=[_drive_label(d) for d in self._drives])
        if self._drives:
            if self.drive_var.get() not in [
                    _drive_label(d) for d in self._drives]:
                self.combo.current(0)
        else:
            self.drive_var.set("")
            self.combo.configure(values=[])

    def _selected_drive(self):
        label = self.drive_var.get()
        for d in self._drives:
            if _drive_label(d) == label:
                return d
        return None

    def create(self):
        drive = self._selected_drive()
        if not drive:
            messagebox.showerror("请选择 U 盘",
                                 "没有检测到可移动 U 盘。请插入 U 盘后点「刷新」。",
                                 parent=self.win)
            return

        existing = ucprotect.key_path(drive["path"])
        overwrite = False
        try:
            import os
            if os.path.exists(existing):
                overwrite = messagebox.askyesno(
                    "已有认证文件",
                    f"{drive['drive']} 里已经有 ucprotect.key。\n"
                    "继续会覆盖它，原来使用这只 U 盘的认证将失效。继续吗？",
                    parent=self.win)
                if not overwrite:
                    return
        except Exception:
            pass

        state, backup_code, record = ucprotect.create_instance(
            drive.get("drive_id", ""), strict=bool(self.strict_var.get()))
        try:
            path = ucprotect.write_key_file(drive["path"], record)
        except OSError as e:
            messagebox.showerror(
                "写入失败",
                f"无法写入 {drive['drive']} 根目录：\n{e}\n\n"
                "请确认 U 盘没有写保护，也没有被其他程序占用。",
                parent=self.win)
            return

        self.app.persist_auth_state(state)
        _log(self.app, "info",
             f"U 盘认证已创建: {drive.get('drive')} ({drive.get('drive_id')}) "
             f"key_id={record['key_id']} 文件={path}")

        BackupCodeWindow(self.win.master, backup_code).show()
        try:
            self.win.grab_release()
        except tk.TclError:
            pass
        self.win.destroy()
        if self.on_close:
            self.on_close()
        if self.on_success:
            self.on_success()

    def cancel(self):
        try:
            ok = messagebox.askyesno(
                "还没有创建认证 U 盘",
                "没有认证 U 盘就无法打开设置面板。\n"
                "下次启动会再次提示创建。现在关闭吗？",
                parent=self.win)
        except tk.TclError:
            ok = True
        if not ok:
            return
        try:
            self.win.grab_release()
        except tk.TclError:
            pass
        self.win.destroy()
        if self.on_close:
            self.on_close()


class InstallKeyWindow:
    """往另一只 U 盘安装认证：需要同时插入有效认证 U 盘 + 目标 U 盘。"""

    def __init__(self, master, app):
        self.app = app
        self.win = tk.Toplevel(master)
        self.win.title("UCopy - 为其他 U 盘安装认证")
        self.win.resizable(False, False)
        self.win.grab_set()

        frm = ttk.Frame(self.win, padding=14)
        frm.pack(fill="both", expand=True)

        ttk.Label(frm, text="为其他 U 盘安装认证",
                  font=("", 11, "bold")).grid(row=0, column=0, columnspan=2,
                                              sticky="w")
        ttk.Label(
            frm,
            text="需要同时插入两只 U 盘：一只有效认证 U 盘，一只目标 U 盘。\n"
                 "认证通过后两只都能用来打开设置，备份码不变。",
            justify="left").grid(row=1, column=0, columnspan=2, sticky="w",
                                 pady=(6, 10))

        self.source_var = tk.StringVar(value=self._source_text())
        ttk.Label(frm, text="当前有效认证:").grid(row=2, column=0, sticky="w")
        ttk.Label(frm, textvariable=self.source_var,
                  foreground="#256029").grid(row=2, column=1, sticky="w")

        ttk.Label(frm, text="目标 U 盘:").grid(row=3, column=0, sticky="w",
                                             pady=(6, 3))
        self.target_var = tk.StringVar()
        self.combo = ttk.Combobox(frm, textvariable=self.target_var,
                                  state="readonly", width=34)
        self.combo.grid(row=3, column=1, sticky="w", pady=(6, 3))

        ttk.Button(frm, text="刷新", command=self.refresh).grid(
            row=4, column=1, sticky="e", pady=(2, 0))

        btn = ttk.Frame(frm)
        btn.grid(row=5, column=0, columnspan=2, pady=(12, 0))
        ttk.Button(btn, text="安装认证", command=self.install).pack(
            side=tk.LEFT, padx=6)
        ttk.Button(btn, text="关闭", command=self.close).pack(
            side=tk.LEFT, padx=6)

        self._sources = []
        self._targets = []
        self.refresh()

    def _source_text(self):
        hits, _ = ucprotect.find_keys(self.app.auth_state())
        if not hits:
            return "未检测到有效认证 U 盘"
        return "、".join(h["drive"]["drive"] for h in hits)

    def refresh(self):
        state = self.app.auth_state()
        self._sources, failures = ucprotect.find_keys(state)
        self.source_var.set(self._source_text())
        source_ids = {h["drive"].get("drive_id") for h in self._sources}
        drives = ucprotect.list_removable_drives()
        self._targets = [d for d in drives
                         if d.get("drive_id") not in source_ids]
        labels = [_drive_label(d) for d in self._targets]
        self.combo.configure(values=labels)
        if labels:
            self.combo.current(0)
        else:
            self.target_var.set("")
        if failures:
            details = "\n".join(
                f"  {f['drive'].get('drive')}: "
                f"{REASON_TEXT.get(f['reason'], f['reason'])}"
                for f in failures)
            _log(self.app, "warning", "U 盘认证文件未通过校验:\n" + details)

    def _target(self):
        label = self.target_var.get()
        for d in self._targets:
            if _drive_label(d) == label:
                return d
        return None

    def install(self):
        if not self._sources:
            messagebox.showerror(
                "缺少有效认证 U 盘",
                "请先插入一只有效的认证 U 盘，再插入目标 U 盘，然后点「刷新」。",
                parent=self.win)
            return
        target = self._target()
        if not target:
            messagebox.showerror(
                "缺少目标 U 盘",
                "没有可安装的目标 U 盘。需要再插入一只 U 盘，点「刷新」后选择它。",
                parent=self.win)
            return

        state = self.app.auth_state()
        record = ucprotect.add_key(state, target.get("drive_id", ""))
        try:
            path = ucprotect.write_key_file(target["path"], record)
        except OSError as e:
            messagebox.showerror(
                "写入失败",
                f"无法写入 {target['drive']} 根目录：\n{e}\n\n"
                "请确认 U 盘没有写保护。",
                parent=self.win)
            return

        self.app.persist_auth_state(state)
        _log(self.app, "info",
             f"已为 {target.get('drive')} ({target.get('drive_id')}) 安装认证: "
             f"key_id={record['key_id']} 文件={path}")
        messagebox.showinfo(
            "安装完成",
            f"已为 {target['drive']} 安装认证。\n"
            f"现在共有 {ucprotect.key_count(state)} 只认证 U 盘。\n"
            "备份码没有改变。",
            parent=self.win)
        self.refresh()

    def close(self):
        try:
            self.win.grab_release()
        except tk.TclError:
            pass
        self.win.destroy()


class BackupUnlockWindow:
    """没有有效认证 U 盘时的入口：输入备份码解除认证并重设。"""

    def __init__(self, master, app, on_reset=None, on_close=None,
                 reset_only=False):
        self.app = app
        self.on_reset = on_reset
        self.on_close = on_close
        self.win = tk.Toplevel(master)
        self.win.title("UCopy - 解除认证")
        self.win.resizable(False, False)
        self.win.protocol("WM_DELETE_WINDOW", self.cancel)
        self.win.grab_set()

        frm = ttk.Frame(self.win, padding=14)
        frm.pack(fill="both", expand=True)

        ttk.Label(frm, text="未检测到有效的认证 U 盘",
                  font=("", 11, "bold")).grid(row=0, column=0, columnspan=2,
                                              sticky="w")

        hits, failures = ucprotect.find_keys(app.auth_state())
        lines = ["插入的 U 盘没有通过认证。"]
        for f in failures:
            lines.append(
                f"{f['drive'].get('drive')}: "
                f"{REASON_TEXT.get(f['reason'], f['reason'])}")
        lines.append("")
        lines.append("如果认证 U 盘全部丢失，输入创建认证时显示的 32 位备份码，")
        lines.append("可以解除认证并重新设置。新的备份码会在重设后给出。")
        ttk.Label(frm, text="\n".join(lines), justify="left").grid(
            row=1, column=0, columnspan=2, sticky="w", pady=(6, 10))

        ttk.Label(frm, text="备份码:").grid(row=2, column=0, sticky="w")
        self.code_var = tk.StringVar()
        entry = ttk.Entry(frm, textvariable=self.code_var, width=42,
                          font=("Courier", 10))
        entry.grid(row=2, column=1, sticky="w", pady=3)
        entry.focus_set()

        self.err_var = tk.StringVar(value="")
        ttk.Label(frm, textvariable=self.err_var, foreground="red").grid(
            row=3, column=0, columnspan=2, sticky="w")

        btn = ttk.Frame(frm)
        btn.grid(row=4, column=0, columnspan=2, pady=(10, 0))
        ttk.Button(btn, text="解除认证并重设", command=self.reset).pack(
            side=tk.LEFT, padx=6)
        ttk.Button(btn, text="取消", command=self.cancel).pack(
            side=tk.LEFT, padx=6)

        if reset_only:
            ttk.Label(frm,
                      text="解除后需要重新创建认证 U 盘，旧的认证 U 盘全部失效。",
                      foreground="#666").grid(row=5, column=0, columnspan=2,
                                              sticky="w", pady=(8, 0))

        self.win.bind("<Return>", lambda e: self.reset())

    def reset(self):
        if not ucprotect.verify_backup_code(self.app.auth_state(),
                                            self.code_var.get()):
            self.err_var.set("备份码不正确")
            try:
                _log(self.app, "warning", "备份码校验失败")
            except Exception:
                pass
            return
        try:
            ok = messagebox.askyesno(
                "确认解除认证",
                "备份码正确。\n\n"
                "解除后，所有认证 U 盘立即失效，需要重新设置。\n"
                "确定继续吗？",
                parent=self.win)
        except tk.TclError:
            ok = True
        if not ok:
            return
        _log(self.app, "warning", "用户使用备份码解除了 U 盘认证")
        self.app.clear_auth()
        try:
            self.win.grab_release()
        except tk.TclError:
            pass
        self.win.destroy()
        if self.on_close:
            self.on_close()
        if self.on_reset:
            self.on_reset()

    def cancel(self):
        try:
            self.win.grab_release()
        except tk.TclError:
            pass
        self.win.destroy()
        if self.on_close:
            self.on_close()
