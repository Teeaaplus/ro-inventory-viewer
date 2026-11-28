#!/usr/bin/env python3
"""RO Inventory Viewer v2.0.0 合規防線、資料一致與前端核心邏輯測試（標準 unittest 格式）。"""
import json
import os
import re
import subprocess
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP_VERSION = '2.0.2'


class TestViewerComplianceAndCore(unittest.TestCase):
    def test_no_external_login_or_server_files(self):
        # 依遊戲規範禁止網頁外程式自動登入，確認相關檔案已徹底移除
        for removed in (
            os.path.join('src', 'login.py'),
            os.path.join('src', 'sync_inventory.py'),
            os.path.join('src', 'server.py'),
            'start.bat',
            'start.command',
            os.path.join('data', 'accounts.example.json'),
            os.path.join('data', 'passwords.example.json'),
        ):
            self.assertFalse(os.path.exists(os.path.join(ROOT, removed)), f'Should be removed: {removed}')

    def test_exporter_strict_readonly_manual_compliance(self):
        exp_path = os.path.join(ROOT, 'extras', 'ro-idle-exporter.user.js')
        with open(exp_path, encoding='utf-8') as f:
            txt = f.read()

        # Metadata & version alignment
        self.assertIn(f'@version      {APP_VERSION}', txt)
        for meta in ('@author', '@license      MIT', '@homepageURL', '@supportURL', '@downloadURL', '@updateURL', '@grant        none'):
            self.assertIn(meta, txt)

        # Must NEVER log in, mutate game state, or run periodic timers
        for forbidden in ('/api/auth/login', 'setInterval', "method: 'POST'", 'method: "POST"', 'PUT', 'DELETE', 'PATCH'):
            self.assertNotIn(forbidden, txt, f'Forbidden construct in exporter: {forbidden}')

        # Must only fetch read-only endpoints with deferCatchup=1
        self.assertIn("method: 'GET'", txt)
        self.assertIn('/api/storage', txt)
        self.assertIn('/api/characters', txt)
        self.assertIn('deferCatchup=1', txt)

    def test_dashboard_security_xss_and_no_server_hooks(self):
        with open(os.path.join(ROOT, 'dashboard.html'), encoding='utf-8') as f:
            html = f.read()

        self.assertIn(f"var APP_VERSION = '{APP_VERSION}';", html)
        for sink in ('innerHTML', 'insertAdjacentHTML', 'document.write', 'eval('):
            self.assertNotIn(sink, html, f'Unsafe DOM sink found: {sink}')
        for legacy_api in ('__RO_LOCAL_SERVER__', '/api/sync', '/api/accounts', '/api/auth/login', 'passwords.json'):
            self.assertNotIn(legacy_api, html, f'Legacy external-login reference found: {legacy_api}')

    def test_embedded_data_parity_and_repo_hygiene(self):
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

        self.assertEqual(demo_html, demo_disk)
        self.assertEqual(len(demo_html['accounts']), 3)
        self.assertEqual([len(a['characters']) for a in demo_html['accounts']], [4, 4, 6])
        self.assertEqual(items_html, items_disk)
        self.assertGreater(len(items_html), 1000)

        # Required repo files & .gitignore coverage
        for req_file in (
            'LICENSE',
            'README.md',
            os.path.join('.github', 'ISSUE_TEMPLATE', 'bug_report.md'),
            os.path.join('.github', 'workflows', 'ci.yml'),
            os.path.join('.github', 'workflows', 'pages.yml'),
        ):
            self.assertTrue(os.path.isfile(os.path.join(ROOT, req_file)), f'Missing {req_file}')

        with open(os.path.join(ROOT, '.gitignore'), encoding='utf-8') as f:
            gi = f.read()
        for must_ignore in ('inventory.json', 'ro-inv-*.json', '*.csv', 'accounts.json', 'passwords.json', 'cookies/'):
            self.assertIn(must_ignore, gi)

        # Zero emojis in project files
        emoji_re = re.compile(r'[\U0001F300-\U0001FAFF\u2600-\u27BF]')
        for rel in (
            'dashboard.html',
            'README.md',
            os.path.join('extras', 'ro-idle-exporter.user.js'),
            os.path.join('.github', 'ISSUE_TEMPLATE', 'bug_report.md'),
            os.path.join('.github', 'workflows', 'ci.yml'),
            os.path.join('.github', 'workflows', 'pages.yml'),
            os.path.join('tests', 'test_viewer.py'),
        ):
            with open(os.path.join(ROOT, rel), encoding='utf-8') as f:
                self.assertIsNone(emoji_re.search(f.read()), f'Emoji found in {rel}')

    def _require_node(self):
        try:
            r = subprocess.run(['node', '--version'], capture_output=True, text=True)
            if r.returncode != 0:
                self.skipTest('node not available')
        except FileNotFoundError:
            self.skipTest('node not available')

    def test_exporter_js_helpers(self):
        self._require_node()
        harness = (
            "const fs = require('fs');\n"
            "const src = fs.readFileSync(process.argv[1], 'utf8');\n"
            "const m = src.match(/function hashAccountId[\\s\\S]*?function formatNow/);\n"
            "if (!m) throw new Error('exporter helpers not found');\n"
            "const code = m[0].replace(/function formatNow$/, '') + '\\nreturn { makeAccountId, extractEquippedUids, normalizeItems, clampPosition, parsePackItems, applyItemNames, collectUsedCardNames };';\n"
            "const { makeAccountId, extractEquippedUids, normalizeItems, clampPosition, parsePackItems, applyItemNames, collectUsedCardNames } = new Function(code)();\n"
            "const c1 = clampPosition(-50, 9999, 100, 40, 1280, 800);\n"
            "if (c1.left !== 8 || c1.top !== 752) throw new Error('bad clamp: ' + JSON.stringify(c1));\n"
            "const c2 = clampPosition(200, 150, 100, 40, 1280, 800);\n"
            "if (c2.left !== 200 || c2.top !== 150) throw new Error('bad clamp passthrough: ' + JSON.stringify(c2));\n"
            "const sampleJs = 'var e={items:[{id:1752,name:`火箭矢`,weight:2},{id:4500,name:`新卡片`,weight:1}],equipment:[{id:2316,name:`鋼鐵鎧甲`,slots:1}]};';\n"
            "const parsed = parsePackItems(sampleJs);\n"
            "if (parsed['1752'] !== '火箭矢' || parsed['2316'] !== '鋼鐵鎧甲[1]') throw new Error('bad parsePackItems: ' + JSON.stringify(parsed));\n"
            "const testSt = [{ itemId: 1752, name: '', count: 50, cards: [4500] }];\n"
            "applyItemNames(testSt, parsed);\n"
            "if (testSt[0].name !== '火箭矢') throw new Error('applyItemNames failed');\n"
            "const cNames = collectUsedCardNames(testSt, [], parsed);\n"
            "if (cNames['4500'] !== '新卡片') throw new Error('collectUsedCardNames failed: ' + JSON.stringify(cNames));\n"
            "const idA = makeAccountId('主帳@1');\n"
            "const idB = makeAccountId('主帳#1');\n"
            "if (idA === idB) throw new Error('acctId collision: ' + idA);\n"
            "if (idA !== makeAccountId('主帳@1')) throw new Error('acctId not deterministic');\n"
            "const eq = extractEquippedUids({ armor: { uid: 'u1' }, weapon: 'u2', bad: ['x'], none: null });\n"
            "if (eq.length !== 2 || !eq.includes('u1') || !eq.includes('u2')) throw new Error('bad eq: ' + JSON.stringify(eq));\n"
            "const items = normalizeItems([\n"
            "  {itemId: 501, qty: 0}, {itemId: 502, qty: -5}, {itemId: -5, qty: 2}, {itemId: 1.5, qty: 2},\n"
            "  {uid: 'u1', itemId: 2316, qty: 1, refine: 7, cards: [4031]}, {itemId: 508, qty: 3}\n"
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

    def test_dashboard_import_history_diff_and_csv_export(self):
        self._require_node()
        harness = (
            "const fs = require('fs');\n"
            "const html = fs.readFileSync(process.argv[1], 'utf8');\n"
            "const mItems = html.match(/var ITEM_NAMES = (\\{.*?\\});/);\n"
            "const mRes = html.match(/function resolveName[\\s\\S]*?function itemGroupKey/);\n"
            "const mSan = html.match(/function sanitizeImportedData[\\s\\S]*?function hydrateData/);\n"
            "const mSt = html.match(/function accountStorage[\\s\\S]*?function allCharacters/);\n"
            "const mCore = html.match(/var HISTORY_STORAGE_KEY[\\s\\S]*?\\/\\* ---------- UI 互動與本機歷史管理 ---------- \\*\\//);\n"
            "if (!mItems || !mRes || !mSan || !mSt || !mCore) throw new Error('dashboard helpers not found');\n"
            "const code = [\n"
            "  'var state = {};',\n"
            "  'var ITEM_NAMES = ' + mItems[1] + ';',\n"
            "  mRes[0].replace(/function itemGroupKey$/, ''),\n"
            "  mSan[0].replace(/function hydrateData$/, ''),\n"
            "  mSt[0].replace(/function allCharacters$/, ''),\n"
            "  mCore[0].replace(/\\/\\* ---------- UI 互動與本機歷史管理 ---------- \\*\\/$/, ''),\n"
            "  'return { sanitizeImportedData, accountStorage, computeInventoryDiff, appendSnapshotToHistory, csvCell, buildInventoryCsv, formatRelativeDayTag };'\n"
            "].join('\\n');\n"
            "const api = new Function(code)();\n"
            "// 1. Import sanitizer & legacy storage fallback\n"
            "for (const bad of [null, {}, [], { accounts: 'nope' }, { accounts: [{ id: '   ' }] }]) {\n"
            "  let threw = false;\n"
            "  try { api.sanitizeImportedData(bad, 'bad.json'); } catch (e) { threw = true; }\n"
            "  if (!threw) throw new Error('should have thrown for ' + JSON.stringify(bad));\n"
            "}\n"
            "const rMix = api.sanitizeImportedData({\n"
            "  updatedAt: '2026-11-28 19:00',\n"
            "  accounts: [\n"
            "    { id: 'test', storage: 'invalid', characters: null },\n"
            "    { id: 'leg', characters: [{ name: 'c1', zeny: -10, inventory: [], storage: [{ itemId: 508, count: 7 }] }] }\n"
            "  ]\n"
            "}, 'mix.json');\n"
            "if (rMix.data.accounts[0].storage.length !== 0) throw new Error('not repaired');\n"
            "if (api.accountStorage(rMix.data.accounts[1]).length !== 1) throw new Error('legacy storage lost');\n"
            "// 2. Multi-snapshot history cap (30) & dedup\n"
            "let hist = [];\n"
            "for (let i = 1; i <= 35; i++) {\n"
            "  hist = api.appendSnapshotToHistory(hist, { updatedAt: '2026-11-' + String(i).padStart(2,'0') + ' 10:00', accounts: [{ id: 'a1', storage: [{ itemId: 508, count: i }], characters: [] }] }, '2026-11-28 10:00', 30);\n"
            "}\n"
            "if (hist.length !== 30) throw new Error('expected 30 snapshots, got ' + hist.length);\n"
            "const beforeDedup = hist.length;\n"
            "hist = api.appendSnapshotToHistory(hist, hist[0], '2026-11-28 11:00', 30);\n"
            "if (hist.length !== beforeDedup) throw new Error('duplicate snapshot was not deduped');\n"
            "// 3. Offline common-account diff (excludes added/removed/carried accounts)\n"
            "const prevSnap = {\n"
            "  updatedAt: '2026-11-21 10:00',\n"
            "  accounts: [\n"
            "    { id: 'a1', name: '主帳', storage: [{ itemId: 508, count: 10 }], characters: [{ name: '小騎', zeny: 100000, inventory: [] }] },\n"
            "    { id: 'a_old', name: '舊帳', storage: [{ itemId: 909, count: 500 }], characters: [{ name: '舊角', zeny: 999999, inventory: [] }] }\n"
            "  ]\n"
            "};\n"
            "const currSnap = {\n"
            "  updatedAt: '2026-11-28 10:00',\n"
            "  accounts: [\n"
            "    { id: 'a1', name: '主帳', storage: [{ itemId: 508, count: 35 }, { itemId: 2316, count: 1, refine: 7, cards: [4031] }], characters: [{ name: '小騎', zeny: 180000, inventory: [] }] },\n"
            "    { id: 'a_new', name: '新帳', storage: [{ itemId: 4079, count: 99 }], characters: [{ name: '新角', zeny: 5000000, inventory: [] }] }\n"
            "  ]\n"
            "};\n"
            "const diff = api.computeInventoryDiff(prevSnap, currSnap);\n"
            "if (!diff.available || diff.comparedCount !== 1 || diff.zenyDelta !== 80000) throw new Error('bad diff: ' + JSON.stringify(diff));\n"
            "if (diff.addedAccounts.length !== 1 || diff.removedAccounts.length !== 1) throw new Error('missing added/removed: ' + JSON.stringify(diff));\n"
            "if (diff.gained.length !== 2 || diff.lost.length !== 0) throw new Error('bad item deltas: ' + JSON.stringify(diff));\n"
            "// 4. CSV export: UTF-8 BOM, headers, refine/cards/equipped, quoting & formula injection guard\n"
            "const csvRes = api.buildInventoryCsv({\n"
            "  accounts: [{\n"
            "    id: 'a1', name: '=HYPERLINK(\"evil\")',\n"
            "    storage: [{ itemId: 2316, count: 1, refine: 7, cards: [4031] }],\n"
            "    characters: [{ name: '角色,測試', zeny: 0, inventory: [{ itemId: 508, name: '+SUM(A1)', count: 5, equipped: true }] }]\n"
            "  }]\n"
            "});\n"
            "if (!csvRes.csv.startsWith('\\uFEFF')) throw new Error('missing UTF-8 BOM');\n"
            "if (csvRes.rowCount !== 2) throw new Error('expected 2 CSV rows, got ' + csvRes.rowCount);\n"
            "if (!csvRes.csv.includes(\"'=HYPERLINK\")) throw new Error('formula injection not neutralized for account');\n"
            "if (!csvRes.csv.includes(\"'+SUM(A1)\")) throw new Error('formula injection not neutralized for item');\n"
            "if (!csvRes.csv.includes('\"角色,測試\"')) throw new Error('comma cell not quoted');\n"
            "if (!csvRes.csv.includes('大嘴鳥卡片')) throw new Error('card name not resolved in CSV');\n"
            "// 5. Relative day label check\n"
            "const baseMs = Date.parse('2026-11-28T19:00:00');\n"
            "if (api.formatRelativeDayTag('2026-11-27 18:00', baseMs) !== '昨天') throw new Error('bad yesterday tag');\n"
            "if (api.formatRelativeDayTag('2026-11-21 18:00', baseMs) !== '7 天前') throw new Error('bad 7-day tag');\n"
        )
        r = subprocess.run(
            ['node', '-e', harness, os.path.join(ROOT, 'dashboard.html')],
            capture_output=True, text=True,
        )
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == '__main__':
    unittest.main(verbosity=2)
