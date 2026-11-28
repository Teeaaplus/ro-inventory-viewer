#!/usr/bin/env python3
"""RO 唯讀帳號登入與 API 請求介面（僅使用 Python 標準函式庫＋curl）。

安全設計：
- 嚴格唯讀防線：除 POST /api/auth/login 外，禁止任何非 GET 請求。
- 密碼由 passwords.json 讀取，透過 curl --data @- 從 stdin 傳入，不出現在命令列或 log。
- Cookie 檔存於 cookies/ck_<帳號>（含特殊字元時附雜湊避免碰撞），建檔即設 0600 權限（macOS/Linux）。
- 內建 login guard：每次執行每個帳號最多 POST /api/auth/login 一次，失敗不重試。
- 內建風控急停（StopRun）：遇到 HTTP 403/429/451、非 JSON 擋頁、或封鎖／驗證／頻率限制字樣立刻中止。
"""
import base64
import ctypes
import hashlib
import json
import os
import re
import subprocess

if os.name == 'nt':
    from ctypes import wintypes

BASE_URL = os.environ.get('RO_BASE_URL', 'https://ro-idle.app')
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PASS_FILE = os.environ.get('RO_PASS_FILE', os.path.join(ROOT, 'passwords.json'))
COOKIE_DIR = os.environ.get('RO_COOKIE_DIR', os.path.join(ROOT, 'cookies'))
DPAPI_PREFIX = 'dpapi:'

# 精準比對風控／封鎖／頻率限制／驗證字樣（避免誤中「背包容量限制」「裝備上鎖」等一般訊息）
STOP_RE = re.compile(
    r'\bban(ned)?\b|\bblocked\b|\bip.?block|suspend(ed)?|forbidden|captcha|turnstile|challenge|'
    r'rate.?limit|too.?many|throttl|account.?restrict|login.?restrict|account.?locked|'
    r'violation|abuse|cheat|bot.?detect|cloudflare|access denied|human.?verif|'
    r'封號|封鎖|帳號封|永久封|停權|違規|驗證碼|人機驗證|異常登入|登入限制|頻率限制|請求限制|速率限制|鎖帳|鎖定帳號|帳號鎖|請求過於頻繁|過於頻繁|操作過快',
    re.I,
)

_SAFE_ACC_RE = re.compile(r'^[A-Za-z0-9_-]+$')
_HTTP_MARKER_RE = re.compile(r'\r?\n__HTTP__(\d+)\s*$')
_LOGIN_TRIED = set()


class StopRun(Exception):
    """疑似風控／封鎖／頻率限制／驗證擋頁，必須立刻停止整輪同步。"""


class AccountFail(Exception):
    """單一帳號失敗（例如帳密錯誤或連線異常），跳過該帳且不重試登入。"""

    def __init__(self, msg, fatal=False):
        super().__init__(msg)
        self.fatal = fatal


def dpapi_supported():
    """在 Windows 上檢查系統原生 DPAPI（CryptProtectData）是否可用。"""
    if os.name != 'nt':
        return False
    return _CRYPT32 is not None and _KERNEL32 is not None


if os.name == 'nt':
    class _DATA_BLOB(ctypes.Structure):
        _fields_ = [
            ('cbData', wintypes.DWORD),
            ('pbData', ctypes.POINTER(ctypes.c_char)),
        ]

    try:
        _CRYPT32 = ctypes.windll.crypt32
        _KERNEL32 = ctypes.windll.kernel32
        _CRYPT32.CryptProtectData.argtypes = [
            ctypes.POINTER(_DATA_BLOB), wintypes.LPCWSTR, ctypes.POINTER(_DATA_BLOB),
            ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_DATA_BLOB),
        ]
        _CRYPT32.CryptProtectData.restype = wintypes.BOOL
        _CRYPT32.CryptUnprotectData.argtypes = [
            ctypes.POINTER(_DATA_BLOB), ctypes.c_void_p, ctypes.POINTER(_DATA_BLOB),
            ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_DATA_BLOB),
        ]
        _CRYPT32.CryptUnprotectData.restype = wintypes.BOOL
        _KERNEL32.LocalFree.argtypes = [wintypes.HLOCAL]
        _KERNEL32.LocalFree.restype = wintypes.HLOCAL
    except Exception:
        _CRYPT32 = None
        _KERNEL32 = None


def protect_password(plain_text):
    """在 Windows 以目前使用者的 DPAPI 加密密碼；macOS/Linux 維持 0600 檔案權限保護。"""
    s = str(plain_text or '')
    if not s or s.startswith(DPAPI_PREFIX) or not dpapi_supported():
        return s
    raw = s.encode('utf-8')
    buf = ctypes.create_string_buffer(raw, len(raw))
    blob_in = _DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    blob_out = _DATA_BLOB()
    # CRYPTPROTECT_UI_FORBIDDEN = 0x1
    ok = _CRYPT32.CryptProtectData(
        ctypes.byref(blob_in), None, None, None, None, 0x1, ctypes.byref(blob_out)
    )
    if not ok:
        raise RuntimeError('Windows DPAPI 加密失敗')
    try:
        cipher = ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        _KERNEL32.LocalFree(blob_out.pbData)
    return DPAPI_PREFIX + base64.b64encode(cipher).decode('ascii')


def unprotect_password(stored_val):
    """解密 Windows DPAPI 密文；向下相容既有的明文密碼。"""
    if not isinstance(stored_val, str) or not stored_val:
        return ''
    if not stored_val.startswith(DPAPI_PREFIX):
        return stored_val
    if not dpapi_supported():
        raise RuntimeError('此密碼檔為 Windows DPAPI 加密格式，無法在非 Windows 系統解密，請重新輸入密碼')
    try:
        cipher = base64.b64decode(stored_val[len(DPAPI_PREFIX):].encode('ascii'), validate=True)
    except Exception:
        raise RuntimeError('本機密碼密文格式損壞，請在「帳號設定」重新儲存密碼')
    if not cipher:
        raise RuntimeError('本機密碼密文為空，請在「帳號設定」重新儲存密碼')
    buf = ctypes.create_string_buffer(cipher, len(cipher))
    blob_in = _DATA_BLOB(len(cipher), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    blob_out = _DATA_BLOB()
    ok = _CRYPT32.CryptUnprotectData(
        ctypes.byref(blob_in), None, None, None, None, 0x1, ctypes.byref(blob_out)
    )
    if not ok:
        raise RuntimeError('無法解密本機密碼（可能已更換電腦或 Windows 帳號），請在「帳號設定」重新儲存密碼')
    try:
        plain = ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        _KERNEL32.LocalFree(blob_out.pbData)
    return plain.decode('utf-8')


def protect_password_dict(pw_cfg):
    """在 Windows 上平滑將 passwords.json 內既有明文密碼升級為 DPAPI 密文。"""
    if not isinstance(pw_cfg, dict) or not dpapi_supported():
        return dict(pw_cfg) if isinstance(pw_cfg, dict) else {}
    out = {}
    for k, v in pw_cfg.items():
        if k == '_說明' or not isinstance(v, str) or not v:
            out[k] = v
        else:
            out[k] = protect_password(v)
    return out


def _get_password(acc):
    if not os.path.isfile(PASS_FILE):
        raise FileNotFoundError(
            f'找不到密碼檔：{PASS_FILE}（請複製 data/passwords.example.json 為 passwords.json）'
        )
    with open(PASS_FILE, encoding='utf-8') as f:
        data = json.load(f)
    pw = data.get(acc) or data.get('_default')
    if not pw:
        raise KeyError(f'passwords.json 中找不到帳號 {acc} 的密碼，且未設定 _default')
    try:
        return unprotect_password(pw)
    except RuntimeError as e:
        raise AccountFail(str(e), fatal=True) from e


def _cookie_path(acc, create_dir=True):
    if create_dir:
        os.makedirs(COOKIE_DIR, exist_ok=True)
    raw = str(acc)
    if _SAFE_ACC_RE.match(raw):
        return os.path.join(COOKIE_DIR, f'ck_{raw}')
    safe = ''.join(ch if ch.isalnum() or ch in ('_', '-') else '_' for ch in raw)
    digest = hashlib.sha256(raw.encode('utf-8')).hexdigest()[:8]
    return os.path.join(COOKIE_DIR, f'ck_{safe}_{digest}')


def delete_cookie(acc):
    """移除指定帳號的本機 cookie 檔（包含舊版未加雜湊檔名）。"""
    candidates = {_cookie_path(acc, create_dir=False)}
    legacy_safe = ''.join(ch if ch.isalnum() or ch in ('_', '-', '.') else '_' for ch in str(acc))
    candidates.add(os.path.join(COOKIE_DIR, f'ck_{legacy_safe}'))
    for path in candidates:
        try:
            if os.path.isfile(path):
                os.remove(path)
        except OSError:
            pass


def req_http(acc, method, path, body=None, timeout=60):
    """對 ro-idle.app 發送請求，回傳 (http_code, parsed_json_or_None, raw_head, curl_err)。"""
    method = str(method).upper()
    if method != 'GET' and path != '/api/auth/login':
        raise PermissionError(f'read-only guard: 不允許 {method} {path}')

    ck = _cookie_path(acc)
    cmd = [
        'curl', '-s', '-m', str(timeout),
        '-b', ck, '-c', ck,
        '-X', method,
        '-H', 'X-RO-Client: 1',
        '-H', 'Content-Type: application/json',
        '-w', '\n__HTTP__%{http_code}',
        BASE_URL + path,
    ]
    data = None
    if body is not None:
        cmd += ['--data', '@-']
        data = json.dumps(body)

    try:
        if not os.path.exists(ck):
            os.close(os.open(ck, os.O_CREAT | os.O_WRONLY, 0o600))
    except Exception:
        pass

    try:
        proc = subprocess.run(
            cmd, input=data, capture_output=True, text=True,
            encoding='utf-8', errors='replace', timeout=timeout + 10
        )
        out = proc.stdout or ''
        rc = getattr(proc, 'returncode', 0)
        err = (getattr(proc, 'stderr', '') or '').strip()
    except subprocess.TimeoutExpired:
        out, rc, err = '', 0, ''

    try:
        os.chmod(ck, 0o600)
    except Exception:
        pass

    m = _HTTP_MARKER_RE.search(out)
    code = int(m.group(1)) if m else 0
    raw = out[:m.start()] if m else out
    try:
        js = json.loads(raw) if raw.strip() else None
    except Exception:
        js = None
    curl_err = f'curl({rc}): {err[:200]}' if (rc != 0 and err and js is None) else ''
    return code, js, raw[:200], curl_err


def classify(code, js, raw, want=None):
    """判讀回應狀態：回傳 ok / unauth / fail；遇到疑似風控／封鎖直接 raise StopRun。"""
    txt = json.dumps(js, ensure_ascii=False) if js is not None else raw
    if code in (403, 429, 451):
        raise StopRun(f'HTTP {code}（疑似風控或頻率限制，已立即停止）{txt[:120]}')
    if js is None:
        if code == 0 or not raw.strip() or code >= 500:
            return 'fail'
        raise StopRun(f'非 JSON 回應（疑似擋頁／驗證）HTTP {code} {raw[:100]!r}')
    if isinstance(js, dict) and want and want in js:
        return 'ok'
    if isinstance(js, dict) and 'error' in js:
        e = json.dumps(js.get('error'), ensure_ascii=False)
        if 'UNAUTH' in e.upper() or code == 401:
            return 'unauth'
        if STOP_RE.search(e):
            raise StopRun(f'伺服器回傳疑似限制訊息：{e[:160]}')
        return 'fail'
    if code == 401:
        return 'unauth'
    if code == 0 or code < 300:
        return 'ok' if want is None else 'fail'
    return 'fail'


def extract_error(js, raw='', curl_err=''):
    if isinstance(js, dict):
        err = js.get('error')
        if isinstance(err, dict):
            return str(err.get('message') or err.get('code') or err)
        if err:
            return str(err)
        if js.get('message') and not js.get('ok'):
            return str(js.get('message'))
    if curl_err:
        return curl_err
    if raw and raw.strip():
        return raw.strip()[:120]
    return ''


def req(acc, method, path, body=None, timeout=60):
    """簡化請求介面：對 ro-idle.app 發送請求並回傳解析後的 dict/list。"""
    code, js, raw, curl_err = req_http(acc, method, path, body=body, timeout=timeout)
    if js is not None:
        return js
    if curl_err:
        return {'error': curl_err}
    if raw.strip():
        return {'raw': raw[:300]}
    return {}


def login_once(acc):
    """單次登入（受 login guard 保護，每次執行每帳號最多 1 次；風控直接 StopRun，失敗不重試）。"""
    if acc in _LOGIN_TRIED:
        raise AccountFail('本輪已登入過 1 次，依規則不再重複登入', fatal=True)
    _LOGIN_TRIED.add(acc)
    code, js, raw, curl_err = req_http(acc, 'POST', '/api/auth/login', {
        'username': acc,
        'password': _get_password(acc),
    })
    if code in (403, 429, 451):
        raise StopRun(f'登入回傳 HTTP {code}（疑似風控或頻率限制，已立即停止）')
    if js is None:
        if code == 0 or not raw.strip():
            raise AccountFail(f'登入無回應（{curl_err or "網路逾時"}）', fatal=True)
        raise StopRun(f'登入回傳非 JSON 頁面（疑似驗證擋頁）HTTP {code}')
    if isinstance(js, dict) and 'error' in js:
        e_json = json.dumps(js.get('error'), ensure_ascii=False)
        if STOP_RE.search(e_json):
            raise StopRun(f'登入回傳疑似限制訊息：{e_json[:160]}')
        raise AccountFail(f'登入失敗：{extract_error(js, raw, curl_err)}', fatal=True)
    if code >= 400:
        raise AccountFail(f'登入失敗（HTTP {code}）', fatal=True)
    return js


def login(acc, force=False):
    """便利包裝（內部仍走 classify 與 login_once，確保具備完整 StopRun 與單次登入保護）。"""
    if not force:
        code, js, raw, _ = req_http(acc, 'GET', '/api/characters')
        kind = classify(code, js, raw, want=None)
        if kind == 'ok' and ((isinstance(js, dict) and 'characters' in js) or isinstance(js, list)):
            return {'ok': True, 'reused': True}
    return login_once(acc)


def reset_login_guard():
    """重設本次執行的登入計數（僅供測試與新的一輪同步前使用）。"""
    _LOGIN_TRIED.clear()
