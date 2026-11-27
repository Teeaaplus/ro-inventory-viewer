#!/usr/bin/env python3
"""RO 倉庫與背包同步工具：唯讀抓取各帳號背包＋倉庫，輸出給 dashboard.html 使用的 inventory.json。

用法：
  python3 sync_inventory.py                 # 抓取 accounts.json 內全部帳號並輸出 inventory.json
  python3 sync_inventory.py --demo          # 產生內建 3 帳號（4/4/6 角色）範例檔 sample_inventory.json
  python3 sync_inventory.py acc1 acc2       # 僅抓取指定帳號
"""
import argparse
import datetime
import json
import os
import sys
import time

import login as auth

ROOT = os.path.dirname(os.path.abspath(__file__))
ACCOUNTS_FILE = os.environ.get('RO_ACCOUNTS_FILE', os.path.join(ROOT, 'accounts.json'))
ITEM_NAMES_FILE = os.environ.get('RO_ITEM_NAMES_FILE', os.path.join(ROOT, 'item_names.json'))
OUT_FILE = os.environ.get('RO_INV_OUT', os.path.join(ROOT, 'inventory.json'))
SLEEP_SEC = float(os.environ.get('RO_SYNC_SLEEP', '3'))
MAX_TRIES = 3


def load_item_names(path=ITEM_NAMES_FILE):
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, encoding='utf-8') as f:
            raw = json.load(f)
        out = {}
        for k, v in raw.items():
            if isinstance(v, list) and len(v) >= 2:
                out[int(k)] = str(v[1])
            elif isinstance(v, str):
                out[int(k)] = v
        return out
    except Exception:
        return {}


def load_accounts_config(path=ACCOUNTS_FILE):
    if not os.path.isfile(path):
        raise FileNotFoundError(
            f'找不到帳號設定檔：{path}（請複製 accounts.example.json 為 accounts.json）'
        )
    with open(path, encoding='utf-8') as f:
        d = json.load(f)
    accounts = d.get('accounts') or {}
    labels = d.get('labels') or {}
    if isinstance(accounts, list):
        accounts = {str(a): {} for a in accounts}
    return accounts, labels


def _extract_error(res):
    if not isinstance(res, dict):
        return ''
    err = res.get('error')
    if isinstance(err, dict):
        return str(err.get('message') or err.get('code') or err)
    if err:
        return str(err)
    if res.get('message') and not res.get('ok'):
        return str(res.get('message'))
    if res.get('raw'):
        return str(res.get('raw'))[:120]
    return ''


def _fetch_with_retry(acc, path, validator, raise_on_fail=True):
    last_res = None
    for attempt in range(MAX_TRIES):
        r = auth.req(acc, 'GET', path)
        last_res = r
        if validator(r):
            return r
        if attempt == 0:
            login_res = auth.login(acc, force=True)
            login_err = _extract_error(login_res)
            if login_err and login_err != 'login_guard_blocked':
                raise RuntimeError(f'帳號 {acc} 登入失敗：{login_err}')
            time.sleep(SLEEP_SEC)
        else:
            time.sleep(SLEEP_SEC)
    if raise_on_fail:
        detail = _extract_error(last_res) or '伺服器未回傳有效資料'
        raise RuntimeError(f'帳號 {acc} 讀取 {path} 失敗：{detail}')
    return None


def _normalize_items(raw_items, names_map):
    agg = {}
    for it in raw_items or []:
        if not isinstance(it, dict):
            continue
        iid = it.get('itemId') or it.get('id')
        if iid is None:
            continue
        iid = int(iid)
        qty = int(it.get('qty') or it.get('count') or it.get('amount') or 1)
        name = it.get('name') or names_map.get(iid) or str(iid)
        if iid not in agg:
            agg[iid] = {'itemId': iid, 'name': name, 'count': 0}
        agg[iid]['count'] += qty
    return sorted(agg.values(), key=lambda x: (-x['count'], x['itemId']))


def fetch_account(acc, char_map, label, names_map):
    """唯讀抓取單一帳號的角色列表、各角色背包與共用倉庫。"""
    # 若 accounts.json 未列出角色 ID，自動透過 /api/characters 取得
    if not char_map:
        res = _fetch_with_retry(
            acc, '/api/characters',
            lambda r: (isinstance(r, dict) and isinstance(r.get('characters'), list)) or isinstance(r, list)
        )
        chars_raw = res.get('characters', []) if isinstance(res, dict) else (res or [])
        char_map = {}
        for c in chars_raw:
            if isinstance(c, dict) and c.get('id') is not None:
                char_map[str(c.get('name') or c['id'])] = int(c['id'])
        time.sleep(SLEEP_SEC)

    characters = []
    for cname, cid in char_map.items():
        snap = _fetch_with_retry(
            acc, f'/api/characters/{cid}?deferCatchup=1',
            lambda r: isinstance(r, dict) and isinstance((r.get('snapshot') or r).get('inventory'), list),
            raise_on_fail=False,
        )
        time.sleep(SLEEP_SEC)
        if not snap:
            print(f'[WARN] {acc}/{cname}({cid}) 讀取失敗，略過', flush=True)
            continue
        body = snap.get('snapshot') or snap
        ch_info = body.get('character') or {}
        characters.append({
            'name': ch_info.get('name') or cname,
            'jobName': ch_info.get('jobName') or ch_info.get('job') or '',
            'map': body.get('mapId') or ch_info.get('mapId') or '',
            'zeny': int(ch_info.get('zeny') or 0),
            'inventory': _normalize_items(body.get('inventory'), names_map),
        })

    st_res = _fetch_with_retry(
        acc, '/api/storage',
        lambda r: isinstance(r, dict) and isinstance((r.get('storage') or {}).get('items'), list)
    )
    time.sleep(SLEEP_SEC)
    storage_items = _normalize_items(((st_res or {}).get('storage') or {}).get('items'), names_map)

    return {
        'id': acc,
        'name': label or acc,
        'storage': storage_items,
        'characters': characters,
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


def write_atomic(path, payload):
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def main():
    ap = argparse.ArgumentParser(description='RO 庫存與倉庫同步工具')
    ap.add_argument('--demo', action='store_true', help='輸出內建測試資料到 sample_inventory.json')
    ap.add_argument('-o', '--output', default='', help='指定輸出檔路徑')
    ap.add_argument('accounts', nargs='*', help='僅同步指定帳號（省略則同步全部）')
    args = ap.parse_args()

    if args.demo:
        dest = args.output or os.path.join(ROOT, 'sample_inventory.json')
        write_atomic(dest, build_demo_data())
        print(f'已寫入測試資料：{dest}')
        return 0

    accounts, labels = load_accounts_config()
    names_map = load_item_names()
    targets = args.accounts or list(accounts.keys())
    out_accounts = []
    for acc in targets:
        if acc not in accounts:
            print(f'[WARN] accounts.json 找不到帳號 {acc}，略過', flush=True)
            continue
        print(f'同步帳號：{acc} …', flush=True)
        out_accounts.append(fetch_account(acc, accounts[acc], labels.get(acc), names_map))

    if not out_accounts:
        print('沒有成功同步任何帳號，未寫入檔案。', file=sys.stderr)
        return 1

    payload = {
        'updatedAt': datetime.datetime.now().strftime('%Y-%m-%d %H:%M'),
        'accounts': out_accounts,
    }
    dest = args.output or OUT_FILE
    write_atomic(dest, payload)
    print(f'同步完成：{dest}（{len(out_accounts)} 個帳號）')
    return 0


if __name__ == '__main__':
    sys.exit(main())
