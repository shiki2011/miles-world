/* ==========================================================================
   THE MILES ALMANAC — Client-Side AES-256-GCM Vault & Interactive Magazine
   ========================================================================== */
(() => {
  'use strict';

  const SESSION_KEY_NAME = 'miles_almanac_session_key_v1';

  const state = {
    data: null,
    vaultMeta: null,
    partySize: 4,          // 4 = Family of 4, 2 = Friends/Duo, 1 = Solo
    currencyFocus: 'all',  // 'all' | 'vpoint' | 'amex' | 'marriott'
    spotlightTab: 'family4',
    famCalTab: 'honolulu_vip',
    holidayPeriodFilter: 'all',
    destCategory: 'all',
    cabinFilter: 'all',
    sweetspotTab: 'price_gaps_2x',
    budgetIndex: 3,        // Default: 10万pt
    planFilter: 'all',
    rankingTab: 'japan_top30',
    explorerLimit: 40,
  };

  /* ---------- Utilities ---------- */
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[c]));
  const fmt = (n) => (n === null || n === undefined || Number.isNaN(Number(n))) ? '—' : Math.round(Number(n)).toLocaleString('ja-JP');
  const fmtYen = (n) => (n === null || n === undefined) ? '—' : `¥${Math.round(Number(n)).toLocaleString('ja-JP')}`;
  const fmtPts = (n, suffix = 'pt') => (n === null || n === undefined) ? '交換不可' : `${Math.round(Number(n)).toLocaleString('ja-JP')}${suffix}`;

  function b64ToBytes(b64) {
    const bin = atob(b64);
    const out = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
    return out;
  }

  function bytesToB64(bytes) {
    let s = '';
    for (let i = 0; i < bytes.length; i++) s += String.fromCharCode(bytes[i]);
    return btoa(s);
  }

  async function gunzipToString(u8) {
    const ds = new DecompressionStream('gzip');
    const stream = new Blob([u8]).stream().pipeThrough(ds);
    const ab = await new Response(stream).arrayBuffer();
    return new TextDecoder('utf-8').decode(ab);
  }

  async function deriveAesKey(password, saltBytes, iterations) {
    const enc = new TextEncoder();
    const baseKey = await crypto.subtle.importKey('raw', enc.encode(password), 'PBKDF2', false, ['deriveKey']);
    return crypto.subtle.deriveKey(
      { name: 'PBKDF2', salt: saltBytes, iterations, hash: 'SHA-256' },
      baseKey,
      { name: 'AES-GCM', length: 256 },
      true,
      ['decrypt']
    );
  }

  async function decryptVaultWithKey(vault, cryptoKey) {
    const iv = b64ToBytes(vault.iv);
    const ct = b64ToBytes(vault.ct);
    const plainBuf = await crypto.subtle.decrypt({ name: 'AES-GCM', iv }, cryptoKey, ct);
    const plainBytes = new Uint8Array(plainBuf);
    const jsonStr = vault.gzip ? await gunzipToString(plainBytes) : new TextDecoder('utf-8').decode(plainBytes);
    return JSON.parse(jsonStr);
  }

  function cabinChip(cabin) {
    if (cabin === 'First') return '<span class="chip chip-cabin-first">First</span>';
    if (cabin === 'Business') return '<span class="chip chip-cabin-biz">Business</span>';
    return `<span class="chip chip-cabin-econ">${esc(cabin)}</span>`;
  }

  function statusChip(status, badgeText) {
    if (status === 'positive') return `<span class="chip chip-ok">${esc(badgeText || '空席確認済')}</span>`;
    if (status === 'unknown') return `<span class="chip chip-warn">${esc(badgeText || '空席数未公表')}</span>`;
    return `<span class="chip chip-muted">${esc(badgeText || status)}</span>`;
  }

  function formatTaxCell(rec) {
    if (rec.taxes === null || rec.taxes === undefined) {
      return rec.program === 'KrisFlyer' ? '<span class="chip chip-ok">燃油0円</span>' : '—';
    }
    const raw = `${Number(rec.taxes).toLocaleString('ja-JP')} ${esc(rec.currency || '')}`;
    const jpy = rec.taxes_jpy !== null && rec.taxes_jpy !== undefined ? `<br><small>(約${fmtYen(rec.taxes_jpy)})</small>` : '';
    return `${raw}${jpy}`;
  }

  /* ---------- Bootstrap & Authentication ---------- */
  async function init() {
    bindStaticEvents();

    const params = new URLSearchParams(window.location.search);
    // Optional local dev mode: if ?dev=1 and plain report_data.json is present
    if (params.get('dev') === '1') {
      try {
        const res = await fetch('./data/report_data.json', { cache: 'no-store' });
        if (res.ok) {
          state.data = await res.json();
          unlockAndRender();
          return;
        }
      } catch (_) { /* fall back to encrypted vault */ }
    }

    // Load encrypted vault metadata
    try {
      const res = await fetch('./data/vault.enc.json', { cache: 'no-store' });
      if (!res.ok) throw new Error(`Vault HTTP ${res.status}`);
      const vault = await res.json();
      state.vaultMeta = vault;
      $('gate-snapshot-label').textContent = vault.snapshot_label || 'Encrypted Snapshot';

      // Attempt session auto-unlock (same browser tab session only)
      const savedKeyB64 = sessionStorage.getItem(SESSION_KEY_NAME);
      if (savedKeyB64) {
        try {
          const raw = b64ToBytes(savedKeyB64);
          const key = await crypto.subtle.importKey('raw', raw, { name: 'AES-GCM' }, false, ['decrypt']);
          state.data = await decryptVaultWithKey(vault, key);
          unlockAndRender();
          return;
        } catch (_) {
          sessionStorage.removeItem(SESSION_KEY_NAME);
        }
      }
    } catch (err) {
      // Fallback: try plain report_data.json (e.g. if opened directly on local web/ folder)
      try {
        const res = await fetch('../data/report_data.json', { cache: 'no-store' });
        if (res.ok) {
          state.data = await res.json();
          unlockAndRender();
          return;
        }
      } catch (_) { /* ignore */ }
      $('gate-snapshot-label').textContent = '読込エラー';
      showGateError(`暗号化データ(data/vault.enc.json)を読み込めませんでした: ${err.message}`);
    }
  }

  function showGateError(msg) {
    const el = $('gate-error');
    el.textContent = msg;
    el.hidden = false;
  }

  function unlockAndRender() {
    $('auth-gate').hidden = true;
    $('app-shell').hidden = false;
    renderAll();
  }

  function bindStaticEvents() {
    $('auth-form').addEventListener('submit', async (e) => {
      e.preventDefault();
      const pw = $('gate-password').value;
      const btn = $('gate-submit');
      $('gate-error').hidden = true;
      if (!state.vaultMeta) {
        showGateError('暗号化データの読み込みが完了していません。再読み込みしてください。');
        return;
      }
      btn.disabled = true;
      btn.textContent = '復号中...';
      try {
        const key = await deriveAesKey(pw, b64ToBytes(state.vaultMeta.salt), state.vaultMeta.iter || 600000);
        state.data = await decryptVaultWithKey(state.vaultMeta, key);
        const exported = new Uint8Array(await crypto.subtle.exportKey('raw', key));
        sessionStorage.setItem(SESSION_KEY_NAME, bytesToB64(exported));
        $('gate-password').value = '';
        unlockAndRender();
      } catch (_) {
        showGateError('パスコードが正しくありません。大文字・小文字をご確認のうえ再入力してください。');
        $('gate-password').select();
      } finally {
        btn.disabled = false;
        btn.textContent = '解錠して閲覧';
      }
    });

    $('btn-lock').addEventListener('click', () => {
      sessionStorage.removeItem(SESSION_KEY_NAME);
      state.data = null;
      $('app-shell').hidden = true;
      $('auth-gate').hidden = false;
      $('gate-password').focus();
    });

    // Global Party Size Switcher
    $('party-switcher').addEventListener('click', (e) => {
      const btn = e.target.closest('button[data-party]');
      if (!btn) return;
      state.partySize = Number(btn.dataset.party);
      $('party-switcher').querySelectorAll('button').forEach((b) => b.classList.toggle('active', b === btn));
      // Sync spotlight & explorer seats automatically when appropriate
      if (state.partySize === 4) {
        state.spotlightTab = 'family4';
        $('exp-seats').value = '4';
      } else if (state.partySize === 2) {
        state.spotlightTab = 'duo2';
        $('exp-seats').value = '2';
      } else {
        $('exp-seats').value = '1';
      }
      syncTabActive('spotlight-tabs', 'tab', state.spotlightTab);
      renderSpotlights();
      renderBudgetStage();
      renderDreamPlans();
      renderExplorer();
    });

    // Global Point Currency Switcher
    $('currency-switcher').addEventListener('click', (e) => {
      const btn = e.target.closest('button[data-currency]');
      if (!btn) return;
      state.currencyFocus = btn.dataset.currency;
      $('currency-switcher').querySelectorAll('button').forEach((b) => b.classList.toggle('active', b === btn));
      renderSpotlights();
      renderFamilyCalendar();
      renderBudgetStage();
      renderDreamPlans();
    });

    // Section tabs
    $('spotlight-tabs').addEventListener('click', (e) => {
      const btn = e.target.closest('button[data-tab]');
      if (!btn) return;
      state.spotlightTab = btn.dataset.tab;
      syncTabActive('spotlight-tabs', 'tab', state.spotlightTab);
      renderSpotlights();
    });

    $('famcal-tabs').addEventListener('click', (e) => {
      const btn = e.target.closest('button[data-fcal]');
      if (!btn) return;
      state.famCalTab = btn.dataset.fcal;
      syncTabActive('famcal-tabs', 'fcal', state.famCalTab);
      renderFamilyCalendar();
    });

    $('famcal-cards').addEventListener('click', (e) => {
      const btn = e.target.closest('button[data-hperiod]');
      if (!btn) return;
      state.holidayPeriodFilter = btn.dataset.hperiod;
      renderFamilyCalendar();
    });

    $('dest-tabs').addEventListener('click', (e) => {
      const btn = e.target.closest('button[data-cat]');
      if (!btn) return;
      state.destCategory = btn.dataset.cat;
      syncTabActive('dest-tabs', 'cat', state.destCategory);
      renderDestinations();
    });

    $('cabin-tabs').addEventListener('click', (e) => {
      const btn = e.target.closest('button[data-cabin]');
      if (!btn) return;
      state.cabinFilter = btn.dataset.cabin;
      syncTabActive('cabin-tabs', 'cabin', state.cabinFilter);
      renderCabins();
    });

    $('sweetspot-tabs').addEventListener('click', (e) => {
      const btn = e.target.closest('button[data-ss]');
      if (!btn) return;
      state.sweetspotTab = btn.dataset.ss;
      syncTabActive('sweetspot-tabs', 'ss', state.sweetspotTab);
      renderSweetSpots();
    });

    $('plan-tabs').addEventListener('click', (e) => {
      const btn = e.target.closest('button[data-filter]');
      if (!btn) return;
      state.planFilter = btn.dataset.filter;
      syncTabActive('plan-tabs', 'filter', state.planFilter);
      renderDreamPlans();
    });

    $('ranking-tabs').addEventListener('click', (e) => {
      const btn = e.target.closest('button[data-rk]');
      if (!btn) return;
      state.rankingTab = btn.dataset.rk;
      syncTabActive('ranking-tabs', 'rk', state.rankingTab);
      renderRankings();
    });

    // Explorer inputs
    ['exp-search', 'exp-jp', 'exp-seats', 'exp-cabin', 'exp-currency', 'exp-sort'].forEach((id) => {
      $(id).addEventListener('input', () => { state.explorerLimit = 40; renderExplorer(); });
      $(id).addEventListener('change', () => { state.explorerLimit = 40; renderExplorer(); });
    });
    $('exp-more').addEventListener('click', () => {
      state.explorerLimit += 50;
      renderExplorer();
    });

    // Refresh modal & Lightbox
    $('btn-refresh-modal').addEventListener('click', () => { $('refresh-modal').hidden = false; });
    document.addEventListener('click', (e) => {
      if (e.target.matches('[data-close="modal"]')) $('refresh-modal').hidden = true;
      if (e.target.matches('[data-close="lightbox"]')) $('lightbox').hidden = true;
      const zoomImg = e.target.closest('img[data-zoom]');
      if (zoomImg) {
        $('lightbox-img').src = zoomImg.src;
        $('lightbox-caption').textContent = zoomImg.dataset.zoom || zoomImg.alt || '';
        $('lightbox').hidden = false;
      }
    });
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') {
        $('refresh-modal').hidden = true;
        $('lightbox').hidden = true;
      }
    });
  }

  function syncTabActive(containerId, dataKey, value) {
    $(containerId).querySelectorAll('button').forEach((b) => {
      b.classList.toggle('active', b.dataset[dataKey] === value);
    });
  }

  /* ---------- Render Orchestrator ---------- */
  function renderAll() {
    renderHeroAndMeta();
    renderVpointAlerts();
    renderSpotlights();
    renderFamilyCalendar();
    renderProgramsAndMatrix();
    renderDestinations();
    renderShortHaul();
    renderCabins();
    renderSweetSpots();
    renderBudgetSelector();
    renderBudgetStage();
    renderDreamPlans();
    renderStatistics();
    renderRankings();
    renderExplorer();
  }

  /* ---------- Hero & Metadata ---------- */
  function renderHeroAndMeta() {
    const { meta, photos } = state.data;
    $('hero-img').src = photos.sq_a380_suites;
    $('header-data-badge').textContent = `${meta.snapshot_label} · ${meta.date_range.min}〜${meta.date_range.max}`;
    $('hero-issue').textContent = `ISSUE 2026 · ${meta.data_mode === 'seats_aero_live' ? 'SEATS.AERO LIVE API SYNC' : 'FULL 12-CSV BASELINE SNAPSHOT'}`;

    const metrics = [
      { label: '解析した特典航空券データ', val: fmt(meta.total_award_rows) + ' 行', sub: `非重複路線×日付 ${fmt(meta.unique_route_date_combos)} 件` },
      { label: '日本発着 4席以上確認ルート', val: fmt(meta.japan_family4_route_count) + ' 系統', sub: `2席以上は ${fmt(meta.japan_duo2_route_count)} 系統` },
      { label: 'プログラム間2倍以上の価格差', val: fmt(meta.price_gaps_2x_count) + ' 件', sub: `ビジより安いF ${fmt(meta.first_cheaper_count)} 件` },
      { label: '2席以上取れる希少ファースト', val: fmt(meta.first_2plus_count) + ' 行', sub: `4席以上 ${fmt(meta.first_4plus_count)} 行を確認` },
      { label: '分離集計アップグレード在庫', val: fmt(meta.total_upgrade_rows) + ' 行', sub: '通常特典とは厳密分離' },
    ];
    $('hero-metrics').innerHTML = metrics.map((m) => `
      <div class="hero-metric">
        <span>${esc(m.label)}</span>
        <strong>${esc(m.val)}</strong>
        <small>${esc(m.sub)}</small>
      </div>
    `).join('');

    // Refresh modal detail & GitHub Actions deep link
    const repo = (state.vaultMeta && state.vaultMeta.github_repo) || '';
    if (repo) {
      const link = $('github-actions-link');
      link.href = `https://github.com/${repo}/actions/workflows/update-and-deploy.yml`;
      link.hidden = false;
    }
    const sm = meta.sync_meta;
    const te = meta.trip_enrich_meta;
    $('refresh-status-detail').innerHTML = sm
      ? `モード: Seats.aero Live API (${esc(sm.mode)})<br>最終同期(UTC): ${esc(sm.synced_at_utc)}<br>消費コール数: ${sm.calls_made}回${te && te.calls_made ? ` ＋ /trips便詳細 ${te.calls_made}回（${te.enriched_items}件深掘り）` : ''}（残クォータ: ${esc(sm.rate_limit_remaining || '—')} / 1,000）`
      : `現在表示中: ${esc(meta.snapshot_label)}<br>生成日時(UTC): ${esc(meta.generated_at_utc)}<br>GitHub Secrets に <code>SEATS_AERO_API_KEY</code>・<code>SITE_PASSWORD</code>（および通知用の <code>ALERT_EMAIL_TO</code> / <code>SMTP_USER</code> / <code>SMTP_PASS</code>）を登録すると1日3回自動監視＆メール通知が稼働します。`;

    $('footer-meta').innerHTML = `
      <div>DATA RANGE: ${esc(meta.date_range.min)} — ${esc(meta.date_range.max)}</div>
      <div>GENERATED: ${esc(meta.generated_at_utc.slice(0, 19).replace('T', ' '))} UTC</div>
    `;
  }

  /* ---------- Spotlight: Alerts + Family4 / Duo2 ---------- */
  function renderVpointAlerts() {
    const alerts = state.data.spotlights.vpoint_2026_alerts || [];
    $('vpoint-alerts').innerHTML = alerts.map((a) => `
      <article class="alert-card">
        <div class="alert-card-meta">2026年最新制度アップデート · ${esc(a.date)}</div>
        <h4>${esc(a.title)}</h4>
        <p>${esc(a.impact)}</p>
      </article>
    `).join('');
  }

  function renderSpotlights() {
    const isFam = state.spotlightTab === 'family4';
    const items = isFam ? state.data.spotlights.japan_family4 : state.data.spotlights.japan_duo2;
    const pax = isFam ? 4 : 2;
    const cf = state.currencyFocus;

    $('spotlight-cards').innerHTML = items.map((r) => {
      const totalMiles = r.miles * pax;
      const totalAmex = r.amex_best ? r.amex_best * pax : null;
      const totalMb = r.mb_points ? r.mb_points * pax : null;
      const totalVpt = r.vpoint_best ? r.vpoint_best * pax : null;
      const totalTax = r.taxes_jpy !== null ? r.taxes_jpy * pax : null;
      const totalCash = r.cash_ref_jpy * pax;

      return `
        <article class="spot-card">
          <div class="spot-top">
            <div class="spot-route">
              ${esc(r.origin_ja)} → ${esc(r.dest_ja)}
              <small>${esc(r.origin)}-${esc(r.dest)} · ${esc(r.product)} ${r.flight ? `(${esc(r.flight)} / ${esc(r.aircraft)})` : ''} · 例: ${esc(r.date)}</small>
            </div>
            ${cabinChip(r.cabin)}
          </div>
          <div class="spot-badges">
            <span class="chip chip-ok">最大 ${r.max_seats} 席（${r.days_avail}日確認）</span>
            <span class="chip chip-muted">${esc(r.program)}</span>
            ${r.yen_per_mile ? `<span class="chip chip-avios">約${r.yen_per_mile}円/mi</span>` : ''}
          </div>
          <div class="spot-metrics">
            <div><span>${pax}名片道 合計マイル</span><strong>${fmt(totalMiles)}</strong></div>
            <div><span>1名あたりマイル</span><strong>${fmt(r.miles)}</strong></div>
            <div><span>${pax}名 諸税目安</span><strong>${r.program === 'KrisFlyer' ? '燃油0円' : (totalTax !== null ? fmtYen(totalTax) : '—')}</strong></div>
          </div>
          <div class="spot-points">
            <div class="pt-pill ${cf === 'amex' ? 'highlight' : ''}">
              <span style="color:var(--amex-fg)">アメックス(${pax}名)</span>
              <strong>${fmtPts(totalAmex)}</strong>
            </div>
            <div class="pt-pill ${cf === 'marriott' ? 'highlight' : ''}">
              <span style="color:var(--marriott-fg)">Marriott(${pax}名)</span>
              <strong>${fmtPts(totalMb)}</strong>
            </div>
            <div class="pt-pill ${cf === 'vpoint' ? 'highlight' : ''}">
              <span style="color:var(--vpoint-fg)">Vポイント(${pax}名)</span>
              <strong>${fmtPts(totalVpt)}</strong>
            </div>
          </div>
          <div class="spot-foot">
            <span>現金参考(${pax}名片道): <strong>${fmtYen(totalCash)}</strong></span>
            ${r.booking_url ? `<a href="${esc(r.booking_url)}" target="_blank" rel="noopener">公式予約へ ↗</a>` : ''}
          </div>
        </article>
      `;
    }).join('');
  }

  function formatFlightBrief(flight, aircraft, dep, arr, stops) {
    const bits = [];
    if (stops === 0) bits.push('直行便');
    else if (stops > 0) bits.push(`乗継${stops}回`);
    if (dep) bits.push(`${dep}発${arr ? `→${arr}着` : ''}`);
    if (flight) bits.push(flight);
    if (aircraft) bits.push(aircraft);
    return bits.join(' · ');
  }

  function renderFamilyCalendar() {
    const fc = state.data.spotlights.family_calendar || { counts: {}, fri_sun: [], late_oct: [], long_holidays: [] };
    const rfData = state.data.spotlights.rare_first_duo || { total_routes: 0, japan_routes: 0, items: [] };
    const sol = state.data.spotlights.solaseed_watch || null;
    const hnl = state.data.spotlights.honolulu_watch || null;
    const counts = fc.counts || {};
    const tab = state.famCalTab;
    const cf = state.currencyFocus;

    // Update tab labels with live matched counts
    const solNewsCnt = sol && sol.news && sol.news.items ? sol.news.items.length : 0;
    const hnlHits = hnl && hnl.counts ? (hnl.counts.total_holiday_hits || 0) : 0;
    const labels = {
      honolulu_vip: `🌺 ホノルル4人J/F（最優先）${hnlHits > 0 ? ` [${fmt(hnlHits)}件]` : ''}`,
      late_oct: `10月ラスト2週 (10/18〜31・土日挟み) [${fmt(counts.late_oct_total || 0)}件]`,
      fri_sun: `金曜往路 → 日曜復路 (2泊3日) [${fmt(counts.fri_sun_total || 0)}件]`,
      long_holidays: `日本の長期休暇・3連休 [${fmt(counts.long_holidays_total || 0)}件]`,
      rare_first_duo: `🥂 希少ファースト 2席以上速報 [${fmt(rfData.total_routes || 0)}路線]`,
      solaseed: `🟢 ソラシドエア監視・Vpt比較${solNewsCnt > 0 ? ` [新着${solNewsCnt}件]` : ''}`,
    };
    $('famcal-tabs').querySelectorAll('button[data-fcal]').forEach((b) => {
      if (labels[b.dataset.fcal]) b.textContent = labels[b.dataset.fcal];
    });

    if (tab === 'honolulu_vip') {
      if (!hnl) {
        $('famcal-summary').innerHTML = 'ホノルル4人ビジネス以上 最優先監視データを準備中です。';
        $('famcal-cards').innerHTML = '';
        return;
      }
      const hc = hnl.counts || {};
      const bm = hnl.benchmarks || {};
      const rc = hnl.release_calendar || {};
      const relRows = rc.upcoming_releases || [];
      const activeRems = rc.active_reminders || [];
      const tips = rc.strategy_tips || [];
      const allHolidayCards = [
        ...(hnl.roundtrip_4plus || []),
        ...(hnl.oneway_4plus || []),
        ...(hnl.split_2plus2 || []),
      ];
      const dealHolidayCards = allHolidayCards.filter((x) => x.alert_eligible);
      const displayOnlyHolidayCards = allHolidayCards.filter((x) => !x.alert_eligible);
      const anytimeCards = hnl.anytime_4plus || [];

      const bizMax = bm.business_alert_max_ow || 85000;
      const fstMax = bm.first_alert_max_ow || 115000;
      $('famcal-summary').innerHTML = `長期休暇前後(±3日)のホノルル4人J/F：<strong>お得アラート対象 ${fmt(hc.alert_eligible_hits || 0)}件</strong>（ビジ片道 ${fmt(bizMax)}mi以下・F片道 ${fmt(fstMax)}mi以下のみ最優先メール通知）／ 割高・参考表示のみ ${fmt(hc.display_only_hits || 0)}件（通常期4席: ${fmt(hc.anytime_4plus || 0)}件）`;

      const renderHnlCard = (h) => {
        const isRt = h.tier === 'roundtrip_4plus';
        const isDeal = Boolean(h.alert_eligible);
        const isSuper = h.deal_tier === 'super_deal';
        const cardCls = isSuper ? 'hnl-vip-card hnl-super-card' : (isDeal ? 'hnl-vip-card' : 'hnl-display-only-card');
        const routeHead = isRt
          ? `${esc(h.origin_ja)} ⇄ ${esc(h.dest_ja)}`
          : `${esc(h.direction)}：${esc(h.origin_ja)} → ${esc(h.dest_ja)}`;
        const dateHead = isRt
          ? `<strong>${esc(h.out_date_ja)} → ${esc(h.ret_date_ja)}</strong><span>${h.nights}泊</span>`
          : `<strong>${esc(h.date_ja)}</strong><span>${h.seats}席</span>`;
        const miles4p = isRt ? h.rt_miles_4p : h.miles_4p;
        const miles1p = isRt ? h.rt_miles_1p : h.miles_1p;
        const unitLbl = isRt ? '往復' : '片道';
        const metaTxt = isRt
          ? formatFlightBrief(h.out_flight, h.out_aircraft, h.out_dep_time, '', h.out_stops)
          : formatFlightBrief(h.flight, h.aircraft, h.dep_time, h.arr_time, h.stops);
        const dealChipCls = isSuper ? 'chip-hnl-super' : (isDeal ? 'chip-ok' : 'chip-muted');
        return `
          <article class="spot-card famcal-card ${cardCls}">
            <div class="spot-top">
              <div class="spot-route">
                ${routeHead}
                <small>${esc(h.product)}（${esc(h.program)}）</small>
              </div>
              <span class="chip ${isDeal ? 'chip-hnl' : 'chip-muted'}">${esc(h.cabin)}</span>
            </div>
            <div class="famcal-date-strip ${isDeal ? 'hnl-strip' : ''}">${dateHead}</div>
            <div class="spot-badges">
              ${h.deal_badge ? `<span class="chip ${dealChipCls}">${esc(h.deal_badge)}</span>` : ''}
              <span class="chip chip-hnl-tier">${esc(h.tier_label)}</span>
              <span class="chip chip-amex">${esc(h.window_tag)}</span>
              <span class="chip chip-gold">${esc(h.flagship_badge)}</span>
            </div>
            ${metaTxt ? `<div class="famcal-flight-meta">✈ ${esc(metaTxt)}</div>` : ''}
            <div class="spot-metrics">
              <div><span>4人${unitLbl} 合計マイル</span><strong>${fmt(miles4p)}</strong></div>
              <div><span>1人${unitLbl}マイル</span><strong>${fmt(miles1p)}</strong></div>
              <div><span>平均基準(1人)</span><strong>${h.benchmark_miles_1p ? `${fmt(h.benchmark_miles_1p)} (${h.pct_vs_avg > 0 ? '+' : ''}${h.pct_vs_avg}%)` : '—'}</strong></div>
            </div>
            <div class="spot-points">
              <div class="pt-pill ${cf === 'amex' ? 'highlight' : ''}">
                <span style="color:var(--amex-fg)">アメックス(4人)</span>
                <strong>${fmtPts(h.amex_4p)}</strong>
              </div>
              <div class="pt-pill ${cf === 'marriott' ? 'highlight' : ''}">
                <span style="color:var(--marriott-fg)">Marriott(4人)</span>
                <strong>${fmtPts(h.mb_4p)}</strong>
              </div>
              <div class="pt-pill ${cf === 'vpoint' ? 'highlight' : ''}">
                <span style="color:var(--vpoint-fg)">Vポイント(4人)</span>
                <strong>${fmtPts(h.vpt_4p)}</strong>
              </div>
            </div>
            <div class="spot-foot">
              <span>${h.est_cash_4p ? `現金参考(4人): <strong>${fmtYen(h.est_cash_4p)}</strong>` : (isDeal ? '即座の片道・分割確保推奨' : '割高帯のため参考表示のみ')}</span>
              ${h.booking_url ? `<a href="${esc(h.booking_url)}" target="_blank" rel="noopener">公式予約へ ↗</a>` : ''}
            </div>
          </article>
        `;
      };

      const remAlertsHtml = activeRems.map((r) => `
        <div class="sol-banner sol-banner-hot">
          <strong>${esc(r.tag)} — ${esc(r.title)}</strong>
          <p>${esc(r.detail)}</p>
          <a href="${esc(r.url)}" target="_blank" rel="noopener">航空会社公式サイトへ ↗</a>
        </div>
      `).join('');

      const relTableRows = relRows.map((r) => `
        <tr>
          <td><strong>${esc(r.holiday_name)}</strong><br><small style="color:var(--ink-muted)">${esc(r.note)}</small></td>
          <td class="num">${esc(r.jal_open_ja)}<br><span class="chip ${r.jal_days_left <= 14 ? 'chip-hnl' : 'chip-muted'}">${r.jal_days_left >= 0 ? `あと${r.jal_days_left}日` : '発売済'}</span></td>
          <td class="num">${esc(r.ana_open_ja)}<br><span class="chip ${r.ana_days_left <= 14 ? 'chip-hnl' : 'chip-muted'}">${r.ana_days_left >= 0 ? `あと${r.ana_days_left}日` : '発売済'}</span></td>
        </tr>
      `).join('');

      const dealCardsHtml = dealHolidayCards.length
        ? `<div class="spotlight-cards">${dealHolidayCards.map(renderHnlCard).join('')}</div>`
        : `<div class="famcal-empty">現在のスナップショットでは「平均よりお得な帯（ビジ片道 ${fmt(bizMax)}mi以下 / F片道 ${fmt(fstMax)}mi以下）」の長期休暇前後ホノルル4席は未検知です。条件を満たすお得な便が出た瞬間だけ最優先メール通知します。</div>`;

      const displayOnlyHtml = displayOnlyHolidayCards.length ? `
        <h4 class="sol-subhead">📋 長期休暇前後・割高帯の参考表示のみ（メール通知対象外：${displayOnlyHolidayCards.length}件）</h4>
        <div class="spotlight-cards">${displayOnlyHolidayCards.map(renderHnlCard).join('')}</div>
      ` : '';

      const anytimeHtml = anytimeCards.length ? `
        <h4 class="sol-subhead">時期問わず先の日程で見つかった ホノルル4席以上 ビジネス/ファースト（${anytimeCards.length}件）</h4>
        <div class="spotlight-cards">${anytimeCards.slice(0, 6).map(renderHnlCard).join('')}</div>
      ` : '';

      $('famcal-cards').innerHTML = `
        <div class="sol-panel">
          ${remAlertsHtml}
          <h4 class="sol-subhead">🔥 長期休暇前後(±3日) 平均マイルよりお得なホノルル4人J/F（最優先アラート対象）</h4>
          ${dealCardsHtml}
          ${displayOnlyHtml}
          ${anytimeHtml}
          <h4 class="sol-subhead">📅 JAL 360日前(00:00 JST) / ANA 355日前(09:00 JST) 予約開始カレンダー（7日前＆前日に自動メール通知）</h4>
          <div class="table-scroll">
            <table class="data-table">
              <thead>
                <tr><th>対象長期休暇（出発基準日）</th><th>JAL 360日前 予約開始</th><th>ANA 355日前 予約開始（A380 FLYING HONU）</th></tr>
              </thead>
              <tbody>${relTableRows}</tbody>
            </table>
          </div>
          <div class="sol-banner">
            <strong>💡 家族4人ホノルル・ビジネス攻略ポイント（自動監視 × 355/360日前手動の併用）</strong>
            <ul class="hnl-tips-list">${tips.map((t) => `<li>${esc(t)}</li>`).join('')}</ul>
          </div>
        </div>
      `;
      return;
    }

    if (tab === 'solaseed') {
      if (!sol) {
        $('famcal-summary').innerHTML = 'ソラシドエア監視データを準備中です。';
        $('famcal-cards').innerHTML = '';
        return;
      }
      const rem = sol.reminders || {};
      const activeRems = rem.active || [];
      const newsItems = (sol.news && sol.news.items) || [];
      const routes = sol.routes_table || [];
      $('famcal-summary').innerHTML = `次回一斉発売目安：<strong>${esc(rem.next_release_label || '年2回：1月下旬・8月下旬')}</strong>${rem.days_until_est !== undefined ? `（目安まであと約 <strong>${rem.days_until_est}日</strong>）` : ''} ／ ${esc(sol.vpoint_note || '')}`;

      const remBanner = activeRems.length ? activeRems.map((r) => `
        <div class="sol-banner sol-banner-hot">
          <strong>⏰ ${esc(r.title)}</strong>
          <p>${esc(r.period_note)} ${esc(r.action_tip)}</p>
          <a href="${esc(r.url)}" target="_blank" rel="noopener">公式お知らせを確認 ↗</a>
        </div>
      `).join('') : `
        <div class="sol-banner">
          <strong>📅 年2回の一斉発売リマインダー稼働中（1月中旬・8月中旬に自動メール通知）</strong>
          <p>次回目安：${esc(rem.next_release_label || '1月下旬 / 8月下旬')}。発売直前はVポイント→ソラシドマイルの事前移行（反映まで数日〜約1週間）をお忘れなく。</p>
        </div>
      `;

      const newsHtml = newsItems.length ? `
        <div class="sol-news-list">
          ${newsItems.map((n) => `
            <a class="sol-news-item" href="${esc(n.url)}" target="_blank" rel="noopener">
              <span class="chip chip-ok">${esc(n.tag)}</span>
              <strong>${esc(n.title)}</strong>
              <span class="sol-news-arrow">↗</span>
            </a>
          `).join('')}
        </div>
      ` : `<p class="sol-muted">公開お知らせ・ふらっとマイル（片道3,000mi級）を毎日自動監視中。新しい減額マイルや一斉発売告知が公開され次第、こちらへの掲載＆メール通知を行います。</p>`;

      const tableRows = routes.map((r) => `
        <tr>
          <td><strong>羽田 ⇄ ${esc(r.dest_ja)} (${esc(r.dest)})</strong></td>
          <td class="num">${fmt(r.L_ow)} / ${fmt(r.R_ow)} / ${fmt(r.H_ow)}</td>
          <td class="num"><strong>${fmt(r.L_4p_rt)} Vpt</strong></td>
          <td class="num">${fmt(r.R_4p_rt)} Vpt</td>
          <td class="num">${fmt(r.H_4p_rt)} Vpt</td>
          <td>${esc(r.note)}</td>
        </tr>
      `).join('');

      $('famcal-cards').innerHTML = `
        <div class="sol-panel">
          ${remBanner}
          <div class="sol-links-row">
            <a href="${esc(sol.members_url)}" target="_blank" rel="noopener" class="btn-primary">スマイルクラブ ログイン＆空席照会 ↗</a>
            <a href="${esc(sol.info_url)}" target="_blank" rel="noopener" class="btn-outline-dark">公式お知らせ一覧 ↗</a>
            <a href="${esc(sol.campaign_url)}" target="_blank" rel="noopener" class="btn-outline-dark">ふらっとマイル等キャンペーン ↗</a>
          </div>
          <h4 class="sol-subhead">公式お知らせ・減額マイル最新検知（ログイン不要の公開ページ監視）</h4>
          ${newsHtml}
          <h4 class="sol-subhead">羽田発 ソラシドエア全6路線 4人家族往復 必要Vポイント一覧（100%等価）</h4>
          <div class="table-scroll">
            <table class="data-table">
              <thead>
                <tr><th>路線</th><th>片道(L/R/H期)</th><th>4人往復 L期</th><th>4人往復 R期</th><th>4人往復 H期</th><th>活用メモ</th></tr>
              </thead>
              <tbody>${tableRows}</tbody>
            </table>
          </div>
        </div>
      `;
      return;
    }

    if (tab === 'rare_first_duo') {
      const rfItems = rfData.items || [];
      $('famcal-summary').innerHTML = `友人2人・夫婦で乗れる<strong>希少ファーストクラス2席以上</strong>：全 <strong>${fmt(rfData.total_routes || 0)}路線</strong>（うち日本発着 <strong>${fmt(rfData.japan_routes || 0)}路線</strong>）から上位 ${rfItems.length}件を表示。JAL/ANA開放直後のスナイパー監視で新着が出次第メール即通知します。`;
      if (!rfItems.length) {
        $('famcal-cards').innerHTML = `<div class="famcal-empty">現在のスナップショットでは2席以上のファーストクラスが見つかりませんでした。1日3回の自動監視で新着が出次第ここに表示され、メールでも速報通知されます。</div>`;
        return;
      }
      $('famcal-cards').innerHTML = rfItems.map((rf) => {
        const metaTxt = formatFlightBrief(rf.flight, rf.aircraft, rf.dep_time, rf.arr_time, rf.stops);
        return `
          <article class="spot-card famcal-card rare-first-card">
            <div class="spot-top">
              <div class="spot-route">
                ${esc(rf.origin_ja)} → ${esc(rf.dest_ja)}
                <small>${esc(rf.origin)}-${esc(rf.dest)} · ${esc(rf.product)}（${esc(rf.program)}）</small>
              </div>
              <span class="chip chip-cabin-first">First 2+席</span>
            </div>
            <div class="famcal-date-strip rare-first-strip">
              <strong>${esc(rf.date_ja)}</strong>
              <span>計 ${rf.days_avail}日確認</span>
            </div>
            <div class="spot-badges">
              <span class="chip chip-gold">${esc(rf.flagship_badge || '希少ファースト')}</span>
              <span class="chip chip-ok">${rf.seats}席（最大${rf.max_seats}席）</span>
              ${rf.is_japan ? '<span class="chip chip-amex">日本発着</span>' : ''}
              ${rf.cpp_jpy ? `<span class="chip chip-avios">約${rf.cpp_jpy}円/mi</span>` : ''}
            </div>
            ${metaTxt ? `<div class="famcal-flight-meta">✈ ${esc(metaTxt)}</div>` : ''}
            <div class="spot-metrics">
              <div><span>2名片道 合計マイル</span><strong>${fmt(rf.miles_2p)}</strong></div>
              <div><span>1名あたりマイル</span><strong>${fmt(rf.miles_1p)}</strong></div>
              <div><span>2名 諸税目安</span><strong>${rf.program === 'KrisFlyer' ? '燃油0円' : (rf.tax_jpy_2p !== null ? fmtYen(rf.tax_jpy_2p) : '—')}</strong></div>
            </div>
            <div class="spot-points">
              <div class="pt-pill ${cf === 'amex' ? 'highlight' : ''}">
                <span style="color:var(--amex-fg)">アメックス(2名)</span>
                <strong>${fmtPts(rf.amex_2p)}</strong>
              </div>
              <div class="pt-pill ${cf === 'marriott' ? 'highlight' : ''}">
                <span style="color:var(--marriott-fg)">Marriott(2名)</span>
                <strong>${fmtPts(rf.mb_2p)}</strong>
              </div>
              <div class="pt-pill ${cf === 'vpoint' ? 'highlight' : ''}">
                <span style="color:var(--vpoint-fg)">Vポイント(2名)</span>
                <strong>${fmtPts(rf.vpt_2p)}</strong>
              </div>
            </div>
            <div class="spot-foot">
              <span>現金参考(2名片道): <strong>${rf.est_cash_1p ? fmtYen(rf.est_cash_1p * 2) : '—'}</strong></span>
              ${rf.booking_url ? `<a href="${esc(rf.booking_url)}" target="_blank" rel="noopener">公式予約へ ↗</a>` : ''}
            </div>
          </article>
        `;
      }).join('');
      return;
    }

    const renderFamilyRoundTripCard = (d) => {
      const outMeta = formatFlightBrief(d.out_flight, d.out_aircraft, d.out_dep_time, d.out_arr_time, d.out_stops);
      const retMeta = formatFlightBrief(d.ret_flight, d.ret_aircraft, d.ret_dep_time, d.ret_arr_time, d.ret_stops);
      return `
        <article class="spot-card famcal-card">
          <div class="spot-top">
            <div class="spot-route">
              ${esc(d.metro_ja)} ⇄ ${esc(d.dest_ja)}
              <small>${esc(d.out_origin)}→${esc(d.dest)}→${esc(d.ret_dest)} · ${esc(d.product)}（${esc(d.program)}）</small>
            </div>
            ${cabinChip(d.cabin)}
          </div>
          <div class="famcal-date-strip">
            <strong>${esc(d.out_date_ja)} → ${esc(d.ret_date_ja)}</strong>
            <span>${d.nights}泊</span>
          </div>
          <div class="spot-badges">
            <span class="chip chip-amex">${esc(d.window_tag)}</span>
            <span class="chip chip-ok">往路 ${d.out_seats}席 / 復路 ${d.ret_seats}席</span>
            ${d.after_work_fri ? '<span class="chip chip-night">🌙 金曜夜発・直行便</span>' : ''}
            ${d.flagship_badge ? `<span class="chip chip-gold">${esc(d.flagship_badge)}</span>` : ''}
            ${d.cpp_jpy ? `<span class="chip chip-avios">約${d.cpp_jpy}円/mi</span>` : ''}
          </div>
          ${(outMeta || retMeta) ? `<div class="famcal-flight-meta">✈ 往路: ${esc(outMeta || '—')}${retMeta ? ` ／ 復路: ${esc(retMeta)}` : ''}</div>` : ''}
          ${d.solaseed_ref ? `<div class="sol-inline-ref">🟢 <strong>ソラシド比較：</strong>${esc(d.solaseed_ref.verdict)}（${esc(d.solaseed_ref.range_label)}） <a href="${esc(d.solaseed_ref.booking_url)}" target="_blank" rel="noopener">公式照会 ↗</a></div>` : ''}
          <div class="spot-metrics">
            <div><span>4人往復 合計マイル</span><strong>${fmt(d.rt_miles_4p)}</strong></div>
            <div><span>1人往復マイル</span><strong>${fmt(d.rt_miles_1p)}</strong></div>
            <div><span>4人諸税目安</span><strong>${d.program.includes('KrisFlyer') ? '燃油0円' : (d.rt_tax_jpy_4p ? fmtYen(d.rt_tax_jpy_4p) : '—')}</strong></div>
          </div>
          <div class="spot-points">
            <div class="pt-pill ${cf === 'amex' ? 'highlight' : ''}">
              <span style="color:var(--amex-fg)">アメックス(4人往復)</span>
              <strong>${fmtPts(d.amex_4p)}</strong>
            </div>
            <div class="pt-pill ${cf === 'marriott' ? 'highlight' : ''}">
              <span style="color:var(--marriott-fg)">Marriott(4人往復)</span>
              <strong>${fmtPts(d.mb_4p)}</strong>
            </div>
            <div class="pt-pill ${cf === 'vpoint' ? 'highlight' : ''}">
              <span style="color:var(--vpoint-fg)">Vポイント(4人往復)</span>
              <strong>${fmtPts(d.vpt_4p)}</strong>
            </div>
          </div>
          <div class="spot-foot">
            <span>現金参考(4人往復): <strong>${d.est_cash_rt_1p ? fmtYen(d.est_cash_rt_1p * 4) : '—'}</strong></span>
            ${d.booking_url ? `<a href="${esc(d.booking_url)}" target="_blank" rel="noopener">公式予約へ ↗</a>` : ''}
          </div>
        </article>
      `;
    };

    if (tab === 'long_holidays') {
      const periods = fc.long_holidays_by_period || [];
      const pf = state.holidayPeriodFilter || 'all';
      const summaryParts = periods.map((b) => `${b.label.replace(/^[^\s]+\s/, '')}: ${b.total}件`).join(' ／ ');
      $('famcal-summary').innerHTML = `日本の長期休暇を <strong>7期間別</strong> に分離表示中（計 ${fmt(counts.long_holidays_total || 0)}件）：${esc(summaryParts)}`;

      const pillButtons = [
        `<button type="button" data-hperiod="all" class="holiday-pill ${pf === 'all' ? 'active' : ''}">すべて表示（7期間別）</button>`,
        ...periods.map((b) => `
          <button type="button" data-hperiod="${esc(b.key)}" class="holiday-pill ${pf === b.key ? 'active' : ''}">
            ${esc(b.label)} <span class="holiday-pill-cnt">${fmt(b.total)}</span>
          </button>
        `),
      ].join('');

      const visiblePeriods = pf === 'all' ? periods : periods.filter((b) => b.key === pf);
      const blocksHtml = visiblePeriods.map((b) => `
        <div class="holiday-period-block">
          <div class="holiday-period-head">
            <h4>${esc(b.label)}</h4>
            <span class="chip ${b.total > 0 ? 'chip-ok' : 'chip-muted'}">${b.total > 0 ? `全 ${fmt(b.total)}件（上位 ${b.items.length}件表示）` : '現在 0件・自動監視中'}</span>
          </div>
          ${b.items.length
            ? `<div class="spotlight-cards">${b.items.map(renderFamilyRoundTripCard).join('')}</div>`
            : `<div class="holiday-empty-line">この休暇期間の往復4席以上おすすめ枠は現在スナップショット未検知です。1日3回の自動監視で出次第、ここへの掲載＆メール通知を行います。</div>`}
        </div>
      `).join('');

      $('famcal-cards').innerHTML = `
        <div class="sol-panel">
          <div class="holiday-pill-bar">${pillButtons}</div>
          ${blocksHtml}
        </div>
      `;
      return;
    }

    const items = fc[tab] || [];
    $('famcal-summary').innerHTML = tab === 'late_oct'
      ? `10月18日〜10月31日完結（11月除外）かつ<strong>土日を挟む</strong>往復4席以上おすすめプラン上位 <strong>${items.length}件</strong> を厳選表示（1日3回自動監視）`
      : `金曜発→日曜戻（2泊3日）の往復4席以上プラン上位 <strong>${items.length}件</strong>（<code>/trips</code>連携により金曜17時以降発・直行便を自動優遇）`;

    if (!items.length) {
      $('famcal-cards').innerHTML = `<div class="famcal-empty">現在のスナップショットではこの日程条件に一致する4席往復おすすめ枠が見つかりませんでした。1日3回の Seats.aero API 自動監視で新着が出次第ここに表示され、メールでも通知されます。</div>`;
      return;
    }

    $('famcal-cards').innerHTML = items.map(renderFamilyRoundTripCard).join('');
  }

  /* ---------- Chapter 1: Program Ranking & Transfer Matrix ---------- */
  function renderProgramsAndMatrix() {
    const { ranking, transfer_matrix, avios_hub_guide } = state.data.section1_programs;
    const scoreLabels = [
      ['japan_access', '日本発着'], ['partners', '提携網'],
      ['availability', '空席豊富'], ['miles_cost', '必要数'],
      ['surcharges', '低燃油'], ['expiry', '有効期限'],
      ['transfer', '移行容易'], ['first_biz', 'F/J充実'],
      ['short_haul', '国内近距'], ['flexibility', '変更柔軟'],
    ];

    $('program-ranking-grid').innerHTML = ranking.map((p) => `
      <article class="prog-card">
        <div class="prog-head">
          <span class="prog-rank-num">#${p.rank}</span>
          <h3 class="prog-title">${esc(p.name)}</h3>
          <span class="prog-score">${p.overall.toFixed(1)}</span>
        </div>
        <p class="prog-tagline">${esc(p.tagline)}</p>
        <div class="spot-badges" style="margin-bottom:0.7rem">
          ${p.best_for.map((b) => `<span class="chip chip-muted">${esc(b)}</span>`).join('')}
        </div>
        <div class="score-bars">
          ${scoreLabels.map(([k, lbl]) => {
            const v = p.scores[k] || 0;
            return `<div class="score-row"><span>${lbl}</span><div class="score-track"><div class="score-fill" style="width:${v * 10}%"></div></div><span class="num">${v.toFixed(1)}</span></div>`;
          }).join('')}
        </div>
        <p class="prog-pros"><strong>強み：</strong>${esc(p.pros)}</p>
        <p class="prog-cons"><strong>注意点：</strong>${esc(p.cons)}</p>
      </article>
    `).join('');

    $('avios-callout').innerHTML = `
      <h3>Avios（アビオス）5社 1:1 相互移行ハブの威力</h3>
      <p>${esc(avios_hub_guide.summary)}</p>
      <div class="avios-chain">
        ${avios_hub_guide.programs.map((n, i) => `<span class="avios-node">${esc(n)}</span>${i < avios_hub_guide.programs.length - 1 ? '<span class="avios-arrow">⇄ 1:1 ⇄</span>' : ''}`).join('')}
      </div>
    `;

    $('transfer-matrix-table').innerHTML = `
      <thead>
        <tr>
          <th>プログラム（アライアンス）</th>
          <th>アメックス直接</th>
          <th class="num">10万mi必要<br>アメックスpt</th>
          <th>Marriott Bonvoy</th>
          <th class="num">10万mi必要<br>Marriott pt</th>
          <th>Vポイント (2026最新)</th>
          <th class="num">10万mi必要<br>Vポイント</th>
          <th>有効期限・燃油の特徴</th>
        </tr>
      </thead>
      <tbody>
        ${transfer_matrix.map((r) => `
          <tr>
            <td>
              <strong>${esc(r.display_ja)}</strong><br>
              <small style="color:var(--ink-muted)">${esc(r.alliance)}${r.avios_hub ? ' · <span style="color:var(--avios-fg);font-weight:700">Avios 1:1対応</span>' : ''}</small>
            </td>
            <td>${r.amex_direct_ok ? `<span class="chip chip-amex">${esc(r.amex_rate_label)}</span>` : `<span class="chip chip-muted">${esc(r.amex_rate_label)}</span>`}</td>
            <td class="num">${r.amex_for_100k ? `<strong>${fmt(r.amex_for_100k)}</strong>` : (r.amex_via_mb_for_100k ? `<small>間接 ${fmt(r.amex_via_mb_for_100k)}</small>` : '—')}</td>
            <td>${r.mb_direct_ok ? `<span class="chip chip-marriott">${esc(r.mb_rate_label)}</span>` : `<span class="chip chip-muted">${esc(r.mb_rate_label)}</span>`}</td>
            <td class="num">${r.mb_for_100k ? `<strong>${fmt(r.mb_for_100k)}</strong>` : '—'}</td>
            <td>${r.vpoint_ok ? `<span class="chip chip-vpoint">${esc(r.vpoint_rate_label)}</span>` : `<span class="chip chip-muted">${esc(r.vpoint_rate_label)}</span>`}</td>
            <td class="num">${r.vpoint_for_100k ? `<strong>${fmt(r.vpoint_for_100k)}</strong>${r.vpoint_alt_for_100k ? `<br><small>(70%枠 ${fmt(r.vpoint_alt_for_100k.points)})</small>` : ''}` : '—'}</td>
            <td style="font-size:0.74rem;max-width:250px">${esc(r.expiry)}<br><span style="color:var(--ink-muted)">${esc(r.fuel_surcharge)}</span></td>
          </tr>
        `).join('')}
      </tbody>
    `;
  }

  /* ---------- Chapter 2: Destinations ---------- */
  function renderDestinations() {
    const list = state.data.section2_destinations.filter((d) => state.destCategory === 'all' || d.category === state.destCategory);
    $('dest-grid').innerHTML = list.map((d) => {
      const ls = d.live_stats || {};
      return `
        <article class="dest-card">
          <div class="dest-photo">
            <img src="${esc(d.photo)}" alt="${esc(d.name)}" loading="lazy" data-zoom="${esc(d.name)} — ${esc(d.marriott_hotel)}" />
            <div class="dest-photo-overlay">
              <div class="dest-ranks">
                <span>${esc(d.category)} · 人気 #${d.pop_rank}</span>
                <span>マイルおすすめ #${d.mile_rank}</span>
              </div>
              <div class="dest-photo-title">${esc(d.name)}</div>
            </div>
          </div>
          <div class="dest-body">
            <p>${esc(d.popularity_note)}</p>
            <div class="dest-sweet"><strong>スイートスポット：</strong>${esc(d.mile_sweet_spot)}</div>
            <p style="font-size:0.75rem"><strong>Marriott提携ホテル：</strong>${esc(d.marriott_hotel)}</p>
            <div class="dest-meta-row">
              <span class="chip chip-vpoint">4人家族相性 ${d.family_fit}</span>
              <span class="chip chip-amex">2人旅相性 ${d.duo_fit}</span>
              ${ls.group4_positive > 0 ? `<span class="chip chip-ok">実データ4席+ ${fmt(ls.group4_positive)}件</span>` : (ls.total_priced_rows > 0 ? `<span class="chip chip-warn">データ掲載 ${fmt(ls.total_priced_rows)}件</span>` : '<span class="chip chip-muted">公式チャート分析</span>')}
            </div>
          </div>
        </article>
      `;
    }).join('');
  }

  /* ---------- Chapter 3: Short Haul ---------- */
  function renderShortHaul() {
    $('short-haul-grid').innerHTML = state.data.section3_short_haul.map((s) => `
      <article class="sh-card">
        <div class="spot-top">
          <span class="sh-rank">SWEET SPOT #${s.rank}</span>
          <span class="chip chip-ok">${esc(s.status_tag)}</span>
        </div>
        <h3>${esc(s.title)}</h3>
        <div class="sh-route">${esc(s.route)}</div>
        <div class="sh-facts">
          <div><span>必要マイル目安</span><strong>片道 ${fmt(s.miles_ow)} / 往復 ${fmt(s.miles_rt)} mi</strong></div>
          <div><span>諸税・燃油</span><strong>${esc(s.taxes)}</strong></div>
        </div>
        <div class="sh-group-box">
          <strong>${state.partySize === 4 ? '4人家族なら：' : '2人旅なら：'}</strong>${esc(state.partySize === 4 ? s.family_4_rt : s.duo_2_rt)}
        </div>
        <p style="margin:0;font-size:0.79rem;color:var(--ink-secondary)">${esc(s.why)}</p>
        <div class="spot-foot">
          <span style="font-size:0.74rem">${esc(s.best_currency)}</span>
          <a href="${esc(s.url)}" target="_blank" rel="noopener">公式サイト ↗</a>
        </div>
      </article>
    `).join('');
  }

  /* ---------- Chapter 4: Flagship Cabins ---------- */
  function renderCabins() {
    const list = state.data.section4_cabins.filter((c) => state.cabinFilter === 'all' || c.cabin === state.cabinFilter);
    $('cabin-gallery').innerHTML = list.map((c) => {
      const lm = c.live_match || {};
      const badgeCls = lm.positive_rows > 0 ? 'chip-ok' : (lm.unknown_rows > 0 ? 'chip-warn' : 'chip-muted');
      const liveText = lm.positive_rows > 0
        ? `実空席 ${fmt(lm.positive_rows)}行（2席+ ${fmt(lm.seats2_rows)} / 4席+ ${fmt(lm.seats4_rows)}）最安 ${fmt(lm.min_miles)}mi`
        : (lm.unknown_rows > 0 ? `価格掲載 ${fmt(lm.unknown_rows)}行（残席数未公表）最安 ${fmt(lm.min_miles)}mi` : lm.badge);

      return `
        <article class="cabin-card">
          <div class="cabin-photos">
            <img src="${esc(c.photo)}" alt="${esc(c.name)}" loading="lazy" data-zoom="${esc(c.airline)} ${esc(c.name)}" />
            <img src="${esc(c.photo_alt)}" alt="${esc(c.name)} サブ" loading="lazy" data-zoom="${esc(c.airline)} ${esc(c.name)}" />
          </div>
          <div class="cabin-body">
            <div class="cabin-head">
              <div>
                <div class="cabin-airline">${esc(c.airline)} · ${esc(c.aircraft)}</div>
                <h3>${esc(c.name)}</h3>
              </div>
              ${cabinChip(c.cabin)}
            </div>
            <div class="spot-badges">
              <span class="chip ${badgeCls}">${esc(liveText)}</span>
            </div>
            <div class="cabin-specs">
              <div><strong>座席・個室：</strong>${esc(c.seat_spec)}</div>
              <div><strong>食・シャンパン：</strong>${esc(c.dining)}</div>
              <div><strong>ラウンジ：</strong>${esc(c.lounge)}</div>
              <div><strong>特別設備：</strong>${esc(c.special)}</div>
              <div><strong>就航路線：</strong>${esc(c.routes)}</div>
              <div><strong>必要マイル：</strong>${esc(c.miles_guide)}</div>
              <div><strong>ポイント移行：</strong>${esc(c.transfer_summary)}</div>
              <div><strong>希少性：</strong>${esc(c.rarity)}</div>
            </div>
            <div class="cabin-footer">
              <span>対応プログラム: ${c.programs.map((p) => `<span class="chip chip-muted">${esc(p)}</span>`).join(' ')}</span>
              <a href="${esc(c.booking_url)}" target="_blank" rel="noopener">公式シート詳細 ↗</a>
            </div>
          </div>
        </article>
      `;
    }).join('');
  }

  /* ---------- Chapter 5: Full-CSV Sweet Spots ---------- */
  function renderSweetSpots() {
    const ss = state.data.section5_sweet_spots;
    const tab = state.sweetspotTab;
    const titleEl = $('sweetspot-title');
    const noteEl = $('sweetspot-note');
    const tbl = $('sweetspot-table');

    if (tab === 'price_gaps_2x') {
      titleEl.textContent = '同一路線・同日・同クラスで必要マイルが2倍以上違うケース（最大歪み）';
      noteEl.textContent = 'どのマイレージプログラムで発券するかだけで消費ポイントが半減〜1/10に';
      tbl.innerHTML = `
        <thead><tr><th>路線</th><th>クラス</th><th>搭乗日</th><th>最安プログラム</th><th class="num">最安マイル</th><th>最高値プログラム</th><th class="num">最高マイル</th><th class="num">価格倍率</th><th class="num">最安 アメックス / Marriott</th></tr></thead>
        <tbody>${ss.price_gaps_2x.map((r) => `
          <tr>
            <td class="route-cell"><strong>${esc(r.route_ja)}</strong><small>${esc(r.origin)}-${esc(r.dest)} (${esc(r.product)})</small></td>
            <td>${cabinChip(r.cabin)}</td>
            <td class="num">${esc(r.date)}</td>
            <td><span class="chip chip-ok">${esc(r.low_program)}</span>${r.low_seats ? ` <small>${r.low_seats}席</small>` : ''}</td>
            <td class="num"><strong>${fmt(r.low_miles)}</strong></td>
            <td>${esc(r.high_program)}</td>
            <td class="num">${fmt(r.high_miles)}</td>
            <td class="num"><strong style="color:var(--marriott-fg)">${r.ratio}x</strong></td>
            <td class="num">${fmtPts(r.low_pts.amex_best)} / ${fmtPts(r.low_pts.mb_points)}</td>
          </tr>`).join('')}
        </tbody>`;
      return;
    }

    if (tab === 'first_cheaper_than_biz') {
      titleEl.textContent = 'ビジネスクラスよりファーストクラスの方が安い「価格逆転」現象';
      noteEl.textContent = '同一路線・同日・同一プログラムでファーストの方が少ないマイルで発券可能';
      tbl.innerHTML = `
        <thead><tr><th>路線</th><th>搭乗日</th><th>プログラム</th><th class="num">ファースト</th><th class="num">ビジネス</th><th class="num">逆転節約幅</th><th class="num">F残席</th><th>状態</th><th class="num">Marriott / アメックス</th></tr></thead>
        <tbody>${ss.first_cheaper_than_biz.map((r) => `
          <tr>
            <td class="route-cell"><strong>${esc(r.route_ja)}</strong><small>${esc(r.origin)}-${esc(r.dest)} (${esc(r.product)})</small></td>
            <td class="num">${esc(r.date)}</td>
            <td><strong>${esc(r.program)}</strong></td>
            <td class="num"><strong style="color:var(--ok-fg)">${fmt(r.first_miles)}</strong></td>
            <td class="num">${fmt(r.biz_miles)}</td>
            <td class="num"><strong>-${fmt(r.saving)} mi</strong></td>
            <td class="num">${r.first_seats ?? '不明'}</td>
            <td>${statusChip(r.status)}</td>
            <td class="num">${fmtPts(r.pts.mb_points)} / ${fmtPts(r.pts.amex_best)}</td>
          </tr>`).join('')}
        </tbody>`;
      return;
    }

    if (tab === 'direction_asymmetry') {
      titleEl.textContent = '往路と復路で空席掲載日数に極端な差がある路線（非対称性）';
      noteEl.textContent = '片道ずつ別プログラム・別ルートで組む「オープンジョー戦略」の根拠データ';
      tbl.innerHTML = `
        <thead><tr><th>路線（有利方向）</th><th>クラス</th><th>プログラム</th><th class="num">往路掲載日数</th><th class="num">逆方向日数</th><th class="num">非対称倍率</th></tr></thead>
        <tbody>${ss.direction_asymmetry.map((r) => `
          <tr>
            <td class="route-cell"><strong>${esc(r.route_ja)}</strong><small>${esc(r.origin)}→${esc(r.dest)} (${esc(r.product)})</small></td>
            <td>${cabinChip(r.cabin)}</td>
            <td>${esc(r.program)}</td>
            <td class="num"><strong>${fmt(r.outbound_days)} 日</strong></td>
            <td class="num">${fmt(r.inbound_days)} 日</td>
            <td class="num"><strong style="color:var(--brass-dark)">${r.ratio}x</strong></td>
          </tr>`).join('')}
        </tbody>`;
      return;
    }

    // Standard enriched record table for remaining tabs
    const metaMap = {
      iqr_outliers: ['統計的IQR外れ値として異常に割安な特典航空券', '同路線・同プログラムの第1四分位(Q1)を大きく下回る価格ディップ'],
      low_miles_low_tax: ['必要マイル数と諸税（円換算2万円以下）の両方が少ない航空券', 'キャッシュアウトを抑えて最大効率で飛べるスイートスポット'],
      first_4plus: ['4席以上同時確保できた奇跡のファーストクラス', '家族4人や友人グループでファーストクラスを体験できる超希少枠'],
      first_2plus_routes: ['2席以上確保できる希少なファーストクラス路線', '夫婦・友人2人で並んで乗れるファーストクラスの狙い目'],
      fifth_freedom: ['第五の自由路線（ハブ空港以外を結ぶ名物フライト）', '成田⇄LAX(SQ B77W)・成田⇄台北(キャセイ)・FRA⇄JFK(SQ)など'],
    };
    titleEl.textContent = metaMap[tab][0];
    noteEl.textContent = metaMap[tab][1];
    const rows = ss[tab] || [];
    tbl.innerHTML = renderRecordTableHtml(rows, { showExtra: tab === 'iqr_outliers' ? 'iqr' : (tab === 'first_2plus_routes' ? 'days2' : (tab === 'fifth_freedom' ? 'days' : '')) });
  }

  function renderRecordTableHtml(rows, opts = {}) {
    return `
      <thead>
        <tr>
          <th>路線・機材</th>
          <th>クラス</th>
          <th>プログラム</th>
          <th>搭乗日・空席</th>
          <th class="num">必要マイル</th>
          <th class="num">アメックス</th>
          <th class="num">Marriott</th>
          <th class="num">Vポイント</th>
          <th class="num">諸税・燃油</th>
          <th class="num">${opts.showExtra === 'iqr' ? 'Q1比割引' : (opts.showExtra === 'mph' ? 'マイル/時' : '1mi価値目安')}</th>
        </tr>
      </thead>
      <tbody>
        ${rows.map((r) => `
          <tr>
            <td class="route-cell">
              <strong>${esc(r.origin_ja)} → ${esc(r.dest_ja)}</strong>
              <small>${esc(r.origin)}-${esc(r.dest)} · ${esc(r.product)}${r.flight ? ` ${esc(r.flight)}` : ''}${r.aircraft ? ` (${esc(r.aircraft)})` : ''}</small>
            </td>
            <td>${cabinChip(r.cabin)}</td>
            <td>
              <strong>${esc(r.program)}</strong><br>
              <small style="color:var(--ink-muted)">${esc(r.transfer_tier)}</small>
            </td>
            <td>
              <span class="num">${esc(r.date)}</span><br>
              ${r.seats ? `<span class="chip chip-ok">${r.seats}席${r.days_2plus ? ` / ${r.days_2plus}日` : (r.days_avail ? ` / ${r.days_avail}日` : '')}</span>` : statusChip(r.status)}
            </td>
            <td class="num"><strong>${fmt(r.miles)}</strong></td>
            <td class="num">${r.amex_direct ? `<strong>${fmt(r.amex_direct)}</strong>` : (r.amex_best ? `<small>間接 ${fmt(r.amex_best)}</small>` : '—')}</td>
            <td class="num">${r.mb_points ? `<strong>${fmt(r.mb_points)}</strong>` : '—'}</td>
            <td class="num">${r.vpoint_best ? `<strong style="color:var(--vpoint-fg)">${fmt(r.vpoint_best)}</strong>` : '—'}</td>
            <td class="num">${formatTaxCell(r)}</td>
            <td class="num">${
              opts.showExtra === 'iqr' ? `<strong style="color:var(--ok-fg)">-${r.discount_vs_q1_pct}%</strong><br><small>Q1: ${fmt(r.q1)}</small>` :
              opts.showExtra === 'mph' ? `<strong>${fmt(r.miles_per_hour)}</strong><br><small>${r.hours}h</small>` :
              (r.yen_per_mile ? `<strong>${r.yen_per_mile}円</strong>` : '—')
            }</td>
          </tr>
        `).join('')}
      </tbody>
    `;
  }

  /* ---------- Chapter 6: Budget Simulator ---------- */
  function renderBudgetSelector() {
    const tiers = state.data.section6_budgets;
    $('budget-selector').innerHTML = tiers.map((t, idx) => `
      <button type="button" class="budget-btn ${idx === state.budgetIndex ? 'active' : ''}" data-idx="${idx}">
        <strong>${esc(t.label)}</strong>
        <span>${fmt(t.points)} pt</span>
      </button>
    `).join('');

    $('budget-selector').querySelectorAll('button').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.budgetIndex = Number(btn.dataset.idx);
        $('budget-selector').querySelectorAll('button').forEach((b, i) => b.classList.toggle('active', i === state.budgetIndex));
        renderBudgetStage();
      });
    });
  }

  function renderBudgetStage() {
    const t = state.data.section6_budgets[state.budgetIndex];
    const pKey = state.partySize === 4 ? 'family4' : (state.partySize === 2 ? 'duo' : 'solo');
    const cf = state.currencyFocus;

    const cols = [
      { key: 'vpoint', chip: 'chip-vpoint', title: 'Vポイント（2026最新ルート）', sub: 'ソラシド100% / SMBC ANA 60% / WAON→JAL 50%', data: t.vpoint },
      { key: 'amex', chip: 'chip-amex', title: 'アメックス MR Plus', sub: 'ANA 1:1(年4万上限) / 海外11社 1.25:1', data: t.amex },
      { key: 'marriott', chip: 'chip-marriott', title: 'Marriott Bonvoy', sub: '6万pt→2.5万mi(UA 3万mi) / 5泊目無料', data: t.marriott },
    ];

    $('budget-stage').innerHTML = `
      <h3 class="budget-headline">${esc(t.label)}で広がる旅：${esc(t.headline)}</h3>
      <div class="budget-cols">
        ${cols.map((c) => `
          <div class="budget-col ${cf === c.key ? 'focus-ring' : ''}">
            <div class="budget-col-head">
              <span class="chip ${c.chip}">${esc(c.title)}</span>
              <small style="color:var(--ink-muted)">${esc(c.sub)}</small>
            </div>
            <div class="budget-item ${pKey === 'family4' ? 'active-party' : ''}">
              <label>4人家族で使うなら</label>
              <p>${esc(c.data.family4)}</p>
            </div>
            <div class="budget-item ${pKey === 'duo' ? 'active-party' : ''}">
              <label>友人2人・夫婦で使うなら</label>
              <p>${esc(c.data.duo)}</p>
            </div>
            <div class="budget-item ${pKey === 'solo' ? 'active-party' : ''}">
              <label>ソロ・回数重視 / 豪華1回</label>
              <p>${esc(c.data.solo)}</p>
            </div>
            <div class="budget-item">
              <label>ホテル宿泊との最適ミックス</label>
              <p>${esc(c.data.hotel_combo)}</p>
            </div>
          </div>
        `).join('')}
      </div>
    `;
  }

  /* ---------- Chapter 7: 26 Dream Travel Plans ---------- */
  function renderDreamPlans() {
    const pax = state.partySize;
    const cf = state.currencyFocus;
    const list = state.data.section7_dream_plans.filter((p) => state.planFilter === 'all' || (p.party_tags || []).includes(state.planFilter));

    $('plans-grid').innerHTML = list.map((p) => {
      const m1 = p.summary_miles_1p || 0;
      const mTotal = m1 * pax;
      const aTotal = p.summary_amex_1p ? p.summary_amex_1p * pax : null;
      const mbTotal = p.summary_mb_1p ? p.summary_mb_1p * pax : null;
      const vTotal = p.summary_vpt_1p ? p.summary_vpt_1p * pax : null;
      const badgeCls = p.availability_badge.includes('スナップショット空席確認済') ? 'chip-ok'
        : (p.availability_badge.includes('未公表') ? 'chip-warn' : 'chip-muted');

      return `
        <article class="plan-card">
          <div class="plan-photos">
            <img src="${esc(p.photo_dest)}" alt="${esc(p.destination_label)}" loading="lazy" data-zoom="${esc(p.title)}" />
            <img src="${esc(p.photo_cabin)}" alt="${esc(p.title)} キャビン" loading="lazy" data-zoom="${esc(p.title)}" />
          </div>
          <div class="plan-body">
            <div class="plan-badges">
              <span class="chip ${badgeCls}">${esc(p.availability_badge)}</span>
              ${p.party_tags.includes('family4') ? '<span class="chip chip-vpoint">4人家族◎</span>' : ''}
              ${p.party_tags.includes('duo2') ? '<span class="chip chip-amex">友人2人◎</span>' : ''}
              ${p.min_confirmed_seats ? `<span class="chip chip-ok">実空席 ${p.min_confirmed_seats}席確認</span>` : ''}
            </div>
            <h3>${esc(p.title)}</h3>
            <p class="plan-sub">${esc(p.subtitle)}</p>
            <p class="plan-why">${esc(p.why)}</p>
            ${p.matched_legs && p.matched_legs.length ? `
              <div class="plan-legs">
                ${p.matched_legs.map((lg) => `
                  <div class="plan-leg-row">
                    <span><strong>${esc(lg.leg_label)}</strong><br><small>${esc(lg.program)} · ${esc(lg.date)}${lg.seats ? ` · ${lg.seats}席` : ' · 残席未公表'}</small></span>
                    <span class="num"><strong>${fmt(lg.miles)} mi</strong><br><small>${lg.program === 'KrisFlyer' ? '燃油0円' : (lg.taxes_jpy ? `諸税約${fmtYen(lg.taxes_jpy)}` : '')}</small></span>
                  </div>
                `).join('')}
              </div>
            ` : (p.chart_summary ? `
              <div class="plan-legs">
                <div class="plan-leg-row">
                  <span><strong>${esc(p.chart_summary.program)}</strong><br><small>${esc(p.chart_summary.taxes_label)}</small></span>
                  <span class="num"><strong>${fmt(p.chart_summary.miles_1p)} mi/片道</strong></span>
                </div>
              </div>
            ` : '')}
            <div class="plan-totals">
              <div class="pt-pill ${cf === 'amex' ? 'highlight' : ''}">
                <span style="color:var(--amex-fg)">アメックス(${pax}名)</span>
                <strong>${fmtPts(aTotal)}</strong>
              </div>
              <div class="pt-pill ${cf === 'marriott' ? 'highlight' : ''}">
                <span style="color:var(--marriott-fg)">Marriott(${pax}名)</span>
                <strong>${fmtPts(mbTotal)}</strong>
              </div>
              <div class="pt-pill ${cf === 'vpoint' ? 'highlight' : ''}">
                <span style="color:var(--vpoint-fg)">Vポイント(${pax}名)</span>
                <strong>${fmtPts(vTotal)}</strong>
              </div>
            </div>
            <div style="font-size:0.74rem;color:var(--ink-muted);display:flex;justify-content:space-between">
              <span>区間合計マイル（${pax}名）</span>
              <strong class="num" style="color:var(--ink-primary)">${fmt(mTotal)} マイル</strong>
            </div>
            <div class="plan-hotel"><strong>Marriottホテル連携：</strong>${esc(p.marriott_hotel)}</div>
          </div>
        </article>
      `;
    }).join('');
  }

  /* ---------- Chapter 8: Statistical Deep Dive & Custom SVG Charts ---------- */
  function renderStatistics() {
    const { meta, section8_statistics: st } = state.data;
    const sc = meta.status_counts || {};
    const kpis = [
      { l: '特典航空券 総観測行', v: fmt(meta.total_award_rows), s: '12ソース統合・重複ファイル除外済' },
      { l: '非重複 路線×日付×クラス', v: fmt(meta.unique_route_date_combos), s: '複数社重複の非加算集計' },
      { l: '空席確認済 (positive)', v: fmt(sc.positive || 0), s: `空席不明 ${fmt(sc.unknown || 0)} / ゼロ ${fmt(sc.zero || 0)}` },
      { l: '分離集計アップグレード', v: fmt(meta.total_upgrade_rows), s: 'MTM・Alaska・eUpgrade・PNPZ' },
    ];
    $('stats-kpi-row').innerHTML = kpis.map((k) => `
      <div class="stat-kpi"><span>${esc(k.l)}</span><strong>${esc(k.v)}</strong><small>${esc(k.s)}</small></div>
    `).join('');

    // SVG Chart 1: Lead time multi-series bars (All vs SQ Biz vs SQ First)
    $('chart-lead').innerHTML = buildGroupedBarSvg(
      st.lead_stats.map((d) => ({ label: d.lead, v1: d.rate_pct, v2: d.sq_biz_rate, v3: d.sq_first_rate })),
      ['全体空席率', 'SQビジネス', 'SQファースト'],
      ['#1b4a79', '#b3873b', '#8c342f'],
      100
    );

    // SVG Chart 2: Month trend
    $('chart-month').innerHTML = buildGroupedBarSvg(
      st.month_stats.map((d) => ({ label: d.month.slice(2), v1: d.rate_pct, v2: d.sq_biz_rate, v3: d.sq_first_rate })),
      ['全体空席率', 'SQビジネス', 'SQファースト'],
      ['#1b4a79', '#b3873b', '#8c342f'],
      100
    );

    // SVG Chart 3: Weekday
    $('chart-weekday').innerHTML = buildGroupedBarSvg(
      st.weekday_stats.map((d) => ({ label: d.label_ja, v1: d.rate_pct, v2: d.sq_biz_rate, v3: d.sq_first_rate })),
      ['全体空席率', 'SQビジネス', 'SQファースト'],
      ['#1b4a79', '#b3873b', '#8c342f'],
      100
    );

    // SVG Chart 4: Taxes median horizontal bar
    $('chart-taxes').innerHTML = buildHorizontalBarSvg(st.tax_comparison.slice(0, 11));

    // Program x Cabin distribution table
    $('prog-dist-table').innerHTML = `
      <thead><tr><th>プログラム</th><th>クラス</th><th>状態</th><th class="num">件数</th><th class="num">最小</th><th class="num">中央値</th><th class="num">最大</th></tr></thead>
      <tbody>${st.program_distribution.map((r) => `
        <tr>
          <td><strong>${esc(r.program)}</strong></td>
          <td>${cabinChip(r.cabin)}</td>
          <td>${statusChip(r.status)}</td>
          <td class="num">${fmt(r.count)}</td>
          <td class="num">${fmt(r.min)}</td>
          <td class="num"><strong>${fmt(r.median)}</strong></td>
          <td class="num">${fmt(r.max)}</td>
        </tr>`).join('')}
      </tbody>`;

    // Upgrade separate box
    const up = st.upgrade_summary;
    $('upgrade-summary-box').innerHTML = `
      <div class="upgrade-src-list">
        ${up.by_source.map((s) => `<div class="upgrade-src-item"><span>${esc(s.source)}</span><strong>${fmt(s.rows)} 行</strong></div>`).join('')}
      </div>
      <h4 style="margin:0 0 0.5rem;font-size:0.84rem">日本発着 主なアップグレード在庫（トップ10）</h4>
      <table class="data-table">
        <thead><tr><th>路線</th><th>機材</th><th>ソース</th><th class="num">観測数</th></tr></thead>
        <tbody>${up.japan_top.slice(0, 10).map((u) => `
          <tr>
            <td><strong>${esc(u.route_ja)}</strong> (${esc(u.origin)}-${esc(u.dest)})</td>
            <td class="num">${esc(u.aircraft)}</td>
            <td style="font-size:0.72rem">${esc(u.source.replace('(1).csv', ''))}</td>
            <td class="num"><strong>${fmt(u.rows)}</strong></td>
          </tr>`).join('')}
        </tbody>
      </table>
    `;

    $('method-guardrails').innerHTML = `
      <h4>データ解釈上の重要な統計的注意事項（スナップショットの限界）</h4>
      <ul>${st.methodology_notes.map((n) => `<li>${esc(n)}</li>`).join('')}</ul>
    `;
  }

  function buildGroupedBarSvg(items, legend, colors, maxVal) {
    const W = 540, H = 225, padL = 36, padR = 12, padT = 26, padB = 34;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;
    const step = plotW / Math.max(1, items.length);
    const barW = Math.max(4, Math.min(14, (step - 8) / 3));

    let grid = '';
    for (let yv = 0; yv <= maxVal; yv += 25) {
      const y = padT + plotH - (yv / maxVal) * plotH;
      grid += `<line x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}" stroke="#e7e1d6" stroke-width="1"/>`;
      grid += `<text x="${padL - 5}" y="${y + 3}" text-anchor="end" font-size="9" fill="#707b8a" font-family="JetBrains Mono">${yv}%</text>`;
    }

    let bars = '';
    items.forEach((it, idx) => {
      const cx = padL + idx * step + step / 2;
      const vals = [it.v1, it.v2, it.v3];
      vals.forEach((v, bi) => {
        const h = Math.max(1, (Math.min(maxVal, v) / maxVal) * plotH);
        const x = cx - (barW * 1.5) + bi * barW;
        const y = padT + plotH - h;
        bars += `<rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${(barW - 1).toFixed(1)}" height="${h.toFixed(1)}" fill="${colors[bi]}" rx="1"><title>${esc(it.label)} ${legend[bi]}: ${v}%</title></rect>`;
      });
      bars += `<text x="${cx.toFixed(1)}" y="${H - 12}" text-anchor="middle" font-size="9.5" fill="#4a5565" font-family="JetBrains Mono">${esc(it.label)}</text>`;
    });

    const legSvg = legend.map((l, i) => `
      <rect x="${padL + i * 115}" y="6" width="9" height="9" fill="${colors[i]}" rx="1.5"/>
      <text x="${padL + i * 115 + 13}" y="14" font-size="10" fill="#4a5565">${esc(l)}</text>
    `).join('');

    return `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="統計グラフ">${legSvg}${grid}${bars}</svg>`;
  }

  function buildHorizontalBarSvg(items) {
    const W = 540, rowH = 22, padL = 108, padR = 78, padT = 8;
    const H = padT + items.length * rowH + 10;
    const maxV = Math.max(10000, ...items.map((x) => x.median_jpy));
    const plotW = W - padL - padR;

    const rows = items.map((it, i) => {
      const y = padT + i * rowH;
      const bw = Math.max(3, (it.median_jpy / maxV) * plotW);
      const col = it.median_jpy <= 12000 ? '#1b6944' : (it.median_jpy <= 45000 ? '#b3873b' : '#8c342f');
      return `
        <text x="${padL - 8}" y="${y + 14}" text-anchor="end" font-size="10.5" fill="#141c26" font-weight="600">${esc(it.program)}</text>
        <rect x="${padL}" y="${y + 4}" width="${bw.toFixed(1)}" height="12" fill="${col}" rx="2"><title>${esc(it.note)}</title></rect>
        <text x="${(padL + bw + 6).toFixed(1)}" y="${y + 14}" font-size="10" fill="#4a5565" font-family="JetBrains Mono">${it.median_jpy === 0 ? '燃油0円' : fmtYen(it.median_jpy)}</text>
      `;
    }).join('');
    return `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="プログラム別諸税比較">${rows}</svg>`;
  }

  /* ---------- Chapter 9: 14 Purpose-Based Rankings ---------- */
  function renderRankings() {
    const rks = state.data.section9_rankings;
    const tab = state.rankingTab;
    const titles = {
      japan_top30: ['日本発着の割安な特典航空券 TOP30', '東京・大阪・福岡・名古屋発着を必要マイル昇順で抽出'],
      near_asia_top20: ['近距離海外旅行のスイートスポット TOP20', '台北・香港・シンガポール・バンコク・グアムの割安路線'],
      business_top30: ['ビジネスクラスのスイートスポット TOP30', '空席確認済（positive）かつ日本発着優先'],
      first_top30: ['ファーストクラスのスイートスポット TOP30', '空席確認済の超割安ファーストクラス厳選'],
      group_premium_top20: ['夫婦・友人(2名)・家族(4名)で利用しやすい上級クラス TOP20', '複数席の実空席が確認された日本発着F/J路線'],
      long_eff_top20: ['飛行時間当たりのポイント効率が高い長距離便 TOP20', '6時間以上の長距離F/Jで1時間あたりマイル最少'],
      bucket_list_top20: ['一生に一度は体験したい航空券 TOP20', 'ANA/JAL/SQ/Etihad/Lufthansa/Qatar 世界最高峰ファースト'],
      rare_aircraft_now: ['今しか体験できない可能性がある希少機材・座席', '退役・改修リスクや限定機数で優先的に乗るべき名機'],
    };
    $('ranking-title').textContent = titles[tab][0];
    $('ranking-note').textContent = titles[tab][1];

    if (tab === 'rare_aircraft_now') {
      $('ranking-table').innerHTML = `
        <thead><tr><th class="num">順位</th><th>希少機材・座席</th><th>今すぐ乗るべき理由</th></tr></thead>
        <tbody>${rks.rare_aircraft_now.map((r) => `
          <tr>
            <td class="num"><strong>#${r.rank}</strong></td>
            <td><strong>${esc(r.name)}</strong></td>
            <td>${esc(r.reason)}</td>
          </tr>`).join('')}
        </tbody>`;
      return;
    }

    $('ranking-table').innerHTML = renderRecordTableHtml(rks[tab] || [], { showExtra: tab === 'long_eff_top20' ? 'mph' : '' });
  }

  /* ---------- Chapter 10: Interactive Award Explorer ---------- */
  function renderExplorer() {
    const q = $('exp-search').value.trim().toLowerCase();
    const jpMode = $('exp-jp').value;
    const minSeats = Number($('exp-seats').value);
    const cab = $('exp-cabin').value;
    const curr = $('exp-currency').value;
    const sort = $('exp-sort').value;

    let rows = state.data.explorer_rows.filter((r) => {
      if (jpMode === 'jp' && !r.is_japan) return false;
      if (minSeats > 0 && ((r.seats || 0) < minSeats || r.status !== 'positive')) return false;
      if (cab !== 'all' && r.cabin !== cab) return false;
      if (curr === 'vpoint' && !r.vpoint_best) return false;
      if (curr === 'amex_direct' && !r.amex_direct) return false;
      if (curr === 'marriott' && !r.mb_points) return false;
      if (q) {
        const hay = `${r.origin} ${r.dest} ${r.origin_ja} ${r.dest_ja} ${r.program} ${r.product} ${r.aircraft} ${r.flight}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    rows.sort((a, b) => {
      if (sort === 'miles_asc') return a.miles - b.miles;
      if (sort === 'cpp_desc') return (b.yen_per_mile || 0) - (a.yen_per_mile || 0);
      if (sort === 'seats_desc') return (b.seats || 0) - (a.seats || 0) || a.miles - b.miles;
      if (sort === 'tax_asc') return (a.taxes_jpy ?? 9999999) - (b.taxes_jpy ?? 9999999);
      return 0;
    });

    $('exp-count').textContent = `${fmt(rows.length)} 件ヒット（人数モード: ${state.partySize}名）`;
    const slice = rows.slice(0, state.explorerLimit);
    $('explorer-table').innerHTML = slice.length
      ? renderRecordTableHtml(slice)
      : '<tbody><tr><td style="padding:2rem;text-align:center;color:var(--ink-muted)">条件に一致する便が見つかりませんでした。「必要席数」や「日本発着」フィルタを緩めてお試しください。</td></tr></tbody>';

    const moreBtn = $('exp-more');
    moreBtn.hidden = rows.length <= state.explorerLimit;
    moreBtn.textContent = `さらに表示（残り ${fmt(rows.length - state.explorerLimit)} 件）`;
  }

  document.addEventListener('DOMContentLoaded', init);
})();
