#!/usr/bin/env python3
"""RO Inventory Viewer 單元與本機伺服器整合測試（標準 unittest 格式）。"""
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT, 'src')
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import login
import server as srv_mod
import sync_inventory


class TestViewerCore(unittest.TestCase):
    def test_demo_data_structure(self):
        demo = sync_inventory.build_demo_data()
        self.assertEqual(len(demo['accounts']), 3)
        counts = [len(a['characters']) for a in demo['accounts']]
        self.assertEqual(counts, [4, 4, 6])
        self.assertTrue(all(isinstance(a.get('storage'), list) and len(a['storage']) > 0 for a in demo['accounts']))

    def test_cookie_path_no_collision_and_delete(self):
        with tempfile.TemporaryDirectory() as td:
            orig_dir = login.COOKIE_DIR
            login.COOKIE_DIR = os.path.join(td, 'cookies')
            try:
                p1 = login._cookie_path('a@b')
                p2 = login._cookie_path('a#b')
                self.assertNotEqual(p1, p2)
                self.assertTrue(login._cookie_path('my_acc-1').endswith('ck_my_acc-1'))
                with open(p1, 'w', encoding='utf-8') as f:
                    f.write('dummy')
                self.assertTrue(os.path.isfile(p1))
                login.delete_cookie('a@b')
                self.assertFalse(os.path.isfile(p1))
            finally:
                login.COOKIE_DIR = orig_dir

    def test_readonly_guard(self):
        with self.assertRaises(PermissionError):
            login.req('demo_acc', 'POST', '/api/characters/1/commands', {'command': 'sell'})

    def test_stop_re_precision(self):
        # True positives: real restriction/block/captcha/rate-limit errors must trigger StopRun
        for msg in (
            '{"error":{"code":"LIMIT","message":"請先通過驗證碼 captcha"}}',
            '{"error":{"code":"BLOCK","message":"請求過於頻繁，帳號暫時封鎖"}}',
            '{"error":{"code":"RL","message":"rate limit exceeded"}}',
        ):
            with self.assertRaises(login.StopRun):
                login.classify(200, json.loads(msg), msg)

        # False positive guard: harmless gameplay errors must NOT trigger StopRun
        for harmless in (
            '{"error":{"code":"FULL","message":"背包容量限制"}}',
            '{"error":{"code":"LOCKED_ITEM","message":"裝備已上鎖無法移動"}}',
        ):
            self.assertEqual(login.classify(400, json.loads(harmless), harmless), 'fail')

    def test_defensive_item_and_equipment_parsing(self):
        # equipment with dict/list values and malformed qty/refine/cards must not crash
        eq = {'armor': 'u1', 'weapon': {'uid': 'u2'}, 'weird': ['not_hashable'], 'none': None}
        uids = sync_inventory._extract_equipped_uids(eq)
        self.assertEqual(uids, {'u1', 'u2'})

        items = sync_inventory._normalize_items(
            [
                {'uid': 'u1', 'itemId': '2316', 'qty': 'bad', 'refine': '7', 'cards': [4031, {'bad': 1}, 'oops']},
                {'uid': {'unhashable': 1}, 'itemId': 508, 'qty': 3, 'refine': 'not_num', 'cards': 'not_list'},
                {'itemId': 501, 'qty': 0},
                {'itemId': 'invalid_id', 'qty': 1},
            ],
            {2316: '鋼鐵鎧甲', 508: '黃色藥草', 501: '紅色藥水'},
            equipped_uids=uids,
        )
        self.assertEqual(len(items), 2)
        self.assertFalse(any(x['itemId'] == 501 for x in items))
        armor = [x for x in items if x['itemId'] == 2316][0]
        self.assertEqual(armor['count'], 1)
        self.assertEqual(armor['refine'], 7)
        self.assertEqual(armor['cards'], [4031])
        self.assertTrue(armor['equipped'])

    def test_sync_guards_pacing_and_cancel(self):
        with tempfile.TemporaryDirectory() as td:
            pw_file = os.path.join(td, 'pw.json')
            with open(pw_file, 'w', encoding='utf-8') as f:
                json.dump({'_default': 'dummy'}, f)
            orig_pw, orig_ck = login.PASS_FILE, login.COOKIE_DIR
            orig_run, orig_sleep = subprocess.run, time.sleep
            login.PASS_FILE = pw_file
            login.COOKIE_DIR = os.path.join(td, 'cookies')
            sleeps = []
            time.sleep = lambda s: sleeps.append(s)

            try:
                # 1. Login guard blocks second login in same run & TimeoutExpired returns {}
                login.reset_login_guard()
                def fake_run(cmd, **kw):
                    if 'timeout' in kw and kw['timeout'] == 11:
                        raise subprocess.TimeoutExpired(cmd, kw['timeout'])
                    class R:
                        stdout = '{"ok": true}\n__HTTP__200'
                        returncode = 0
                        stderr = ''
                    return R()
                subprocess.run = fake_run
                login.login('demo_acc', force=True)
                with self.assertRaises(login.AccountFail):
                    login.login('demo_acc', force=True)
                self.assertEqual(login.req('demo_acc', 'GET', '/api/storage', timeout=1), {})

                # 2. StopRun triggers immediately on HTTP 403/429, HTML block page, or ban keywords (0 retries)
                for bad_out in (
                    '{"error":"forbidden"}\n__HTTP__403',
                    '{"error":"slow down"}\n__HTTP__429',
                    '<html><body>Just a moment... Cloudflare</body></html>\n__HTTP__200',
                    '{"error":{"code":"LIMIT","message":"請先通過驗證碼 captcha"}}\n__HTTP__200',
                    '{"error":{"code":"BLOCK","message":"請求過於頻繁，帳號暫時封鎖"}}\n__HTTP__200',
                ):
                    login.reset_login_guard()
                    hit = []
                    def fake_stop(cmd, _out=bad_out, _hit=hit, **kw):
                        _hit.append(cmd)
                        class R:
                            stdout = _out
                            returncode = 0
                            stderr = ''
                        return R()
                    subprocess.run = fake_stop
                    with self.assertRaises(login.StopRun):
                        sync_inventory.fetch_account('demo_acc', {}, '示範', {})
                    self.assertEqual(len(hit), 1)

                # 3. Login failure raises AccountFail immediately (1 GET + 1 login, no retry)
                login.reset_login_guard()
                hit = []
                def fake_bad_pw(cmd, **kw):
                    hit.append(cmd)
                    url = [x for x in cmd if x.startswith('http')][0]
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
                with self.assertRaises(login.AccountFail) as ctx:
                    sync_inventory.fetch_account('demo_acc', {}, '示範', {})
                self.assertIn('帳號或密碼錯誤', str(ctx.exception))
                self.assertEqual(len(hit), 2)

                # 4. Multi-account sync: cookie reuse, 25-35s gap, job translation, refine/cards/equipped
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
                        out = '{"characters":[{"id":1,"name":"小騎","job":"lord_knight","baseLv":99,"jobLv":70}]}\n__HTTP__200'
                    else:
                        out = '{"snapshot":{"mapId":"prontera","character":{"name":"小騎","zeny":12345},"equipment":{"armor":"u1"},"inventory":[{"uid":"u1","itemId":2316,"qty":1,"refine":7,"cards":[4031]},{"uid":"u2","itemId":2316,"qty":1}]}}\n__HTTP__200'
                    class R:
                        stdout = out
                        returncode = 0
                        stderr = ''
                    return R()
                subprocess.run = fake_ok
                out_accts, errs, carried = sync_inventory.sync_accounts(
                    ['acc1', 'acc2'],
                    {'acc1': {}, 'acc2': {}},
                    {'acc1': '一號', 'acc2': '二號'},
                    {508: '黃色藥草', 2316: '鋼鐵鎧甲', 4031: '大嘴鳥卡片'},
                    prev_file=os.path.join(td, 'none.json'),
                )
                self.assertEqual(errs, [])
                self.assertEqual(carried, [])
                self.assertEqual(len(login_calls), 0)
                self.assertEqual([a['id'] for a in out_accts], ['acc1', 'acc2'])
                self.assertEqual(out_accts[0]['characters'][0]['jobName'], '騎士領主')
                self.assertEqual(out_accts[0]['characters'][0]['baseLv'], 99)
                self.assertEqual(out_accts[0]['characters'][0]['jobLv'], 70)
                armors_st = [x for x in out_accts[0]['storage'] if x['itemId'] == 2316]
                self.assertEqual(len(armors_st), 2)
                self.assertTrue(any(x.get('refine') == 7 and x.get('cards') == [4031] for x in armors_st))
                armors_inv = [x for x in out_accts[0]['characters'][0]['inventory'] if x['itemId'] == 2316]
                self.assertEqual(len(armors_inv), 2)
                self.assertTrue(any(x.get('equipped') is True for x in armors_inv))
                acc_gaps = [s for s in sleeps if 25.0 <= s <= 35.0]
                self.assertEqual(len(acc_gaps), 1)

                # 5. Stop event cancels sync cleanly
                cancel_ev = threading.Event()
                cancel_ev.set()
                with self.assertRaises(sync_inventory.SyncCancelled):
                    sync_inventory.sync_accounts(['acc1'], {'acc1': {}}, {'acc1': '一號'}, {}, stop_event=cancel_ev)
            finally:
                subprocess.run = orig_run
                time.sleep = orig_sleep
                login.PASS_FILE = orig_pw
                login.COOKIE_DIR = orig_ck

    def test_public_pack_parser_and_cache_overlay(self):
        sample_js = (
            'var e={version:1,items:['
            '{id:1752,name:`火箭矢`,weight:2},'
            '{id:2316,name:`鋼鐵鎧甲`,weight:450,slots:1},'
            '{id:900001,name:`全服廣播`,weight:0}'
            ']};export{e};'
        )
        parsed = sync_inventory.parse_pack_items(sample_js)
        self.assertEqual(parsed[1752], [2, '火箭矢'])
        self.assertEqual(parsed[2316], [450, '鋼鐵鎧甲[1]'])
        self.assertEqual(parsed[900001], [0, '全服廣播'])

        with tempfile.TemporaryDirectory() as td:
            cache_p = os.path.join(td, 'cache.json')
            with open(cache_p, 'w', encoding='utf-8') as f:
                json.dump(
                    {'items': {'501': [7, '被污染名稱'], '1752': [2, '火箭矢'], '900001': [0, '全服廣播']}},
                    f, ensure_ascii=False,
                )
            merged = sync_inventory.load_item_names(cache_path=cache_p)
            # Built-in item_names.json must take priority over remote cache
            self.assertEqual(merged[501], '紅色藥水')
            # Missing IDs are filled from cache
            self.assertEqual(merged[1752], '火箭矢')
            self.assertEqual(merged[900001], '全服廣播')

    def test_public_fetch_pacing_stoprun_and_size_cap(self):
        orig_urlopen = sync_inventory.urllib.request.urlopen
        orig_sleep = time.sleep
        sleeps = []
        time.sleep = lambda s: sleeps.append(s)
        sync_inventory._LAST_REQ_TS[0] = time.time()
        try:
            # 1. HTTP 429 must trigger StopRun (and pace before request)
            def fake_429(req, timeout=20):
                raise urllib.error.HTTPError(req.full_url, 429, 'Too Many Requests', {}, None)
            sync_inventory.urllib.request.urlopen = fake_429
            with self.assertRaises(login.StopRun):
                sync_inventory._fetch_public_text('https://ro-idle.app/info/database?type=items')
            self.assertGreaterEqual(len(sleeps), 1)

            # 2. Oversized response must be rejected cleanly
            class BigResp:
                status = 200
                def read(self, n=-1):
                    return b'x' * (n if n > 0 else 1024)
                def __enter__(self):
                    return self
                def __exit__(self, *a):
                    return False
            sync_inventory.urllib.request.urlopen = lambda req, timeout=20: BigResp()
            with self.assertRaises(RuntimeError):
                sync_inventory._fetch_public_text('https://ro-idle.app/assets/pack.js', max_bytes=1024)
        finally:
            sync_inventory.urllib.request.urlopen = orig_urlopen
            time.sleep = orig_sleep

    def test_version_alignment(self):
        with open(os.path.join(ROOT, 'extras', 'ro-idle-exporter.user.js'), encoding='utf-8') as f:
            txt = f.read()
        self.assertIn(f'@version      {sync_inventory.APP_VERSION}', txt)
        for meta_key in ('@author', '@license      MIT', '@homepageURL', '@supportURL', '@downloadURL', '@updateURL'):
            self.assertIn(meta_key, txt)
        with open(os.path.join(ROOT, 'dashboard.html'), encoding='utf-8') as f:
            html = f.read()
        self.assertIn(f"var APP_VERSION = '{sync_inventory.APP_VERSION}';", html)

    def test_dashboard_embedded_data_parity(self):
        with open(os.path.join(ROOT, 'dashboard.html'), encoding='utf-8') as f:
            html = f.read()
        m_demo = re.search(r'var DEMO_DATA = (\{.*?\});', html)
        m_items = re.search(r'var ITEM_NAMES = (\{.*?\});', html)
        self.assertIsNotNone(m_demo)
        self.assertIsNotNone(m_items)
        demo_html = json.loads(m_demo.group(1))
        items_html = json.loads(m_items.group(1))
        with open(os.path.join(ROOT, 'data', 'sample_inventory.json'), encoding='utf-8') as f:
            demo_disk = json.load(f)
        with open(os.path.join(ROOT, 'data', 'item_names.json'), encoding='utf-8') as f:
            items_disk = {str(k): v[1] for k, v in json.load(f).items()}
        self.assertEqual(demo_html, sync_inventory.build_demo_data())
        self.assertEqual(demo_html, demo_disk)
        self.assertEqual(items_html, items_disk)

    def test_corrupted_dpapi_skips_only_failed_account(self):
        with tempfile.TemporaryDirectory() as td:
            pw_file = os.path.join(td, 'pw.json')
            with open(pw_file, 'w', encoding='utf-8') as f:
                json.dump({'a1': login.DPAPI_PREFIX + '!!!corrupt!!!', 'a2': 'plain_ok'}, f)
            orig_pw, orig_ck = login.PASS_FILE, login.COOKIE_DIR
            orig_run, orig_sleep = subprocess.run, time.sleep
            login.PASS_FILE = pw_file
            login.COOKIE_DIR = os.path.join(td, 'cookies')
            time.sleep = lambda s: None

            def fake_run(cmd, **kw):
                url = [x for x in cmd if x.startswith('http')][0]
                ck_path = cmd[cmd.index('-b') + 1]
                is_a1 = os.path.basename(ck_path).startswith('ck_a1')
                if '/api/auth/login' in url:
                    out = '{"ok": true}\n__HTTP__200'
                elif url.endswith('/api/storage'):
                    if is_a1:
                        out = '{"error":{"code":"UNAUTHENTICATED","message":"請先登入"}}\n__HTTP__401'
                    else:
                        out = '{"storage":{"items":[{"itemId":508,"qty":5}]}}\n__HTTP__200'
                elif url.endswith('/api/characters'):
                    out = '{"characters":[{"id":1,"name":"小騎","job":"knight"}]}\n__HTTP__200'
                else:
                    out = '{"snapshot":{"mapId":"prontera","character":{"name":"小騎","zeny":500},"inventory":[]}}\n__HTTP__200'
                class R:
                    stdout = out
                    returncode = 0
                    stderr = ''
                return R()

            subprocess.run = fake_run
            try:
                out_accts, errs, carried = sync_inventory.sync_accounts(
                    ['a1', 'a2'],
                    {'a1': {}, 'a2': {}},
                    {'a1': '壞密帳', 'a2': '正常帳'},
                    {508: '黃色藥草'},
                    prev_file=os.path.join(td, 'none.json'),
                )
            finally:
                subprocess.run = orig_run
                time.sleep = orig_sleep
                login.PASS_FILE = orig_pw
                login.COOKIE_DIR = orig_ck

            self.assertEqual([a['id'] for a in out_accts], ['a2'])
            self.assertEqual(len(errs), 1)
            self.assertIn('壞密帳', errs[0])
            self.assertEqual(carried, [])

    def test_diagnostic_text_redaction(self):
        raw = (
            '帳號 secret_acc（私密主帳）讀取 C:\\Users\\my_real_name\\Desktop\\passwords.json 失敗，'
            '或 /Users/alice/ro/cookies/ck_secret_acc 異常，密文 dpapi:AQAAANCMnd8BFdERjHo='
        )
        clean = sync_inventory.sanitize_diagnostic_text(
            raw, account_ids=['secret_acc'], labels=['私密主帳'],
        )
        for leaked in ('secret_acc', '私密主帳', 'my_real_name', 'alice', 'AQAAANCMnd'):
            self.assertNotIn(leaked, clean)
        self.assertIn('<account>', clean)
        self.assertIn('<path>', clean)
        self.assertIn('<redacted>', clean)

    def test_dpapi_password_protection_and_legacy_compat(self):
        # Legacy plaintext must always read back seamlessly
        self.assertEqual(login.unprotect_password('legacy_plain_123'), 'legacy_plain_123')
        if login.dpapi_supported():
            enc = login.protect_password('MySecret!密碼123')
            self.assertTrue(enc.startswith(login.DPAPI_PREFIX))
            self.assertNotIn('MySecret', enc)
            self.assertEqual(login.unprotect_password(enc), 'MySecret!密碼123')
            # Double-protect must be idempotent
            self.assertEqual(login.protect_password(enc), enc)
            # Corrupted ciphertext must raise friendly RuntimeError, not raw binascii error
            with self.assertRaises(RuntimeError) as ctx:
                login.unprotect_password(login.DPAPI_PREFIX + '!!!corrupt!!!')
            self.assertIn('密文格式損壞', str(ctx.exception))

    def test_inventory_diff_computation(self):
        prev = {
            'updatedAt': '2026-11-28 00:00',
            'accounts': [{
                'id': 'a1', 'name': '主帳',
                'storage': [
                    {'itemId': 508, 'name': '黃色藥草', 'count': 100},
                    {'itemId': 2316, 'name': '鋼鐵鎧甲', 'count': 1, 'refine': 7, 'cards': [4031]},
                ],
                'characters': [
                    {'name': '小騎', 'zeny': 100000, 'inventory': [{'itemId': 526, 'name': '蜂膠', 'count': 10}]},
                ],
            }],
        }
        curr = {
            'updatedAt': '2026-11-28 01:00',
            'accounts': [{
                'id': 'a1', 'name': '主帳',
                'storage': [
                    {'itemId': 508, 'name': '黃色藥草', 'count': 80},
                    {'itemId': 2316, 'name': '鋼鐵鎧甲', 'count': 1, 'refine': 7, 'cards': [4031]},
                    {'itemId': 4079, 'name': '螳螂卡片', 'count': 2},
                ],
                'characters': [
                    {'name': '小騎', 'zeny': 250000, 'inventory': [{'itemId': 526, 'name': '蜂膠', 'count': 35}]},
                ],
            }],
        }
        diff = sync_inventory.compute_inventory_diff(prev, curr)
        self.assertTrue(diff['available'])
        self.assertEqual(diff['zenyDelta'], 150000)
        self.assertEqual(diff['comparedCount'], 1)
        self.assertEqual(diff['skippedAccounts'], [])
        gained_ids = {x['itemId']: x['delta'] for x in diff['gained']}
        lost_ids = {x['itemId']: x['delta'] for x in diff['lost']}
        self.assertEqual(gained_ids, {526: 25, 4079: 2})
        self.assertEqual(lost_ids, {508: -20})

    def test_carried_accounts_status_and_diff_exclusion(self):
        # 1. Partial sync failure must mark failed account as carried with syncedAt & syncError
        with tempfile.TemporaryDirectory() as td:
            prev_p = os.path.join(td, 'prev.json')
            sync_inventory.write_atomic(prev_p, {
                'updatedAt': '2026-11-28 00:00',
                'accounts': [
                    {
                        'id': 'acc1', 'name': '主帳',
                        'storage': [{'itemId': 508, 'name': '黃色藥草', 'count': 10}],
                        'characters': [{'name': '小騎', 'zeny': 100000, 'inventory': []}],
                    },
                    {
                        'id': 'acc2', 'name': '分身',
                        'storage': [{'itemId': 909, 'name': '傑勒比結晶', 'count': 500}],
                        'characters': [{'name': '小法', 'zeny': 800000, 'inventory': []}],
                    },
                ],
            })
            orig_fetch = sync_inventory.fetch_account
            orig_sleep = time.sleep
            time.sleep = lambda s: None

            def fake_fetch(acc, char_map, label, names_map, on_status=None, stop_event=None):
                if acc == 'acc2':
                    raise login.AccountFail('連線逾時')
                return {
                    'id': acc,
                    'name': label or acc,
                    'syncStatus': 'fresh',
                    'syncedAt': '2026-11-28 01:00',
                    'storage': [{'itemId': 508, 'name': '黃色藥草', 'count': 25}],
                    'characters': [{'name': '小騎', 'zeny': 160000, 'inventory': []}],
                }, 0

            sync_inventory.fetch_account = fake_fetch
            try:
                out_accts, errs, carried_ids = sync_inventory.sync_accounts(
                    ['acc1', 'acc2'],
                    {'acc1': {}, 'acc2': {}},
                    {'acc1': '主帳', 'acc2': '分身'},
                    {508: '黃色藥草', 909: '傑勒比結晶'},
                    prev_file=prev_p,
                )
            finally:
                sync_inventory.fetch_account = orig_fetch
                time.sleep = orig_sleep

            self.assertEqual(carried_ids, ['acc2'])
            self.assertEqual(len(errs), 1)
            by_id = {a['id']: a for a in out_accts}
            self.assertEqual(by_id['acc1']['syncStatus'], 'fresh')
            self.assertEqual(by_id['acc2']['syncStatus'], 'carried')
            self.assertEqual(by_id['acc2']['syncedAt'], '2026-11-28 00:00')
            self.assertIn('連線逾時', by_id['acc2']['syncError'])

            # 2. Diff must exclude carried account (acc2) from both prev and curr so totals/items are accurate
            with open(prev_p, encoding='utf-8') as f:
                prev_snap = json.load(f)
            curr_snap = {
                'updatedAt': '2026-11-28 01:00',
                'carriedAccounts': carried_ids,
                'accounts': out_accts,
            }
            diff = sync_inventory.compute_inventory_diff(prev_snap, curr_snap)
            self.assertTrue(diff['available'])
            self.assertEqual(diff['comparedCount'], 1)
            self.assertEqual(diff['zenyDelta'], 60000)
            self.assertEqual(diff['prevZeny'], 100000)
            self.assertEqual(diff['currZeny'], 160000)
            self.assertEqual([x['itemId'] for x in diff['gained']], [508])
            self.assertEqual(diff['gained'][0]['delta'], 15)
            self.assertEqual(diff['lost'], [])
            self.assertEqual(len(diff['skippedAccounts']), 1)
            self.assertEqual(diff['skippedAccounts'][0]['id'], 'acc2')
            self.assertEqual(diff['skippedAccounts'][0]['syncedAt'], '2026-11-28 00:00')

            # 3. Added or removed accounts must NOT cause fake gains/losses in diff
            curr_changed_set = {
                'updatedAt': '2026-11-28 02:00',
                'accounts': [
                    {
                        'id': 'acc1', 'name': '主帳', 'syncStatus': 'fresh',
                        'storage': [{'itemId': 508, 'name': '黃色藥草', 'count': 15}],
                        'characters': [{'name': '小騎', 'zeny': 110000, 'inventory': []}],
                    },
                    {
                        'id': 'acc3', 'name': '新帳號', 'syncStatus': 'fresh',
                        'storage': [{'itemId': 4079, 'name': '螳螂卡片', 'count': 99}],
                        'characters': [{'name': '新角', 'zeny': 5000000, 'inventory': []}],
                    },
                ],
            }
            diff2 = sync_inventory.compute_inventory_diff(prev_snap, curr_changed_set)
            self.assertEqual(diff2['comparedCount'], 1)
            self.assertEqual(diff2['zenyDelta'], 10000)
            self.assertEqual([x['itemId'] for x in diff2['gained']], [508])
            self.assertEqual(diff2['lost'], [])
            self.assertEqual([a['id'] for a in diff2['addedAccounts']], ['acc3'])
            self.assertEqual([a['id'] for a in diff2['removedAccounts']], ['acc2'])

    def test_dashboard_import_sanitizer_if_node_available(self):
        try:
            r = subprocess.run(['node', '--version'], capture_output=True, text=True)
            if r.returncode != 0:
                self.skipTest('node not available')
        except FileNotFoundError:
            self.skipTest('node not available')
        harness = (
            "const fs = require('fs');\n"
            "const html = fs.readFileSync(process.argv[1], 'utf8');\n"
            "const m = html.match(/function sanitizeImportedData[\\s\\S]*?function hydrateData/);\n"
            "if (!m) throw new Error('sanitizeImportedData not found');\n"
            "const code = m[0].replace(/function hydrateData$/, '') + '\\nreturn sanitizeImportedData;';\n"
            "const sanitize = new Function(code)();\n"
            "// 1. Invalid top-level must throw\n"
            "for (const bad of [null, {}, [], { accounts: 'nope' }, { accounts: [{ id: '   ' }] }]) {\n"
            "  let threw = false;\n"
            "  try { sanitize(bad, 'bad.json'); } catch (e) { threw = true; }\n"
            "  if (!threw) throw new Error('should have thrown for ' + JSON.stringify(bad));\n"
            "}\n"
            "// 2. Malformed fields repaired tolerantly without crashing\n"
            "const r1 = sanitize({\n"
            "  updatedAt: '2026-11-28 11:00',\n"
            "  accounts: [\n"
            "    { id: 'test', storage: 'invalid', characters: null },\n"
            "    { id: 'test', name: '覆蓋', storage: [\n"
            "      { itemId: 508, count: 5, cards: [4031, -1, 'bad'], refine: '7' },\n"
            "      { itemId: -2, count: 3 },\n"
            "      { itemId: 1.5, count: 2 },\n"
            "      { itemId: 501, count: -9 },\n"
            "      { itemId: 502, count: 0 }\n"
            "    ], characters: [{ name: '小騎', zeny: -100, inventory: 'oops' }] }\n"
            "  ]\n"
            "}, 'mix.json');\n"
            "if (r1.data.accounts.length !== 2) throw new Error('expected 2 accounts');\n"
            "if (!Array.isArray(r1.data.accounts[0].storage) || !Array.isArray(r1.data.accounts[0].characters)) throw new Error('not repaired to arrays');\n"
            "const st2 = r1.data.accounts[1].storage;\n"
            "if (st2.length !== 1 || st2[0].itemId !== 508 || st2[0].refine !== 7 || st2[0].cards.length !== 1 || st2[0].cards[0] !== 4031) throw new Error('bad item sanitize: ' + JSON.stringify(st2));\n"
            "const ch2 = r1.data.accounts[1].characters[0];\n"
            "if (ch2.zeny !== 0 || !Array.isArray(ch2.inventory)) throw new Error('bad char sanitize: ' + JSON.stringify(ch2));\n"
            "if (r1.stats.skippedItems !== 3) throw new Error('expected 3 skippedItems, got ' + r1.stats.skippedItems);\n"
            "if (r1.stats.duplicateIds.indexOf('test') === -1) throw new Error('missing duplicate id warning');\n"
            "if (r1.warnings.length < 4) throw new Error('expected warnings, got ' + JSON.stringify(r1.warnings));\n"
            "// 3. Legacy character-level storage must still be returned by accountStorage()\n"
            "const m2 = html.match(/function accountStorage[\\s\\S]*?function allCharacters/);\n"
            "if (!m2) throw new Error('accountStorage not found');\n"
            "const accountStorage = new Function(m2[0].replace(/function allCharacters$/, '') + '\\nreturn accountStorage;')();\n"
            "const rLeg = sanitize({ accounts: [{ id: 'leg', characters: [{ name: 'c1', zeny: 0, inventory: [], storage: [{ itemId: 508, count: 7 }] }] }] }, 'leg.json');\n"
            "const legSt = accountStorage(rLeg.data.accounts[0]);\n"
            "if (legSt.length !== 1 || legSt[0].itemId !== 508 || legSt[0].count !== 7) throw new Error('legacy storage lost: ' + JSON.stringify(legSt));\n"
        )
        r = subprocess.run(
            ['node', '-e', harness, os.path.join(ROOT, 'dashboard.html')],
            capture_output=True, text=True,
        )
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_exporter_js_logic_if_node_available(self):
        try:
            r = subprocess.run(['node', '--version'], capture_output=True, text=True)
            if r.returncode != 0:
                self.skipTest('node not available')
        except FileNotFoundError:
            self.skipTest('node not available')
        with open(os.path.join(ROOT, 'extras', 'ro-idle-exporter.user.js'), encoding='utf-8') as f:
            src = f.read()
        # Extract pure helpers (hashAccountId, makeAccountId, normalizeItems) and test edge cases
        harness = (
            "const fs = require('fs');\n"
            "const src = fs.readFileSync(process.argv[1], 'utf8');\n"
            "const m1 = src.match(/function hashAccountId[\\s\\S]*?function formatNow/);\n"
            "if (!m1) throw new Error('helpers not found');\n"
            "const code = m1[0].replace(/function formatNow$/, '') + '\\nreturn { makeAccountId, extractEquippedUids, normalizeItems };';\n"
            "const { makeAccountId, extractEquippedUids, normalizeItems } = new Function(code)();\n"
            "const idA = makeAccountId('主帳@1');\n"
            "const idB = makeAccountId('主帳#1');\n"
            "if (idA === idB) throw new Error('acctId collision: ' + idA);\n"
            "if (idA !== makeAccountId('主帳@1')) throw new Error('acctId not deterministic');\n"
            "const eq = extractEquippedUids({ armor: { uid: 'u1' }, weapon: 'u2', bad: ['x'], none: null });\n"
            "if (eq.length !== 2 || eq.indexOf('u1') === -1 || eq.indexOf('u2') === -1) throw new Error('bad eq: ' + JSON.stringify(eq));\n"
            "const items = normalizeItems([\n"
            "  {itemId: 501, qty: 0}, {itemId: 502, qty: -5}, {itemId: -5, qty: 2}, {itemId: 1.5, qty: 2},\n"
            "  {uid: 'u1', itemId: 2316, qty: 1, refine: 7}, {itemId: 508, qty: 3}\n"
            "], eq);\n"
            "if (items.length !== 2) throw new Error('bad normalize count: ' + JSON.stringify(items));\n"
            "const armor = items.find((x) => x.itemId === 2316);\n"
            "if (!armor || !armor.equipped || armor.refine !== 7) throw new Error('bad armor: ' + JSON.stringify(armor));\n"
            "if (items.some((x) => x.itemId === 502)) throw new Error('negative qty leaked');\n"
        )
        r = subprocess.run(
            ['node', '-e', harness, os.path.join(ROOT, 'extras', 'ro-idle-exporter.user.js')],
            capture_output=True, text=True,
        )
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_auto_refresh_items_when_unknown_and_stale(self):
        with tempfile.TemporaryDirectory() as td:
            cache_p = os.path.join(td, 'item_names_cache.json')
            orig_upd = sync_inventory.update_item_names_cache
            calls = []

            def fake_update(base_url=None, cache_path=None, timeout=20, stop_event=None):
                calls.append(cache_path)
                with open(cache_path, 'w', encoding='utf-8') as f:
                    json.dump({'items': {'999999': [1, '測試新道具']}}, f, ensure_ascii=False)
                return {999999: '測試新道具'}

            sync_inventory.update_item_names_cache = fake_update
            try:
                # 1. All names known + missing cache -> should NOT refresh
                known_accts = [{'id': 'a1', 'storage': [{'itemId': 501, 'name': '紅色藥水', 'count': 1}], 'characters': []}]
                self.assertFalse(sync_inventory.maybe_refresh_item_names(known_accts, cache_path=cache_p))
                self.assertEqual(len(calls), 0)

                # 2. Unknown numeric ID + missing cache -> SHOULD refresh and fill name
                unk_accts = [{'id': 'a1', 'storage': [{'itemId': 999999, 'name': '999999', 'count': 2}], 'characters': []}]
                self.assertTrue(sync_inventory.maybe_refresh_item_names(unk_accts, cache_path=cache_p))
                self.assertEqual(len(calls), 1)
                self.assertEqual(unk_accts[0]['storage'][0]['name'], '測試新道具')

                # 3. Unknown numeric ID + fresh cache (<12h) -> should NOT refresh again
                unk2 = [{'id': 'a1', 'storage': [{'itemId': 888888, 'name': '888888', 'count': 1}], 'characters': []}]
                self.assertFalse(sync_inventory.maybe_refresh_item_names(unk2, cache_path=cache_p))
                self.assertEqual(len(calls), 1)

                # 4. Unknown numeric ID + stale cache (>12h) -> SHOULD refresh again
                old_ts = time.time() - (13 * 3600)
                os.utime(cache_p, (old_ts, old_ts))
                self.assertTrue(sync_inventory.maybe_refresh_item_names(unk2, cache_path=cache_p))
                self.assertEqual(len(calls), 2)

                # 5. StopRun during auto-refresh must propagate (not swallowed)
                os.utime(cache_p, (old_ts, old_ts))
                def fake_stop(*a, **kw):
                    raise login.StopRun('HTTP 429')
                sync_inventory.update_item_names_cache = fake_stop
                with self.assertRaises(login.StopRun):
                    sync_inventory.maybe_refresh_item_names(unk2, cache_path=cache_p)
            finally:
                sync_inventory.update_item_names_cache = orig_upd

    def test_repo_hygiene_and_line_endings(self):
        self.assertTrue(os.path.isfile(os.path.join(ROOT, 'LICENSE')))
        self.assertTrue(os.path.isfile(os.path.join(ROOT, 'data', 'item_names.json')))
        self.assertTrue(os.path.isfile(os.path.join(ROOT, 'extras', 'ro-idle-exporter.user.js')))
        self.assertGreater(len(sync_inventory.load_item_names()), 1000)

        with open(os.path.join(ROOT, '.gitignore'), encoding='utf-8') as f:
            gitignore = f.read()
        for must_ignore in ('accounts.json', 'passwords.json', 'cookies/', 'inventory.json'):
            self.assertIn(must_ignore, gitignore)

        with open(os.path.join(ROOT, 'start.bat'), 'rb') as f:
            bat_bytes = f.read()
        self.assertIn(b'\r\n', bat_bytes)
        self.assertEqual(bat_bytes.count(b'\n'), bat_bytes.count(b'\r\n'))

        with open(os.path.join(ROOT, 'start.command'), 'rb') as f:
            cmd_bytes = f.read()
        self.assertNotIn(b'\r\n', cmd_bytes)

        forbidden = [s.strip() for s in os.environ.get('RO_FORBIDDEN_STRINGS', '').split(',') if s.strip()]
        if forbidden:
            skip_dirs = {'.git', 'cookies', '__pycache__'}
            for dirpath, dirnames, filenames in os.walk(ROOT):
                dirnames[:] = [d for d in dirnames if d not in skip_dirs]
                for fn in filenames:
                    if fn in ('test_viewer.py', 'accounts.json', 'passwords.json', 'inventory.json'):
                        continue
                    p = os.path.join(dirpath, fn)
                    with open(p, encoding='utf-8', errors='ignore') as f:
                        txt = f.read()
                    for bad in forbidden:
                        self.assertNotIn(bad, txt, f'Leak {bad} in {p}')


class TestLiveLocalServer(unittest.TestCase):
    def test_host_csrf_cookie_cleanup_and_password_isolation(self):
        with tempfile.TemporaryDirectory() as td:
            orig_acc = sync_inventory.ACCOUNTS_FILE
            orig_out = sync_inventory.OUT_FILE
            orig_prev = sync_inventory.PREV_FILE
            orig_pw = login.PASS_FILE
            orig_ck = login.COOKIE_DIR
            sync_inventory.ACCOUNTS_FILE = os.path.join(td, 'accounts.json')
            sync_inventory.OUT_FILE = os.path.join(td, 'inventory.json')
            sync_inventory.PREV_FILE = os.path.join(td, 'inventory_prev.json')
            login.PASS_FILE = os.path.join(td, 'passwords.json')
            login.COOKIE_DIR = os.path.join(td, 'cookies')

            httpd = srv_mod.create_server(0)
            port = httpd.server_address[1]
            t = threading.Thread(target=httpd.serve_forever, daemon=True)
            t.start()
            base = f'http://127.0.0.1:{port}'
            try:
                # 1. DNS rebinding guard: evil Host header must be rejected on GET & POST
                req_rebind_get = urllib.request.Request(base + '/', headers={'Host': 'evil.example'})
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req_rebind_get)
                self.assertEqual(ctx.exception.code, 403)

                req_rebind_post = urllib.request.Request(
                    base + '/api/sync/stop', data=b'{}', method='POST',
                    headers={'Host': 'evil.example', 'X-CSRF-Token': srv_mod.CSRF_TOKEN},
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req_rebind_post)
                self.assertEqual(ctx.exception.code, 403)

                # 2. Normal localhost GET works
                html = urllib.request.urlopen(base + '/').read().decode('utf-8')
                self.assertIn('__RO_LOCAL_SERVER__=true', html)
                d = json.loads(urllib.request.urlopen(base + '/api/data').read().decode('utf-8'))
                self.assertEqual(len(d['accounts']), 3)

                # 3. POST without CSRF or with cross-site Origin must return 403
                req_bad = urllib.request.Request(
                    base + '/api/accounts',
                    data=json.dumps({'id': 'a1', 'password': 'secret'}).encode('utf-8'),
                    headers={'Content-Type': 'application/json'},
                    method='POST',
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req_bad)
                self.assertEqual(ctx.exception.code, 403)

                req_bad_origin = urllib.request.Request(
                    base + '/api/sync/stop', data=b'{}', method='POST',
                    headers={'X-CSRF-Token': srv_mod.CSRF_TOKEN, 'Origin': 'https://evil.example'},
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req_bad_origin)
                self.assertEqual(ctx.exception.code, 403)

                # Non-ASCII CSRF token must return 403 cleanly (not raise TypeError in compare_digest)
                req_non_ascii_csrf = urllib.request.Request(
                    base + '/api/sync/stop', data=b'{}', method='POST',
                    headers={'X-CSRF-Token': 'bad-token-\xe9'},
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req_non_ascii_csrf)
                self.assertEqual(ctx.exception.code, 403)

                # 4. Save account, never leak password, and delete account also removes cookie file
                req_ok = urllib.request.Request(
                    base + '/api/accounts',
                    data=json.dumps({'id': 'a1', 'label': '測試主帳', 'password': 'TOP_SECRET_PW'}).encode('utf-8'),
                    headers={'Content-Type': 'application/json', 'X-CSRF-Token': srv_mod.CSRF_TOKEN},
                    method='POST',
                )
                res = json.loads(urllib.request.urlopen(req_ok).read().decode('utf-8'))
                self.assertEqual(len(res['accounts']), 1)
                self.assertTrue(res['accounts'][0]['hasPassword'])
                self.assertNotIn('TOP_SECRET_PW', json.dumps(res))
                if login.dpapi_supported():
                    with open(login.PASS_FILE, encoding='utf-8') as f:
                        pw_disk = json.load(f)
                    self.assertTrue(pw_disk['a1'].startswith(login.DPAPI_PREFIX))
                    self.assertNotIn('TOP_SECRET_PW', json.dumps(pw_disk))
                    self.assertEqual(login._get_password('a1'), 'TOP_SECRET_PW')

                ck_file = login._cookie_path('a1')
                with open(ck_file, 'w', encoding='utf-8') as f:
                    f.write('# cookie')
                self.assertTrue(os.path.isfile(ck_file))

                req_del = urllib.request.Request(
                    base + '/api/accounts',
                    data=json.dumps({'action': 'delete', 'id': 'a1'}).encode('utf-8'),
                    headers={'Content-Type': 'application/json', 'X-CSRF-Token': srv_mod.CSRF_TOKEN},
                    method='POST',
                )
                res_del = json.loads(urllib.request.urlopen(req_del).read().decode('utf-8'))
                self.assertEqual(res_del['accounts'], [])
                self.assertFalse(os.path.isfile(ck_file))

                # 5. GET /api/diff (unavailable when no prev, available when prev+curr exist)
                d_none = json.loads(urllib.request.urlopen(base + '/api/diff').read().decode('utf-8'))
                self.assertFalse(d_none['available'])
                sync_inventory.write_atomic(sync_inventory.PREV_FILE, {
                    'updatedAt': '2026-11-28 00:00',
                    'accounts': [{'id': 'a1', 'storage': [{'itemId': 508, 'name': '黃色藥草', 'count': 5}], 'characters': [{'name': 'c1', 'zeny': 100, 'inventory': []}]}],
                })
                sync_inventory.write_atomic(sync_inventory.OUT_FILE, {
                    'updatedAt': '2026-11-28 01:00',
                    'accounts': [{'id': 'a1', 'storage': [{'itemId': 508, 'name': '黃色藥草', 'count': 12}], 'characters': [{'name': 'c1', 'zeny': 350, 'inventory': []}]}],
                })
                d_ok = json.loads(urllib.request.urlopen(base + '/api/diff').read().decode('utf-8'))
                self.assertTrue(d_ok['available'])
                self.assertEqual(d_ok['zenyDelta'], 250)
                self.assertEqual(d_ok['gained'][0]['delta'], 7)

                # 6. GET /api/item-names returns item map, POST /api/items/refresh enforces cooldown, POST /api/sync/stop returns 200
                imap = json.loads(urllib.request.urlopen(base + '/api/item-names').read().decode('utf-8'))
                self.assertGreater(len(imap), 1000)

                orig_upd_srv = sync_inventory.update_item_names_cache
                srv_mod._LAST_ITEM_REFRESH_TS = 0.0
                sync_inventory.update_item_names_cache = lambda: {1752: '火箭矢'}
                try:
                    req_ref1 = urllib.request.Request(
                        base + '/api/items/refresh', data=b'{}',
                        headers={'X-CSRF-Token': srv_mod.CSRF_TOKEN}, method='POST',
                    )
                    r_ref = json.loads(urllib.request.urlopen(req_ref1).read().decode('utf-8'))
                    self.assertEqual(r_ref['count'], 1)
                    # Immediate second refresh must be rejected with 429 cooldown
                    req_ref2 = urllib.request.Request(
                        base + '/api/items/refresh', data=b'{}',
                        headers={'X-CSRF-Token': srv_mod.CSRF_TOKEN}, method='POST',
                    )
                    with self.assertRaises(urllib.error.HTTPError) as ctx:
                        urllib.request.urlopen(req_ref2)
                    self.assertEqual(ctx.exception.code, 429)
                finally:
                    sync_inventory.update_item_names_cache = orig_upd_srv
                    srv_mod._LAST_ITEM_REFRESH_TS = 0.0

                req_stop_ok = urllib.request.Request(
                    base + '/api/sync/stop', data=b'{}',
                    headers={'X-CSRF-Token': srv_mod.CSRF_TOKEN}, method='POST',
                )
                st_stop = json.loads(urllib.request.urlopen(req_stop_ok).read().decode('utf-8'))
                self.assertIs(st_stop.get('running'), False)

                # 7. GET /api/diagnostics must return rich sanitized metadata and never leak account ID, label, password, or paths
                sync_inventory.write_atomic(sync_inventory.ACCOUNTS_FILE, {
                    'accounts': {'priv_acc': {}},
                    'labels': {'priv_acc': '秘密帳號'},
                })
                sync_inventory.write_atomic(login.PASS_FILE, {
                    'priv_acc': login.protect_password('TOP_SECRET_PW'),
                })
                sync_inventory.write_atomic(sync_inventory.OUT_FILE, {
                    'updatedAt': '2026-11-28 01:00',
                    'partialErrors': ['秘密帳號：讀取 C:\\Users\\realuser\\ck 逾時'],
                    'accounts': [],
                })
                orig_sync_msg = srv_mod._SYNC_STATE['message']
                orig_sync_err = srv_mod._SYNC_STATE['error']
                orig_events = list(srv_mod._RECENT_EVENTS)
                with srv_mod._SYNC_LOCK:
                    srv_mod._SYNC_STATE['message'] = '秘密帳號 讀取 C:\\Users\\realuser\\app\\passwords.json 失敗'
                    srv_mod._SYNC_STATE['error'] = 'priv_acc：連線逾時'
                    srv_mod._RECENT_EVENTS.append('19:00:00 同步失敗：priv_acc 逾時')
                try:
                    diag = json.loads(urllib.request.urlopen(base + '/api/diagnostics').read().decode('utf-8'))
                finally:
                    with srv_mod._SYNC_LOCK:
                        srv_mod._SYNC_STATE['message'] = orig_sync_msg
                        srv_mod._SYNC_STATE['error'] = orig_sync_err
                        srv_mod._RECENT_EVENTS.clear()
                        srv_mod._RECENT_EVENTS.extend(orig_events)
                self.assertEqual(diag['version'], sync_inventory.APP_VERSION)
                self.assertEqual(diag['configuredAccounts'], 1)
                self.assertEqual(diag['passwordsConfigured'], 1)
                self.assertGreater(diag['builtinItemNames'], 1000)
                self.assertTrue(bool(diag['curl']))
                self.assertEqual(diag['snapshotUpdatedAt'], '2026-11-28 01:00')
                self.assertEqual(len(diag['snapshotPartialErrors']), 1)
                self.assertGreaterEqual(len(diag['recentEvents']), 1)
                diag_blob = json.dumps(diag, ensure_ascii=False)
                for secret in ('priv_acc', '秘密帳號', 'realuser', 'TOP_SECRET_PW'):
                    self.assertNotIn(secret, diag_blob)
                self.assertIn('<account>', diag['lastSync']['error'])
                self.assertIn('<path>', diag['lastSync']['message'])
                self.assertIn('<account>', diag['snapshotPartialErrors'][0])
                self.assertIn('<account>', diag['recentEvents'][-1])
            finally:
                httpd.shutdown()
                httpd.server_close()
                sync_inventory.ACCOUNTS_FILE = orig_acc
                sync_inventory.OUT_FILE = orig_out
                sync_inventory.PREV_FILE = orig_prev
                login.PASS_FILE = orig_pw
                login.COOKIE_DIR = orig_ck

    def test_sync_background_lifecycle_conflict_cancel_and_diff(self):
        with tempfile.TemporaryDirectory() as td:
            orig_acc = sync_inventory.ACCOUNTS_FILE
            orig_out = sync_inventory.OUT_FILE
            orig_prev = sync_inventory.PREV_FILE
            orig_pw = login.PASS_FILE
            orig_ck = login.COOKIE_DIR
            orig_sync_fn = sync_inventory.sync_accounts
            orig_state = dict(srv_mod._SYNC_STATE)

            sync_inventory.ACCOUNTS_FILE = os.path.join(td, 'accounts.json')
            sync_inventory.OUT_FILE = os.path.join(td, 'inventory.json')
            sync_inventory.PREV_FILE = os.path.join(td, 'inventory_prev.json')
            login.PASS_FILE = os.path.join(td, 'passwords.json')
            login.COOKIE_DIR = os.path.join(td, 'cookies')

            sync_inventory.write_atomic(sync_inventory.ACCOUNTS_FILE, {
                'accounts': {'acc1': {}, 'acc2': {}},
                'labels': {'acc1': '主帳', 'acc2': '分身'},
            })
            # Seed an initial snapshot on disk
            sync_inventory.write_atomic(sync_inventory.OUT_FILE, {
                'updatedAt': '2026-11-28 10:00',
                'source': 'sync',
                'accounts': [
                    {
                        'id': 'acc1', 'name': '主帳', 'syncStatus': 'fresh', 'syncedAt': '2026-11-28 10:00',
                        'storage': [{'itemId': 508, 'name': '黃色藥草', 'count': 10}],
                        'characters': [{'name': '小騎', 'zeny': 100000, 'inventory': []}],
                    },
                    {
                        'id': 'acc2', 'name': '分身', 'syncStatus': 'fresh', 'syncedAt': '2026-11-28 10:00',
                        'storage': [{'itemId': 909, 'name': '傑勒比結晶', 'count': 50}],
                        'characters': [{'name': '小法', 'zeny': 200000, 'inventory': []}],
                    },
                ],
            })

            httpd = srv_mod.create_server(0)
            port = httpd.server_address[1]
            t = threading.Thread(target=httpd.serve_forever, daemon=True)
            t.start()
            base = f'http://127.0.0.1:{port}'

            def post_json(path):
                req = urllib.request.Request(
                    base + path, data=b'{}',
                    headers={'X-CSRF-Token': srv_mod.CSRF_TOKEN}, method='POST',
                )
                return json.loads(urllib.request.urlopen(req).read().decode('utf-8'))

            def wait_idle(timeout=5.0):
                end = time.time() + timeout
                while time.time() < end:
                    st = json.loads(urllib.request.urlopen(base + '/api/sync/status').read().decode('utf-8'))
                    if not st.get('running'):
                        return st
                    time.sleep(0.03)
                self.fail('sync worker did not finish in time')

            try:
                # 1. Start sync, verify 409 on duplicate start, then cancel via /api/sync/stop without overwriting disk
                started_ev = threading.Event()

                def blocking_sync(targets, accounts, labels, names_map, on_status=None, on_done=None, prev_file=None, stop_event=None):
                    started_ev.set()
                    if stop_event is not None and stop_event.wait(3.0):
                        raise sync_inventory.SyncCancelled('使用者已手動停止同步')
                    return [], [], []

                sync_inventory.sync_accounts = blocking_sync
                st1 = post_json('/api/sync')
                self.assertTrue(st1['running'])
                self.assertTrue(started_ev.wait(2.0))

                # Concurrent /api/sync must return 409 Conflict
                req_dup = urllib.request.Request(
                    base + '/api/sync', data=b'{}',
                    headers={'X-CSRF-Token': srv_mod.CSRF_TOKEN}, method='POST',
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req_dup)
                self.assertEqual(ctx.exception.code, 409)

                # Stop active sync cleanly
                post_json('/api/sync/stop')
                st_done = wait_idle()
                self.assertEqual(st_done['error'], 'cancelled')
                with open(sync_inventory.OUT_FILE, encoding='utf-8') as f:
                    after_cancel = json.load(f)
                self.assertEqual(after_cancel['updatedAt'], '2026-11-28 10:00')
                self.assertFalse(os.path.isfile(sync_inventory.PREV_FILE))

                # 2. Successful sync with partial carried account -> creates inventory_prev.json & accurate /api/diff
                seen_targets = []

                def partial_ok_sync(targets, accounts, labels, names_map, on_status=None, on_done=None, prev_file=None, stop_event=None):
                    seen_targets.extend(targets)
                    if on_done:
                        on_done(len(targets))
                    return (
                        [
                            {
                                'id': 'acc1', 'name': '主帳', 'syncStatus': 'fresh', 'syncedAt': '2026-11-28 11:00',
                                'storage': [{'itemId': 508, 'name': '黃色藥草', 'count': 30}],
                                'characters': [{'name': '小騎', 'zeny': 175000, 'inventory': []}],
                            },
                            {
                                'id': 'acc2', 'name': '分身', 'syncStatus': 'carried', 'syncedAt': '2026-11-28 10:00',
                                'syncError': '連線逾時',
                                'storage': [{'itemId': 909, 'name': '傑勒比結晶', 'count': 50}],
                                'characters': [{'name': '小法', 'zeny': 200000, 'inventory': []}],
                            },
                        ],
                        ['分身：連線逾時'],
                        ['acc2'],
                    )

                sync_inventory.sync_accounts = partial_ok_sync
                post_json('/api/sync')
                st_ok = wait_idle()
                self.assertEqual(st_ok['error'], '')
                self.assertEqual(seen_targets, ['acc1', 'acc2'])
                self.assertTrue(os.path.isfile(sync_inventory.PREV_FILE))

                diff = json.loads(urllib.request.urlopen(base + '/api/diff').read().decode('utf-8'))
                self.assertTrue(diff['available'])
                self.assertEqual(diff['comparedCount'], 1)
                self.assertEqual(diff['zenyDelta'], 75000)
                self.assertEqual(diff['gained'][0]['delta'], 20)
                self.assertEqual(len(diff['skippedAccounts']), 1)
                self.assertEqual(diff['skippedAccounts'][0]['id'], 'acc2')
            finally:
                httpd.shutdown()
                httpd.server_close()
                sync_inventory.sync_accounts = orig_sync_fn
                with srv_mod._SYNC_LOCK:
                    srv_mod._SYNC_STATE.clear()
                    srv_mod._SYNC_STATE.update(orig_state)
                srv_mod._SYNC_STOP.clear()
                sync_inventory.ACCOUNTS_FILE = orig_acc
                sync_inventory.OUT_FILE = orig_out
                sync_inventory.PREV_FILE = orig_prev
                login.PASS_FILE = orig_pw
                login.COOKIE_DIR = orig_ck


if __name__ == '__main__':
    unittest.main(verbosity=2)
