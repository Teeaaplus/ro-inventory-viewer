// ==UserScript==
// @name         RO-Idle 庫存一鍵匯出器（唯讀）
// @namespace    ro-inventory-viewer
// @version      2.0.2
// @description  在已登入的 ro-idle.app 頁面新增可拖曳的「匯出庫存」懸浮按鈕，僅於玩家手動點擊時唯讀抓取倉庫與角色背包並下載 JSON（無自動操作、免密碼）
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

  function clampPosition(left, top, btnW, btnH, vw, vh, margin = 8) {
    const maxL = Math.max(margin, vw - btnW - margin);
    const maxT = Math.max(margin, vh - btnH - margin);
    return {
      left: Math.min(Math.max(margin, Math.round(left)), Math.round(maxL)),
      top: Math.min(Math.max(margin, Math.round(top)), Math.round(maxT)),
    };
  }

  function extractJsArray(text, key) {
    const re = new RegExp(`(?:^|[,{])\\s*${key}\\s*:\\s*\\[`);
    const m = re.exec(text);
    if (!m) return '';
    const start = m.index + m[0].length - 1;
    let depth = 0;
    let inStr = null;
    let esc = false;
    for (let i = start; i < text.length; i++) {
      const ch = text[i];
      if (inStr) {
        if (esc) esc = false;
        else if (ch === '\\') esc = true;
        else if (ch === inStr) inStr = null;
      } else {
        if (ch === '"' || ch === "'" || ch === '`') inStr = ch;
        else if (ch === '[') depth++;
        else if (ch === ']') {
          depth--;
          if (depth === 0) return text.slice(start, i + 1);
        }
      }
    }
    return '';
  }

  function parsePackItems(jsText) {
    const out = {};
    for (const secKey of ['items', 'equipment']) {
      const arrText = extractJsArray(jsText, secKey);
      if (!arrText) continue;
      let depth = 0;
      let inStr = null;
      let esc = false;
      let objStart = -1;
      for (let i = 0; i < arrText.length; i++) {
        const ch = arrText[i];
        if (inStr) {
          if (esc) esc = false;
          else if (ch === '\\') esc = true;
          else if (ch === inStr) inStr = null;
        } else {
          if (ch === '"' || ch === "'" || ch === '`') inStr = ch;
          else if (ch === '{') {
            if (depth === 0) objStart = i;
            depth++;
          } else if (ch === '}') {
            depth--;
            if (depth === 0 && objStart >= 0) {
              const obj = arrText.slice(objStart, i + 1);
              const mid = /(?:^|[,{])\s*id\s*:\s*(\d+)\b/.exec(obj);
              const mname = /(?:^|[,{])\s*name\s*:\s*(`[^`]*`|"[^"]*"|'[^']*')/.exec(obj);
              const mslots = /(?:^|[,{])\s*slots\s*:\s*(\d+)\b/.exec(obj);
              if (mid && mname) {
                const iid = String(Number(mid[1]));
                let nm = mname[1].slice(1, -1);
                const sl = mslots ? Number(mslots[1]) : 0;
                if (sl > 0 && !nm.endsWith(']')) nm = `${nm}[${sl}]`;
                out[iid] = nm;
              }
              objStart = -1;
            }
          }
        }
      }
    }
    return out;
  }

  function applyItemNames(items, namesMap) {
    if (!namesMap || typeof namesMap !== 'object') return;
    for (const it of items || []) {
      if (!it || it.itemId == null) continue;
      const k = String(it.itemId);
      if ((!it.name || String(it.name) === k) && namesMap[k]) {
        it.name = namesMap[k];
      }
    }
  }

  function collectUsedCardNames(stItems, characters, namesMap) {
    const out = {};
    if (!namesMap || typeof namesMap !== 'object') return out;
    const lists = [stItems || [], ...(characters || []).map((c) => c.inventory || [])];
    for (const list of lists) {
      for (const it of list) {
        if (!it || !Array.isArray(it.cards)) continue;
        for (const cid of it.cards) {
          const k = String(cid);
          if (namesMap[k]) out[k] = namesMap[k];
        }
      }
    }
    return out;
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

  const POS_STORAGE_KEY = 'ro_inv_export_btn_pos_v1';
  const ITEM_NAMES_CACHE_KEY = 'ro_inv_item_names_cache_v1';
  const ITEM_NAMES_TTL_MS = 24 * 3600 * 1000;
  const MAX_PACK_CHARS = 10 * 1024 * 1024;

  function findLoadedPackPath() {
    try {
      const nodes = document.querySelectorAll('link[href*="/assets/pack-"], script[src*="/assets/pack-"]');
      for (const n of nodes) {
        const u = n.getAttribute('href') || n.getAttribute('src') || '';
        const m = u.match(/(\/assets\/pack-[^"'?#]+\.js)/);
        if (m) return m[1];
      }
      if (window.performance && typeof window.performance.getEntriesByType === 'function') {
        for (const ent of window.performance.getEntriesByType('resource')) {
          const m = String(ent.name || '').match(/(\/assets\/pack-[^"'?#]+\.js)/);
          if (m) return m[1];
        }
      }
    } catch (e) {}
    return '';
  }

  async function fetchStaticText(path) {
    const res = await fetch(path, { method: 'GET', credentials: 'omit' });
    if (res.status === 403 || res.status === 429 || res.status === 451) {
      throw new Error(`HTTP ${res.status}（疑似風控或頻率限制，已立即停止）`);
    }
    if (!res.ok) throw new Error(`HTTP ${res.status} (${path})`);
    const txt = await res.text();
    if (txt.length > MAX_PACK_CHARS) throw new Error('靜態內容包過大，已略過');
    return txt;
  }

  async function loadPublicItemNames() {
    try {
      const raw = window.localStorage.getItem(ITEM_NAMES_CACHE_KEY);
      if (raw) {
        const cached = JSON.parse(raw);
        if (cached && cached.items && typeof cached.items === 'object' &&
            Number.isFinite(cached.ts) && (Date.now() - cached.ts) < ITEM_NAMES_TTL_MS) {
          return cached.items;
        }
      }
    } catch (e) {}

    let packPath = findLoadedPackPath();
    if (!packPath) {
      const html = await fetchStaticText('/info/database?type=items');
      const m = html.match(/href="(\/assets\/pack-[^"]+\.js)"/);
      if (!m) return {};
      packPath = m[1];
    }
    const jsText = await fetchStaticText(packPath);
    const parsed = parsePackItems(jsText);
    if (Object.keys(parsed).length > 0) {
      try {
        window.localStorage.setItem(ITEM_NAMES_CACHE_KEY, JSON.stringify({ ts: Date.now(), items: parsed }));
      } catch (e) {}
    }
    return parsed;
  }

  function createButton() {
    if (document.getElementById('ro-inv-export-btn')) return;
    const btn = document.createElement('button');
    btn.id = 'ro-inv-export-btn';
    btn.type = 'button';
    btn.textContent = '匯出庫存';
    btn.title = '點擊匯出庫存；按住可拖曳移動位置';
    Object.assign(btn.style, {
      position: 'fixed',
      right: '16px',
      bottom: '56px',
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
      cursor: 'grab',
      userSelect: 'none',
      touchAction: 'none',
    });

    function applyPos(left, top) {
      const w = btn.offsetWidth || 96;
      const h = btn.offsetHeight || 40;
      const clamped = clampPosition(left, top, w, h, window.innerWidth, window.innerHeight);
      btn.style.left = `${clamped.left}px`;
      btn.style.top = `${clamped.top}px`;
      btn.style.right = 'auto';
      btn.style.bottom = 'auto';
      return clamped;
    }

    function restoreSavedPos() {
      try {
        const raw = window.localStorage.getItem(POS_STORAGE_KEY);
        if (!raw) return;
        const pos = JSON.parse(raw);
        if (pos && Number.isFinite(pos.left) && Number.isFinite(pos.top)) {
          applyPos(pos.left, pos.top);
        }
      } catch (e) {}
    }

    function savePos(pos) {
      try {
        window.localStorage.setItem(POS_STORAGE_KEY, JSON.stringify({ left: pos.left, top: pos.top }));
      } catch (e) {}
    }

    let dragging = false;
    let moved = false;
    let suppressClick = false;
    let startX = 0;
    let startY = 0;
    let origLeft = 0;
    let origTop = 0;

    btn.addEventListener('pointerdown', (e) => {
      if (e.pointerType === 'mouse' && e.button !== 0) return;
      const rect = btn.getBoundingClientRect();
      dragging = true;
      moved = false;
      startX = e.clientX;
      startY = e.clientY;
      origLeft = rect.left;
      origTop = rect.top;
      try { btn.setPointerCapture(e.pointerId); } catch (err) {}
    });

    btn.addEventListener('pointermove', (e) => {
      if (!dragging) return;
      const dx = e.clientX - startX;
      const dy = e.clientY - startY;
      if (!moved && Math.hypot(dx, dy) > 5) {
        moved = true;
        btn.style.cursor = 'grabbing';
      }
      if (moved) {
        applyPos(origLeft + dx, origTop + dy);
      }
    });

    function finishDrag(e) {
      if (!dragging) return;
      dragging = false;
      btn.style.cursor = 'grab';
      try { btn.releasePointerCapture(e.pointerId); } catch (err) {}
      if (moved) {
        suppressClick = true;
        const rect = btn.getBoundingClientRect();
        savePos(applyPos(rect.left, rect.top));
        setTimeout(() => { suppressClick = false; }, 0);
      }
    }
    btn.addEventListener('pointerup', finishDrag);
    btn.addEventListener('pointercancel', finishDrag);

    window.addEventListener('resize', () => {
      if (btn.style.left && btn.style.left !== 'auto') {
        const rect = btn.getBoundingClientRect();
        applyPos(rect.left, rect.top);
      }
    });

    let running = false;
    btn.addEventListener('click', async () => {
      if (suppressClick) {
        suppressClick = false;
        return;
      }
      if (running) return;
      const label = window.prompt('請輸入這個帳號的顯示名稱（可任意取名，用於儀表板區分）：', '我的帳號');
      if (label === null) return;
      const acctName = label.trim() || '我的帳號';
      const acctId = makeAccountId(acctName);

      running = true;
      btn.setAttribute('aria-busy', 'true');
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

        let namesMap = {};
        try {
          namesMap = await loadPublicItemNames();
        } catch (nameErr) {
          if (nameErr && /HTTP (403|429|451)/.test(String(nameErr.message || ''))) throw nameErr;
        }
        applyItemNames(stItems, namesMap);
        for (const ch of characters) applyItemNames(ch.inventory, namesMap);
        const cardNames = collectUsedCardNames(stItems, characters, namesMap);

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
        if (Object.keys(cardNames).length > 0) payload.itemNames = cardNames;

        const stamp = new Date().toISOString().slice(0, 10).replace(/-/g, '');
        downloadJson(`ro-inv-${acctId}-${stamp}.json`, payload);
        btn.textContent = `已匯出（${characters.length} 角色）`;
        setTimeout(() => { btn.textContent = '匯出庫存'; }, 4000);
      } catch (err) {
        window.alert('匯出失敗：' + (err && err.message ? err.message : String(err)));
        btn.textContent = '匯出庫存';
      } finally {
        running = false;
        btn.removeAttribute('aria-busy');
        btn.style.opacity = '1';
      }
    });

    document.body.appendChild(btn);
    restoreSavedPos();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', createButton);
  } else {
    createButton();
  }
})();
