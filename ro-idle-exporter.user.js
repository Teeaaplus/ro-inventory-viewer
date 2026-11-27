// ==UserScript==
// @name         RO-Idle 庫存一鍵匯出器（唯讀）
// @namespace    ro-inventory-viewer
// @version      1.0.0
// @description  在已登入的 ro-idle.app 頁面新增「匯出庫存」按鈕，唯讀抓取角色背包與倉庫並下載成 JSON（免密碼、免裝 Python）
// @match        https://ro-idle.app/*
// @grant        none
// ==/UserScript==

(function () {
  'use strict';

  const SLEEP_MS = 3000; // 低頻保護：每次 API 請求間隔 3 秒
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

  async function apiGet(path) {
    const res = await fetch(path, {
      method: 'GET',
      credentials: 'include',
      headers: {
        'X-RO-Client': '1',
        'Accept': 'application/json',
      },
    });
    if (!res.ok) throw new Error(`HTTP ${res.status} (${path})`);
    return res.json();
  }

  function normalizeItems(rawList) {
    const byId = new Map();
    for (const it of rawList || []) {
      if (!it || typeof it !== 'object') continue;
      const iid = it.itemId ?? it.id;
      if (iid == null) continue;
      const numId = Number(iid);
      const qty = Number(it.qty ?? it.count ?? it.amount ?? 1) || 1;
      const name = it.name ? String(it.name) : '';
      if (!byId.has(numId)) {
        byId.set(numId, { itemId: numId, name, count: 0 });
      }
      byId.get(numId).count += qty;
    }
    return Array.from(byId.values()).sort((a, b) => b.count - a.count || a.itemId - b.itemId);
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
    btn.textContent = '📦 匯出庫存';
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
      const acctId = acctName.replace(/[^\w\u4e00-\u9fff-]/g, '_') || 'account';

      running = true;
      btn.disabled = true;
      btn.style.opacity = '0.85';

      try {
        btn.textContent = '⏳ 讀取角色清單…';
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
          btn.textContent = `⏳ 讀取角色 ${i + 1}/${charsRaw.length}（${cname}）…`;
          await sleep(SLEEP_MS);
          const snapRes = await apiGet(`/api/characters/${cid}?deferCatchup=1`);
          const body = (snapRes && snapRes.snapshot) ? snapRes.snapshot : (snapRes || {});
          const chInfo = body.character || {};
          characters.push({
            name: chInfo.name || cname,
            jobName: chInfo.jobName || chInfo.job || c.jobName || c.job || '',
            map: body.mapId || chInfo.mapId || '',
            zeny: Number(chInfo.zeny ?? c.zeny ?? 0) || 0,
            inventory: normalizeItems(body.inventory),
          });
        }

        btn.textContent = '⏳ 讀取帳號倉庫…';
        await sleep(SLEEP_MS);
        const stRes = await apiGet('/api/storage');
        const stItems = normalizeItems(stRes && stRes.storage ? stRes.storage.items : []);

        const payload = {
          updatedAt: formatNow(),
          accounts: [
            {
              id: acctId,
              name: acctName,
              storage: stItems,
              characters,
            },
          ],
        };

        const stamp = new Date().toISOString().slice(0, 10).replace(/-/g, '');
        downloadJson(`ro-inv-${acctId}-${stamp}.json`, payload);
        btn.textContent = `✅ 已匯出（${characters.length} 角色）`;
        setTimeout(() => { btn.textContent = '📦 匯出庫存'; }, 4000);
      } catch (err) {
        window.alert('匯出失敗：' + (err && err.message ? err.message : String(err)));
        btn.textContent = '📦 匯出庫存';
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
