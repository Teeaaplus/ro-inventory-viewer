#!/usr/bin/env python3
"""驗證 ro-inventory-viewer 獨立運作、慢速唯讀節流、風控急停、login guard、範例資料結構與零個人資訊外洩。"""
import json, os, subprocess, sys, tempfile, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT, 'src')
sys.path.insert(0, SRC_DIR)
import login
import sync_inventory

# 1. Demo data structure: 3 accounts with 4, 4, 6 characters
demo = sync_inventory.build_demo_data()
assert len(demo['accounts']) == 3
counts = [len(a['characters']) for a in demo['accounts']]
assert counts == [4, 4, 6], f'Expected [4, 4, 6], got {counts}'
assert all(isinstance(a.get('storage'), list) and len(a['storage']) > 0 for a in demo['accounts'])

# 2. Read-only guard, login guard, StopRun anti-ban guard, and pacing tests
with tempfile.TemporaryDirectory() as td:
    pw_file = os.path.join(td, 'pw.json')
    with open(pw_file, 'w', encoding='utf-8') as f:
        json.dump({'_default': 'dummy'}, f)
    login.PASS_FILE = pw_file
    login.COOKIE_DIR = os.path.join(td, 'cookies')
    login.reset_login_guard()

    # 2a. Hard read-only guard rejects non-GET outside /api/auth/login
    try:
        login.req('demo_acc', 'POST', '/api/characters/1/commands', {'command': 'sell'})
        raise AssertionError('Expected PermissionError for write POST')
    except PermissionError:
        pass

    orig_run = subprocess.run
    orig_sleep = time.sleep
    sleeps = []
    time.sleep = lambda s: sleeps.append(s)

    try:
        # 2b. Login guard blocks second login in same run & handles TimeoutExpired
        calls = []
        def fake_run(cmd, **kw):
            calls.append(cmd)
            if 'timeout' in kw and kw['timeout'] == 11:
                raise subprocess.TimeoutExpired(cmd, kw['timeout'])
            class R:
                stdout = '{"ok": false}\n__HTTP__200'
                returncode = 0
                stderr = ''
            return R()
        subprocess.run = fake_run
        r1 = login.login('demo_acc', force=True)
        r2 = login.login('demo_acc', force=True)
        assert r2 == {'ok': False, 'error': 'login_guard_blocked'}, r2
        r3 = login.req('demo_acc', 'GET', '/api/storage', timeout=1)
        assert r3 == {}, r3

        # 2c. StopRun triggers immediately on HTTP 403/429, HTML block page, or ban/captcha keywords
        for bad_out in (
            '{"error":"forbidden"}\n__HTTP__403',
            '{"error":"slow down"}\n__HTTP__429',
            '<html><body>Just a moment... Cloudflare</body></html>\n__HTTP__200',
            '{"error":{"code":"LIMIT","message":"請先通過驗證 captcha"}}\n__HTTP__200',
            '{"error":{"code":"BLOCK","message":"請求過於頻繁，帳號暫時封鎖"}}\n__HTTP__200',
        ):
            login.reset_login_guard()
            hit = []
            def fake_stop(cmd, **kw):
                hit.append(cmd)
                class R:
                    stdout = bad_out
                    returncode = 0
                    stderr = ''
                return R()
            subprocess.run = fake_stop
            try:
                sync_inventory.fetch_account('demo_acc', {}, '示範', {})
                raise AssertionError(f'Expected StopRun for {bad_out!r}')
            except login.StopRun:
                assert len(hit) == 1, f'StopRun must not retry, got {len(hit)} calls'

        # 2d. Login failure raises AccountFail immediately (max 1 login, no retry)
        login.reset_login_guard()
        hit = []
        def fake_bad_pw(cmd, **kw):
            hit.append(cmd)
            url = cmd[-1] if cmd[-1].startswith('http') else cmd[-3]
            if url.endswith('/api/auth/login'):
                out = '{"error":{"code":"INVALID_CREDENTIALS","message":"帳號或密碼錯誤"}}\n__HTTP__401'
            else:
                out = '{"error":{"code":"UNAUTHENTICATED","message":"請先登入"}}\n__HTTP__401'
            class R:
                stdout = out
                returncode = 0
                stderr = ''
            return R()
        subprocess.run = fake_bad_pw
        try:
            sync_inventory.fetch_account('demo_acc', {}, '示範', {})
            raise AssertionError('Expected AccountFail on wrong password')
        except login.AccountFail as e:
            assert '帳號或密碼錯誤' in str(e), str(e)
            assert len(hit) == 2, f'Expected 1 GET + 1 login, got {len(hit)}'

        # 2e. Multi-account sync: cookie reuse (0 login), 25-35s gap between accounts, job translation, refine/cards/equipped
        sleeps.clear()
        sync_inventory._LAST_REQ_TS[0] = 0.0
        login_calls = []
        def fake_ok(cmd, **kw):
            url = [x for x in cmd if x.startswith('http')][0]
            if '/api/auth/login' in url:
                login_calls.append(url)
                out = '{"ok": true}\n__HTTP__200'
            elif url.endswith('/api/storage'):
                out = '{"storage":{"items":[{"itemId":508,"qty":10},{"itemId":2316,"qty":1,"refine":7,"cards":[4031]},{"itemId":2316,"qty":2,"refine":0}]}}\n__HTTP__200'
            elif url.endswith('/api/characters'):
                out = '{"characters":[{"id":1,"name":"小騎","job":"lord_knight"}]}\n__HTTP__200'
            else:
                out = '{"snapshot":{"mapId":"prontera","character":{"name":"小騎","zeny":12345},"equipment":{"armor":"u1"},"inventory":[{"uid":"u1","itemId":2316,"qty":1,"refine":7,"cards":[4031]},{"uid":"u2","itemId":2316,"qty":1}]}}\n__HTTP__200'
            class R:
                stdout = out
                returncode = 0
                stderr = ''
            return R()
        subprocess.run = fake_ok
        out_accts, errs = sync_inventory.sync_accounts(
            ['acc1', 'acc2'],
            {'acc1': {}, 'acc2': {}},
            {'acc1': '一號', 'acc2': '二號'},
            {508: '黃色藥草', 2316: '鋼鐵鎧甲', 4031: '大嘴鳥卡片'},
            prev_file=os.path.join(td, 'none.json'),
        )
        assert not errs, errs
        assert len(login_calls) == 0, f'Valid cookie should not login, got {login_calls}'
        assert [a['id'] for a in out_accts] == ['acc1', 'acc2']
        assert out_accts[0]['characters'][0]['jobName'] == '騎士領主'
        # Verify +7 carded armor and +0 armor stay separated in storage & equipped flag is preserved
        armors_st = [x for x in out_accts[0]['storage'] if x['itemId'] == 2316]
        assert len(armors_st) == 2, armors_st
        assert any(x.get('refine') == 7 and x.get('cards') == [4031] for x in armors_st), armors_st
        armors_inv = [x for x in out_accts[0]['characters'][0]['inventory'] if x['itemId'] == 2316]
        assert len(armors_inv) == 2 and any(x.get('equipped') is True for x in armors_inv), armors_inv
        acc_gaps = [s for s in sleeps if 25.0 <= s <= 35.0]
        assert len(acc_gaps) == 1, f'Expected 1 account gap in 25-35s, got sleeps={sleeps}'

        # 2f. Cancel event interrupts sync cleanly without overwriting data
        import threading as _th
        cancel_ev = _th.Event()
        cancel_ev.set()
        try:
            sync_inventory.sync_accounts(
                ['acc1'], {'acc1': {}}, {'acc1': '一號'}, {}, stop_event=cancel_ev
            )
            raise AssertionError('Expected SyncCancelled when stop_event is set')
        except sync_inventory.SyncCancelled:
            pass
    finally:
        subprocess.run = orig_run
        time.sleep = orig_sleep

# 3. Verify .gitignore protects sensitive files, project layout, script line endings, & optional env-based leak scan
assert os.path.isfile(os.path.join(ROOT, 'LICENSE')), 'Missing LICENSE file'
assert os.path.isfile(os.path.join(ROOT, 'data', 'item_names.json')), 'Missing data/item_names.json'
assert os.path.isfile(os.path.join(ROOT, 'extras', 'ro-idle-exporter.user.js')), 'Missing extras/ro-idle-exporter.user.js'
assert len(sync_inventory.load_item_names()) > 1000, 'Expected >1000 item names from data/item_names.json'
gitignore = open(os.path.join(ROOT, '.gitignore'), encoding='utf-8').read()
for must_ignore in ('accounts.json', 'passwords.json', 'cookies/', 'inventory.json'):
    assert must_ignore in gitignore, f'Missing {must_ignore} in .gitignore'
bat_bytes = open(os.path.join(ROOT, 'start.bat'), 'rb').read()
assert b'\r\n' in bat_bytes and bat_bytes.count(b'\n') == bat_bytes.count(b'\r\n'), 'start.bat must use CRLF'
cmd_bytes = open(os.path.join(ROOT, 'start.command'), 'rb').read()
assert b'\r\n' not in cmd_bytes, 'start.command must use LF'
forbidden = [s.strip() for s in os.environ.get('RO_FORBIDDEN_STRINGS', '').split(',') if s.strip()]
if forbidden:
    skip_dirs = {'.git', 'cookies', '__pycache__'}
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames if d not in skip_dirs]
        for fn in filenames:
            if fn in ('test_viewer.py', 'accounts.json', 'passwords.json', 'inventory.json'):
                continue
            p = os.path.join(dirpath, fn)
            txt = open(p, encoding='utf-8', errors='ignore').read()
            for bad in forbidden:
                assert bad not in txt, f'Leak {bad} in {p}'

print('ALL VIEWER CHECKS PASSED (slow-read pacing, anti-ban StopRun, login guard, zero leaks)')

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
        html = urllib.request.urlopen(base + '/').read().decode('utf-8')
        assert '__RO_LOCAL_SERVER__=true' in html
        d = json.loads(urllib.request.urlopen(base + '/api/data').read().decode('utf-8'))
        assert len(d['accounts']) == 3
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
        req_ok = urllib.request.Request(
            base + '/api/accounts',
            data=json.dumps({'id': 'a1', 'label': '測試主帳', 'password': 'TOP_SECRET_PW'}).encode('utf-8'),
            headers={'Content-Type': 'application/json', 'X-CSRF-Token': srv_mod.CSRF_TOKEN},
            method='POST',
        )
        res = json.loads(urllib.request.urlopen(req_ok).read().decode('utf-8'))
        assert len(res['accounts']) == 1 and res['accounts'][0]['hasPassword'] is True
        assert 'TOP_SECRET_PW' not in json.dumps(res)
        # POST /api/sync/stop requires CSRF and returns 200 with valid token
        req_stop_bad = urllib.request.Request(base + '/api/sync/stop', data=b'{}', method='POST')
        try:
            urllib.request.urlopen(req_stop_bad)
            raise AssertionError('Expected 403 on /api/sync/stop without CSRF')
        except urllib.error.HTTPError as e:
            assert e.code == 403
        req_stop_ok = urllib.request.Request(
            base + '/api/sync/stop', data=b'{}',
            headers={'X-CSRF-Token': srv_mod.CSRF_TOKEN}, method='POST',
        )
        st_stop = json.loads(urllib.request.urlopen(req_stop_ok).read().decode('utf-8'))
        assert st_stop.get('running') is False
    finally:
        httpd.shutdown()
        httpd.server_close()
        sync_inventory.ACCOUNTS_FILE = sync_mod_orig_acc
        sync_inventory.OUT_FILE = sync_mod_orig_out
        login.PASS_FILE = auth_orig_pw

print('LIVE SERVER + CSRF + PASSWORD ISOLATION CHECKS PASSED')
