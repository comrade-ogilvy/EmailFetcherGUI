#!/usr/bin/env python3
"""
EmailFetcher GUI - a simple Windows 10/11 front-end for emailfetcher.py.

Pure standard library (Tkinter). It reuses the engine in emailfetcher.py rather
than reimplementing any mail logic: fetches run on a background thread via
engine.run(), the engine's log output streams into a pane, per-account results
appear in a table, and an optional interval timer replaces cron on Windows.

Run from source:   python emailfetcher_gui.py
Build a .exe:      see build_exe.bat  (PyInstaller, one-file, windowed)
"""

import os
import sys
import json
import queue
import logging
import threading

import tkinter as tk
from tkinter import ttk, filedialog, messagebox, scrolledtext

# Make sibling modules importable whether run as a script or frozen by PyInstaller.
_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import emailfetcher as engine            # noqa: E402
import emailfetcher_config as cfgmod     # noqa: E402

APP_TITLE = "EmailFetcher"
POLL_MS = 120                            # log/queue drain cadence


def account_host(acct):
    """What to show in the 'host' column, whichever protocol the account uses.

    Each source component decides how to describe itself, so this never has to
    know which config key holds the interesting part.
    """
    module = engine.SOURCES.get(acct.get("protocol"))
    if module is None:
        return acct.get("imap_url") or acct.get("pop3_url") or ""
    return module.describe(acct)


# --------------------------------------------------------------------------- #
# GUI settings persistence (window options only -- NOT the mail config).
#
# Resolution order for the settings file:
#   1. --settings <path> on the command line
#   2. the EMAILFETCHER_GUI_SETTINGS environment variable
#   3. gui_settings.json in the current working directory  (default)
# If (3) turns out to be unwritable -- e.g. the app was launched from a
# read-only folder such as Program Files -- the per-user config directory is
# used instead so settings are never silently lost.
# --------------------------------------------------------------------------- #
SETTINGS_FILENAME = "gui_settings.json"
DEFAULT_SETTINGS = {
    "config": "", "state": "", "dry_run": False, "seed": False,
    "verbose": False, "timeout": "60", "auto": False, "interval": "10",
}

_settings_override = None       # set by main() from --settings / env var


def set_settings_path(path):
    global _settings_override
    _settings_override = os.path.abspath(path) if path else None


def user_settings_path():
    """Per-user fallback location."""
    if os.name == "nt":
        base = os.environ.get("APPDATA")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or \
            os.path.join(os.path.expanduser("~"), ".config")
    if not base:
        return os.path.join(_HERE, SETTINGS_FILENAME)
    folder = os.path.join(base, "EmailFetcher")
    try:
        os.makedirs(folder, exist_ok=True)
    except OSError:
        return os.path.join(_HERE, SETTINGS_FILENAME)
    return os.path.join(folder, SETTINGS_FILENAME)


def _writable(path):
    """True if `path` can be created/written in its directory."""
    folder = os.path.dirname(path) or "."
    if os.path.exists(path):
        return os.access(path, os.W_OK)
    return os.path.isdir(folder) and os.access(folder, os.W_OK)


def settings_path():
    if _settings_override:
        return _settings_override
    env = os.environ.get("EMAILFETCHER_GUI_SETTINGS")
    if env:
        return os.path.abspath(env)
    try:
        cwd_path = os.path.join(os.getcwd(), SETTINGS_FILENAME)
    except OSError:
        # The working directory can be missing (deleted, or an unmapped share).
        return user_settings_path()
    if _writable(cwd_path):
        return cwd_path
    return user_settings_path()      # read-only folder -> per-user fallback


def load_settings():
    s = dict(DEFAULT_SETTINGS)
    try:
        with open(settings_path(), "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            s.update({k: data[k] for k in DEFAULT_SETTINGS if k in data})
    except (OSError, ValueError):
        pass
    return s


def save_settings(s):
    try:
        with open(settings_path(), "w", encoding="utf-8") as fh:
            json.dump(s, fh, indent=2)
        return True
    except OSError:
        return False


# --------------------------------------------------------------------------- #
# Logging bridge: engine logs (background thread) -> thread-safe queue -> UI
# --------------------------------------------------------------------------- #
class QueueLogHandler(logging.Handler):
    def __init__(self, q):
        super().__init__()
        self.q = q

    def emit(self, record):
        try:
            self.q.put(("log", record.levelno, self.format(record)))
        except Exception:  # noqa: BLE001
            pass


# --------------------------------------------------------------------------- #
# Per-account editor dialog
# --------------------------------------------------------------------------- #
class AccountDialog(tk.Toplevel):
    """Add/edit one source account.

    The protocol-specific half of this form is not written here: each source
    component declares its own rows, checkboxes, notes and defaults, and this
    renders whatever it is given. Adding a protocol needs no change to the GUI.
    """

    def __init__(self, master, protocol, acct=None):
        super().__init__(master)
        self.module = engine.SOURCES[protocol]
        self.title(("Edit" if acct else "Add") + " %s account" % self.module.TITLE)
        self.transient(master)
        self.resizable(False, False)
        self.result = None
        self.protocol_name = protocol
        acct = acct or {}
        self._mk_slot = []

        def val(k, d=""):
            return tk.StringVar(value=acct.get(k, self.module.FORM_DEFAULTS.get(k, d)))

        def boolvar(k, d=False):
            raw = str(acct.get(k, "")).strip().lower()
            v = d if raw == "" else raw in ("1", "true", "yes", "on", "y", "t",
                                            "enabled")
            return tk.BooleanVar(value=v)

        # One variable per key the component asked for, plus the shared ones.
        self.vars = {}
        for _label, key, _widget in self.module.FORM_ROWS:
            self.vars[key] = val(key)
        self.checks = {}
        for key, _label, default in self.module.FORM_CHECKS:
            self.checks[key] = boolvar(key, default)

        self.v_read = boolvar("mark_as_read", False)
        self.v_enabled = boolvar("enabled", True)
        self.v_tlsverify = boolvar("tls_verify", True)
        self.v_ca = val("tls_ca_file")
        self.v_sni = val("tls_server_name")
        self.v_fp = val("tls_fingerprint")

        frm = ttk.Frame(self, padding=12)
        frm.grid(sticky="nsew")
        frm.columnconfigure(1, weight=1)
        r = 0

        def row(label, widget):
            nonlocal r
            ttk.Label(frm, text=label).grid(row=r, column=0, sticky="w", pady=2)
            widget.grid(row=r, column=1, sticky="ew", pady=2, padx=(8, 0))
            r += 1

        # ---- the component's own fields ----------------------------------
        for label, key, kind in self.module.FORM_ROWS:
            var = self.vars[key]
            if kind == "secret":
                w = ttk.Entry(frm, textvariable=var, show="\u2022")
            elif kind == "port":
                w = ttk.Entry(frm, textvariable=var, width=8)
            else:
                w = ttk.Entry(frm, textvariable=var, width=36)
            row(label, w)

        for text, level in self.module.FORM_NOTES:
            colour = "#b9770e" if level == "warn" else "#5f6368"
            ttk.Label(frm, text=text, foreground=colour, wraplength=380).grid(
                row=r, column=0, columnspan=2, sticky="w"); r += 1

        # ---- actions a component offers (e.g. mint a new mailbox) --------
        for text, action in getattr(self.module, "FORM_ACTIONS", []):
            bar = ttk.Frame(frm)
            bar.grid(row=r, column=0, columnspan=2, sticky="ew", pady=(6, 0)); r += 1
            self.btn_action = ttk.Button(
                bar, text=text, command=lambda a=action: self._run_action(a))
            self.btn_action.pack(side="left")
            self.v_actionstatus = tk.StringVar(value="")
            ttk.Label(bar, textvariable=self.v_actionstatus,
                      foreground="#5f6368").pack(side="left", padx=(8, 0))

        # ---- shared switches ---------------------------------------------
        ttk.Checkbutton(frm, text="Account enabled (uncheck to skip on every run)",
                        variable=self.v_enabled).grid(row=r, column=0, columnspan=2,
                                                      sticky="w", pady=(8, 0)); r += 1
        ttk.Checkbutton(frm, text="Import as already-read",
                        variable=self.v_read).grid(row=r, column=0, columnspan=2,
                                                   sticky="w", pady=(2, 0)); r += 1
        for key, label, _default in self.module.FORM_CHECKS:
            ttk.Checkbutton(frm, text=label, variable=self.checks[key]).grid(
                row=r, column=0, columnspan=2, sticky="w"); r += 1

        adv = ttk.LabelFrame(frm, text="TLS (advanced - leave default unless needed)",
                             padding=8)
        adv.grid(row=r, column=0, columnspan=2, sticky="ew", pady=(10, 0)); r += 1
        adv.columnconfigure(1, weight=1)
        ttk.Checkbutton(adv, text="Verify certificate (recommended)",
                        variable=self.v_tlsverify).grid(row=0, column=0, columnspan=3,
                                                        sticky="w")
        ttk.Label(adv, text="CA file").grid(row=1, column=0, sticky="w", pady=2)
        ttk.Entry(adv, textvariable=self.v_ca).grid(row=1, column=1, sticky="ew", padx=4)
        ttk.Button(adv, text="...", width=3,
                   command=self._pick_ca).grid(row=1, column=2)
        ttk.Label(adv, text="Server name").grid(row=2, column=0, sticky="w", pady=2)
        ttk.Entry(adv, textvariable=self.v_sni).grid(row=2, column=1, columnspan=2,
                                                     sticky="ew", padx=4)
        ttk.Label(adv, text="Fingerprint").grid(row=3, column=0, sticky="w", pady=2)
        ttk.Entry(adv, textvariable=self.v_fp).grid(row=3, column=1, columnspan=2,
                                                    sticky="ew", padx=4)

        btns = ttk.Frame(frm)
        btns.grid(row=r, column=0, columnspan=2, sticky="e", pady=(12, 0))
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side="right")
        ttk.Button(btns, text="OK", command=self._ok).pack(side="right", padx=(0, 6))

        self.bind("<Return>", lambda e: self._ok())
        self.bind("<Escape>", lambda e: self.destroy())
        self.grab_set()
        self.wait_window(self)

    def _pick_ca(self):
        p = filedialog.askopenfilename(title="CA bundle (PEM)",
                                       filetypes=[("PEM", "*.pem *.crt *.cer"),
                                                  ("All files", "*.*")])
        if p:
            self.v_ca.set(p)

    # ---- component actions ------------------------------------------------
    def _tls_from_form(self):
        return {"tls_verify": self.v_tlsverify.get(),
                "tls_ca_file": self.v_ca.get().strip() or None,
                "tls_server_name": self.v_sni.get().strip() or None,
                "tls_fingerprint": self.v_fp.get().strip() or None}

    def _run_action(self, action):
        if action != "new_mailbox":
            return
        if self.vars.get("email", tk.StringVar()).get().strip() or \
                self.vars.get("app_password", tk.StringVar()).get():
            if not messagebox.askyesno(
                    APP_TITLE,
                    "Replace the address and password in this form with a "
                    "newly created mailbox?\n\nThe current password cannot be "
                    "recovered from mail.tm afterwards.", parent=self):
                return

        api = self.vars.get("api_url").get().strip() or engine.MAILTM_API
        tls = self._tls_from_form()
        self.btn_action.config(state="disabled")
        self.v_actionstatus.set("Creating mailbox at %s ..." % api)

        # The worker only drops its outcome in a slot; every Tk call stays on
        # the main thread, which polls for it -- the same discipline the main
        # window uses for engine logs.
        self._mk_slot = []

        def work():
            try:
                self._mk_slot.append(
                    (engine.mailtm_create_mailbox(api_url=api, tls=tls), None))
            except Exception as exc:  # noqa: BLE001 - reported in the dialog
                self._mk_slot.append((None, exc))

        threading.Thread(target=work, daemon=True).start()
        self.after(150, self._poll_action)

    def _poll_action(self):
        if not self.winfo_exists():
            return
        if not self._mk_slot:
            self.after(150, self._poll_action)
            return
        made, error = self._mk_slot.pop()
        self.btn_action.config(state="normal")
        if error is not None:
            self.v_actionstatus.set("Creation failed.")
            messagebox.showerror(APP_TITLE, "Could not create a mailbox:\n\n%s"
                                 % error, parent=self)
            return
        address, password = made
        self.vars["email"].set(address)
        self.vars["app_password"].set(password)
        self.v_actionstatus.set("Created %s - save the config to keep it."
                                % address)

    # ---- result -----------------------------------------------------------
    def _ok(self):
        acct = {"protocol": self.protocol_name}
        for _label, key, _kind in self.module.FORM_ROWS:
            acct[key] = self.vars[key].get() if key == "app_password" \
                else self.vars[key].get().strip()

        # The component says which keys it cannot work without; report the
        # first missing one in its own words rather than guessing here.
        for key in ("email",) + tuple(k for _l, k, _w in self.module.FORM_ROWS):
            if key in ("email", "app_password", "api_token") and \
                    key in self.module.REQUIRED and not acct.get(key):
                label = next((l for l, k, _w in self.module.FORM_ROWS if k == key),
                             key)
                messagebox.showerror(APP_TITLE, "%s is required." % label,
                                     parent=self)
                return
        if not acct.get("email"):
            messagebox.showerror(APP_TITLE, "Email is required.", parent=self)
            return

        b = lambda v: "true" if v.get() else "false"  # noqa: E731
        acct["mark_as_read"] = b(self.v_read)
        acct["enabled"] = b(self.v_enabled)
        for key in self.checks:
            acct[key] = b(self.checks[key])
        acct.update({
            "tls_verify": b(self.v_tlsverify),
            "tls_ca_file": self.v_ca.get().strip(),
            "tls_server_name": self.v_sni.get().strip(),
            "tls_fingerprint": self.v_fp.get().strip(),
        })
        # `username` is only meaningful where the component asks for it; the
        # engine falls back to `email` everywhere else.
        acct.setdefault("username", "")
        self.result = acct
        self.destroy()


# --------------------------------------------------------------------------- #
# Config editor window
# --------------------------------------------------------------------------- #
class ConfigEditor(tk.Toplevel):
    def __init__(self, master, path, focus_email=None):
        super().__init__(master)
        self.title("Edit configuration - %s" % os.path.basename(path))
        self.transient(master)
        self.path = path
        self.saved = False
        self._focus_email = focus_email
        try:
            self.model = cfgmod.load_model(path) if os.path.exists(path) \
                else cfgmod.empty_model()
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror(APP_TITLE, "Could not read config:\n%s" % exc,
                                 parent=master)
            self.model = cfgmod.empty_model()

        outer = ttk.Frame(self, padding=10)
        outer.grid(sticky="nsew")
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        outer.columnconfigure(0, weight=1)

        # Gmail destination
        g = ttk.LabelFrame(outer, text="Gmail destination", padding=8)
        g.grid(row=0, column=0, sticky="ew")
        g.columnconfigure(1, weight=1)
        self.gv = {}
        for i, k in enumerate(cfgmod.GMAIL_FIELDS):
            ttk.Label(g, text=k).grid(row=i, column=0, sticky="w", pady=1)
            var = tk.StringVar(value=self.model["gmail"].get(k, ""))
            show = "\u2022" if k == "app_password" else ""
            ttk.Entry(g, textvariable=var, show=show).grid(row=i, column=1,
                                                           sticky="ew", padx=6, pady=1)
            self.gv[k] = var

        # Options
        o = ttk.LabelFrame(outer, text="Label options", padding=8)
        o.grid(row=1, column=0, sticky="ew", pady=(8, 0))
        o.columnconfigure(1, weight=1)
        ttk.Label(o, text="label_parent").grid(row=0, column=0, sticky="w")
        self.ov_parent = tk.StringVar(value=self.model["options"].get("label_parent", ""))
        ttk.Entry(o, textvariable=self.ov_parent).grid(row=0, column=1, sticky="ew", padx=6)
        cml = str(self.model["options"].get("create_missing_labels", "true")).lower()
        self.ov_create = tk.BooleanVar(value=cml in ("1", "true", "yes", "on"))
        ttk.Checkbutton(o, text="Create missing labels (else fall back to INBOX)",
                        variable=self.ov_create).grid(row=1, column=0, columnspan=2,
                                                      sticky="w", pady=(4, 0))

        # Accounts
        a = ttk.LabelFrame(outer, text="Source accounts", padding=8)
        a.grid(row=2, column=0, sticky="nsew", pady=(8, 0))
        outer.rowconfigure(2, weight=1)
        a.columnconfigure(0, weight=1)
        a.rowconfigure(0, weight=1)

        cols = ("on", "protocol", "email", "host", "flags")
        self.tree = ttk.Treeview(a, columns=cols, show="headings", height=8)
        for c, w in zip(cols, (34, 66, 210, 170, 110)):
            self.tree.heading(c, text=("" if c == "on" else c))
            self.tree.column(c, width=w, anchor="w")
        self.tree.tag_configure("disabled", foreground="#9aa0a6")
        self.tree.grid(row=0, column=0, sticky="nsew")
        sb = ttk.Scrollbar(a, orient="vertical", command=self.tree.yview)
        sb.grid(row=0, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.bind("<Double-1>", lambda e: self._edit())

        bar = ttk.Frame(a)
        bar.grid(row=1, column=0, columnspan=2, sticky="w", pady=(6, 0))
        # One "Add" button per source component, named by the component itself.
        for proto in engine.PROTOCOLS:
            ttk.Button(bar, text="Add %s" % engine.SOURCES[proto].TITLE,
                       command=lambda p=proto: self._add(p)).pack(side="left",
                                                                  padx=(0, 4))
        ttk.Button(bar, text="Edit", command=self._edit).pack(side="left")
        ttk.Button(bar, text="Enable/Disable",
                   command=self._toggle_enabled).pack(side="left", padx=4)
        ttk.Button(bar, text="Remove", command=self._remove).pack(side="left", padx=4)

        foot = ttk.Frame(outer)
        foot.grid(row=3, column=0, sticky="e", pady=(10, 0))
        ttk.Button(foot, text="Cancel", command=self.destroy).pack(side="right")
        ttk.Button(foot, text="Save", command=self._save).pack(side="right", padx=(0, 6))
        ttk.Button(foot, text="Validate", command=self._validate).pack(side="right", padx=(0, 6))

        self._refresh_tree()
        self.grab_set()

    def _refresh_tree(self):
        self.tree.delete(*self.tree.get_children())
        for i, acct in enumerate(self.model["accounts"]):
            host = account_host(acct)
            on = str(acct.get("enabled", "true")).lower() not in \
                ("0", "false", "no", "off", "n", "f", "disabled")
            flags = []
            if str(acct.get("delete_imap_messages", acct.get("delete_after_fetch", ""))).lower() \
                    in ("1", "true", "yes", "on"):
                flags.append("delete")
            if str(acct.get("mark_as_read", "")).lower() in ("1", "true", "yes", "on"):
                flags.append("read")
            if acct.get("tls_fingerprint"):
                flags.append("pinned")
            self.tree.insert("", "end", iid=str(i),
                             values=("\u2713" if on else "\u2013",
                                     acct["protocol"], acct.get("email", ""),
                                     host, ",".join(flags)),
                             tags=() if on else ("disabled",))
            if self._focus_email and acct.get("email") == self._focus_email:
                self.tree.selection_set(str(i))
                self.tree.see(str(i))

    def _toggle_enabled(self):
        i = self._selected_index()
        if i is None:
            return
        acct = self.model["accounts"][i]
        cur = str(acct.get("enabled", "true")).lower()
        on = cur not in ("0", "false", "no", "off", "n", "f", "disabled")
        acct["enabled"] = "false" if on else "true"
        self._refresh_tree()
        self.tree.selection_set(str(i))

    def _selected_index(self):
        sel = self.tree.selection()
        return int(sel[0]) if sel else None

    def _add(self, proto):
        dlg = AccountDialog(self, proto)
        if dlg.result:
            self.model["accounts"].append(dlg.result)
            self._refresh_tree()

    def _edit(self):
        i = self._selected_index()
        if i is None:
            return
        acct = self.model["accounts"][i]
        dlg = AccountDialog(self, acct["protocol"], acct)
        if dlg.result:
            # Start from what was in the file so keys the dialog does not expose
            # (e.g. rate_delay) survive an edit, then apply what was edited.
            merged = dict(acct)
            merged.update(dlg.result)
            merged["section"] = acct.get("section", "")
            self.model["accounts"][i] = merged
            self._refresh_tree()

    def _remove(self):
        i = self._selected_index()
        if i is None:
            return
        if messagebox.askyesno(APP_TITLE, "Remove this account?", parent=self):
            del self.model["accounts"][i]
            self._refresh_tree()

    def _collect(self):
        for k, var in self.gv.items():
            self.model["gmail"][k] = var.get().strip()
        self.model["options"]["label_parent"] = self.ov_parent.get().strip()
        self.model["options"]["create_missing_labels"] = \
            "true" if self.ov_create.get() else "false"

    def _validate(self):
        self._collect()
        issues = cfgmod.validate_model(self.model)
        if not issues:
            messagebox.showinfo(APP_TITLE, "Config looks valid.", parent=self)
        else:
            msg = "\n".join("- %s" % m for _, m in issues[:12])
            messagebox.showwarning(APP_TITLE, "Warnings:\n\n" + msg, parent=self)

    def _save(self):
        self._collect()
        if not self.model["gmail"].get("email"):
            messagebox.showerror(APP_TITLE, "Gmail email is required.", parent=self)
            return
        try:
            cfgmod.save_model(self.path, self.model)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror(APP_TITLE, "Save failed:\n%s" % exc, parent=self)
            return
        self.saved = True
        self.destroy()


# --------------------------------------------------------------------------- #
# Main window
# --------------------------------------------------------------------------- #
class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(APP_TITLE)
        self.geometry("860x620")
        self.minsize(720, 520)

        self.q = queue.Queue()
        self.worker = None
        self.stop_event = threading.Event()
        self.auto_job = None

        self._install_log_handler()
        self._build()
        self._load_settings_into_ui()
        self.after(POLL_MS, self._drain)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # ---- setup -----------------------------------------------------------
    def _install_log_handler(self):
        h = QueueLogHandler(self.q)
        h.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s",
                                         "%H:%M:%S"))
        engine.LOG.addHandler(h)
        engine.LOG.setLevel(logging.INFO)
        engine.LOG.propagate = False

    def _build(self):
        pad = dict(padx=6, pady=3)

        top = ttk.Frame(self, padding=8)
        top.pack(fill="x")
        top.columnconfigure(1, weight=1)

        self.v_config = tk.StringVar()
        self.v_state = tk.StringVar(value=os.path.join(os.getcwd(),
                                                       "emailfetcher_state.json"))
        ttk.Label(top, text="Config file").grid(row=0, column=0, sticky="w", **pad)
        ttk.Entry(top, textvariable=self.v_config).grid(row=0, column=1, sticky="ew", **pad)
        ttk.Button(top, text="Browse", command=self._pick_config).grid(row=0, column=2, **pad)
        ttk.Button(top, text="New", command=self._new_config).grid(row=0, column=3, **pad)
        ttk.Button(top, text="Edit...", command=self._edit_config).grid(row=0, column=4, **pad)

        ttk.Label(top, text="State file").grid(row=1, column=0, sticky="w", **pad)
        ttk.Entry(top, textvariable=self.v_state).grid(row=1, column=1, sticky="ew", **pad)
        ttk.Button(top, text="Browse", command=self._pick_state).grid(row=1, column=2, **pad)

        opts = ttk.Frame(self, padding=(8, 0))
        opts.pack(fill="x")
        self.v_dry = tk.BooleanVar()
        self.v_seed = tk.BooleanVar()
        self.v_verbose = tk.BooleanVar()
        self.v_timeout = tk.StringVar(value="60")
        self.v_auto = tk.BooleanVar()
        self.v_interval = tk.StringVar(value="10")
        ttk.Checkbutton(opts, text="Dry run", variable=self.v_dry).pack(side="left")
        ttk.Checkbutton(opts, text="Seed", variable=self.v_seed).pack(side="left", padx=6)
        ttk.Checkbutton(opts, text="Verbose", variable=self.v_verbose,
                        command=self._set_level).pack(side="left")
        ttk.Label(opts, text="Timeout").pack(side="left", padx=(12, 2))
        ttk.Spinbox(opts, from_=5, to=600, width=5,
                    textvariable=self.v_timeout).pack(side="left")
        ttk.Checkbutton(opts, text="Auto-run every", variable=self.v_auto,
                        command=self._toggle_auto).pack(side="left", padx=(16, 2))
        ttk.Spinbox(opts, from_=1, to=1440, width=5,
                    textvariable=self.v_interval).pack(side="left")
        ttk.Label(opts, text="min").pack(side="left", padx=(2, 0))

        run = ttk.Frame(self, padding=8)
        run.pack(fill="x")
        self.btn_run = ttk.Button(run, text="Run now", command=self._run_clicked)
        self.btn_run.pack(side="left")
        self.btn_stop = ttk.Button(run, text="Stop", command=self._stop_clicked,
                                   state="disabled")
        self.btn_stop.pack(side="left", padx=6)
        ttk.Button(run, text="Clear log", command=self._clear_log).pack(side="left")
        ttk.Button(run, text="Save settings",
                   command=self._save_settings).pack(side="right")

        paned = ttk.Panedwindow(self, orient="vertical")
        paned.pack(fill="both", expand=True, padx=8, pady=(0, 8))

        acc = ttk.Labelframe(paned, text="Accounts  (right-click for actions)",
                             padding=4)
        cols = ("on", "protocol", "email", "host", "result")
        self.tree = ttk.Treeview(acc, columns=cols, show="headings", height=7)
        for c, w in zip(cols, (34, 62, 230, 175, 140)):
            self.tree.heading(c, text=("" if c == "on" else c))
            self.tree.column(c, width=w, anchor="w",
                             stretch=(c in ("email", "host")))
        self.tree.tag_configure("disabled", foreground="#9aa0a6")
        self.tree.pack(side="left", fill="both", expand=True)
        sb = ttk.Scrollbar(acc, orient="vertical", command=self.tree.yview)
        sb.pack(side="right", fill="y")
        self.tree.configure(yscrollcommand=sb.set)
        self._build_context_menu()
        paned.add(acc, weight=1)

        logf = ttk.Labelframe(paned, text="Log", padding=4)
        self.log = scrolledtext.ScrolledText(logf, height=12, wrap="word",
                                             state="disabled", font=("Consolas", 9))
        self.log.pack(fill="both", expand=True)
        for lvl, col in (("ERROR", "#c0392b"), ("WARNING", "#b9770e"),
                         ("DEBUG", "#7f8c8d")):
            self.log.tag_config(lvl, foreground=col)
        paned.add(logf, weight=2)

        self.status = tk.StringVar(value="Ready.")
        ttk.Label(self, textvariable=self.status, relief="sunken",
                  anchor="w", padding=4).pack(fill="x", side="bottom")

    # ---- file pickers ----------------------------------------------------
    def _pick_config(self):
        p = filedialog.askopenfilename(title="Config",
                                       filetypes=[("Config", "*.cfg *.ini"),
                                                  ("All files", "*.*")])
        if p:
            self.v_config.set(p)
            self._reload_accounts()

    def _new_config(self):
        p = filedialog.asksaveasfilename(title="New config", defaultextension=".cfg",
                                         initialfile="emailfetcher.cfg",
                                         filetypes=[("Config", "*.cfg")])
        if p:
            self.v_config.set(p)
            ConfigEditor(self, p).wait_window()
            self._reload_accounts()

    def _edit_config(self):
        p = self.v_config.get().strip()
        if not p:
            messagebox.showinfo(APP_TITLE, "Choose or create a config file first.")
            return
        ed = ConfigEditor(self, p)
        ed.wait_window()
        if ed.saved:
            self._reload_accounts()
            self.status.set("Config saved.")

    def _pick_state(self):
        p = filedialog.asksaveasfilename(title="State file", defaultextension=".json",
                                         initialfile="emailfetcher_state.json",
                                         filetypes=[("JSON", "*.json")])
        if p:
            self.v_state.set(p)

    # ---- accounts view ---------------------------------------------------
    def _build_context_menu(self):
        self.menu = tk.Menu(self, tearoff=0)
        self.menu.add_command(label="Fetch this account",
                              command=lambda: self._fetch_selected(False))
        self.menu.add_command(label="Fetch this account (dry run)",
                              command=lambda: self._fetch_selected(True))
        self.menu.add_separator()
        self.menu.add_command(label="Enable / disable",
                              command=self._toggle_enabled)
        self.menu.add_command(label="Edit account...", command=self._edit_selected)
        self.menu.add_separator()
        self.menu.add_command(label="Copy email address", command=self._copy_email)
        # Button-3 on Windows/Linux; Button-2 is right-click on macOS.
        self.tree.bind("<Button-3>", self._popup_menu)
        self.tree.bind("<Button-2>", self._popup_menu)
        self.tree.bind("<Double-1>", lambda e: self._edit_selected())

    def _popup_menu(self, event):
        row = self.tree.identify_row(event.y)
        if not row:
            return
        self.tree.selection_set(row)
        acct = self._account_by_iid(row)
        if acct is not None:
            on = str(acct.get("enabled", "true")).lower() not in \
                ("0", "false", "no", "off", "n", "f", "disabled")
            self.menu.entryconfig(3, label="Disable account" if on
                                  else "Enable account")
        try:
            self.menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.menu.grab_release()

    def _account_by_iid(self, iid):
        for a in self._model_accounts:
            if a.get("email", "") == iid:
                return a
        return None

    def _selected_email(self):
        sel = self.tree.selection()
        return sel[0] if sel else None

    def _fetch_selected(self, dry):
        email = self._selected_email()
        if not email:
            return
        self._start_run(manual=True, only_email=email, force_dry=dry)

    def _copy_email(self):
        email = self._selected_email()
        if email:
            self.clipboard_clear()
            self.clipboard_append(email)
            self.status.set("Copied %s" % email)

    def _edit_selected(self):
        email = self._selected_email()
        if not email:
            return
        path = self.v_config.get().strip()
        if not path or not os.path.exists(path):
            return
        ed = ConfigEditor(self, path, focus_email=email)
        ed.wait_window()
        if ed.saved:
            self._reload_accounts()

    def _toggle_enabled(self):
        """Flip `enabled` for the selected account and write it back to the cfg."""
        email = self._selected_email()
        path = self.v_config.get().strip()
        if not email or not path or not os.path.exists(path):
            return
        try:
            model = cfgmod.load_model(path)
            for a in model["accounts"]:
                if a.get("email") == email:
                    cur = str(a.get("enabled", "true")).lower()
                    on = cur not in ("0", "false", "no", "off", "n", "f", "disabled")
                    a["enabled"] = "false" if on else "true"
                    break
            else:
                return
            cfgmod.save_model(path, model)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror(APP_TITLE, "Could not update config:\n%s" % exc)
            return
        self._reload_accounts()
        self.status.set("%s is now %s." % (email, "disabled" if on else "enabled"))

    def _reload_accounts(self):
        keep = self._selected_email()          # survive a rebuild (e.g. after toggle)
        self.tree.delete(*self.tree.get_children())
        self._model_accounts = []
        path = self.v_config.get().strip()
        if not path or not os.path.exists(path):
            return
        try:
            model = cfgmod.load_model(path)
        except Exception as exc:  # noqa: BLE001
            self.status.set("Config read error: %s" % exc)
            return
        self._model_accounts = model["accounts"]
        n_on = 0
        for acct in model["accounts"]:
            host = account_host(acct)
            on = str(acct.get("enabled", "true")).lower() not in \
                ("0", "false", "no", "off", "n", "f", "disabled")
            n_on += 1 if on else 0
            self.tree.insert("", "end", iid=acct.get("email", host),
                             values=("\u2713" if on else "\u2013",
                                     acct["protocol"], acct.get("email", ""),
                                     host, "" if on else "disabled"),
                             tags=() if on else ("disabled",))
        self.status.set("Loaded %d account(s); %d enabled."
                        % (len(model["accounts"]), n_on))
        if keep and self.tree.exists(keep):
            self.tree.selection_set(keep)
            self.tree.focus(keep)

    # ---- settings persistence -------------------------------------------
    def _load_settings_into_ui(self):
        s = load_settings()
        if s.get("config"):
            self.v_config.set(s["config"])
        if s.get("state"):
            self.v_state.set(s["state"])
        self.v_dry.set(bool(s.get("dry_run")))
        self.v_seed.set(bool(s.get("seed")))
        self.v_verbose.set(bool(s.get("verbose")))
        self.v_timeout.set(str(s.get("timeout", "60")))
        self.v_interval.set(str(s.get("interval", "10")))
        self._set_level()
        # Fall back to a config sitting next to the working dir if none saved.
        if not self.v_config.get().strip():
            default_cfg = os.path.join(os.getcwd(), "emailfetcher.cfg")
            if os.path.exists(default_cfg):
                self.v_config.set(default_cfg)
        self._reload_accounts()
        # Restore auto-run last, so the timer uses the loaded interval.
        if s.get("auto"):
            self.v_auto.set(True)
            self._toggle_auto()

    def _current_settings(self):
        return {
            "config": self.v_config.get().strip(),
            "state": self.v_state.get().strip(),
            "dry_run": bool(self.v_dry.get()),
            "seed": bool(self.v_seed.get()),
            "verbose": bool(self.v_verbose.get()),
            "timeout": self.v_timeout.get().strip() or "60",
            "auto": bool(self.v_auto.get()),
            "interval": self.v_interval.get().strip() or "10",
        }

    def _save_settings(self, silent=False):
        ok = save_settings(self._current_settings())
        if silent:
            return
        if ok:
            self.status.set("Settings saved: %s" % settings_path())
        else:
            messagebox.showerror(APP_TITLE, "Could not save settings.")

    # ---- run control -----------------------------------------------------
    def _set_level(self):
        engine.LOG.setLevel(logging.DEBUG if self.v_verbose.get() else logging.INFO)

    def _run_clicked(self):
        self._start_run(manual=True)

    def _start_run(self, manual=False, only_email=None, force_dry=False):
        if self.worker and self.worker.is_alive():
            if manual:
                messagebox.showinfo(APP_TITLE, "A run is already in progress.")
            return
        path = self.v_config.get().strip()
        if not path or not os.path.exists(path):
            messagebox.showerror(APP_TITLE, "Select a valid config file first.")
            return
        try:
            timeout = max(1, int(self.v_timeout.get()))
        except ValueError:
            timeout = 60

        # reset the result column (only the target row for a single-account run)
        targets = [only_email] if only_email else self.tree.get_children()
        for iid in targets:
            if self.tree.exists(iid):
                v = list(self.tree.item(iid, "values"))
                v[4] = ""
                self.tree.item(iid, values=v)

        self.stop_event.clear()
        self.btn_run.config(state="disabled")
        self.btn_stop.config(state="normal")
        dry = bool(force_dry or self.v_dry.get())
        self.status.set("Running %s%s..."
                        % (only_email or "all accounts",
                           " (dry run)" if dry else ""))

        args = dict(config_path=path, state_path=self.v_state.get().strip(),
                    dry_run=dry, seed=self.v_seed.get(), timeout=timeout,
                    only_email=only_email)
        self.worker = threading.Thread(target=self._worker, kwargs=args, daemon=True)
        self.worker.start()

    def _worker(self, **kw):
        def on_account(email, imported, err):
            self.q.put(("acct", email, imported, err))
        try:
            total = engine.run(stop_event=self.stop_event, on_account=on_account, **kw)
            self.q.put(("done", total, None))
        except SystemExit:
            self.q.put(("done", None, "Config was rejected (see log)."))
        except Exception as exc:  # noqa: BLE001
            engine.LOG.error("Run failed: %s", exc)
            self.q.put(("done", None, str(exc)))

    def _stop_clicked(self):
        self.stop_event.set()
        self.status.set("Stopping after current account...")
        self.btn_stop.config(state="disabled")

    # ---- queue drain (UI thread) ----------------------------------------
    def _drain(self):
        try:
            while True:
                item = self.q.get_nowait()
                kind = item[0]
                if kind == "log":
                    self._append_log(item[1], item[2])
                elif kind == "acct":
                    self._update_account(item[1], item[2], item[3])
                elif kind == "done":
                    self._run_finished(item[1], item[2])
        except queue.Empty:
            pass
        self.after(POLL_MS, self._drain)

    def _append_log(self, levelno, text):
        tag = logging.getLevelName(levelno)
        self.log.config(state="normal")
        self.log.insert("end", text + "\n", tag if tag in ("ERROR", "WARNING", "DEBUG") else "")
        self.log.see("end")
        self.log.config(state="disabled")

    def _update_account(self, email, imported, err):
        if not self.tree.exists(email):
            return
        v = list(self.tree.item(email, "values"))
        v[4] = ("ERROR" if err else ("+%d" % imported if imported else "up to date"))
        self.tree.item(email, values=v)

    def _run_finished(self, total, err):
        self.btn_run.config(state="normal")
        self.btn_stop.config(state="disabled")
        if err:
            self.status.set("Finished with error: %s" % err)
        elif total is None:
            self.status.set("Finished.")
        else:
            self.status.set("Done. %d message(s) imported." % total)
        if self.v_auto.get() and not self.stop_event.is_set():
            self._schedule_auto()

    # ---- auto-run scheduler ---------------------------------------------
    def _toggle_auto(self):
        if self.v_auto.get():
            self._schedule_auto()
            self.status.set("Auto-run enabled.")
        else:
            if self.auto_job:
                self.after_cancel(self.auto_job)
                self.auto_job = None
            self.status.set("Auto-run disabled.")

    def _schedule_auto(self):
        if self.auto_job:
            self.after_cancel(self.auto_job)
        try:
            minutes = max(1, int(self.v_interval.get()))
        except ValueError:
            minutes = 10
        self.auto_job = self.after(minutes * 60_000, self._auto_fire)

    def _auto_fire(self):
        self.auto_job = None
        if self.v_auto.get():
            self._start_run(manual=False)

    # ---- misc ------------------------------------------------------------
    def _clear_log(self):
        self.log.config(state="normal")
        self.log.delete("1.0", "end")
        self.log.config(state="disabled")

    def _on_close(self):
        self._save_settings(silent=True)
        if self.worker and self.worker.is_alive():
            if not messagebox.askyesno(APP_TITLE, "A run is in progress. Quit anyway?"):
                return
            self.stop_event.set()
        self.destroy()


def main():
    import argparse
    ap = argparse.ArgumentParser(description="EmailFetcher GUI")
    ap.add_argument("--settings", metavar="PATH", default=None,
                    help="Path to the GUI settings JSON (default: "
                         "gui_settings.json in the current folder).")
    args, _ = ap.parse_known_args()
    if args.settings:
        set_settings_path(args.settings)
    App().mainloop()


if __name__ == "__main__":
    main()
