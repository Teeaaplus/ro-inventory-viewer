#!/usr/bin/env python3
"""RO 唯讀帳號登入與 API 請求介面（僅使用 Python 標準函式庫＋curl）。

安全設計：
- 密碼由 passwords.json 讀取，透過 curl --data @- 從 stdin 傳入，不出現在命令列。
- Cookie 檔存於 cookies/ck_<帳號>，建檔即設 0600 權限。
- 內建 login guard：每次執行每個帳號最多 POST /api/auth/login 一次，避免重複登入被鎖帳。
- 僅提供唯讀查詢用介面，不包含任何下單或寫入遊戲的指令。
"""
import json
import os
import subprocess

BASE_URL = os.environ.get('RO_BASE_URL', 'https://ro-idle.app')
ROOT = os.path.dirname(os.path.abspath(__file__))
PASS_FILE = os.environ.get('RO_PASS_FILE', os.path.join(ROOT, 'passwords.json'))
COOKIE_DIR = os.environ.get('RO_COOKIE_DIR', os.path.join(ROOT, 'cookies'))

_LOGIN_TRIED = set()


def _get_password(acc):
    if not os.path.isfile(PASS_FILE):
        raise FileNotFoundError(
            f'找不到密碼檔：{PASS_FILE}（請複製 passwords.example.json 為 passwords.json）'
        )
    with open(PASS_FILE, encoding='utf-8') as f:
        data = json.load(f)
    pw = data.get(acc) or data.get('_default')
    if not pw:
        raise KeyError(f'passwords.json 中找不到帳號 {acc} 的密碼，且未設定 _default')
    return pw


def _cookie_path(acc):
    os.makedirs(COOKIE_DIR, exist_ok=True)
    safe = ''.join(ch if ch.isalnum() or ch in ('_', '-', '.') else '_' for ch in str(acc))
    return os.path.join(COOKIE_DIR, f'ck_{safe}')


def req(acc, method, path, body=None, timeout=90):
    """對 ro-idle.app 發送請求，自動帶入該帳號的 cookie。"""
    ck = _cookie_path(acc)
    cmd = [
        'curl', '-s', '-m', str(timeout),
        '-b', ck, '-c', ck,
        '-X', method,
        '-H', 'X-RO-Client: 1',
        '-H', 'Content-Type: application/json',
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
        out = proc.stdout
        rc = getattr(proc, 'returncode', 0)
        err = (getattr(proc, 'stderr', '') or '').strip()
    except subprocess.TimeoutExpired:
        out, rc, err = '', 0, ''

    try:
        os.chmod(ck, 0o600)
    except Exception:
        pass

    try:
        if out.strip():
            return json.loads(out)
        if rc != 0 and err:
            return {'error': f'curl({rc}): {err[:200]}'}
        return {}
    except Exception:
        return {'raw': out[:300]}


def login(acc, force=False):
    """檢查既有 session；若已失效則登入一次（同一次執行內受 login guard 保護）。"""
    if not force:
        r = req(acc, 'GET', '/api/characters')
        if (isinstance(r, dict) and 'characters' in r) or isinstance(r, list):
            return {'ok': True, 'reused': True}
    if acc in _LOGIN_TRIED:
        return {'ok': False, 'error': 'login_guard_blocked'}
    _LOGIN_TRIED.add(acc)
    return req(acc, 'POST', '/api/auth/login', {
        'username': acc,
        'password': _get_password(acc),
    })


def reset_login_guard():
    """重設本次執行的登入計數（僅供測試使用）。"""
    _LOGIN_TRIED.clear()
