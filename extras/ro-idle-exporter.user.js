// ==UserScript==
// @name         RO-Idle 庫存一鍵匯出器（唯讀）
// @namespace    ro-inventory-viewer
// @version      2.0.0
// @description  在已登入的 ro-idle.app 頁面新增「匯出庫存」按鈕，僅於玩家手動點擊時唯讀抓取倉庫與角色背包並下載 JSON（無自動操作、免密碼）
// @author       Teeaaplus
// @license      MIT
// @homepageURL  https://github.com/Teeaaplus/ro-inventory-viewer
// @supportURL   https://github.com/Teeaaplus/ro-inventory-viewer
// @downloadURL  https://raw.githubusercontent.com/Teeaaplus/ro-inventory-viewer/main/extras/ro-idle-exporter.user.js
// @updateURL    https://raw.githubusercontent.com/Teeaaplus/ro-inventory-viewer/main/extras/ro-idle-exporter.user.js
// @match        https://ro-idle.app/*
// @grant        none
// ==/UserScript==

// 合規聲明：
// 1. 僅讀取目前瀏覽器已登入之帳號資料（純唯讀 GET，不執行任何登入或寫入操作）。
// 2. 僅在玩家手動點擊右下角「匯出庫存」按鈕時執行一次，無任何定時輪詢或自動操作。
// 3. 匯出結果僅存於本機下載資料夾，不上傳任何外部伺服器。

(function () {
  'use strict';

  const GAP_MIN_MS = 2200; // 低頻隨機節流：2.2～3.4 秒
  const GAP_MAX_MS = 3400;
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const jitterSleep = () => sleep(GAP_MIN_MS + Math.floor(Math.random() * (GAP_MAX_MS - GAP_MIN_MS)));

  const JOB_MAP = {
    novice: '初心者', super_novice: '超級初心者', high_novice: '轉生初心者',
    swordman: '劍士', swordsman: '劍士', knight: '騎士', crusader: '十字軍',
    lord_knight: '騎士領主', paladin: '聖殿十字軍',
    mage: '魔法師', wizard: '巫師', sage: '賢者',
    high_wizard: '超魔導師', professor: '智者', scholar: '智者',
    archer: '弓箭手', hunter: '獵人', bard: '詩人', dancer: '舞孃',
    sniper: '神射手', clown: '搞笑藝人', gypsy: '冷豔舞姬',
    acolyte: '服事', priest: '祭司', monk: '武僧',
    high_priest: '神官', champion: '武宗',
    merchant: '商人', blacksmith: '鐵匠', alchemist: '鍊金術師',
    whitesmith: '神工匠', creator: '創造者',
    thief: '盜賊', assassin: '刺客', rogue: '流氓',
    assassin_cross: '十字刺客', stalker: '神行無蹤',
  };

  function translateJob(raw) {
    if (!raw) return '';
    const s = String(raw).trim();
    return JOB_MAP[s] || JOB_MAP[s.toLowerCase()] || s;
  }

  async function apiGet(path) {
    const res = await fetch(path, {
      method: 'GET',
      credentials: 'include',
      headers: {
        'X-RO-Client': '1',
        'Accept': 'application/json',
      },
    });
    if (res.status === 403 || res.status === 429 || res.status === 451) {
      throw new Error(`HTTP ${res.status}（疑似風控或頻率限制，已立即停止）`);
    }
    if (!res.ok) throw new Error(`HTTP ${res.status} (${path})`);
    return res.json();
  }

  function hashAccountId(raw) {
    let h = 2166136261;
    for (let i = 0; i < raw.length; i++) {
      h ^= raw.charCodeAt(i);
      h = Math.imul(h, 16777619);
    }
    return (h >>> 0).toString(16).padStart(8, '0');
  }

  function makeAccountId(acctName) {
    const safeBase = acctName.replace(/[^\w\u4e00-\u9fff-]/g, '_') || 'account';
    return `${safeBase}_${hashAccountId(acctName)}`;
  }

  function extractEquippedUids(equipment) {
    if (!equipment || typeof equipment !== 'object') return [];
    const uids = [];
    for (const v of Object.values(equipment)) {
      if (typeof v === 'string' || typeof v === 'number') {
        uids.push(v);
      } else if (v && typeof v === 'object' && (typeof v.uid === 'string' || typeof v.uid === 'number')) {
        uids.push(v.uid);
      }
    }
    return uids;
  }

  function normalizeItems(rawList, eqUids) {
    const eqSet = new Set((eqUids || []).filter((u) => typeof u === 'string' || typeof u === 'number'));
    const byKey = new Map();
    for (const it of rawList || []) {
      if (!it || typeof it !== 'object') continue;
      const iid = it.itemId ?? it.id;
      if (iid == null) continue;
      const numId = Number(iid);
      if (!Number.isInteger(numId) || numId <= 0) continue;
      const rawVal = it.qty ?? it.count ?? it.amount;
      const rawQty = rawVal === undefined ? 1 : Number(rawVal);
      if (!Number.isFinite(rawQty) || rawQty <= 0) continue;
      const qty = rawQty;
      const name = it.name ? String(it.name) : '';
      const rawRef = Number(it.refine ?? 0);
      const refine = Number.isFinite(rawRef) && rawRef > 0 ? Math.floor(rawRef) : 0;
      const cards = Array.isArray(it.cards)
        ? it.cards.map(Number).filter((c) => Number.isInteger(c) && c > 0).sort((a, b) => a - b)
        : [];
      const equipped = Boolean(it.equipped || ((typeof it.uid === 'string' || typeof it.uid === 'number') && eqSet.has(it.uid)));
      const key = `${numId}|${refine}|${cards.join(',')}|${equipped ? 1 : 0}`;
      if (!byKey.has(key)) {
        const rec = { itemId: numId, name, count: 0 };
        if (refine > 0) rec.refine = refine;
        if (cards.length) rec.cards = cards;
        if (equipped) rec.equipped = true;
        byKey.set(key, rec);
      }
      byKey.get(key).count += qty;
    }
    return Array.from(byKey.values()).sort((a, b) => b.count - a.count || a.itemId - b.itemId);
  }

  function formatNow() {
    const d = new Date();
    const pad = (n) => String(n).padStart(2, '0');
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }

  function downloadJson(filename, obj) {
    const blob = new Blob([JSON.stringify(obj, null, 2)], { type: 'application/json;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 5000);
  }

  function createButton() {
    if (document.getElementById('ro-inv-export-btn')) return;
    const btn = document.createElement('button');
    btn.id = 'ro-inv-export-btn';
    btn.textContent = '匯出庫存';
    Object.assign(btn.style, {
      position: 'fixed',
      right: '16px',
      bottom: '16px',
      zIndex: '99999',
      padding: '10px 14px',
      borderRadius: '10px',
      border: '1px solid rgba(255,255,255,0.2)',
      background: '#c05f2e',
      color: '#ffffff',
      fontSize: '14px',
      fontWeight: '600',
      fontFamily: '"Noto Sans TC", "Microsoft JhengHei", sans-serif',
      boxShadow: '0 4px 12px rgba(0,0,0,0.28)',
      cursor: 'pointer',
    });

    let running = false;
    btn.addEventListener('click', async () => {
      if (running) return;
      const label = window.prompt('請輸入這個帳號的顯示名稱（可任意取名，用於儀表板區分）：', '我的帳號');
      if (label === null) return;
      const acctName = label.trim() || '我的帳號';
      const acctId = makeAccountId(acctName);

      running = true;
      btn.disabled = true;
      btn.style.opacity = '0.85';

      try {
        btn.textContent = '讀取帳號倉庫…';
        const stRes = await apiGet('/api/storage');
        const stItems = normalizeItems(stRes && stRes.storage ? stRes.storage.items : []);

        btn.textContent = '讀取角色清單…';
        await jitterSleep();
        const chRes = await apiGet('/api/characters');
        const charsRaw = Array.isArray(chRes) ? chRes : (chRes && Array.isArray(chRes.characters) ? chRes.characters : []);
        if (!charsRaw.length) {
          throw new Error('讀不到角色清單，請確認已在 ro-idle.app 登入帳號');
        }

        const characters = [];
        for (let i = 0; i < charsRaw.length; i++) {
          const c = charsRaw[i];
          const cid = c.id;
          const cname = c.name || `角色${cid}`;
          btn.textContent = `讀取角色 ${i + 1}/${charsRaw.length}（${cname}）…`;
          await jitterSleep();
          const snapRes = await apiGet(`/api/characters/${cid}?deferCatchup=1`);
          const body = (snapRes && snapRes.snapshot) ? snapRes.snapshot : (snapRes || {});
          const chInfo = body.character || {};
          const eqUids = extractEquippedUids(body.equipment);
          const chRec = {
            name: chInfo.name || cname,
            jobName: translateJob(chInfo.jobName || chInfo.job || c.jobName || c.job || ''),
            map: body.mapId || chInfo.mapId || '',
            zeny: Number(chInfo.zeny ?? c.zeny ?? 0) || 0,
            inventory: normalizeItems(body.inventory, eqUids),
          };
          const baseLv = Number(chInfo.baseLv ?? chInfo.baseLevel ?? c.baseLv ?? c.baseLevel ?? 0) || 0;
          const jobLv = Number(chInfo.jobLv ?? chInfo.jobLevel ?? c.jobLv ?? c.jobLevel ?? 0) || 0;
          if (baseLv > 0) chRec.baseLv = baseLv;
          if (jobLv > 0) chRec.jobLv = jobLv;
          characters.push(chRec);
        }

        const nowStr = formatNow();
        const payload = {
          updatedAt: nowStr,
          source: 'export',
          accounts: [
            {
              id: acctId,
              name: acctName,
              syncStatus: 'imported',
              syncedAt: nowStr,
              storage: stItems,
              characters,
            },
          ],
        };

        const stamp = new Date().toISOString().slice(0, 10).replace(/-/g, '');
        downloadJson(`ro-inv-${acctId}-${stamp}.json`, payload);
        btn.textContent = `已匯出（${characters.length} 角色）`;
        setTimeout(() => { btn.textContent = '匯出庫存'; }, 4000);
      } catch (err) {
        window.alert('匯出失敗：' + (err && err.message ? err.message : String(err)));
        btn.textContent = '匯出庫存';
      } finally {
        running = false;
        btn.disabled = false;
        btn.style.opacity = '1';
      }
    });

    document.body.appendChild(btn);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', createButton);
  } else {
    createButton();
  }
})();
