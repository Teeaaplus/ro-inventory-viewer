#!/usr/bin/env python3
"""驗證 ro-inventory-viewer 獨立運作、login guard、範例資料結構與零個人資訊外洩。"""
import json, os, subprocess, sys, tempfile

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
import login
import sync_inventory

# 1. Demo data structure: 3 accounts with 4, 4, 6 characters
demo = sync_inventory.build_demo_data()
assert len(demo['accounts']) == 3
counts = [len(a['characters']) for a in demo['accounts']]
assert counts == [4, 4, 6], f'Expected [4, 4, 6], got {counts}'
assert all(isinstance(a.get('storage'), list) and len(a['storage']) > 0 for a in demo['accounts'])

# 2. Login guard blocks second login in same run & handles TimeoutExpired
with tempfile.TemporaryDirectory() as td:
    pw_file = os.path.join(td, 'pw.json')
    with open(pw_file, 'w', encoding='utf-8') as f:
        json.dump({'_default': 'dummy'}, f)
    login.PASS_FILE = pw_file
    login.COOKIE_DIR = os.path.join(td, 'cookies')
    login.reset_login_guard()
    calls = []
    orig_run = subprocess.run
    def fake_run(cmd, **kw):
        calls.append(cmd)
        if 'timeout' in kw and kw['timeout'] == 11:
            raise subprocess.TimeoutExpired(cmd, kw['timeout'])
        class R:
            stdout = '{"ok": false}'
        return R()
    subprocess.run = fake_run
    try:
        r1 = login.login('demo_acc', force=True)
        r2 = login.login('demo_acc', force=True)
        assert r2 == {'ok': False, 'error': 'login_guard_blocked'}, r2
        r3 = login.req('demo_acc', 'GET', '/api/storage', timeout=1)
        assert r3 == {}, r3
        # Verify sync surfaces login error instead of silently returning 0 characters
        login.reset_login_guard()
        def fake_run_err(cmd, **kw):
            class R:
                stdout = '{"error":{"code":"INVALID_CREDENTIALS","message":"帳號或密碼錯誤"}}'
                returncode = 0
                stderr = ''
            return R()
        subprocess.run = fake_run_err
        try:
            sync_inventory.fetch_account('demo_acc', {}, '示範', {})
            raise AssertionError('Expected RuntimeError on login failure')
        except RuntimeError as e:
            assert '帳號或密碼錯誤' in str(e), str(e)
    finally:
        subprocess.run = orig_run

# 3. Verify .gitignore protects sensitive files & optional env-based leak scan
gitignore = open(os.path.join(ROOT, '.gitignore'), encoding='utf-8').read()
for must_ignore in ('accounts.json', 'passwords.json', 'cookies/', 'inventory.json'):
    assert must_ignore in gitignore, f'Missing {must_ignore} in .gitignore'
bat_bytes = open(os.path.join(ROOT, 'start.bat'), 'rb').read()
assert b'\r\n' in bat_bytes and bat_bytes.count(b'\n') == bat_bytes.count(b'\r\n'), 'start.bat must use CRLF'
cmd_bytes = open(os.path.join(ROOT, 'start.command'), 'rb').read()
assert b'\r\n' not in cmd_bytes, 'start.command must use LF'
forbidden = [s.strip() for s in os.environ.get('RO_FORBIDDEN_STRINGS', '').split(',') if s.strip()]
if forbidden:
    for fn in os.listdir(ROOT):
        p = os.path.join(ROOT, fn)
        if not os.path.isfile(p) or fn == 'test_viewer.py':
            continue
        txt = open(p, encoding='utf-8', errors='ignore').read()
        for bad in forbidden:
            assert bad not in txt, f'Leak {bad} in {fn}'

print('ALL VIEWER CHECKS PASSED (3 accounts: 4/4/6 chars, login guard OK, zero leaks)')

# 4. Live local server test (127.0.0.1, CSRF protection, password never exposed)
import threading, urllib.request, urllib.error
import server as srv_mod

with tempfile.TemporaryDirectory() as td:
    sync_mod_orig_acc = sync_inventory.ACCOUNTS_FILE
    sync_mod_orig_out = sync_inventory.OUT_FILE
    auth_orig_pw = login.PASS_FILE
    sync_inventory.ACCOUNTS_FILE = os.path.join(td, 'accounts.json')
    sync_inventory.OUT_FILE = os.path.join(td, 'inventory.json')
    login.PASS_FILE = os.path.join(td, 'passwords.json')

    httpd = srv_mod.create_server(0)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    base = f'http://127.0.0.1:{port}'
    try:
        # GET / injects local server flag
        html = urllib.request.urlopen(base + '/').read().decode('utf-8')
        assert '__RO_LOCAL_SERVER__=true' in html
        # GET /api/data falls back to demo 3 accounts
        d = json.loads(urllib.request.urlopen(base + '/api/data').read().decode('utf-8'))
        assert len(d['accounts']) == 3
        # POST without CSRF must return 403
        req_bad = urllib.request.Request(
            base + '/api/accounts',
            data=json.dumps({'id': 'a1', 'password': 'secret'}).encode('utf-8'),
            headers={'Content-Type': 'application/json'},
            method='POST',
        )
        try:
            urllib.request.urlopen(req_bad)
            raise AssertionError('Expected 403 without CSRF token')
        except urllib.error.HTTPError as e:
            assert e.code == 403
        # POST with valid CSRF saves account and NEVER exposes password back
        req_ok = urllib.request.Request(
            base + '/api/accounts',
            data=json.dumps({'id': 'a1', 'label': '測試主帳', 'password': 'TOP_SECRET_PW'}).encode('utf-8'),
            headers={'Content-Type': 'application/json', 'X-CSRF-Token': srv_mod.CSRF_TOKEN},
            method='POST',
        )
        res = json.loads(urllib.request.urlopen(req_ok).read().decode('utf-8'))
        assert len(res['accounts']) == 1 and res['accounts'][0]['hasPassword'] is True
        assert 'TOP_SECRET_PW' not in json.dumps(res)
    finally:
        httpd.shutdown()
        httpd.server_close()
        sync_inventory.ACCOUNTS_FILE = sync_mod_orig_acc
        sync_inventory.OUT_FILE = sync_mod_orig_out
        login.PASS_FILE = auth_orig_pw

print('LIVE SERVER + CSRF + PASSWORD ISOLATION CHECKS PASSED')
