#!/usr/bin/env python3
"""RO 庫存檢視器本機伺服器（純 Python 標準函式庫，免 pip install）。

安全設計：
- 僅綁定 127.0.0.1（本機回環，外部網路無法連線）。
- 每次啟動產生隨機 CSRF Token，所有寫入與同步 POST 請求皆須驗證 X-CSRF-Token。
- /api/accounts 永不回傳密碼明文，只回傳是否已設定密碼（hasPassword）。
- 帳號與密碼僅存於使用者本機目錄，已列於 .gitignore。
"""
import collections
import datetime
import http.server
import json
import os
import platform
import secrets
import socketserver
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser

SRC_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(SRC_DIR)
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import login as auth
import sync_inventory as sync_mod

HOST = '127.0.0.1'
DEFAULT_PORT = int(os.environ.get('RO_VIEWER_PORT', '8765'))
CSRF_TOKEN = secrets.token_hex(16)

_SYNC_LOCK = threading.Lock()
_SYNC_STOP = threading.Event()
ITEM_REFRESH_COOLDOWN_SEC = 60.0
_LAST_ITEM_REFRESH_TS = 0.0
_SYNC_STATE = {
    'running': False,
    'message': '尚未同步',
    'done': 0,
    'total': 0,
    'error': '',
    'updatedAt': '',
}
_RECENT_EVENTS = collections.deque(maxlen=8)
_CURL_VER_CACHE = [None]


def _record_event(msg):
    ts = datetime.datetime.now().strftime('%H:%M:%S')
    with _SYNC_LOCK:
        _RECENT_EVENTS.append(f'{ts} {msg}')


def _get_curl_version():
    if _CURL_VER_CACHE[0] is not None:
        return _CURL_VER_CACHE[0]
    try:
        r = subprocess.run(
            ['curl', '--version'], capture_output=True, text=True,
            encoding='utf-8', errors='replace', timeout=3,
        )
        first = (r.stdout or '').splitlines()[0].strip() if r.returncode == 0 and r.stdout else ''
        ver = ' '.join(first.split()[:2]) if first else '無法取得版本'
    except FileNotFoundError:
        ver = '未找到 curl'
    except Exception:
        ver = '偵測失敗'
    _CURL_VER_CACHE[0] = ver
    return ver


def _read_json(path, default):
    if not os.path.isfile(path):
        return default
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return default


def _write_json(path, obj, mode=None):
    tmp = path + '.tmp'
    text = json.dumps(obj, ensure_ascii=False, indent=2)
    if mode is not None and os.name != 'nt':
        fd = os.open(tmp, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, mode)
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            f.write(text)
    else:
        with open(tmp, 'w', encoding='utf-8') as f:
            f.write(text)
    if mode is not None:
        try:
            os.chmod(tmp, mode)
        except Exception:
            pass
    os.replace(tmp, path)


def _get_diagnostics():
    acc_cfg = _read_json(sync_mod.ACCOUNTS_FILE, {'accounts': {}, 'labels': {}})
    accounts = acc_cfg.get('accounts') if isinstance(acc_cfg.get('accounts'), dict) else {}
    labels = acc_cfg.get('labels') if isinstance(acc_cfg.get('labels'), dict) else {}
    pw_cfg = _read_json(auth.PASS_FILE, {})
    if not isinstance(pw_cfg, dict):
        pw_cfg = {}

    acct_ids = list(accounts.keys())
    label_vals = [v for v in labels.values() if isinstance(v, str) and v.strip()]
    has_default_pw = bool(pw_cfg.get('_default'))
    pw_configured = sum(1 for aid in acct_ids if bool(pw_cfg.get(aid)) or has_default_pw)
    dpapi_cnt = 0
    plain_cnt = 0
    for k, v in pw_cfg.items():
        if k == '_說明' or not isinstance(v, str) or not v:
            continue
        if v.startswith(auth.DPAPI_PREFIX):
            dpapi_cnt += 1
        else:
            plain_cnt += 1

    cookie_cnt = 0
    if os.path.isdir(auth.COOKIE_DIR):
        try:
            cookie_cnt = sum(1 for fn in os.listdir(auth.COOKIE_DIR) if fn.startswith('ck_'))
        except OSError:
            cookie_cnt = 0

    builtin_names = sync_mod._read_names_file(sync_mod.ITEM_NAMES_FILE)
    cache_raw = _read_json(sync_mod.ITEM_CACHE_FILE, {})
    cache_items = cache_raw.get('items') if isinstance(cache_raw, dict) and isinstance(cache_raw.get('items'), dict) else {}
    cache_updated_at = str(cache_raw.get('updatedAt') or '') if isinstance(cache_raw, dict) else ''

    inv_raw = _read_json(sync_mod.OUT_FILE, {})
    snap_updated_at = ''
    snap_partial_errors = []
    if isinstance(inv_raw, dict) and not inv_raw.get('isDemo'):
        snap_updated_at = str(inv_raw.get('updatedAt') or '')
        for pe in (inv_raw.get('partialErrors') or [])[:3]:
            clean_pe = sync_mod.sanitize_diagnostic_text(pe, acct_ids, label_vals)
            if clean_pe:
                snap_partial_errors.append(clean_pe)

    with _SYNC_LOCK:
        st = dict(_SYNC_STATE)
        raw_events = list(_RECENT_EVENTS)
    sanitized_events = [
        sync_mod.sanitize_diagnostic_text(ev, acct_ids, label_vals)
        for ev in raw_events
    ]

    return {
        'version': sync_mod.APP_VERSION,
        'os': platform.system() or os.name,
        'osRelease': platform.release() or '',
        'python': platform.python_version(),
        'curl': _get_curl_version(),
        'dpapiEncrypted': auth.dpapi_supported(),
        'configuredAccounts': len(accounts),
        'passwordsConfigured': pw_configured,
        'dpapiCount': dpapi_cnt,
        'plainPasswordCount': plain_cnt,
        'cookieFiles': cookie_cnt,
        'hasInventory': os.path.isfile(sync_mod.OUT_FILE),
        'hasPrevSnapshot': os.path.isfile(sync_mod.PREV_FILE),
        'hasItemCache': os.path.isfile(sync_mod.ITEM_CACHE_FILE),
        'builtinItemNames': len(builtin_names),
        'cachedItemNames': len(cache_items),
        'itemCacheUpdatedAt': cache_updated_at,
        'snapshotUpdatedAt': snap_updated_at,
        'snapshotPartialErrors': snap_partial_errors,
        'recentEvents': sanitized_events,
        'lastSync': {
            'running': bool(st.get('running')),
            'done': int(st.get('done') or 0),
            'total': int(st.get('total') or 0),
            'updatedAt': str(st.get('updatedAt') or ''),
            'message': sync_mod.sanitize_diagnostic_text(st.get('message'), acct_ids, label_vals),
            'error': sync_mod.sanitize_diagnostic_text(st.get('error'), acct_ids, label_vals),
        },
    }


def _get_accounts_summary():
    acc_cfg = _read_json(sync_mod.ACCOUNTS_FILE, {'accounts': {}, 'labels': {}})
    pw_cfg = _read_json(auth.PASS_FILE, {})
    accounts = acc_cfg.get('accounts') or {}
    labels = acc_cfg.get('labels') or {}
    has_default_pw = bool(pw_cfg.get('_default'))
    rows = []
    for acc_id, chars in accounts.items():
        rows.append({
            'id': acc_id,
            'label': labels.get(acc_id, ''),
            'charCount': len(chars) if isinstance(chars, dict) else 0,
            'hasPassword': bool(pw_cfg.get(acc_id)) or has_default_pw,
        })
    return {
        'accounts': rows,
        'hasDefaultPassword': has_default_pw,
        'dpapiEncrypted': auth.dpapi_supported(),
    }


def _save_account(payload):
    action = payload.get('action') or 'upsert'
    acc_id = str(payload.get('id') or '').strip()
    if not acc_id:
        raise ValueError('帳號不可空白')

    acc_cfg = _read_json(sync_mod.ACCOUNTS_FILE, {'accounts': {}, 'labels': {}})
    acc_cfg.setdefault('accounts', {})
    acc_cfg.setdefault('labels', {})
    pw_cfg = _read_json(auth.PASS_FILE, {})

    if action == 'delete':
        acc_cfg['accounts'].pop(acc_id, None)
        acc_cfg['labels'].pop(acc_id, None)
        pw_cfg.pop(acc_id, None)
        auth.delete_cookie(acc_id)
    else:
        label = str(payload.get('label') or '').strip()
        password = str(payload.get('password') or '')
        acc_cfg['accounts'].setdefault(acc_id, {})
        if label:
            acc_cfg['labels'][acc_id] = label
        elif acc_id in acc_cfg['labels']:
            del acc_cfg['labels'][acc_id]
        if password:
            pw_cfg[acc_id] = auth.protect_password(password)

    # 在 Windows 上順手將既有的明文密碼平滑升級為 DPAPI 密文
    pw_cfg = auth.protect_password_dict(pw_cfg)
    _write_json(sync_mod.ACCOUNTS_FILE, acc_cfg, mode=0o600)
    _write_json(auth.PASS_FILE, pw_cfg, mode=0o600)
    return _get_accounts_summary()


def _run_sync_worker():
    try:
        accounts, labels = sync_mod.load_accounts_config()
        if not accounts:
            raise ValueError('尚未設定任何帳號，請先在「帳號設定」新增帳號')
        names_map = sync_mod.load_item_names()
        targets = list(accounts.keys())
        with _SYNC_LOCK:
            _SYNC_STATE.update({'total': len(targets), 'done': 0, 'error': ''})

        def _on_status(msg):
            print(f'[sync] {datetime.datetime.now().strftime("%H:%M:%S")} {msg}', flush=True)
            with _SYNC_LOCK:
                _SYNC_STATE['message'] = msg

        def _on_done(n):
            with _SYNC_LOCK:
                _SYNC_STATE['done'] = n

        out_accounts, partial_errors, carried_ids = sync_mod.sync_accounts(
            targets, accounts, labels, names_map,
            on_status=_on_status,
            on_done=_on_done,
            prev_file=sync_mod.OUT_FILE,
            stop_event=_SYNC_STOP,
        )
        now_s = datetime.datetime.now().strftime('%Y-%m-%d %H:%M')
        payload = {'updatedAt': now_s, 'source': 'sync', 'accounts': out_accounts}
        if partial_errors:
            payload['partialErrors'] = partial_errors
        if carried_ids:
            payload['carriedAccounts'] = carried_ids
        sync_mod.save_prev_snapshot(sync_mod.OUT_FILE, sync_mod.PREV_FILE)
        sync_mod.write_atomic(sync_mod.OUT_FILE, payload)
        done_msg = f'同步完成（{len(out_accounts)} 個帳號，更新時間 {now_s}）'
        if partial_errors:
            done_msg += f'；部分帳號跳過：{"；".join(partial_errors[:2])}'
        print(f'[sync] {datetime.datetime.now().strftime("%H:%M:%S")} {done_msg}', flush=True)
        _record_event(done_msg)
        with _SYNC_LOCK:
            _SYNC_STATE.update({
                'running': False,
                'message': done_msg,
                'updatedAt': now_s,
                'error': '',
            })
    except sync_mod.SyncCancelled:
        print(f'[sync] {datetime.datetime.now().strftime("%H:%M:%S")} 使用者已手動停止同步（未覆蓋舊資料）', flush=True)
        _record_event('手動停止同步（未覆蓋舊資料）')
        with _SYNC_LOCK:
            _SYNC_STATE.update({
                'running': False,
                'error': 'cancelled',
                'message': '已手動停止同步（未覆蓋舊資料）',
            })
    except auth.StopRun as e:
        print(f'[sync] STOP 疑似風控／限制，已立即中止：{e}', flush=True)
        _record_event(f'風控急停：{e}')
        with _SYNC_LOCK:
            _SYNC_STATE.update({
                'running': False,
                'error': str(e),
                'message': f'偵測到疑似限制／風控，已立即全部停止（未覆蓋舊資料）：{e}',
            })
    except Exception as e:
        print(f'[sync] 同步失敗：{e}', flush=True)
        _record_event(f'同步失敗：{e}')
        with _SYNC_LOCK:
            _SYNC_STATE.update({
                'running': False,
                'error': str(e),
                'message': f'同步失敗：{e}',
            })


def _start_sync():
    with _SYNC_LOCK:
        if _SYNC_STATE['running']:
            return False, dict(_SYNC_STATE)
        _SYNC_STOP.clear()
        _SYNC_STATE.update({
            'running': True,
            'message': '準備開始同步…',
            'done': 0,
            'total': 0,
            'error': '',
        })
    t = threading.Thread(target=_run_sync_worker, daemon=True)
    t.start()
    return True, dict(_SYNC_STATE)


def _stop_sync():
    with _SYNC_LOCK:
        if not _SYNC_STATE['running']:
            return dict(_SYNC_STATE)
        _SYNC_STOP.set()
        _SYNC_STATE['message'] = '正在停止同步…'
        return dict(_SYNC_STATE)


class ViewerHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        # 簡潔輸出，絕不記錄任何請求 body 或密碼；並略過本機進度輪詢免洗版
        msg = fmt % args
        if '/api/sync/status' in msg:
            return
        sys.stdout.write('[server] %s\n' % msg)
        sys.stdout.flush()

    def _send_json(self, status, obj):
        blob = json.dumps(obj, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(blob)))
        self.end_headers()
        self.wfile.write(blob)

    def _send_html(self, html_text):
        blob = html_text.encode('utf-8')
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(blob)))
        self.end_headers()
        self.wfile.write(blob)

    def _check_host(self):
        host = (self.headers.get('Host') or '').strip().lower()
        port = self.server.server_address[1]
        allowed = {f'127.0.0.1:{port}', f'localhost:{port}'}
        if port == 80:
            allowed.update({'127.0.0.1', 'localhost'})
        if host not in allowed:
            self._send_json(403, {'error': '拒絕非本機 Host 來源連線'})
            return False
        return True

    def _check_csrf(self):
        origin = (self.headers.get('Origin') or '').strip().lower()
        if origin:
            port = self.server.server_address[1]
            if origin not in {f'http://127.0.0.1:{port}', f'http://localhost:{port}'}:
                self._send_json(403, {'error': '拒絕跨站 Origin 請求'})
                return False
        tok = self.headers.get('X-CSRF-Token', '')
        if not secrets.compare_digest(tok.encode('utf-8'), CSRF_TOKEN.encode('utf-8')):
            self._send_json(403, {'error': '無效的本機驗證碼，請重新整理頁面'})
            return False
        return True

    def _read_body_json(self):
        length = int(self.headers.get('Content-Length') or 0)
        if length > 1024 * 1024:
            raise ValueError('請求內容過大')
        raw = self.rfile.read(length) if length > 0 else b'{}'
        return json.loads(raw.decode('utf-8'))

    def do_GET(self):
        if not self._check_host():
            return
        path = urllib.parse.urlparse(self.path).path
        if path in ('/', '/index.html', '/dashboard.html'):
            html_path = os.path.join(ROOT, 'dashboard.html')
            with open(html_path, encoding='utf-8') as f:
                html = f.read()
            inject = (
                f'<script>window.__RO_LOCAL_SERVER__=true;'
                f'window.__RO_CSRF__={json.dumps(CSRF_TOKEN)};</script>'
            )
            html = html.replace('</head>', inject + '\n  </head>', 1)
            self._send_html(html)
            return
        if path == '/api/data':
            if os.path.isfile(sync_mod.OUT_FILE):
                data = _read_json(sync_mod.OUT_FILE, None)
                if data and isinstance(data.get('accounts'), list):
                    self._send_json(200, data)
                    return
            self._send_json(200, sync_mod.build_demo_data())
            return
        if path == '/api/accounts':
            self._send_json(200, _get_accounts_summary())
            return
        if path == '/api/item-names':
            names = sync_mod.load_item_names()
            self._send_json(200, {str(k): v for k, v in names.items()})
            return
        if path == '/api/diff':
            prev = _read_json(sync_mod.PREV_FILE, None)
            curr = _read_json(sync_mod.OUT_FILE, None)
            if prev and curr and not curr.get('isDemo'):
                names = sync_mod.load_item_names()
                self._send_json(200, sync_mod.compute_inventory_diff(prev, curr, names))
            else:
                self._send_json(200, {'available': False})
            return
        if path == '/api/sync/status':
            with _SYNC_LOCK:
                self._send_json(200, dict(_SYNC_STATE))
            return
        if path == '/api/diagnostics':
            self._send_json(200, _get_diagnostics())
            return
        self._send_json(404, {'error': 'not found'})

    def do_POST(self):
        if not self._check_host() or not self._check_csrf():
            return
        path = urllib.parse.urlparse(self.path).path
        if path == '/api/accounts':
            try:
                body = self._read_body_json()
                summary = _save_account(body)
                self._send_json(200, summary)
            except Exception as e:
                self._send_json(400, {'error': str(e)})
            return
        if path == '/api/sync':
            started, st = _start_sync()
            self._send_json(202 if started else 409, st)
            return
        if path == '/api/sync/stop':
            st = _stop_sync()
            self._send_json(200, st)
            return
        if path == '/api/items/refresh':
            global _LAST_ITEM_REFRESH_TS
            with _SYNC_LOCK:
                now_ts = time.time()
                remain = ITEM_REFRESH_COOLDOWN_SEC - (now_ts - _LAST_ITEM_REFRESH_TS)
                if remain > 0:
                    self._send_json(429, {'error': f'請稍候 {int(remain) + 1} 秒再更新物品名稱表'})
                    return
                _LAST_ITEM_REFRESH_TS = now_ts
            try:
                updated = sync_mod.update_item_names_cache()
                self._send_json(200, {'count': len(updated), 'items': {str(k): v for k, v in updated.items()}})
            except auth.StopRun as e:
                self._send_json(429, {'error': str(e)})
            except Exception as e:
                self._send_json(502, {'error': f'更新物品資料庫失敗：{e}'})
            return
        self._send_json(404, {'error': 'not found'})


class ThreadingTCPServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    # Windows 上 SO_REUSEADDR 允許雙開綁定同一個埠號造成 CSRF 錯亂，故僅在非 Windows 啟用
    allow_reuse_address = (os.name != 'nt')
    daemon_threads = True


def create_server(port=DEFAULT_PORT):
    for p in (port, 0):
        try:
            return ThreadingTCPServer((HOST, p), ViewerHandler)
        except OSError:
            continue
    raise RuntimeError('無法綁定本機埠號')


def main():
    no_browser = '--no-browser' in sys.argv
    srv = create_server(DEFAULT_PORT)
    actual_port = srv.server_address[1]
    url = f'http://{HOST}:{actual_port}/'
    print(f'RO 庫存檢視器已啟動：{url}', flush=True)
    print('（僅限本機連線；關閉本視窗即可停止服務）', flush=True)
    if not no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print('\n已停止服務。', flush=True)
    finally:
        srv.server_close()
    return 0


if __name__ == '__main__':
    sys.exit(main())
