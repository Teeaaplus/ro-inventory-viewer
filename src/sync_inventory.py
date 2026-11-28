#!/usr/bin/env python3
"""RO 倉庫與背包慢速唯讀同步工具：抓各帳號倉庫＋背包，輸出給 dashboard.html 使用的 inventory.json。

防風控唯讀規則：
1. 一次只開一個帳號：先用既有 cookie 讀 GET /api/storage，只有回 401/UNAUTHENTICATED 才登入 1 次。
2. 同帳號內每個請求隨機間隔 2.0～3.2 秒；切換不同帳號前隨機等待 25～35 秒。
3. 每帳號每次執行最多登入 1 次，登入失敗立刻跳過該帳號、絕不重試。
4. 遇到 HTTP 403/429/451、非 JSON 擋頁、或封鎖／驗證／頻率限制訊息 → 立刻整輪停止，不重試、不覆蓋舊資料。
5. 同帳號連續 2 隻角色失敗跳過該帳其餘角色；連續 3 個帳號網路異常中止整輪。

用法：
  python sync_inventory.py                 # 慢速抓取 accounts.json 內全部帳號並輸出 inventory.json
  python sync_inventory.py --demo          # 產生內建 3 帳號（4/4/6 角色）範例檔 sample_inventory.json
  python sync_inventory.py acc1 acc2       # 僅抓取指定帳號
"""
import argparse
import datetime
import json
import os
import random
import re
import sys
import time
import urllib.error
import urllib.request

SRC_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(SRC_DIR)
DATA_DIR = os.path.join(ROOT, 'data')
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import login as auth

APP_VERSION = '1.2.5'
ACCOUNTS_FILE = os.environ.get('RO_ACCOUNTS_FILE', os.path.join(ROOT, 'accounts.json'))
ITEM_NAMES_FILE = os.environ.get('RO_ITEM_NAMES_FILE', os.path.join(DATA_DIR, 'item_names.json'))
ITEM_CACHE_FILE = os.environ.get('RO_ITEM_CACHE_FILE', os.path.join(ROOT, 'item_names_cache.json'))
ITEM_CACHE_TTL_SEC = 12 * 3600
MAX_PUBLIC_BYTES = 10 * 1024 * 1024
OUT_FILE = os.environ.get('RO_INV_OUT', os.path.join(ROOT, 'inventory.json'))
PREV_FILE = os.environ.get('RO_INV_PREV', os.path.join(ROOT, 'inventory_prev.json'))

# 慢速節流參數（可用環境變數微調，預設比一般腳本更保守以降低風控風險）
REQ_GAP_MIN = float(os.environ.get('RO_REQ_GAP_MIN', '2.0'))
REQ_GAP_MAX = float(os.environ.get('RO_REQ_GAP_MAX', '3.2'))
ACC_GAP_MIN = float(os.environ.get('RO_ACC_GAP_MIN', '25.0'))
ACC_GAP_MAX = float(os.environ.get('RO_ACC_GAP_MAX', '35.0'))

JOB_MAP = {
    'novice': '初心者', 'super_novice': '超級初心者', 'high_novice': '轉生初心者',
    'swordman': '劍士', 'swordsman': '劍士', 'knight': '騎士', 'crusader': '十字軍',
    'lord_knight': '騎士領主', 'paladin': '聖殿十字軍',
    'mage': '魔法師', 'wizard': '巫師', 'sage': '賢者',
    'high_wizard': '超魔導師', 'professor': '智者', 'scholar': '智者',
    'archer': '弓箭手', 'hunter': '獵人', 'bard': '詩人', 'dancer': '舞孃',
    'sniper': '神射手', 'clown': '搞笑藝人', 'gypsy': '冷豔舞姬',
    'acolyte': '服事', 'priest': '祭司', 'monk': '武僧',
    'high_priest': '神官', 'champion': '武宗',
    'merchant': '商人', 'blacksmith': '鐵匠', 'alchemist': '鍊金術師',
    'whitesmith': '神工匠', 'creator': '創造者',
    'thief': '盜賊', 'assassin': '刺客', 'rogue': '流氓',
    'assassin_cross': '十字刺客', 'stalker': '神行無蹤',
}

_LAST_REQ_TS = [0.0]


class SyncCancelled(Exception):
    """使用者手動中止同步。"""


def _sleep_cancelable(seconds, stop_event=None):
    if stop_event is not None:
        if stop_event.is_set():
            raise SyncCancelled('使用者已手動停止同步')
        if seconds > 0 and stop_event.wait(seconds):
            raise SyncCancelled('使用者已手動停止同步')
    elif seconds > 0:
        time.sleep(seconds)


def _pace_request(stop_event=None):
    """同帳號內請求節流：至少間隔 REQ_GAP_MIN～REQ_GAP_MAX 秒（含隨機抖動）。"""
    if stop_event is not None and stop_event.is_set():
        raise SyncCancelled('使用者已手動停止同步')
    lo = max(0.0, REQ_GAP_MIN)
    hi = max(lo, REQ_GAP_MAX)
    gap = random.uniform(lo, hi)
    wait = _LAST_REQ_TS[0] + gap - time.time()
    if wait > 0:
        _sleep_cancelable(wait, stop_event)


def _mark_request_done():
    _LAST_REQ_TS[0] = time.time()


def _translate_job(raw_job):
    if not raw_job:
        return ''
    s = str(raw_job).strip()
    return JOB_MAP.get(s) or JOB_MAP.get(s.lower()) or s


def _extract_js_array(text, key):
    """從 ro-idle.app 公開靜態內容包 JS 中抽出 key:[...] 區塊（純 Python，免 Node）。"""
    m = re.search(rf'(?:^|[,{{])\s*{re.escape(key)}\s*:\s*\[', text)
    if not m:
        return ''
    start = m.end() - 1
    depth = 0
    in_str = None
    esc = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == '\\':
                esc = True
            elif ch == in_str:
                in_str = None
        else:
            if ch in ('"', "'", '`'):
                in_str = ch
            elif ch == '[':
                depth += 1
            elif ch == ']':
                depth -= 1
                if depth == 0:
                    return text[start:i + 1]
    return ''


def parse_pack_items(js_text):
    """解析公開靜態內容包內的 items / equipment，回傳 {int_id: [weight, name]}。"""
    out = {}
    for sec_key in ('items', 'equipment'):
        arr_text = _extract_js_array(js_text, sec_key)
        if not arr_text:
            continue
        depth = 0
        in_str = None
        esc = False
        obj_start = None
        for i, ch in enumerate(arr_text):
            if in_str:
                if esc:
                    esc = False
                elif ch == '\\':
                    esc = True
                elif ch == in_str:
                    in_str = None
            else:
                if ch in ('"', "'", '`'):
                    in_str = ch
                elif ch == '{':
                    if depth == 0:
                        obj_start = i
                    depth += 1
                elif ch == '}':
                    depth -= 1
                    if depth == 0 and obj_start is not None:
                        obj = arr_text[obj_start:i + 1]
                        mid = re.search(r'(?:^|[,{])\s*id\s*:\s*(\d+)\b', obj)
                        mname = re.search(r'(?:^|[,{])\s*name\s*:\s*(`[^`]*`|"[^"]*"|\'[^\']*\')', obj)
                        mw = re.search(r'(?:^|[,{])\s*weight\s*:\s*(\d+)\b', obj)
                        mslots = re.search(r'(?:^|[,{])\s*slots\s*:\s*(\d+)\b', obj)
                        if mid and mname:
                            iid = int(mid.group(1))
                            nm = mname.group(1)[1:-1]
                            w = int(mw.group(1)) if mw else 0
                            sl = int(mslots.group(1)) if mslots else 0
                            if sl > 0 and not nm.endswith(']'):
                                nm = f'{nm}[{sl}]'
                            out[iid] = [w, nm]
                        obj_start = None
    return out


def _fetch_public_text(url, timeout=20, max_bytes=MAX_PUBLIC_BYTES, stop_event=None):
    """公開靜態資源唯讀 GET：不帶 cookie、遵守相同請求節流、遇 403/429/451 立即 StopRun、限制下載大小。"""
    _pace_request(stop_event)
    req = urllib.request.Request(
        url,
        method='GET',
        headers={'User-Agent': f'ro-inventory-viewer/{APP_VERSION}'},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, 'status', 200)
            if status in (403, 429, 451):
                raise auth.StopRun(f'公開資料庫回傳 HTTP {status}（疑似風控或頻率限制，已立即停止）')
            blob = resp.read(max_bytes + 1)
            if len(blob) > max_bytes:
                raise RuntimeError(f'公開資料庫回應超過 {max_bytes // (1024 * 1024)} MB 上限，已略過')
            return blob.decode('utf-8', errors='replace')
    except urllib.error.HTTPError as e:
        if e.code in (403, 429, 451):
            raise auth.StopRun(f'公開資料庫回傳 HTTP {e.code}（疑似風控或頻率限制，已立即停止）')
        raise
    finally:
        _mark_request_done()


def update_item_names_cache(base_url=None, cache_path=None, timeout=20, stop_event=None):
    """從 ro-idle.app 公開資料庫頁面更新本機物品名稱快取（免登入、純靜態 GET、受節流與 StopRun 保護）。"""
    base = (base_url or auth.BASE_URL).rstrip('/')
    dest = cache_path or ITEM_CACHE_FILE
    html = _fetch_public_text(f'{base}/info/database?type=items', timeout=timeout, stop_event=stop_event)
    m = re.search(r'href="(/assets/pack-[^"]+\.js)"', html)
    if not m:
        raise RuntimeError('在公開資料庫頁面找不到內容包路徑（/assets/pack-*.js）')
    pack_path = m.group(1)
    js_text = _fetch_public_text(f'{base}{pack_path}', timeout=timeout, stop_event=stop_event)
    parsed = parse_pack_items(js_text)
    if not parsed:
        raise RuntimeError('無法從公開內容包解析物品資料')
    payload = {
        'updatedAt': datetime.datetime.now().strftime('%Y-%m-%d %H:%M'),
        'packAsset': pack_path,
        'items': {str(k): v for k, v in sorted(parsed.items())},
    }
    write_atomic(dest, payload)
    return {k: v[1] for k, v in parsed.items()}


def _read_names_file(path):
    if not path or not os.path.isfile(path):
        return {}
    try:
        with open(path, encoding='utf-8') as f:
            raw = json.load(f)
        if isinstance(raw, dict) and isinstance(raw.get('items'), dict):
            raw = raw['items']
        out = {}
        for k, v in raw.items():
            iid = _safe_int(k, None)
            if iid is None:
                continue
            if isinstance(v, list) and len(v) >= 2:
                out[iid] = str(v[1])
            elif isinstance(v, str):
                out[iid] = v
        return out
    except Exception:
        return {}


def load_item_names(path=None, cache_path=None):
    """載入內建物品對照表（內建優先），僅以本機公開資料庫快取補齊缺少的 ID。"""
    base_map = _read_names_file(ITEM_NAMES_FILE if path is None else path)
    cache_map = _read_names_file(ITEM_CACHE_FILE if cache_path is None else cache_path)
    for k, v in cache_map.items():
        base_map.setdefault(k, v)
    return base_map


def _cache_is_stale(cache_path, ttl_sec=ITEM_CACHE_TTL_SEC):
    if not cache_path or not os.path.isfile(cache_path):
        return True
    try:
        return (time.time() - os.path.getmtime(cache_path)) >= ttl_sec
    except OSError:
        return True


def _has_unknown_item_names(accounts_list):
    for acct in accounts_list or []:
        lists = [acct.get('storage') or []] + [ch.get('inventory') or [] for ch in (acct.get('characters') or [])]
        for items in lists:
            for it in items:
                iid = it.get('itemId')
                if iid is not None and str(it.get('name') or '') == str(iid):
                    return True
    return False


def _rehydrate_item_names(accounts_list, names_map):
    for acct in accounts_list or []:
        lists = [acct.get('storage') or []] + [ch.get('inventory') or [] for ch in (acct.get('characters') or [])]
        for items in lists:
            for it in items:
                iid = _safe_int(it.get('itemId'), None)
                if iid is not None and str(it.get('name') or '') == str(iid) and iid in names_map:
                    it['name'] = names_map[iid]


def maybe_refresh_item_names(accounts_list, cache_path=None, on_status=None, ttl_sec=ITEM_CACHE_TTL_SEC, stop_event=None):
    """若同步結果含未知數字編號且快取不存在或超過 12 小時，自動從公開資料庫更新一次並補齊名稱。"""
    dest = ITEM_CACHE_FILE if cache_path is None else cache_path
    if not _has_unknown_item_names(accounts_list) or not _cache_is_stale(dest, ttl_sec=ttl_sec):
        return False
    if on_status:
        on_status('偵測到未知道具編號，正在從公開資料庫更新物品名稱表…')
    try:
        update_item_names_cache(cache_path=dest, stop_event=stop_event)
        merged = load_item_names(cache_path=dest)
        _rehydrate_item_names(accounts_list, merged)
        return True
    except (auth.StopRun, SyncCancelled):
        raise
    except Exception as e:
        print(f'[sync] 自動更新公開物品資料庫略過：{e}', flush=True)
        return False


def load_accounts_config(path=None):
    path = ACCOUNTS_FILE if path is None else path
    if not os.path.isfile(path):
        raise FileNotFoundError(
            f'找不到帳號設定檔：{path}（請複製 data/accounts.example.json 為 accounts.json）'
        )
    with open(path, encoding='utf-8') as f:
        d = json.load(f)
    accounts = d.get('accounts') or {}
    labels = d.get('labels') or {}
    if isinstance(accounts, list):
        accounts = {str(a): {} for a in accounts}
    return accounts, labels


def _safe_int(val, default=0):
    try:
        if val is None or isinstance(val, bool):
            return default
        return int(val)
    except (TypeError, ValueError):
        return default


def _extract_equipped_uids(equipment):
    if not isinstance(equipment, dict):
        return set()
    uids = set()
    for v in equipment.values():
        if isinstance(v, (str, int)) and not isinstance(v, bool):
            uids.add(v)
        elif isinstance(v, dict):
            u = v.get('uid')
            if isinstance(u, (str, int)) and not isinstance(u, bool):
                uids.add(u)
    return uids


def _normalize_items(raw_items, names_map, equipped_uids=None):
    agg = {}
    eq_set = {u for u in (equipped_uids or ()) if isinstance(u, (str, int)) and not isinstance(u, bool)}
    for it in raw_items or []:
        if not isinstance(it, dict):
            continue
        iid = _safe_int(it.get('itemId') if it.get('itemId') is not None else it.get('id'), None)
        if iid is None:
            continue
        raw_qty = it.get('qty') if it.get('qty') is not None else (
            it.get('count') if it.get('count') is not None else it.get('amount')
        )
        qty = _safe_int(raw_qty, 1)
        if qty <= 0:
            continue
        name = str(it.get('name')) if it.get('name') else (names_map.get(iid) or str(iid))
        refine = max(0, _safe_int(it.get('refine'), 0))
        raw_cards = it.get('cards') if isinstance(it.get('cards'), list) else []
        card_ids = []
        for c in raw_cards:
            cid = _safe_int(c, None)
            if cid is not None:
                card_ids.append(cid)
        cards = tuple(sorted(card_ids))
        uid = it.get('uid')
        uid_hashable = isinstance(uid, (str, int)) and not isinstance(uid, bool)
        equipped = bool(it.get('equipped') or (uid_hashable and uid in eq_set))
        key = (iid, refine, cards, equipped)
        if key not in agg:
            rec = {'itemId': iid, 'name': name, 'count': 0}
            if refine > 0:
                rec['refine'] = refine
            if cards:
                rec['cards'] = list(cards)
            if equipped:
                rec['equipped'] = True
            agg[key] = rec
        agg[key]['count'] += qty
    return sorted(
        agg.values(),
        key=lambda x: (-x['count'], x['itemId'], -(x.get('refine') or 0), tuple(x.get('cards') or ())),
    )


class _AccountSession:
    """單一帳號的慢速唯讀 Session（沿用 cookie，僅 401 時最多登入 1 次，絕不重試）。"""

    def __init__(self, acc, stop_event=None):
        self.acc = acc
        self.stop_event = stop_event
        self.netfail = 0

    def get(self, path, want=None):
        for attempt in (0, 1):
            _pace_request(self.stop_event)
            code, js, raw, curl_err = auth.req_http(self.acc, 'GET', path)
            _mark_request_done()
            if self.stop_event is not None and self.stop_event.is_set():
                raise SyncCancelled('使用者已手動停止同步')
            kind = auth.classify(code, js, raw, want=want)
            if kind == 'ok':
                self.netfail = 0
                return js
            if kind == 'unauth' and attempt == 0:
                _pace_request(self.stop_event)
                try:
                    auth.login_once(self.acc)
                finally:
                    _mark_request_done()
                if self.stop_event is not None and self.stop_event.is_set():
                    raise SyncCancelled('使用者已手動停止同步')
                continue
            if kind == 'fail' and js is None:
                self.netfail += 1
            detail = auth.extract_error(js, raw, curl_err) or f'HTTP {code}'
            raise auth.AccountFail(f'讀取 {path} 失敗：{detail}', fatal=(kind == 'unauth'))
        raise auth.AccountFail(f'讀取 {path} 失敗', fatal=True)


def fetch_account(acc, char_map, label, names_map, on_status=None, stop_event=None):
    """慢速唯讀抓取單一帳號：先倉庫（沿用 cookie），再角色清單與各角色背包。"""
    sess = _AccountSession(acc, stop_event=stop_event)

    # 1. 先讀倉庫（沿用 cookie；僅 UNAUTHENTICATED 才登入 1 次）
    if on_status:
        on_status(f'正在讀取 {label or acc} 的倉庫…')
    st_res = sess.get('/api/storage', want='storage')
    st_raw = (st_res.get('storage') or {}).get('items')
    if not isinstance(st_raw, list):
        raise auth.AccountFail(f'帳號 {acc} 倉庫資料格式異常', fatal=False)
    storage_items = _normalize_items(st_raw, names_map)

    # 2. 取得角色清單（同時取得職業代碼與等級）
    meta_by_id = {}
    resolved_chars = []
    if char_map and isinstance(char_map, dict):
        for cname, cid in char_map.items():
            cid_int = _safe_int(cid, None)
            if cid_int is not None:
                resolved_chars.append((str(cname), cid_int))
    else:
        if on_status:
            on_status(f'正在讀取 {label or acc} 的角色清單…')
        ch_res = sess.get('/api/characters', want=None)
        chars_raw = ch_res.get('characters', []) if isinstance(ch_res, dict) else (ch_res if isinstance(ch_res, list) else None)
        if not isinstance(chars_raw, list):
            raise auth.AccountFail(f'帳號 {acc} 角色清單格式異常', fatal=False)
        for c in chars_raw:
            if isinstance(c, dict):
                cid = _safe_int(c.get('id'), None)
                if cid is not None:
                    cname = str(c.get('name') or cid)
                    resolved_chars.append((cname, cid))
                    raw_job = c.get('jobName') or c.get('job') or ''
                    base_lv = _safe_int(c.get('baseLv') if c.get('baseLv') is not None else c.get('baseLevel'), 0)
                    job_lv = _safe_int(c.get('jobLv') if c.get('jobLv') is not None else c.get('jobLevel'), 0)
                    meta_by_id[cid] = {
                        'jobName': _translate_job(raw_job) if raw_job else '',
                        'baseLv': base_lv,
                        'jobLv': job_lv,
                    }

    # 3. 逐隻讀取角色背包（連續 2 隻失敗即跳過該帳其餘角色）
    characters = []
    consec_fail = 0
    for idx, (cname, cid) in enumerate(resolved_chars, 1):
        if on_status:
            on_status(f'正在讀取 {label or acc} 角色 {idx}/{len(resolved_chars)}（{cname}）…')
        try:
            snap = sess.get(f'/api/characters/{cid}?deferCatchup=1', want=None)
            body = (snap.get('snapshot') or snap) if isinstance(snap, dict) else {}
            if not isinstance(body.get('inventory'), list):
                raise auth.AccountFail(f'{cname} 快照缺少背包資料', fatal=False)
        except auth.AccountFail as e:
            if e.fatal:
                raise
            print(f'[WARN] {acc}/{cname}({cid}) {e}，略過', flush=True)
            consec_fail += 1
            if consec_fail >= 2:
                print(f'[WARN] {acc} 連續 {consec_fail} 隻角色失敗，跳過其餘角色', flush=True)
                break
            continue
        consec_fail = 0
        ch_info = body.get('character') if isinstance(body.get('character'), dict) else {}
        eq_uids = _extract_equipped_uids(body.get('equipment'))
        meta = meta_by_id.get(cid) or {}
        job_name = _translate_job(ch_info.get('jobName') or ch_info.get('job')) or meta.get('jobName', '')
        base_lv = _safe_int(ch_info.get('baseLv') if ch_info.get('baseLv') is not None else ch_info.get('baseLevel'), 0) or meta.get('baseLv', 0)
        job_lv = _safe_int(ch_info.get('jobLv') if ch_info.get('jobLv') is not None else ch_info.get('jobLevel'), 0) or meta.get('jobLv', 0)
        ch_rec = {
            'name': ch_info.get('name') or cname,
            'jobName': job_name,
            'map': body.get('mapId') or ch_info.get('mapId') or '',
            'zeny': _safe_int(ch_info.get('zeny'), 0),
            'inventory': _normalize_items(body.get('inventory'), names_map, equipped_uids=eq_uids),
        }
        if base_lv > 0:
            ch_rec['baseLv'] = base_lv
        if job_lv > 0:
            ch_rec['jobLv'] = job_lv
        characters.append(ch_rec)

    return {
        'id': acc,
        'name': label or acc,
        'syncStatus': 'fresh',
        'syncedAt': datetime.datetime.now().strftime('%Y-%m-%d %H:%M'),
        'storage': storage_items,
        'characters': characters,
    }, sess.netfail


def sync_accounts(targets, accounts, labels, names_map, on_status=None, on_done=None, prev_file=None, stop_event=None):
    """慢速同步多個帳號：帳間隨機等 25～35 秒、遇風控 StopRun 立刻全停、不覆蓋舊資料。"""
    prev_file = OUT_FILE if prev_file is None else prev_file
    auth.reset_login_guard()
    order = list(targets)
    if len(order) > 1:
        random.shuffle(order)

    results_by_id = {}
    errors = []
    error_by_id = {}
    netbad = 0

    for idx, acc in enumerate(order, 1):
        if stop_event is not None and stop_event.is_set():
            raise SyncCancelled('使用者已手動停止同步')
        if idx > 1:
            lo = max(0.0, ACC_GAP_MIN)
            hi = max(lo, ACC_GAP_MAX)
            wait_sec = random.uniform(lo, hi)
            if wait_sec > 0:
                msg = f'防風控節流：等待 {wait_sec:.0f} 秒後同步第 {idx}/{len(order)} 個帳號（{labels.get(acc) or acc}）…'
                if on_status:
                    on_status(msg)
                else:
                    print(f'[sync] {msg}', flush=True)
                _sleep_cancelable(wait_sec, stop_event)

        disp = labels.get(acc) or acc
        if on_status:
            on_status(f'正在同步第 {idx}/{len(order)} 個帳號：{disp} …')
        try:
            acct_obj, acc_netfail = fetch_account(
                acc, accounts.get(acc), labels.get(acc), names_map,
                on_status=on_status, stop_event=stop_event,
            )
            results_by_id[acc] = acct_obj
            netbad = (netbad + 1) if acc_netfail >= 2 else 0
        except (auth.StopRun, SyncCancelled):
            raise
        except (auth.AccountFail, FileNotFoundError, KeyError) as e:
            err_msg = f'{disp}：{e}'
            errors.append(err_msg)
            error_by_id[acc] = str(e)
            print(f'[sync] 帳號跳過（不重試）：{err_msg}', flush=True)
            if '無回應' in str(e) or '逾時' in str(e) or 'curl(' in str(e):
                netbad += 1
            else:
                netbad = 0
        if on_done:
            on_done(idx)
        if netbad >= 3:
            raise RuntimeError('連續 3 個帳號網路異常，已中止本輪同步（未覆蓋舊資料）')

    if not results_by_id:
        detail = '；'.join(errors) if errors else '沒有成功同步任何帳號'
        raise RuntimeError(detail)

    # 若部分帳號失敗，嘗試沿用既有 inventory.json 內該帳號的舊資料（避免物品畫面突然消失）
    prev_by_id = {}
    prev_updated_at = ''
    if prev_file and os.path.isfile(prev_file):
        try:
            with open(prev_file, encoding='utf-8') as f:
                prev_data = json.load(f)
            prev_updated_at = str(prev_data.get('updatedAt') or '')
            for pa in (prev_data.get('accounts') or []):
                if isinstance(pa, dict) and pa.get('id'):
                    prev_by_id[pa['id']] = pa
        except Exception:
            pass

    out_accounts = []
    carried_ids = []
    for acc in targets:
        if acc in results_by_id:
            out_accounts.append(results_by_id[acc])
        elif acc in prev_by_id:
            carried_obj = dict(prev_by_id[acc])
            carried_obj['syncStatus'] = 'carried'
            carried_obj['syncedAt'] = str(prev_by_id[acc].get('syncedAt') or prev_updated_at)
            if acc in error_by_id:
                carried_obj['syncError'] = error_by_id[acc]
            out_accounts.append(carried_obj)
            carried_ids.append(acc)

    maybe_refresh_item_names(out_accounts, on_status=on_status, stop_event=stop_event)
    return out_accounts, errors, carried_ids


def save_prev_snapshot(out_file=None, prev_file=None):
    """同步成功覆寫前，將前一份有效庫存快照備份至 inventory_prev.json 供差異比對。"""
    src = OUT_FILE if out_file is None else out_file
    dst = PREV_FILE if prev_file is None else prev_file
    if not src or not dst or not os.path.isfile(src):
        return False
    try:
        with open(src, encoding='utf-8') as f:
            prev_data = json.load(f)
        if not isinstance(prev_data, dict) or prev_data.get('isDemo') or not isinstance(prev_data.get('accounts'), list):
            return False
        write_atomic(dst, prev_data)
        return True
    except Exception:
        return False


def _aggregate_snapshot(data, names_map=None, include_ids=None, exclude_ids=None):
    """彙總快照內指定帳號的 Zeny 與各物品總數（倉庫＋全部角色背包，區分精煉與插卡）。"""
    nmap = names_map or {}
    keep_ids = set(include_ids) if include_ids is not None else None
    skip_ids = set(exclude_ids or ())
    total_zeny = 0
    items = {}
    for acct in (data or {}).get('accounts') or []:
        if not isinstance(acct, dict):
            continue
        aid = str(acct.get('id') or '')
        if keep_ids is not None and aid not in keep_ids:
            continue
        if aid in skip_ids:
            continue
        lists = [acct.get('storage') or []]
        for ch in acct.get('characters') or []:
            if not isinstance(ch, dict):
                continue
            total_zeny += _safe_int(ch.get('zeny'), 0)
            lists.append(ch.get('inventory') or [])
        for lst in lists:
            for it in lst or []:
                if not isinstance(it, dict):
                    continue
                iid = _safe_int(it.get('itemId'), None)
                if iid is None:
                    continue
                cnt = _safe_int(it.get('count'), 0)
                if cnt <= 0:
                    continue
                ref = max(0, _safe_int(it.get('refine'), 0))
                cards = tuple(sorted(_safe_int(c, -1) for c in (it.get('cards') or []) if _safe_int(c, None) is not None))
                key = (iid, ref, cards)
                nm = str(it.get('name') or '')
                if not nm or nm == str(iid):
                    nm = nmap.get(iid) or str(iid)
                if key not in items:
                    rec = {'itemId': iid, 'name': nm, 'count': 0}
                    if ref > 0:
                        rec['refine'] = ref
                    if cards:
                        rec['cards'] = list(cards)
                    items[key] = rec
                items[key]['count'] += cnt
    return total_zeny, items


def compute_inventory_diff(prev_data, curr_data, names_map=None):
    """比對兩份庫存快照，回傳 Zeny 與物品增減明細；僅比對前後皆存在且非 carried 的帳號。"""
    if not isinstance(prev_data, dict) or not isinstance(curr_data, dict):
        return {'available': False}

    prev_accts = {}
    for acct in prev_data.get('accounts') or []:
        if isinstance(acct, dict) and acct.get('id'):
            aid = str(acct['id'])
            prev_accts[aid] = str(acct.get('name') or aid)

    carried_ids = {str(x) for x in (curr_data.get('carriedAccounts') or []) if x}
    skipped_accounts = []
    added_accounts = []
    curr_ids = set()
    compare_ids = set()

    for acct in curr_data.get('accounts') or []:
        if not isinstance(acct, dict):
            continue
        aid = str(acct.get('id') or '')
        if not aid:
            continue
        aname = str(acct.get('name') or aid)
        curr_ids.add(aid)
        if acct.get('syncStatus') == 'carried' or aid in carried_ids:
            carried_ids.add(aid)
            skipped_accounts.append({
                'id': aid,
                'name': aname,
                'syncedAt': str(acct.get('syncedAt') or ''),
                'error': str(acct.get('syncError') or ''),
            })
        elif aid not in prev_accts:
            added_accounts.append({'id': aid, 'name': aname})
        else:
            compare_ids.add(aid)

    removed_accounts = [
        {'id': aid, 'name': aname}
        for aid, aname in prev_accts.items()
        if aid not in curr_ids
    ]

    prev_zeny, prev_items = _aggregate_snapshot(prev_data, names_map, include_ids=compare_ids)
    curr_zeny, curr_items = _aggregate_snapshot(curr_data, names_map, include_ids=compare_ids)
    gained = []
    lost = []
    for key in set(prev_items.keys()) | set(curr_items.keys()):
        p = prev_items.get(key)
        c = curr_items.get(key)
        p_cnt = p['count'] if p else 0
        c_cnt = c['count'] if c else 0
        delta = c_cnt - p_cnt
        if delta == 0:
            continue
        ref_obj = c or p
        entry = {
            'itemId': ref_obj['itemId'],
            'name': ref_obj['name'],
            'prev': p_cnt,
            'curr': c_cnt,
            'delta': delta,
        }
        if ref_obj.get('refine'):
            entry['refine'] = ref_obj['refine']
        if ref_obj.get('cards'):
            entry['cards'] = ref_obj['cards']
        if delta > 0:
            gained.append(entry)
        else:
            lost.append(entry)
    gained.sort(key=lambda x: (-x['delta'], x['itemId']))
    lost.sort(key=lambda x: (x['delta'], x['itemId']))
    return {
        'available': True,
        'prevUpdatedAt': str(prev_data.get('updatedAt') or ''),
        'currUpdatedAt': str(curr_data.get('updatedAt') or ''),
        'prevZeny': prev_zeny,
        'currZeny': curr_zeny,
        'zenyDelta': curr_zeny - prev_zeny,
        'comparedCount': len(compare_ids),
        'skippedAccounts': skipped_accounts,
        'addedAccounts': added_accounts,
        'removedAccounts': removed_accounts,
        'gained': gained,
        'lost': lost,
    }


def build_demo_data():
    """產生內建測試資料：3 個示範帳號（分別為 4、4、6 個角色，共 14 名角色）。"""
    return {
        'updatedAt': '2026-11-27 18:30（範例資料）',
        'isDemo': True,
        'accounts': [
            {
                'id': 'demo_main',
                'name': '示範主帳 A（4角色）',
                'storage': [
                    {'itemId': 937, 'name': '毒牙', 'count': 18520},
                    {'itemId': 1064, 'name': '鞭繩', 'count': 14210},
                    {'itemId': 926, 'name': '蛇鱗', 'count': 12840},
                    {'itemId': 508, 'name': '黃色藥草', 'count': 11350},
                    {'itemId': 757, 'name': '鋁原石', 'count': 10920},
                    {'itemId': 511, 'name': '綠色藥草', 'count': 9640},
                    {'itemId': 993, 'name': '地靈礦石', 'count': 8450},
                    {'itemId': 909, 'name': '傑勒比結晶', 'count': 7810},
                    {'itemId': 1002, 'name': '鐵礦石', 'count': 6920},
                    {'itemId': 733, 'name': '受損的鑽石', 'count': 5420},
                    {'itemId': 4114, 'name': '艾吉歐蜈蚣卡片', 'count': 96},
                    {'itemId': 4079, 'name': '螳螂卡片', 'count': 84},
                    {'itemId': 4133, 'name': '幽靈劍士卡片', 'count': 34},
                    {'itemId': 4115, 'name': '赤蒼蠅卡片', 'count': 19},
                    {'itemId': 4102, 'name': '白幽靈卡片', 'count': 11},
                ],
                'characters': [
                    {
                        'name': '劍士小阿', 'jobName': '騎士', 'map': 'gef_dun01', 'zeny': 148250000,
                        'inventory': [
                            {'itemId': 508, 'name': '黃色藥草', 'count': 620},
                            {'itemId': 757, 'name': '鋁原石', 'count': 410},
                            {'itemId': 4133, 'name': '幽靈劍士卡片', 'count': 3},
                        ],
                    },
                    {
                        'name': '法師小咪', 'jobName': '巫師', 'map': 'gl_church', 'zeny': 92410000,
                        'inventory': [
                            {'itemId': 932, 'name': '死人遺骨', 'count': 1250},
                            {'itemId': 4127, 'name': '夢魘卡片', 'count': 5},
                        ],
                    },
                    {
                        'name': '弓手小楓', 'jobName': '獵人', 'map': 'mjolnir_04', 'zeny': 64180000,
                        'inventory': [
                            {'itemId': 937, 'name': '毒牙', 'count': 1420},
                            {'itemId': 4079, 'name': '螳螂卡片', 'count': 6},
                        ],
                    },
                    {
                        'name': '露天小商', 'jobName': '鐵匠', 'map': 'prontera', 'zeny': 215800000,
                        'inventory': [
                            {'itemId': 1002, 'name': '鐵礦石', 'count': 880},
                            {'itemId': 733, 'name': '受損的鑽石', 'count': 320},
                            {'itemId': 4102, 'name': '白幽靈卡片', 'count': 2},
                        ],
                    },
                ],
            },
            {
                'id': 'demo_sub',
                'name': '示範分身 B（4角色）',
                'storage': [
                    {'itemId': 1032, 'name': '噬人樹花', 'count': 15280},
                    {'itemId': 952, 'name': '仙人掌刺', 'count': 12430},
                    {'itemId': 938, 'name': '粘稠液體', 'count': 11890},
                    {'itemId': 932, 'name': '死人遺骨', 'count': 10460},
                    {'itemId': 757, 'name': '鋁原石', 'count': 8110},
                    {'itemId': 962, 'name': '觸鬚', 'count': 7540},
                    {'itemId': 954, 'name': '發亮鱗片', 'count': 6820},
                    {'itemId': 7012, 'name': '強韌鱗梗', 'count': 6190},
                    {'itemId': 4075, 'name': '艾斯蜘蛛卡片', 'count': 42},
                    {'itemId': 4280, 'name': '邪惡向日葵卡片', 'count': 28},
                    {'itemId': 4122, 'name': '小惡魔卡片', 'count': 17},
                    {'itemId': 4187, 'name': '幽靈弓箭手卡片', 'count': 15},
                    {'itemId': 4033, 'name': '波波利卡片', 'count': 12},
                ],
                'characters': [
                    {
                        'name': '刺客小影', 'jobName': '刺客', 'map': 'in_sphinx3', 'zeny': 78600000,
                        'inventory': [
                            {'itemId': 926, 'name': '蛇鱗', 'count': 950},
                            {'itemId': 4075, 'name': '艾斯蜘蛛卡片', 'count': 4},
                        ],
                    },
                    {
                        'name': '牧師小光', 'jobName': '祭司', 'map': 'gl_chyard', 'zeny': 43250000,
                        'inventory': [
                            {'itemId': 511, 'name': '綠色藥草', 'count': 740},
                            {'itemId': 4122, 'name': '小惡魔卡片', 'count': 2},
                        ],
                    },
                    {
                        'name': '騎士小鐵', 'jobName': '十字軍', 'map': 'pay_dun03', 'zeny': 51900000,
                        'inventory': [
                            {'itemId': 993, 'name': '地靈礦石', 'count': 530},
                            {'itemId': 4187, 'name': '幽靈弓箭手卡片', 'count': 3},
                        ],
                    },
                    {
                        'name': '鍊金小糖', 'jobName': '鍊金術師', 'map': 'aldebaran', 'zeny': 112400000,
                        'inventory': [
                            {'itemId': 1032, 'name': '噬人樹花', 'count': 1100},
                            {'itemId': 938, 'name': '粘稠液體', 'count': 860},
                        ],
                    },
                ],
            },
            {
                'id': 'demo_farm',
                'name': '示範農夫 C（6角色）',
                'storage': [
                    {'itemId': 937, 'name': '毒牙', 'count': 16487},
                    {'itemId': 1064, 'name': '鞭繩', 'count': 16636},
                    {'itemId': 926, 'name': '蛇鱗', 'count': 16997},
                    {'itemId': 508, 'name': '黃色藥草', 'count': 15773},
                    {'itemId': 1032, 'name': '噬人樹花', 'count': 11105},
                    {'itemId': 757, 'name': '鋁原石', 'count': 7299},
                    {'itemId': 511, 'name': '綠色藥草', 'count': 14381},
                    {'itemId': 993, 'name': '地靈礦石', 'count': 13017},
                    {'itemId': 952, 'name': '仙人掌刺', 'count': 8043},
                    {'itemId': 938, 'name': '粘稠液體', 'count': 8243},
                    {'itemId': 932, 'name': '死人遺骨', 'count': 9064},
                    {'itemId': 909, 'name': '傑勒比結晶', 'count': 11115},
                    {'itemId': 1002, 'name': '鐵礦石', 'count': 11026},
                    {'itemId': 7012, 'name': '強韌鱗梗', 'count': 9037},
                    {'itemId': 962, 'name': '觸鬚', 'count': 7127},
                    {'itemId': 954, 'name': '發亮鱗片', 'count': 7089},
                    {'itemId': 733, 'name': '受損的鑽石', 'count': 7917},
                    {'itemId': 4114, 'name': '艾吉歐蜈蚣卡片', 'count': 154},
                    {'itemId': 4079, 'name': '螳螂卡片', 'count': 120},
                    {'itemId': 4133, 'name': '幽靈劍士卡片', 'count': 51},
                    {'itemId': 4075, 'name': '艾斯蜘蛛卡片', 'count': 39},
                    {'itemId': 4280, 'name': '邪惡向日葵卡片', 'count': 24},
                    {'itemId': 4115, 'name': '赤蒼蠅卡片', 'count': 28},
                    {'itemId': 4122, 'name': '小惡魔卡片', 'count': 22},
                    {'itemId': 4127, 'name': '夢魘卡片', 'count': 36},
                    {'itemId': 4187, 'name': '幽靈弓箭手卡片', 'count': 17},
                    {'itemId': 4185, 'name': '飛行魔書卡片', 'count': 32},
                    {'itemId': 4102, 'name': '白幽靈卡片', 'count': 14},
                    {'itemId': 4033, 'name': '波波利卡片', 'count': 14},
                ],
                'characters': [
                    {
                        'name': '農夫一號', 'jobName': '流氓', 'map': 'cmd_fild02', 'zeny': 68420000,
                        'inventory': [
                            {'itemId': 954, 'name': '發亮鱗片', 'count': 610},
                            {'itemId': 4114, 'name': '艾吉歐蜈蚣卡片', 'count': 5},
                        ],
                    },
                    {
                        'name': '農夫二號', 'jobName': '流氓', 'map': 'moc_fild17', 'zeny': 54110000,
                        'inventory': [
                            {'itemId': 952, 'name': '仙人掌刺', 'count': 790},
                            {'itemId': 4115, 'name': '赤蒼蠅卡片', 'count': 3},
                        ],
                    },
                    {
                        'name': '農夫三號', 'jobName': '獵人', 'map': 'gl_knt01', 'zeny': 47890000,
                        'inventory': [
                            {'itemId': 7012, 'name': '強韌鱗梗', 'count': 540},
                            {'itemId': 4185, 'name': '飛行魔書卡片', 'count': 4},
                        ],
                    },
                    {
                        'name': '農夫四號', 'jobName': '獵人', 'map': 'geffen_fild06', 'zeny': 39560000,
                        'inventory': [
                            {'itemId': 1064, 'name': '鞭繩', 'count': 830},
                            {'itemId': 4280, 'name': '邪惡向日葵卡片', 'count': 2},
                        ],
                    },
                    {
                        'name': '農夫五號', 'jobName': '賢者', 'map': 'yuno_fild03', 'zeny': 61300000,
                        'inventory': [
                            {'itemId': 962, 'name': '觸鬚', 'count': 670},
                            {'itemId': 4033, 'name': '波波利卡片', 'count': 2},
                        ],
                    },
                    {
                        'name': '倉管六號', 'jobName': '商人', 'map': 'morocc', 'zeny': 125430000,
                        'inventory': [
                            {'itemId': 909, 'name': '傑勒比結晶', 'count': 1500},
                            {'itemId': 757, 'name': '鋁原石', 'count': 280},
                        ],
                    },
                ],
            },
        ],
    }


_WIN_PATH_RE = re.compile(r'[A-Za-z]:\\[^\s"\'<>|]+')
_POSIX_HOME_RE = re.compile(r'/(?:Users|home)/[^\s"\'<>|]+')
_DPAPI_TOKEN_RE = re.compile(r'dpapi:[A-Za-z0-9+/=]+')


def sanitize_diagnostic_text(text, account_ids=None, labels=None, max_len=240):
    """將錯誤或狀態訊息去敏：遮罩本機路徑、DPAPI 密文、帳號 ID 與顯示名稱。"""
    s = str(text or '').strip()
    if not s:
        return ''
    s = _DPAPI_TOKEN_RE.sub('<redacted>', s)
    s = _WIN_PATH_RE.sub('<path>', s)
    s = _POSIX_HOME_RE.sub('<path>', s)
    tokens = []
    for seq in (account_ids or (), labels or ()):
        for tok in seq:
            t = str(tok or '').strip()
            if len(t) >= 2:
                tokens.append(t)
    for tok in sorted(set(tokens), key=len, reverse=True):
        s = s.replace(tok, '<account>')
    if len(s) > max_len:
        s = s[:max_len] + '…'
    return s


def write_atomic(path, payload):
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def main():
    ap = argparse.ArgumentParser(description='RO 庫存與倉庫慢速唯讀同步工具')
    ap.add_argument('--demo', action='store_true', help='輸出內建測試資料到 data/sample_inventory.json')
    ap.add_argument('--update-items', action='store_true', help='從 ro-idle.app 公開資料庫更新本機物品名稱快取')
    ap.add_argument('-o', '--output', default='', help='指定輸出檔路徑')
    ap.add_argument('accounts', nargs='*', help='僅同步指定帳號（省略則同步全部）')
    args = ap.parse_args()

    if args.update_items:
        updated = update_item_names_cache()
        print(f'已更新本機物品名稱快取：{ITEM_CACHE_FILE}（共 {len(updated)} 筆）')
        return 0

    if args.demo:
        dest = args.output or os.path.join(DATA_DIR, 'sample_inventory.json')
        write_atomic(dest, build_demo_data())
        print(f'已寫入測試資料：{dest}')
        return 0

    accounts, labels = load_accounts_config()
    names_map = load_item_names()
    targets = [a for a in (args.accounts or list(accounts.keys())) if a in accounts]
    if not targets:
        print('accounts.json 中沒有可同步的帳號。', file=sys.stderr)
        return 1

    dest = args.output or OUT_FILE
    try:
        out_accounts, errors, carried_ids = sync_accounts(
            targets, accounts, labels, names_map,
            on_status=lambda m: print(f'[sync] {m}', flush=True),
            prev_file=dest,
        )
    except auth.StopRun as e:
        print(f'[STOP] 偵測到疑似風控／限制，已立即中止（未寫入檔案）：{e}', file=sys.stderr)
        return 3
    except Exception as e:
        print(f'[ERROR] 同步失敗（未寫入檔案）：{e}', file=sys.stderr)
        return 1

    payload = {
        'updatedAt': datetime.datetime.now().strftime('%Y-%m-%d %H:%M'),
        'source': 'sync',
        'accounts': out_accounts,
    }
    if errors:
        payload['partialErrors'] = errors
    if carried_ids:
        payload['carriedAccounts'] = carried_ids
    if dest == OUT_FILE:
        save_prev_snapshot(dest, PREV_FILE)
    write_atomic(dest, payload)
    if errors:
        print(f'部分帳號失敗（已略過）：{"；".join(errors)}', flush=True)
    print(f'同步完成：{dest}（{len(out_accounts)} 個帳號）')
    return 0


if __name__ == '__main__':
    sys.exit(main())
