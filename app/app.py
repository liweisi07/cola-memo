#!/usr/bin/env python3
"""可乐备忘 cola-memo：飞牛 FnOS 原生备忘录应用。

小而全：Markdown 与纯文本笔记直接新建、全文编辑、实时预览；
可导入 .md/.txt/.docx/.xlsx，也能把任意笔记导出为
.md/.txt/.docx/.xlsx；笔记存在 NAS 本地，手机和电脑用浏览器在
局域网内打开就能记。

  * 笔记就是文件：一条笔记就是笔记文件夹里的一个 .md 或 .txt
    文件，标题就是文件名，改名就是移动文件，删进回收站就是移进
    笔记文件夹下的 .trash/ 子目录，随时能恢复。
  * 导入 .docx：标准库 zipfile 解 document.xml 提段落文本（表格
    转 Markdown 表格），存成 .md 笔记。
  * 导入 .xlsx：标准库解 sharedStrings.xml 与 sheet XML，把第一张
    表转成 Markdown 表格笔记。
  * 导出 .docx/.xlsx：标准库 zipfile + xml 现场生成最小合法文件
    （含 [Content_Types].xml 等必需部件），导出的文件能用本应用
    重新导入，文字一致。
  * Markdown 预览：自研小型 JS 渲染器（static/md.js），不引用
    任何外网 CDN，局域网离线也能用。
  * 账号密码：默认 admin/admin，首次运行即写入加盐哈希；
    设置页可改账号密码，登录后用 HttpOnly 会话 cookie 保持
    30 天，未登录打不开任何页面与接口。
  * PWA：manifest + service worker，手机浏览器“添加到主屏幕”
    后可全屏打开，像原生应用一样。

只用 Python 标准库，零 pip 依赖。设置页只应在局域网内访问，
不要把端口映射到公网。
"""

import hashlib
import hmac
import html
import io
import json
import os
import re
import secrets
import shutil
import sys
import threading
import time
import urllib.parse
import warnings
import zipfile
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

warnings.filterwarnings("ignore", category=DeprecationWarning)

APP_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(APP_DIR, "static")

VERSION = "1.0.2"
APPNAME = "cola-memo"
DEFAULT_PORT = 18092
SESSION_COOKIE = "cola_memo_session"
SESSION_TTL = 30 * 24 * 3600  # 会话有效期 30 天
DEFAULT_USERNAME = "admin"
DEFAULT_PASSWORD = "admin"
NOTE_EXTS = {".md": "md", ".txt": "txt"}
TRASH_DIRNAME = ".trash"
MAX_JSON_BODY = 4 * 1024 * 1024
MAX_UPLOAD_BODY = 20 * 1024 * 1024


# --------------------------------------------------------------------------
# Paths / environment
# --------------------------------------------------------------------------

def resolve_data_dir():
    for key in ("COLA_DATA_DIR", "TRIM_PKGVAR"):
        value = os.environ.get(key)
        if value:
            return value
    return os.path.join(APP_DIR, "data")


DATA_DIR = resolve_data_dir()
CONFIG_PATH = os.path.join(DATA_DIR, "config.json")
META_PATH = os.path.join(DATA_DIR, "meta.json")
SESSIONS_PATH = os.path.join(DATA_DIR, "sessions.json")
DEFAULT_NOTES_DIR = os.path.join(DATA_DIR, "notes")


def resolve_port():
    for key in ("COLA_PORT", "wizard_port", "TRIM_SERVICE_PORT"):
        value = os.environ.get(key)
        if value:
            try:
                port = int(value)
            except (TypeError, ValueError):
                continue
            if 1 <= port <= 65535:
                return port
    return DEFAULT_PORT


# --------------------------------------------------------------------------
# Config / meta (atomic JSON files in the data dir)
# --------------------------------------------------------------------------

_config_lock = threading.Lock()
_config = {"notes_folder": "", "save_as_folder": ""}

_meta_lock = threading.Lock()
_meta = {"pinned": {}, "trash": {}}


def _atomic_write(path, data_bytes):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "wb") as fh:
        fh.write(data_bytes)
    os.replace(tmp, path)


def load_config():
    global _config
    existed = os.path.isfile(CONFIG_PATH)
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            if isinstance(data.get("notes_folder"), str):
                with _config_lock:
                    _config["notes_folder"] = data["notes_folder"].strip()
            if isinstance(data.get("save_as_folder"), str):
                with _config_lock:
                    _config["save_as_folder"] = \
                        data["save_as_folder"].strip()
            if _valid_auth(data.get("auth")):
                with _config_lock:
                    _config["auth"] = data["auth"]
    except (OSError, ValueError):
        pass
    if not existed and not _config.get("notes_folder"):
        # First run: seed the notes folder from the install wizard.
        folder = (os.environ.get("wizard_notes_folder") or "").strip()
        if folder:
            canonical, verr = validate_notes_folder(folder)
            if verr:
                print("wizard notes folder ignored (%s): %s"
                      % (folder, verr))
            else:
                with _config_lock:
                    _config["notes_folder"] = canonical
                save_config()
    # 首启或从旧版（无 auth 段）升级：建默认 admin/admin 并存盘。
    _ensure_auth()


def save_config():
    with _config_lock:
        payload = json.dumps(_config, ensure_ascii=False, indent=2)
    _atomic_write(CONFIG_PATH, payload.encode("utf-8"))


def get_config_copy():
    with _config_lock:
        return dict(_config)


def load_meta():
    global _meta
    try:
        with open(META_PATH, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            with _meta_lock:
                if isinstance(data.get("pinned"), dict):
                    _meta["pinned"] = data["pinned"]
                if isinstance(data.get("trash"), dict):
                    _meta["trash"] = data["trash"]
    except (OSError, ValueError):
        pass


def save_meta():
    with _meta_lock:
        payload = json.dumps(_meta, ensure_ascii=False, indent=2)
    _atomic_write(META_PATH, payload.encode("utf-8"))


def get_meta_copy():
    with _meta_lock:
        return json.loads(json.dumps(_meta, ensure_ascii=False))


# --------------------------------------------------------------------------
# 账号密码（加盐哈希存 config.json；会话 token 存 sessions.json）
# --------------------------------------------------------------------------

_sessions_lock = threading.Lock()
_sessions = {}  # token -> {"username": str, "expires": int}


def _hash_password(password, salt):
    return hashlib.sha256((salt + password).encode("utf-8")).hexdigest()


def _new_auth(username, password):
    salt = secrets.token_hex(16)
    return {"username": username, "salt": salt,
            "password_hash": _hash_password(password, salt)}


def _valid_auth(auth):
    return (isinstance(auth, dict)
            and isinstance(auth.get("username"), str)
            and bool(auth["username"])
            and isinstance(auth.get("salt"), str)
            and bool(auth["salt"])
            and isinstance(auth.get("password_hash"), str)
            and bool(auth["password_hash"]))


def get_auth():
    """当前账号配置；未配置时返回默认 admin/admin（内存态）。"""
    with _config_lock:
        auth = _config.get("auth")
    if _valid_auth(auth):
        return auth
    return _new_auth(DEFAULT_USERNAME, DEFAULT_PASSWORD)


def _ensure_auth():
    """保证 _config 里有一份有效的账号配置，不足则建默认并存盘。"""
    with _config_lock:
        dirty = not _valid_auth(_config.get("auth"))
        if dirty:
            _config["auth"] = _new_auth(DEFAULT_USERNAME, DEFAULT_PASSWORD)
    if dirty:
        save_config()


def verify_login(username, password):
    """比对账号与密码（哈希比对，防时序攻击）。"""
    if not isinstance(username, str) or not isinstance(password, str):
        return False
    auth = get_auth()
    if username != auth["username"]:
        return False
    expect = _hash_password(password, auth["salt"])
    return hmac.compare_digest(expect, auth["password_hash"])


def set_auth(username, password):
    """改账号密码：只动 config 的 auth 段，笔记与设置不受影响。"""
    with _config_lock:
        _config["auth"] = _new_auth(username, password)
    save_config()


def load_sessions():
    global _sessions
    try:
        with open(SESSIONS_PATH, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            now = int(time.time())
            with _sessions_lock:
                _sessions = {t: v for t, v in data.items()
                             if isinstance(v, dict)
                             and isinstance(v.get("expires"), int)
                             and v["expires"] > now
                             and isinstance(v.get("username"), str)}
    except (OSError, ValueError):
        pass


def save_sessions():
    with _sessions_lock:
        payload = json.dumps(_sessions, ensure_ascii=False, indent=2)
    _atomic_write(SESSIONS_PATH, payload.encode("utf-8"))


def create_session(username):
    token = secrets.token_hex(32)
    with _sessions_lock:
        _sessions[token] = {"username": username,
                            "expires": int(time.time()) + SESSION_TTL}
    save_sessions()
    return token


def validate_session(token):
    """有效返回账号名；无效或过期返回 None（过期顺手清掉）。"""
    if not token:
        return None
    expired = False
    with _sessions_lock:
        sess = _sessions.get(token)
        if not sess:
            return None
        if sess.get("expires", 0) <= int(time.time()):
            del _sessions[token]
            expired = True
        else:
            return sess.get("username")
    if expired:
        save_sessions()
    return None


def destroy_session(token):
    if not token:
        return
    with _sessions_lock:
        gone = _sessions.pop(token, None) is not None
    if gone:
        save_sessions()


def destroy_other_sessions(keep_token):
    """改密码后只保留当前会话，其它设备/浏览器要重新登录。"""
    with _sessions_lock:
        others = [t for t in _sessions if t != keep_token]
        for t in others:
            del _sessions[t]
    if others:
        save_sessions()


# --------------------------------------------------------------------------
# 笔记文件夹路径校验（与可乐阅读书库校验同一口径）
# --------------------------------------------------------------------------

_VOL_RE = re.compile(r"^/vol[0-9]+$")


def validate_notes_folder(folder):
    """Validate a notes folder path（飞牛上架审核：路径校验）.

    Returns (canonical, error): canonical is the realpath to store
    ("" when unset), error is "" on success.

    Rules:
    - 空表示未设置（用应用数据目录下的 notes/），允许；
    - 须是绝对路径，不含空字符；
    - 规范化后的真实路径（realpath 解析 .. 与符号链接）须位于
      实际存在的 /vol<N> 存储卷下，按完整目录边界判断
      （/volume-fake、/vol1/share-other、/vol1/share/../../etc
      均不通过；符号链接指到卷外也不通过）；
    - 须是已存在的文件夹。
    """
    folder = (folder or "").strip()
    if not folder:
        return "", ""
    if "\x00" in folder:
        return None, "路径不能包含空字符"
    if not folder.startswith("/"):
        return None, "请填写绝对路径，如 /vol1/1000/备忘"
    real = os.path.realpath(folder)
    parts = real.split("/")
    if len(parts) < 2 or not _VOL_RE.match("/" + parts[1]):
        return None, "笔记文件夹须在 NAS 存储卷下，如 /vol1/1000/备忘"
    vol_root = "/" + parts[1]
    if not os.path.isdir(vol_root):
        return None, "存储卷不存在：%s" % vol_root
    if real != vol_root and not real.startswith(vol_root + "/"):
        return None, "笔记文件夹须在 NAS 存储卷下，如 /vol1/1000/备忘"
    if not os.path.isdir(real):
        return None, "文件夹不存在：%s" % folder
    return real, ""


def _vol_root_of(real):
    """Return the /vol<N> root of a realpath, or None if not on a volume."""
    parts = real.split("/")
    if len(parts) < 2 or not _VOL_RE.match("/" + parts[1]):
        return None
    return "/" + parts[1]


def browse_dirs(path):
    """List subfolders for the settings folder picker.

    Returns {"ok": True, "path": canonical, "parent": parent or "",
             "entries": [{"name": str, "path": str}], "can_select": bool}
    or {"ok": False, "error": str}. Error "permission" means the app
    account cannot read that folder (the user must grant it read
    access in 飞牛文件管理 first); on permission errors a human
    readable "message" is included too, worded by where the folder
    sits: the /vol<N> volume root itself, inside /vol*/@appdata,
    or an ordinary folder.

    Rules: path "" lists the existing /vol<N> volumes; otherwise the
    realpath must be a directory under a /vol<N> volume (same
    boundary rule as validate_notes_folder). Only subdirectories are
    listed, natural sort; symlinks pointing outside the volumes are
    skipped. can_select says whether the current folder passes
    validate_notes_folder (i.e. can be saved as the notes folder).
    """
    path = (path or "").strip()
    if not path:
        vols = sorted(
            ("/" + name for name in os.listdir("/")
             if _VOL_RE.match("/" + name)
             and os.path.isdir("/" + name)),
            key=_natural_key)
        return {"ok": True, "path": "", "parent": "",
                "entries": [{"name": os.path.basename(v), "path": v}
                            for v in vols],
                "can_select": False}
    if "\x00" in path:
        return {"ok": False, "error": "路径不能包含空字符"}
    if not path.startswith("/"):
        return {"ok": False, "error": "只能浏览 NAS 存储卷下的文件夹，如 /vol1/1000/备忘"}
    real = os.path.realpath(path)
    vol_root = _vol_root_of(real)
    if vol_root is None or not os.path.isdir(vol_root):
        return {"ok": False, "error": "只能浏览 NAS 存储卷下的文件夹，如 /vol1/1000/备忘"}
    if real != vol_root and not real.startswith(vol_root + "/"):
        return {"ok": False, "error": "只能浏览 NAS 存储卷下的文件夹，如 /vol1/1000/备忘"}
    if not os.path.isdir(real):
        return {"ok": False, "error": "文件夹不存在：%s" % path}
    try:
        items = list(os.scandir(real))
    except PermissionError:
        if real == vol_root:
            # 卷根目录本身：这台 NAS 上应用账号没有列出卷内容的权限，
            # 只能靠直接输完整路径进出自己有权限的子文件夹。
            message = ("这个存储卷打不开列表：飞牛没有给应用列出 %s 内容的权限。"
                       "可以直接在下面输入完整路径前往，比如 %s/1000/备忘。"
                       % (vol_root, vol_root))
        elif "@appdata" in real.split("/"):
            message = ("这个文件夹打不开：飞牛的 @appdata 是系统目录，应用没有权限"
                       "列出里面的内容。可以直接在下面输入完整路径前往，或返回上级"
                       "选别的文件夹。")
        else:
            message = ("这个文件夹打不开：应用账号没有读取权限。请在飞牛文件管理里"
                       "给 cola-memo 账号开读取权限，或返回上级选别的文件夹。")
        return {"ok": False, "error": "permission", "path": real,
                "message": message}
    except OSError:
        return {"ok": False, "error": "打不开该文件夹：%s" % path}
    entries = []
    for item in items:
        try:
            if not item.is_dir(follow_symlinks=True):
                continue
        except OSError:
            continue
        if _vol_root_of(os.path.realpath(item.path)) is None:
            continue
        entries.append({"name": item.name, "path": item.path})
    entries.sort(key=lambda e: _natural_key(e["name"]))
    parent = os.path.dirname(real) if real != vol_root else ""
    _canonical, verr = validate_notes_folder(real)
    return {"ok": True, "path": real, "parent": parent,
            "entries": entries, "can_select": verr == ""}


def _natural_key(name):
    """Natural sort key: 001/002/010 按数字排，不按字典排。"""
    parts = re.split(r"(\d+)", name)
    return [int(p) if p.isdigit() else p.lower() for p in parts]


# --------------------------------------------------------------------------
# Notes model: one note == one .md/.txt file in the notes folder.
# --------------------------------------------------------------------------

def notes_dir():
    """(dir, error): configured folder (validated) or the default
    data/notes/. error is "" on success."""
    cfg = get_config_copy()
    folder = (cfg.get("notes_folder") or "").strip()
    if not folder:
        return DEFAULT_NOTES_DIR, ""
    canonical, verr = validate_notes_folder(folder)
    if verr:
        return None, verr
    return canonical, ""


def folder_status():
    """(ok, error, writable) for the notes folder."""
    folder, error = notes_dir()
    if error:
        return False, error, False
    try:
        os.makedirs(folder, exist_ok=True)
        os.listdir(folder)
    except OSError as exc:
        return False, ("笔记文件夹打不开（%s）。请在飞牛文件管理里给 "
                       "cola-memo 账号该文件夹的读写权限。" % exc), False
    writable = os.access(folder, os.W_OK)
    if not writable:
        return False, ("笔记文件夹不可写。请在飞牛文件管理里给 "
                       "cola-memo 账号该文件夹的读写权限。"), False
    return True, "", True


def note_id_for(rel_path):
    """Stable id from the path relative to the notes folder."""
    return hashlib.sha1(rel_path.encode("utf-8")).hexdigest()[:16]


def _fmt_size(size):
    if size >= 1024 * 1024:
        return "%.1f MB" % (size / 1024.0 / 1024.0)
    if size >= 1024:
        return "%.0f KB" % (size / 1024.0)
    return "%d B" % size


def _fmt_time(ts):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))


_BAD_FILENAME_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def sanitize_title(title):
    """Turn a user title into a safe filename stem."""
    text = (title or "").strip()
    text = _BAD_FILENAME_RE.sub("", text)
    text = text.strip(". ")
    if not text:
        text = "未命名笔记"
    return text[:80]


def _unique_filename(folder, stem, ext):
    """A filename in folder that does not exist yet: stem.ext,
    stem (2).ext, stem (3).ext, ..."""
    name = stem + ext
    if not os.path.exists(os.path.join(folder, name)):
        return name
    num = 2
    while True:
        name = "%s (%d)%s" % (stem, num, ext)
        if not os.path.exists(os.path.join(folder, name)):
            return name
        num += 1


def _read_text_file(path):
    """Decode a note file: UTF-8 first, then GBK, then latin-1."""
    with open(path, "rb") as fh:
        raw = fh.read()
    for encoding in ("utf-8", "gbk"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1")


def list_notes(query=""):
    """(notes, error). notes are public dicts (no local path).

    Flat list, top level of the notes folder only; .trash/ and
    dotfiles are skipped. Pinned first, then mtime desc. query
    matches title or content (case-insensitive).
    """
    folder, error = notes_dir()
    if error:
        return [], error
    try:
        os.makedirs(folder, exist_ok=True)
        names = os.listdir(folder)
    except OSError as exc:
        return [], ("笔记文件夹打不开（%s）。请在飞牛文件管理里给 "
                    "cola-memo 账号该文件夹的读写权限。" % exc)
    meta = get_meta_copy()
    pinned = meta.get("pinned") or {}
    query = (query or "").strip().lower()
    notes = []
    for name in sorted(names):
        if name.startswith("."):
            continue
        ext = os.path.splitext(name)[1].lower()
        fmt = NOTE_EXTS.get(ext)
        if not fmt:
            continue
        full = os.path.join(folder, name)
        if not os.path.isfile(full):
            continue
        try:
            st = os.stat(full)
        except OSError:
            continue
        title = os.path.splitext(name)[0]
        snippet = ""
        content = None
        if query:
            try:
                content = _read_text_file(full)
            except OSError:
                continue
            if query not in title.lower() and query not in content.lower():
                continue
        if content is None:
            try:
                content = _read_text_file(full)
            except OSError:
                content = ""
        snippet = " ".join(content.split())[:120]
        note_id = note_id_for(name)
        notes.append({
            "id": note_id,
            "title": title,
            "format": fmt,
            "size": st.st_size,
            "size_text": _fmt_size(st.st_size),
            "mtime": _fmt_time(st.st_mtime),
            "mtime_ts": st.st_mtime,
            "pinned": bool(pinned.get(note_id)),
            "snippet": snippet,
        })
    notes.sort(key=lambda n: (not n["pinned"], -n["mtime_ts"]))
    for note in notes:
        del note["mtime_ts"]
    return notes, ""


def find_note(note_id):
    """(full_path, title, format) for a note id, or (None, None, None)."""
    folder, error = notes_dir()
    if error:
        return None, None, None
    try:
        names = os.listdir(folder)
    except OSError:
        return None, None, None
    for name in names:
        if name.startswith("."):
            continue
        ext = os.path.splitext(name)[1].lower()
        if ext not in NOTE_EXTS:
            continue
        if note_id_for(name) == note_id:
            full = os.path.join(folder, name)
            if os.path.isfile(full):
                return full, os.path.splitext(name)[0], NOTE_EXTS[ext]
    return None, None, None


def create_note(title, fmt):
    """Create an empty note; returns (note_id, error)."""
    if fmt not in ("md", "txt"):
        return None, "格式只能是 md 或 txt"
    folder, error = notes_dir()
    if error:
        return None, error
    ok, _err, writable = folder_status()
    if not ok:
        return None, _err
    stem = sanitize_title(title)
    ext = "." + fmt
    name = _unique_filename(folder, stem, ext)
    full = os.path.join(folder, name)
    initial = ("# %s\n" % stem) if fmt == "md" else ""
    try:
        _atomic_write(full, initial.encode("utf-8"))
    except OSError as exc:
        return None, "新建笔记失败：%s" % exc
    return note_id_for(name), ""


def save_note_content(note_id, content):
    """Overwrite a note's content; returns error or ""."""
    if not isinstance(content, str):
        return "内容无效"
    full, _title, _fmt = find_note(note_id)
    if not full:
        return "找不到这条笔记"
    try:
        _atomic_write(full, content.encode("utf-8"))
    except OSError as exc:
        return "保存失败：%s" % exc
    return ""


def save_note_as(note_id, folder, name, content, overwrite):
    """Save a copy of a note to a chosen folder ("另存为").

    Returns (result, error, exists):
    - result: {"path": full target path, "in_library": bool,
               "id": new note id or None} on success;
    - error: "" on success;
    - exists: True when the target file already exists and overwrite
      is falsy (nothing was written; the caller should ask the user
      whether to overwrite).

    Rules:
    - folder must pass validate_notes_folder (an /vol* volume dir
      that exists; traversal and symlink escapes are rejected).
      Empty folder means the current notes folder.
    - name: leading/trailing spaces stripped; "/" "\" and NUL are
      rejected outright; other illegal characters are stripped with
      the same _BAD_FILENAME_RE as sanitize_title; empty after that
      is rejected; a missing .md/.txt suffix is filled in with the
      source note's suffix; any other suffix is rejected.
    - content: when given it wins (the text being edited); when
      None the content on disk is copied.
    - in_library is True when the target folder is the notes folder
      itself (realpath comparison); only then does the copy show up
      in the notes list, with id = note_id_for(filename).
    """
    full, _title, fmt = find_note(note_id)
    if not full:
        return None, "找不到这条笔记", False
    folder = (folder or "").strip()
    if folder:
        canonical, verr = validate_notes_folder(folder)
        if verr:
            return None, verr, False
    else:
        canonical, verr = notes_dir()
        if verr:
            return None, verr, False
    if content is None:
        try:
            content = _read_text_file(full)
        except OSError as exc:
            return None, "打不开这条笔记：%s" % exc, False
    if not isinstance(content, str):
        return None, "内容无效", False
    name = (name or "").strip()
    if "/" in name or "\\" in name or "\x00" in name:
        return None, "文件名不能包含 / 或 \\", False
    name = _BAD_FILENAME_RE.sub("", name)
    name = name.strip(". ")
    if not name:
        return None, "文件名不能为空", False
    stem, ext = os.path.splitext(name)
    ext = ext.lower()
    if ext and ext not in NOTE_EXTS:
        return None, "另存为只支持 .md 或 .txt", False
    if not ext:
        ext = "." + fmt
        name = stem + ext
    target = os.path.join(canonical, name)
    if os.path.exists(target) and not overwrite:
        return None, "文件已存在", True
    try:
        _atomic_write(target, content.encode("utf-8"))
    except OSError as exc:
        return None, "另存为失败：%s" % exc, False
    lib_folder, _err = notes_dir()
    in_library = (canonical == lib_folder)
    note_id_new = note_id_for(name) if in_library else None
    return {"path": target, "in_library": in_library,
            "id": note_id_new}, "", False


def rename_note(note_id, title):
    """Rename a note (moves the file); returns (new_id, error)."""
    full, _old_title, fmt = find_note(note_id)
    if not full:
        return None, "找不到这条笔记"
    folder = os.path.dirname(full)
    stem = sanitize_title(title)
    ext = os.path.splitext(full)[1]
    name = _unique_filename(folder, stem, ext)
    new_full = os.path.join(folder, name)
    if new_full == full:
        return note_id, ""
    try:
        os.replace(full, new_full)
    except OSError as exc:
        return None, "重命名失败：%s" % exc
    # 置顶跟着新 id 走。
    meta = get_meta_copy()
    if meta.get("pinned", {}).pop(note_id, None):
        meta["pinned"][note_id_for(name)] = True
        with _meta_lock:
            _meta["pinned"] = meta["pinned"]
        save_meta()
    return note_id_for(name), ""


def set_pinned(note_id, pinned):
    """Pin/unpin a note; returns error or ""."""
    full, _t, _f = find_note(note_id)
    if not full:
        return "找不到这条笔记"
    with _meta_lock:
        if pinned:
            _meta.setdefault("pinned", {})[note_id] = True
        else:
            _meta.setdefault("pinned", {}).pop(note_id, None)
    save_meta()
    return ""


def delete_note(note_id):
    """Move a note into the trash (.trash/ under the notes folder);
    returns (trash_id, error)."""
    full, title, _fmt = find_note(note_id)
    if not full:
        return None, "找不到这条笔记"
    folder = os.path.dirname(full)
    trash_dir = os.path.join(folder, TRASH_DIRNAME)
    try:
        os.makedirs(trash_dir, exist_ok=True)
    except OSError as exc:
        return None, "删除失败：%s" % exc
    base = os.path.basename(full)
    stamp = time.strftime("%Y%m%d%H%M%S")
    trash_name = _unique_filename(trash_dir, "%s_%s" % (
        stamp, os.path.splitext(base)[0]), os.path.splitext(base)[1])
    try:
        os.replace(full, os.path.join(trash_dir, trash_name))
    except OSError as exc:
        return None, "删除失败：%s" % exc
    trash_id = note_id_for(trash_name)
    with _meta_lock:
        _meta.setdefault("pinned", {}).pop(note_id, None)
        _meta.setdefault("trash", {})[trash_id] = {
            "file": trash_name,
            "orig": base,
            "deleted": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
    save_meta()
    return trash_id, ""


def list_trash():
    """Trash items: [{id, title, format, deleted, size_text}]."""
    folder, error = notes_dir()
    if error:
        return [], error
    trash_dir = os.path.join(folder, TRASH_DIRNAME)
    meta = get_meta_copy()
    records = meta.get("trash") or {}
    items = []
    stale = []
    for trash_id, rec in records.items():
        name = rec.get("file") or ""
        full = os.path.join(trash_dir, name)
        if not os.path.isfile(full):
            stale.append(trash_id)
            continue
        try:
            st = os.stat(full)
        except OSError:
            continue
        items.append({
            "id": trash_id,
            "title": os.path.splitext(rec.get("orig") or name)[0],
            "format": NOTE_EXTS.get(
                os.path.splitext(name)[1].lower(), "md"),
            "deleted": rec.get("deleted") or "",
            "size_text": _fmt_size(st.st_size),
        })
    if stale:
        with _meta_lock:
            for trash_id in stale:
                _meta.get("trash", {}).pop(trash_id, None)
        save_meta()
    items.sort(key=lambda i: i["deleted"], reverse=True)
    return items, ""


def restore_note(trash_id):
    """Move a trashed note back; returns (note_id, error)."""
    folder, error = notes_dir()
    if error:
        return None, error
    meta = get_meta_copy()
    rec = (meta.get("trash") or {}).get(trash_id)
    if not rec:
        return None, "回收站里没有这条笔记"
    trash_dir = os.path.join(folder, TRASH_DIRNAME)
    src = os.path.join(trash_dir, rec.get("file") or "")
    if not os.path.isfile(src):
        return None, "回收站里没有这条笔记"
    orig = rec.get("orig") or os.path.basename(src)
    stem = os.path.splitext(orig)[0]
    ext = os.path.splitext(orig)[1]
    name = _unique_filename(folder, stem, ext)
    try:
        os.replace(src, os.path.join(folder, name))
    except OSError as exc:
        return None, "恢复失败：%s" % exc
    with _meta_lock:
        _meta.get("trash", {}).pop(trash_id, None)
    save_meta()
    return note_id_for(name), ""


def empty_trash():
    """Delete everything in the trash; returns error or ""."""
    folder, error = notes_dir()
    if error:
        return error
    trash_dir = os.path.join(folder, TRASH_DIRNAME)
    try:
        shutil.rmtree(trash_dir, ignore_errors=True)
    except OSError as exc:
        return "清空回收站失败：%s" % exc
    with _meta_lock:
        _meta["trash"] = {}
    save_meta()
    return ""


# --------------------------------------------------------------------------
# Markdown 表格（xlsx 导入/导出共用）
# --------------------------------------------------------------------------

_MD_SEP_RE = re.compile(r"^\|?[\s:|-]*\|[\s:|-]*$")


def _split_md_row(line):
    """Split a Markdown table row into cells (strip outer pipes)."""
    text = line.strip()
    if text.startswith("|"):
        text = text[1:]
    if text.endswith("|"):
        text = text[:-1]
    return [cell.strip() for cell in text.split("|")]


def parse_md_table(text):
    """Parse the first Markdown table in text.

    Returns a list of rows (each a list of cell strings), or None
    when the text contains no Markdown table. The first row is the
    header. The table need not start at the top of the text (a .docx
    import, for example, may put paragraphs before the table).
    """
    lines = [ln for ln in (text or "").split("\n") if ln.strip()]
    start = None
    for i in range(len(lines) - 1):
        if (lines[i].strip().startswith("|")
                and _MD_SEP_RE.match(lines[i + 1].strip())
                and "---" in lines[i + 1]):
            start = i
            break
    if start is None:
        return None
    rows = [_split_md_row(lines[start])]
    for line in lines[start + 2:]:
        if not line.strip().startswith("|"):
            break
        rows.append(_split_md_row(line))
    width = max(len(row) for row in rows)
    rows = [row + [""] * (width - len(row)) for row in rows]
    return rows


def rows_to_md_table(rows):
    """Render rows (first row = header) as a Markdown table."""
    if not rows:
        return ""
    width = max(len(row) for row in rows)
    norm = [row + [""] * (width - len(row)) for row in rows]
    out = ["| " + " | ".join(norm[0]) + " |"]
    out.append("| " + " | ".join(["---"] * width) + " |")
    for row in norm[1:]:
        out.append("| " + " | ".join(row) + " |")
    return "\n".join(out) + "\n"


def _xml_escape(text):
    return (text.replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


# --------------------------------------------------------------------------
# .docx：导入（zipfile 解 document.xml）/ 导出（最小合法 OOXML）
# --------------------------------------------------------------------------

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_W = "{%s}" % _W_NS


def _docx_para_text(para):
    """Text of one <w:p>: runs joined; tab -> tab, break -> newline."""
    parts = []
    for node in para.iter():
        tag = node.tag
        if tag == _W + "t":
            parts.append(node.text or "")
        elif tag == _W + "tab":
            parts.append("\t")
        elif tag == _W + "br":
            parts.append("\n")
    return "".join(parts)


def _docx_table_md(table):
    """A <w:tbl> as Markdown table lines (first row = header)."""
    rows = []
    for tr in table.findall(_W + "tr"):
        cells = []
        for tc in tr.findall(_W + "tc"):
            texts = []
            for para in tc.findall(_W + "p"):
                texts.append(_docx_para_text(para))
            cells.append(" ".join(t for t in texts if t != ""))
        rows.append(cells)
    rows = [row for row in rows if any(c.strip() for c in row)]
    if not rows:
        return []
    return rows_to_md_table(rows).rstrip("\n").split("\n")


def docx_to_text(data):
    """Extract plain text from .docx bytes as Markdown-ish text.

    Paragraphs become lines; tables become Markdown tables.
    Raises ValueError with a user-facing reason on bad files.
    """
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise ValueError("这不是有效的 .docx 文件（解不开 zip）")
    try:
        raw = zf.read("word/document.xml")
    except KeyError:
        raise ValueError("这不是有效的 .docx 文件（缺少 word/document.xml）")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        raise ValueError("这不是有效的 .docx 文件（document.xml 解析失败）")
    body = root.find(_W + "body")
    if body is None:
        raise ValueError("这不是有效的 .docx 文件（缺少文档主体）")
    lines = []
    for child in body:
        tag = child.tag
        if tag == _W + "p":
            lines.append(_docx_para_text(child))
        elif tag == _W + "tbl":
            lines.extend(_docx_table_md(child))
    text = "\n".join(lines)
    return text


def text_to_docx(text):
    """Build minimal valid .docx bytes from plain text.

    One line = one paragraph; empty lines = empty paragraphs.
    Contains every part Word/Excel-style readers require:
    [Content_Types].xml, _rels/.rels, word/document.xml,
    docProps/core.xml, docProps/app.xml.
    """
    paras = []
    for line in (text or "").split("\n"):
        if line == "":
            paras.append("<w:p/>")
        else:
            paras.append(
                '<w:p><w:r><w:t xml:space="preserve">%s</w:t></w:r></w:p>'
                % _xml_escape(line))
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<w:document xmlns:w="%s"><w:body>%s</w:body></w:document>'
        % (_W_NS, "".join(paras)))
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/'
        'content-types">'
        '<Default Extension="rels" ContentType="application/vnd.'
        'openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" ContentType='
        '"application/vnd.openxmlformats-officedocument.'
        'wordprocessingml.document.main+xml"/>'
        '<Override PartName="/docProps/core.xml" ContentType='
        '"application/vnd.openxmlformats-package.core-properties+xml"/>'
        '<Override PartName="/docProps/app.xml" ContentType='
        '"application/vnd.openxmlformats-officedocument.'
        'extended-properties+xml"/>'
        '</Types>')
    rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/'
        '2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/'
        'officeDocument/2006/relationships/officeDocument" '
        'Target="word/document.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/'
        'package/2006/relationships/metadata/core-properties" '
        'Target="docProps/core.xml"/>'
        '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/'
        'officeDocument/2006/relationships/extended-properties" '
        'Target="docProps/app.xml"/>'
        '</Relationships>')
    core = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/'
        'package/2006/metadata/core-properties" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/">'
        '<dc:title>可乐备忘</dc:title>'
        '<dc:creator>可乐备忘</dc:creator>'
        '</cp:coreProperties>')
    app_props = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Properties xmlns="http://schemas.openxmlformats.org/'
        'officeDocument/2006/extended-properties">'
        '<Application>可乐备忘</Application>'
        '</Properties>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in (
                ("[Content_Types].xml", content_types),
                ("_rels/.rels", rels),
                ("word/document.xml", document),
                ("docProps/core.xml", core),
                ("docProps/app.xml", app_props)):
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            zf.writestr(info, content.encode("utf-8"))
    return buf.getvalue()


# --------------------------------------------------------------------------
# .xlsx：导入（第一张表 -> Markdown 表格）/ 导出（最小合法 OOXML）
# --------------------------------------------------------------------------

_XL_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_XL_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_XL = "{%s}" % _XL_NS


def _col_to_index(col):
    """Spreadsheet column letters -> 0-based index (A=0, Z=25, AA=26)."""
    index = 0
    for ch in col:
        index = index * 26 + (ord(ch) - ord("A") + 1)
    return index - 1


def _split_cell_ref(ref):
    match = re.match(r"^([A-Z]+)([0-9]+)$", ref or "")
    if not match:
        return 0, 0
    return _col_to_index(match.group(1)), int(match.group(2)) - 1


def _xlsx_first_sheet_name(zf):
    """Name of the first sheet (xl/worksheets/sheet1.xml fallback)."""
    try:
        raw = zf.read("xl/workbook.xml")
        root = ET.fromstring(raw)
        sheets = root.find(_XL + "sheets")
        if sheets is not None:
            for sheet in sheets.findall(_XL + "sheet"):
                rid = sheet.get("{%s}id" % _XL_R)
                if rid:
                    try:
                        rels = ET.fromstring(
                            zf.read("xl/_rels/workbook.xml.rels"))
                    except KeyError:
                        break
                    for rel in rels:
                        if rel.get("Id") == rid:
                            target = rel.get("Target") or ""
                            target = target.lstrip("/")
                            if target.startswith("xl/"):
                                return target
                            return "xl/" + target
                break
    except (KeyError, ET.ParseError):
        pass
    return "xl/worksheets/sheet1.xml"


def xlsx_to_md(data):
    """First sheet of .xlsx bytes as a Markdown table.

    Raises ValueError with a user-facing reason on bad files.
    """
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise ValueError("这不是有效的 .xlsx 文件（解不开 zip）")
    shared = []
    try:
        raw = zf.read("xl/sharedStrings.xml")
        root = ET.fromstring(raw)
        for si in root.findall(_XL + "si"):
            parts = []
            for node in si.iter():
                if node.tag == _XL + "t":
                    parts.append(node.text or "")
            shared.append("".join(parts))
    except KeyError:
        pass
    except ET.ParseError:
        raise ValueError("这不是有效的 .xlsx 文件（sharedStrings 解析失败）")
    sheet_name = _xlsx_first_sheet_name(zf)
    try:
        raw = zf.read(sheet_name)
    except KeyError:
        raise ValueError("这不是有效的 .xlsx 文件（找不到工作表）")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        raise ValueError("这不是有效的 .xlsx 文件（工作表解析失败）")
    grid = {}
    max_row = -1
    max_col = -1
    sheet_data = root.find(_XL + "sheetData")
    if sheet_data is not None:
        for row_el in sheet_data.findall(_XL + "row"):
            for cell in row_el.findall(_XL + "c"):
                ref = cell.get("r") or ""
                col, row = _split_cell_ref(ref)
                ctype = cell.get("t")
                value = ""
                if ctype == "s":
                    v_el = cell.find(_XL + "v")
                    if v_el is not None and v_el.text is not None:
                        try:
                            value = shared[int(v_el.text)]
                        except (ValueError, IndexError):
                            value = ""
                elif ctype == "inlineStr":
                    is_el = cell.find(_XL + "is")
                    if is_el is not None:
                        value = "".join(
                            t.text or "" for t in is_el.iter()
                            if t.tag == _XL + "t")
                elif ctype == "b":
                    v_el = cell.find(_XL + "v")
                    value = ("TRUE" if v_el is not None
                             and v_el.text == "1" else "FALSE")
                else:
                    v_el = cell.find(_XL + "v")
                    if v_el is not None and v_el.text is not None:
                        value = v_el.text
                grid[(row, col)] = value
                max_row = max(max_row, row)
                max_col = max(max_col, col)
    if max_row < 0:
        raise ValueError("这张表是空的，没有可导入的内容")
    rows = []
    for row in range(max_row + 1):
        rows.append([grid.get((row, col), "")
                     for col in range(max_col + 1)])
    # 末尾全空行去掉；行内末尾空单元格保留（表格对齐用）。
    while rows and not any(c.strip() for c in rows[-1]):
        rows.pop()
    if not rows:
        raise ValueError("这张表是空的，没有可导入的内容")
    return rows_to_md_table(rows)


def text_to_xlsx(text):
    """Build minimal valid .xlsx bytes from text.

    If the text starts with a Markdown table, that table is
    exported; otherwise every line becomes one row in column A.
    (Only a leading table counts: a note with intro text plus a
    table must not silently lose the intro on export.)
    Contains every part readers require: [Content_Types].xml,
    _rels/.rels, xl/workbook.xml, xl/_rels/workbook.xml.rels,
    xl/worksheets/sheet1.xml, xl/sharedStrings.xml, xl/styles.xml.
    """
    lines = [ln for ln in (text or "").split("\n") if ln.strip()]
    is_table = (len(lines) >= 2
                and lines[0].strip().startswith("|")
                and _MD_SEP_RE.match(lines[1].strip())
                and "---" in lines[1])
    rows = parse_md_table(text) if is_table else None
    if rows is None:
        rows = [[line] for line in (text or "").split("\n")]
    shared = []
    shared_index = {}
    for row in rows:
        for cell in row:
            if cell not in shared_index:
                shared_index[cell] = len(shared)
                shared.append(cell)
    sheet_rows = []
    for r, row in enumerate(rows, start=1):
        cells = []
        for c, cell in enumerate(row):
            col_letters = ""
            num = c + 1
            while num:
                num, rem = divmod(num - 1, 26)
                col_letters = chr(ord("A") + rem) + col_letters
            cells.append(
                '<c r="%s%d" t="s"><v>%d</v></c>'
                % (col_letters, r, shared_index[cell]))
        sheet_rows.append("<row r=\"%d\">%s</row>" % (r, "".join(cells)))
    width = max(len(row) for row in rows)
    last_col = ""
    num = width
    while num:
        num, rem = divmod(num - 1, 26)
        last_col = chr(ord("A") + rem) + last_col
    sheet = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<worksheet xmlns="%s">'
        '<dimension ref="A1:%s%d"/>'
        '<sheetViews><sheetView workbookViewId="0"/></sheetViews>'
        '<sheetFormatPr defaultRowHeight="15"/>'
        '<sheetData>%s</sheetData></worksheet>'
        % (_XL_NS, last_col, len(rows), "".join(sheet_rows)))
    shared_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<sst xmlns="%s" count="%d" uniqueCount="%d">%s</sst>'
        % (_XL_NS, sum(len(row) for row in rows), len(shared),
           "".join("<si><t xml:space=\"preserve\">%s</t></si>"
                   % _xml_escape(s) for s in shared)))
    workbook = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<workbook xmlns="%s" xmlns:r="%s">'
        '<sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/>'
        '</sheets></workbook>' % (_XL_NS, _XL_R))
    workbook_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/'
        '2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/'
        'officeDocument/2006/relationships/worksheet" '
        'Target="worksheets/sheet1.xml"/>'
        '</Relationships>')
    styles = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<styleSheet xmlns="%s">'
        '<fonts count="1"><font/></fonts>'
        '<fills count="1"><fill><patternFill patternType="none"/>'
        '</fill></fills>'
        '<borders count="1"><border/></borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" '
        'borderId="0"/></cellStyleXfs>'
        '<cellXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" '
        'borderId="0" xfId="0"/></cellXfs>'
        '<cellStyles count="1"><cellStyle name="Normal" xfId="0" '
        'builtinId="0"/></cellStyles></styleSheet>' % _XL_NS)
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/'
        'content-types">'
        '<Default Extension="rels" ContentType="application/vnd.'
        'openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType='
        '"application/vnd.openxmlformats-officedocument.'
        'spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType='
        '"application/vnd.openxmlformats-officedocument.'
        'spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/sharedStrings.xml" ContentType='
        '"application/vnd.openxmlformats-officedocument.'
        'spreadsheetml.sharedStrings+xml"/>'
        '<Override PartName="/xl/styles.xml" ContentType='
        '"application/vnd.openxmlformats-officedocument.'
        'spreadsheetml.styles+xml"/>'
        '</Types>')
    rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/'
        '2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/'
        'officeDocument/2006/relationships/officeDocument" '
        'Target="xl/workbook.xml"/>'
        '</Relationships>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in (
                ("[Content_Types].xml", content_types),
                ("_rels/.rels", rels),
                ("xl/workbook.xml", workbook),
                ("xl/_rels/workbook.xml.rels", workbook_rels),
                ("xl/worksheets/sheet1.xml", sheet),
                ("xl/sharedStrings.xml", shared_xml),
                ("xl/styles.xml", styles)):
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            zf.writestr(info, content.encode("utf-8"))
    return buf.getvalue()


# --------------------------------------------------------------------------
# 导入：按后缀分发（.md/.txt 直存；.docx/.xlsx 转 .md 笔记）
# --------------------------------------------------------------------------

IMPORT_EXTS = {".md", ".txt", ".docx", ".xlsx"}


def import_file_bytes(filename, data):
    """Turn an uploaded file into (title, content, format).

    format is always "md" for the created note. Raises ValueError
    with a user-facing reason when the file cannot be imported.
    """
    ext = os.path.splitext(filename or "")[1].lower()
    stem = os.path.splitext(os.path.basename(filename or ""))[0].strip()
    if not stem:
        stem = "导入的笔记"
    if ext in (".md", ".txt"):
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            try:
                text = data.decode("gbk")
            except UnicodeDecodeError:
                text = data.decode("latin-1")
        return stem, text, "md" if ext == ".md" else "txt"
    if ext == ".docx":
        return stem, docx_to_text(data), "md"
    if ext == ".xlsx":
        return stem, xlsx_to_md(data), "md"
    raise ValueError("不支持导入这种文件，只支持 .md/.txt/.docx/.xlsx")


def parse_multipart(body, boundary):
    """Parse a multipart/form-data body.

    Returns a list of (name, filename, data). Raises ValueError on
    malformed input.
    """
    if not boundary:
        raise ValueError("上传请求缺少 boundary")
    parts = body.split(b"--" + boundary)
    out = []
    for part in parts:
        if part in (b"", b"--", b"--\r\n", b"\r\n"):
            continue
        if part.startswith(b"\r\n"):
            part = part[2:]
        if part.endswith(b"\r\n"):
            part = part[:-2]
        if part.endswith(b"--"):
            part = part[:-2]
        head, sep, data = part.partition(b"\r\n\r\n")
        if not sep:
            continue
        name = None
        filename = None
        for line in head.decode("utf-8", "ignore").split("\r\n"):
            if line.lower().startswith("content-disposition:"):
                for piece in line.split(";"):
                    piece = piece.strip()
                    if piece.startswith("name="):
                        name = piece[5:].strip('"')
                    elif piece.startswith("filename="):
                        filename = piece[9:].strip('"')
        if name is not None:
            out.append((name, filename, data))
    if not out:
        raise ValueError("上传请求里没有文件")
    return out


# --------------------------------------------------------------------------
# HTTP server
# --------------------------------------------------------------------------

STATIC_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript",
    ".css": "text/css",
    ".json": "application/json",
    ".webmanifest": "application/manifest+json",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
}
_ICON_RE = re.compile(r"^[A-Za-z0-9._-]+\.png$")
_NOTE_ID_RE = re.compile(r"^[0-9a-f]{16}$")
EXPORT_TYPES = {
    "md": "text/markdown; charset=utf-8",
    "txt": "text/plain; charset=utf-8",
    "docx": "application/vnd.openxmlformats-officedocument."
            "wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument."
            "spreadsheetml.sheet",
}


def _safe_join(root, *parts):
    """Join parts under root; returns None when the result escapes."""
    path = os.path.join(root, *parts)
    path = os.path.normpath(path)
    if os.path.commonpath([root, path]) != root:
        return None
    return path


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # noqa: D102 - silence access log
        pass

    # -- helpers ---------------------------------------------------------
    def _read_body(self, limit):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > limit:
            raise ValueError("请求体过大或为空")
        return self.rfile.read(length)

    def _read_json(self, limit=MAX_JSON_BODY):
        try:
            raw = self._read_body(limit)
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise ValueError("请求不是有效的 JSON：%s" % exc)
        if not isinstance(data, dict):
            raise ValueError("请求 JSON 必须是一个对象")
        return data

    def _serve_static(self, rel_path, content_type=None):
        path = _safe_join(STATIC_DIR, *rel_path.split("/"))
        if not path or not os.path.isfile(path):
            self.send_error(404, "Not found")
            return
        ext = os.path.splitext(path)[1].lower()
        ctype = content_type or STATIC_TYPES.get(ext,
                                                 "application/octet-stream")
        send_file_range(self, path, ctype)

    # -- auth ----------------------------------------------------------
    def _session_token(self):
        cookie = self.headers.get("Cookie") or ""
        for part in cookie.split(";"):
            part = part.strip()
            if part.startswith(SESSION_COOKIE + "="):
                return part[len(SESSION_COOKIE) + 1:]
        return None

    def _current_user(self):
        return validate_session(self._session_token())

    def _set_session_cookie(self, token):
        if token:
            return [("Set-Cookie",
                     "%s=%s; HttpOnly; Path=/; Max-Age=%d; SameSite=Lax"
                     % (SESSION_COOKIE, token, SESSION_TTL))]
        return [("Set-Cookie",
                 "%s=; HttpOnly; Path=/; Max-Age=0; SameSite=Lax"
                 % SESSION_COOKIE)]

    def _redirect(self, location):
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _redirect_login(self):
        nxt = urllib.parse.quote(self.path, safe="")
        self._redirect("/login?next=" + nxt)

    def _do_login(self):
        try:
            data = self._read_json()
        except ValueError as exc:
            send_json(self, {"ok": False, "error": str(exc)}, status=400)
            return
        username = data.get("username")
        password = data.get("password")
        if (not isinstance(username, str) or not username.strip()
                or not isinstance(password, str) or not password):
            send_json(self, {"ok": False, "error": "请输入账号和密码"},
                      status=400)
            return
        username = username.strip()
        if not verify_login(username, password):
            send_json(self, {"ok": False, "error": "账号或密码错误"},
                      status=401)
            return
        token = create_session(username)
        send_json(self, {"ok": True, "username": username},
                  extra_headers=self._set_session_cookie(token))

    def _do_logout(self):
        destroy_session(self._session_token())
        send_json(self, {"ok": True},
                  extra_headers=self._set_session_cookie(None))

    def _do_change_password(self, user):
        try:
            data = self._read_json()
        except ValueError as exc:
            send_json(self, {"ok": False, "error": str(exc)}, status=400)
            return
        current = data.get("current_password")
        new_username = data.get("new_username")
        new_password = data.get("new_password")
        if (not isinstance(current, str)
                or not isinstance(new_password, str)):
            send_json(self, {"ok": False, "error": "参数无效"}, status=400)
            return
        if not verify_login(user, current):
            send_json(self, {"ok": False, "error": "当前密码不对"},
                      status=401)
            return
        if not new_password:
            send_json(self, {"ok": False, "error": "新密码不能为空"},
                      status=400)
            return
        username = (new_username.strip()
                    if isinstance(new_username, str)
                    and new_username.strip() else user)
        set_auth(username, new_password)
        # 只保留当前会话，其它设备/浏览器要重新登录。
        destroy_other_sessions(self._session_token())
        send_json(self, {"ok": True, "username": username})

    # -- routing ---------------------------------------------------------
    def do_GET(self):
        self._dispatch()

    def do_HEAD(self):
        self._dispatch()

    def do_POST(self):
        self._dispatch()

    def _dispatch(self):
        try:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            if self.command == "POST":
                self._handle_post(path)
            else:
                self._handle_get(path)
        except BrokenPipeError:
            pass
        except Exception as exc:  # noqa: BLE001 - never crash a request
            sys.stderr.write("cola-memo: request %s %s failed: %r\n"
                             % (self.command, self.path, exc))
            try:
                send_json(self, {"ok": False, "error": str(exc)},
                          status=500)
            except Exception:  # noqa: BLE001 - client already gone
                pass

    def _handle_get(self, path):
        # 公开路径：登录页与静态资源（登录页要加载样式）。
        if path == "/login":
            if self._current_user():
                self._redirect("/")
                return
            self._serve_static("login.html")
            return
        if path.startswith("/static/"):
            self._serve_static(path[len("/static/"):])
            return
        if path.startswith("/icons/"):
            name = path[len("/icons/"):]
            if not _ICON_RE.match(name):
                self.send_error(404, "Not found")
                return
            self._serve_static("icons/" + name, "image/png")
            return
        if path == "/manifest.json":
            self._serve_static("manifest.webmanifest",
                               "application/manifest+json")
            return
        if path == "/sw.js":
            self.send_response(200)
            self.send_header("Content-Type", "application/javascript")
            self.send_header("Service-Worker-Allowed", "/")
            with open(os.path.join(STATIC_DIR, "sw.js"), "rb") as fh:
                data = fh.read()
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)
            return
        # 其余页面与接口一律鉴权：页面跳登录页，接口回 401。
        if self._current_user() is None:
            if path in ("/", "/edit"):
                self._redirect_login()
            else:
                send_json(self, {"ok": False, "error": "请先登录"},
                          status=401)
            return
        if path == "/":
            self._serve_static("index.html")
        elif path == "/edit":
            self._serve_static("editor.html")
        elif path == "/api/version":
            send_json(self, {"version": VERSION, "app": APPNAME})
        elif path == "/api/notes":
            qs = urllib.parse.parse_qs(
                urllib.parse.urlparse(self.path).query)
            notes, error = list_notes(qs.get("q", [""])[0])
            folder, _err = notes_dir()
            send_json(self, {
                "notes": notes,
                "folder": folder or "",
                "count": len(notes),
                "error": error,
            })
        elif path.startswith("/api/notes/"):
            note_id = path[len("/api/notes/"):]
            self._serve_note(note_id)
        elif path == "/api/trash":
            items, error = list_trash()
            send_json(self, {"trash": items, "error": error})
        elif path == "/api/settings":
            ok, error, writable = folder_status()
            send_json(self, {
                "notes_folder": get_config_copy().get("notes_folder") or "",
                "save_as_folder":
                    get_config_copy().get("save_as_folder") or "",
                "default_folder": DEFAULT_NOTES_DIR,
                "readable": ok,
                "writable": writable,
                "error": error,
            })
        elif path == "/api/browse":
            qs = urllib.parse.parse_qs(
                urllib.parse.urlparse(self.path).query)
            send_json(self, browse_dirs(qs.get("path", [""])[0]))
        elif path.startswith("/api/export/"):
            self._serve_export(path)
        else:
            self.send_error(404, "Not found")

    def _handle_post(self, path):
        # 登录/退出不需事先登录；其余接口一律鉴权。
        if path == "/api/login":
            self._do_login()
            return
        if path == "/api/logout":
            self._do_logout()
            return
        user = self._current_user()
        if user is None:
            send_json(self, {"ok": False, "error": "请先登录"}, status=401)
            return
        if path == "/api/change-password":
            self._do_change_password(user)
            return
        if path == "/api/notes":
            self._do_create_note()
            return
        if path == "/api/import":
            self._do_import()
            return
        if path == "/api/settings":
            self._do_settings()
            return
        if path == "/api/trash/empty":
            error = empty_trash()
            send_json(self, {"ok": not error, "error": error})
            return
        if path.startswith("/api/notes/"):
            rest = path[len("/api/notes/"):]
            parts = [p for p in rest.split("/") if p != ""]
            if len(parts) == 2 and _NOTE_ID_RE.match(parts[0]):
                note_id, action = parts
                if action == "save":
                    self._do_save_note(note_id)
                elif action == "save-as":
                    self._do_save_as_note(note_id)
                elif action == "rename":
                    self._do_rename_note(note_id)
                elif action == "pin":
                    self._do_pin_note(note_id)
                elif action == "delete":
                    trash_id, error = delete_note(note_id)
                    send_json(self, {"ok": not error, "error": error,
                                     "trash_id": trash_id})
                else:
                    self.send_error(404, "Not found")
                return
            self.send_error(404, "Not found")
            return
        if path.startswith("/api/trash/"):
            rest = path[len("/api/trash/"):]
            parts = [p for p in rest.split("/") if p != ""]
            if len(parts) == 2 and _NOTE_ID_RE.match(parts[0]) \
                    and parts[1] == "restore":
                note_id, error = restore_note(parts[0])
                send_json(self, {"ok": not error, "error": error,
                                 "id": note_id})
                return
            self.send_error(404, "Not found")
            return
        self.send_error(404, "Not found")

    # -- notes -----------------------------------------------------------
    def _serve_note(self, note_id):
        if not _NOTE_ID_RE.match(note_id or ""):
            send_json(self, {"ok": False, "error": "找不到这条笔记"},
                      status=404)
            return
        full, title, fmt = find_note(note_id)
        if not full:
            send_json(self, {"ok": False, "error": "找不到这条笔记"},
                      status=404)
            return
        try:
            content = _read_text_file(full)
        except OSError as exc:
            send_json(self, {"ok": False, "error": "打不开这条笔记：%s"
                             % exc}, status=500)
            return
        meta = get_meta_copy()
        send_json(self, {
            "id": note_id, "title": title, "format": fmt,
            "content": content,
            "pinned": bool((meta.get("pinned") or {}).get(note_id)),
            "mtime": _fmt_time(os.path.getmtime(full)),
        })

    def _serve_export(self, path):
        # /api/export/<id>?format=md|txt|docx|xlsx
        rest = path[len("/api/export/"):]
        note_id = rest.split("/")[0].split("?")[0]
        qs = urllib.parse.parse_qs(
            urllib.parse.urlparse(self.path).query)
        fmt = (qs.get("format", ["md"])[0] or "md").lower()
        if fmt not in EXPORT_TYPES:
            send_json(self, {"ok": False, "error": "不支持导出这种格式"},
                      status=400)
            return
        if not _NOTE_ID_RE.match(note_id or ""):
            send_json(self, {"ok": False, "error": "找不到这条笔记"},
                      status=404)
            return
        full, title, note_fmt = find_note(note_id)
        if not full:
            send_json(self, {"ok": False, "error": "找不到这条笔记"},
                      status=404)
            return
        try:
            content = _read_text_file(full)
        except OSError as exc:
            send_json(self, {"ok": False, "error": "打不开这条笔记：%s"
                             % exc}, status=500)
            return
        if fmt == "docx":
            data = text_to_docx(content)
        elif fmt == "xlsx":
            data = text_to_xlsx(content)
        else:
            data = content.encode("utf-8")
        filename = "%s.%s" % (title, fmt)
        quoted = urllib.parse.quote(filename.encode("utf-8"))
        send_bytes(self, data, EXPORT_TYPES[fmt], extra_headers=[
            ("Content-Disposition",
             "attachment; filename*=UTF-8''%s" % quoted),
        ])

    def _do_create_note(self):
        try:
            data = self._read_json()
        except ValueError as exc:
            send_json(self, {"ok": False, "error": str(exc)}, status=400)
            return
        title = data.get("title") or ""
        fmt = (data.get("format") or "md").lower()
        note_id, error = create_note(title, fmt)
        send_json(self, {"ok": not error, "error": error, "id": note_id})

    def _do_save_note(self, note_id):
        try:
            data = self._read_json()
        except ValueError as exc:
            send_json(self, {"ok": False, "error": str(exc)}, status=400)
            return
        error = save_note_content(note_id, data.get("content"))
        send_json(self, {"ok": not error, "error": error})

    def _do_save_as_note(self, note_id):
        try:
            data = self._read_json()
        except ValueError as exc:
            send_json(self, {"ok": False, "error": str(exc)}, status=400)
            return
        result, error, exists = save_note_as(
            note_id, data.get("folder"), data.get("name"),
            data.get("content"), bool(data.get("overwrite")))
        if error:
            send_json(self, {"ok": False, "error": error,
                             "exists": exists})
            return
        send_json(self, {"ok": True, "path": result["path"],
                         "in_library": result["in_library"],
                         "id": result["id"]})

    def _do_rename_note(self, note_id):
        try:
            data = self._read_json()
        except ValueError as exc:
            send_json(self, {"ok": False, "error": str(exc)}, status=400)
            return
        new_id, error = rename_note(note_id, data.get("title") or "")
        send_json(self, {"ok": not error, "error": error, "id": new_id})

    def _do_pin_note(self, note_id):
        try:
            data = self._read_json()
        except ValueError as exc:
            send_json(self, {"ok": False, "error": str(exc)}, status=400)
            return
        error = set_pinned(note_id, bool(data.get("pinned")))
        send_json(self, {"ok": not error, "error": error})

    def _do_settings(self):
        try:
            data = self._read_json()
        except ValueError as exc:
            send_json(self, {"ok": False, "error": str(exc)}, status=400)
            return
        folder = (data.get("notes_folder") or "").strip()
        canonical, verr = validate_notes_folder(folder)
        if verr:
            send_json(self, {"ok": False, "error": verr}, status=400)
            return
        # 另存为默认文件夹：不传保持原值；传了（含空）先校验再保存，
        # 空表示不设置，填了必须是已存在的 /vol* 文件夹。
        if "save_as_folder" in data:
            save_as = (data.get("save_as_folder") or "").strip()
            save_as_canonical, verr2 = validate_notes_folder(save_as)
            if verr2:
                send_json(self, {"ok": False, "error": verr2}, status=400)
                return
        else:
            save_as_canonical = get_config_copy().get("save_as_folder") or ""
        with _config_lock:
            _config["notes_folder"] = canonical
            _config["save_as_folder"] = save_as_canonical
        save_config()
        ok, status_error, writable = folder_status()
        send_json(self, {"ok": True, "readable": ok,
                         "writable": writable, "error": status_error})

    def _do_import(self):
        content_type = self.headers.get("Content-Type") or ""
        match = re.search(r"boundary=([^;]+)", content_type)
        if not match:
            send_json(self, {"ok": False, "error": "上传请求格式不对"},
                      status=400)
            return
        boundary = match.group(1).strip().strip('"').encode("ascii")
        try:
            body = self._read_body(MAX_UPLOAD_BODY)
            parts = parse_multipart(body, boundary)
        except ValueError as exc:
            send_json(self, {"ok": False, "error": str(exc)}, status=400)
            return
        file_part = None
        for name, filename, data in parts:
            if name == "file" and filename:
                file_part = (filename, data)
                break
        if file_part is None:
            send_json(self, {"ok": False, "error": "请选择要导入的文件"},
                      status=400)
            return
        filename, data = file_part
        try:
            title, content, fmt = import_file_bytes(filename, data)
        except ValueError as exc:
            send_json(self, {"ok": False, "error": str(exc)}, status=400)
            return
        note_id, error = create_note(title, fmt)
        if error:
            send_json(self, {"ok": False, "error": error}, status=500)
            return
        error = save_note_content(note_id, content)
        if error:
            send_json(self, {"ok": False, "error": error}, status=500)
            return
        send_json(self, {"ok": True, "id": note_id, "title": title})


# --------------------------------------------------------------------------
# File serving with HTTP Range
# --------------------------------------------------------------------------

_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")


def send_file_range(handler, path, content_type):
    """Serve path honoring a single Range request. 200 / 206 / 416."""
    try:
        size = os.path.getsize(path)
    except OSError:
        handler.send_error(404, "File not found")
        return
    range_hdr = (handler.headers.get("Range") or "").strip()
    start, end, status = 0, size - 1, 200
    if range_hdr:
        match = _RANGE_RE.match(range_hdr)
        if match:
            first, last = match.group(1), match.group(2)
            if first == "" and last != "":
                # Suffix range: last N bytes.
                start = max(0, size - int(last))
            elif first != "":
                start = int(first)
                end = int(last) if last != "" else size - 1
                if end >= size:
                    # RFC 7233: over-long end clamps to the last byte;
                    # only a start past EOF (or end < start) is 416.
                    end = size - 1
            if start >= size or end < start:
                handler.send_response(416)
                handler.send_header("Content-Range",
                                    "bytes */%d" % size)
                handler.send_header("Accept-Ranges", "bytes")
                handler.end_headers()
                return
            status = 206
    length = end - start + 1
    handler.send_response(status)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Accept-Ranges", "bytes")
    handler.send_header("Content-Length", str(length))
    if status == 206:
        handler.send_header("Content-Range",
                            "bytes %d-%d/%d" % (start, end, size))
    handler.end_headers()
    if handler.command == "HEAD":
        return
    with open(path, "rb") as fh:
        fh.seek(start)
        remaining = length
        while remaining > 0:
            chunk = fh.read(min(65536, remaining))
            if not chunk:
                break
            try:
                handler.wfile.write(chunk)
            except (BrokenPipeError, ConnectionResetError):
                break
            remaining -= len(chunk)


def send_bytes(handler, data, content_type, status=200,
               extra_headers=None):
    handler.send_response(status)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Content-Length", str(len(data)))
    for key, value in (extra_headers or []):
        handler.send_header(key, value)
    handler.end_headers()
    if handler.command != "HEAD":
        handler.wfile.write(data)


def send_json(handler, obj, status=200, extra_headers=None):
    data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    send_bytes(handler, data, "application/json; charset=utf-8",
               status, extra_headers)


def send_text(handler, text, content_type="text/html; charset=utf-8",
              status=200):
    send_bytes(handler, text.encode("utf-8"), content_type, status)


def main():
    os.makedirs(DATA_DIR, exist_ok=True)
    os.makedirs(DEFAULT_NOTES_DIR, exist_ok=True)
    load_config()
    load_meta()
    load_sessions()
    port = resolve_port()
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    server.daemon_threads = True
    cfg = get_config_copy()
    print("cola-memo %s listening on 0.0.0.0:%d data=%s notes=%s"
          % (VERSION, port, DATA_DIR,
             cfg.get("notes_folder") or "(默认)"), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
