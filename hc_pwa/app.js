/* BIDGUARD 사람호출 PWA (T v0.1.0). 화면 출력은 textContent·DOM 조립만 사용(HTML 문자열 삽입 없음). */
(function () {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const el = (t, c, x) => { const n = document.createElement(t); if (c) n.className = c; if (x !== undefined) n.textContent = x; return n; };
  const KEY = 'bg_hc_device_v1';
  let device = localStorage.getItem(KEY) || '';
  let config = null;

  async function api(path, body) {
    const opt = { method: body ? 'POST' : 'GET', cache: 'no-store', headers: { Accept: 'application/json' } };
    if (device) opt.headers['X-HC-Device'] = device;
    if (body) { opt.headers['Content-Type'] = 'application/json'; opt.body = JSON.stringify(body); }
    const r = await fetch(path, opt);
    const d = await r.json().catch(() => ({}));
    if (r.status === 401 && device) { device = ''; localStorage.removeItem(KEY); show(); }
    if (!r.ok || d.ok === false) { const e = Error(d.error || ('HTTP ' + r.status)); e.status = r.status; throw e; }
    return d;
  }
  function show() {
    $('loginCard').hidden = !!device;
    ['setupCard', 'listCard', 'deviceCard'].forEach((id) => { $(id).hidden = !device; });
    if (device) { pushState(); loadCalls(); openFromHash(); }
  }

  $('loginBtn').addEventListener('click', async () => {
    $('loginBtn').disabled = true;
    try {
      const d = await api('/api/hc/login', { admin_token: $('adminToken').value, label: $('label').value });
      device = d.device; localStorage.setItem(KEY, device); $('adminToken').value = '';
      show();
    } catch (e) { $('loginMsg').textContent = e.message; } finally { $('loginBtn').disabled = false; }
  });

  async function pushState() {
    try {
      const [c, me] = await Promise.all([api('/api/hc/config'), api('/api/hc/me')]);
      config = c.firebase;
      const perm = 'Notification' in window ? Notification.permission : 'unsupported';
      const parts = [];
      parts.push(c.push_configured ? '관제기 FCM 설정됨' : '관제기 FCM 미설정(관리자 설정 필요)');
      parts.push(perm === 'granted' ? '알림 허용됨' : perm === 'denied' ? '알림 차단됨 — 휴대폰 설정에서 허용 필요' : '알림 허용 전');
      parts.push(me.has_token ? '이 기기 등록됨' : '이 기기 FCM 미등록');
      if (me.recent_push && me.recent_push[0]) parts.push('최근 발송 ' + me.recent_push[0].code);
      $('pushState').textContent = parts.join(' · ');
      $('enableBtn').disabled = !c.push_configured;
      $('testBtn').disabled = !me.has_token;
    } catch (e) { $('pushState').textContent = e.message; }
  }

  $('enableBtn').addEventListener('click', async () => {
    try {
      if (!config) throw Error('관제기 FCM 웹 설정이 없습니다.');
      if (!('serviceWorker' in navigator) || !('Notification' in window)) throw Error('이 브라우저는 웹 푸시를 지원하지 않습니다. Chrome 을 사용하세요.');
      const perm = await Notification.requestPermission();
      if (perm !== 'granted') throw Error('알림이 허용되지 않았습니다.');
      const reg = await navigator.serviceWorker.register('/hc/firebase-messaging-sw.js', { scope: '/hc/' });
      await navigator.serviceWorker.ready;
      if (!firebase.apps.length) firebase.initializeApp(config);
      const token = await firebase.messaging().getToken({ vapidKey: config.vapidKey, serviceWorkerRegistration: reg });
      if (!token) throw Error('FCM 토큰을 받지 못했습니다.');
      await api('/api/hc/token', { fcm_token: token });
      pushState();
    } catch (e) { $('pushState').textContent = '알림 켜기 실패: ' + e.message; }
  });
  $('testBtn').addEventListener('click', async () => {
    try { const d = await api('/api/hc/test', {}); $('pushState').textContent = d.sent ? '시험 알림을 보냈습니다. 지금 앱을 닫고 화면을 꺼 보세요.' : '발송 실패: ' + JSON.stringify(d.results); }
    catch (e) { $('pushState').textContent = e.message; }
  });
  $('logout').addEventListener('click', async () => {
    if (!confirm('이 기기 등록을 해제할까요? 알림도 더 이상 오지 않습니다.')) return;
    try { await api('/api/hc/logout', {}); } catch (_) { /* 이미 해제 */ }
    device = ''; localStorage.removeItem(KEY); show();
  });

  async function loadCalls() {
    const box = $('calls');
    try {
      const d = await api('/api/hc/calls');
      box.replaceChildren();
      const all = d.calls.map((c) => ({ ...c, label: (c.kind === 'ask' ? '관제기 질문' : '관리인 호출') + ' · ' + c.name }))
        .concat(d.tickets.map((t) => ({ ...t, label: '화면 확인 티켓 · ' + t.name })));
      if (!all.length) box.append(el('p', 'muted', '대기 중인 호출이 없습니다.'));
      all.forEach((c) => {
        const b = el('button', 'call', c.label + (c.expired ? ' · 15분 지남' : ''));
        b.type = 'button';
        b.addEventListener('click', () => { location.hash = 'call=' + c.id; });
        box.append(b);
      });
    } catch (e) { box.replaceChildren(el('p', 'muted', e.message)); }
  }
  $('reload').addEventListener('click', loadCalls);

  function openFromHash() {
    const m = /call=([0-9a-z-]{8,40})/.exec(location.hash);
    if (!m) { $('callCard').hidden = true; return; }
    if (m[1].startsWith('test-')) { const c = $('callCard'); c.hidden = false; c.replaceChildren(el('h2', null, '시험 알림'), el('p', null, '알림을 눌러 이 화면이 열렸다면 시험 성공입니다. 실제 호출 내용은 없습니다.')); return; }
    openCall(m[1]);
  }
  window.addEventListener('hashchange', () => { if (device) openFromHash(); });

  async function openCall(id) {
    const card = $('callCard'); card.hidden = false; card.replaceChildren(el('p', 'muted', '불러오는 중…'));
    let d;
    try { d = await api('/api/hc/calls/' + encodeURIComponent(id)); } catch (e) { card.replaceChildren(el('p', 'muted', e.message)); return; }
    const c = d.call, msg = el('p', 'status'); msg.setAttribute('role', 'status');
    card.replaceChildren(el('h2', null, (c.kind === 'ticket' ? '화면 확인 티켓' : c.kind === 'ask' ? '관제기 질문' : '관리인 호출') + ' · ' + c.name));
    card.append(el('p', null, '문제: ' + (c.reason || '-')));
    if (c.goal) card.append(el('p', 'muted', '할 일: ' + c.goal));
    if (c.kind === 'ticket') {
      // #64 sync_tickets: 응답은 기존 콘솔(shared_hitl)이 기록한다.
      if (c.image_png_b64) { const s = el('div', 'shot'), im = el('img'); im.alt = '수집기 화면(민감 영역 가림)'; im.src = 'data:image/png;base64,' + c.image_png_b64; s.append(im); card.append(s); }
      card.append(el('p', 'muted', '이 티켓의 클릭 응답은 기존 관리 콘솔에서 합니다.'));
      if (d.console_url) { const a = el('a', null, '기존 콘솔에서 응답 열기 ›'); a.href = d.console_url + '#call=' + encodeURIComponent(c.id); a.style.cssText = 'font-weight:700;color:#154c91;min-height:48px;display:flex;align-items:center'; card.append(a); }
      return;
    }
    if (c.status !== 'pending') { card.append(el('p', 'status', '이미 처리된 호출입니다 (' + c.status + ').')); return; }
    if (c.expired) card.append(el('p', 'status', '15분이 지났습니다. 클릭은 보낼 수 없고, 현장 처리·정지만 고를 수 있습니다.'));
    let pick = null;
    if (c.image_jpeg_b64) {
      const s = el('div', 'shot'), im = el('img'), mark = el('div', 'mark'); mark.hidden = true;
      im.alt = '수집기 화면 — 누를 자리를 고르세요'; im.src = 'data:image/jpeg;base64,' + c.image_jpeg_b64;
      im.addEventListener('click', (e) => {
        const r = im.getBoundingClientRect();
        const fx = (e.clientX - r.left) / r.width, fy = (e.clientY - r.top) / r.height;
        // 기존 관리 화면과 같은 10:1 격자 좌표. 수집기가 실제 화면 배율로 바꿔 피코2로 클릭한다.
        pick = { x: Math.min(c.map_w - 1, Math.floor(fx * c.map_w)), y: Math.min(c.map_h - 1, Math.floor(fy * c.map_h)) };
        mark.hidden = false; mark.style.left = (fx * 100) + '%'; mark.style.top = (fy * 100) + '%';
        msg.textContent = '고른 자리: ' + pick.x + ', ' + pick.y + ' (10:1 격자)';
      });
      s.append(im, mark); card.append(s);
    } else card.append(el('p', 'muted', '화면 사진 없음'));
    const send = async (body, label) => {
      try { await api('/api/hc/calls/' + encodeURIComponent(c.id) + '/answer', { version: c.version, ...body }); msg.textContent = label + ' — 수집기에 전달 대기'; card.querySelectorAll('button').forEach((b) => { b.disabled = true; }); loadCalls(); }
      catch (e) { msg.textContent = e.message; if (e.status === 409) setTimeout(() => openCall(c.id), 1500); }
    };
    const btn = (t, cls, fn) => { const b = el('button', cls, t); b.type = 'button'; b.addEventListener('click', fn); return b; };
    const g = el('div', 'grid');
    if (!c.expired) g.append(btn('이 자리 클릭', null, () => (pick ? send({ decision: 'action', action: { action: 'CLICK', x: pick.x, y: pick.y } }, '클릭 지정') : (msg.textContent = '먼저 화면에서 누를 자리를 고르세요.'))));
    if (!c.expired) g.append(btn('해결함 — 다시 진행', 'sub', () => send({ decision: 'retry' }, '다시 진행')));
    g.append(btn('이 단계 건너뛰기', 'sub', () => send({ decision: 'skip' }, '건너뛰기')));
    g.append(btn('현장 사람이 처리', 'sub', () => send({ decision: 'human' }, '현장 처리')));
    g.append(btn('정지', 'warn', () => { if (confirm('이 수집기 경로 실행을 멈춥니다.')) send({ decision: 'stop' }, '정지'); }));
    card.append(g);
    if (!c.expired) {
      // 로그인·보안 입력: 사용자가 직접 입력. 기존 규칙대로 관제기 메모리에만 잠시 두고 기록·로그에 남기지 않는다.
      const lab = el('label', null, '직접 입력 (아이디·암호 등, 영문·숫자·기호 64자)'), inp = el('input');
      inp.type = 'password'; inp.autocomplete = 'off'; inp.maxLength = 64; inp.id = 'typeIn'; lab.htmlFor = 'typeIn';
      card.append(lab, inp, btn('입력값 보내기', 'sub', () => {
        const t = inp.value; if (!/^[\x20-\x7e]{1,64}$/.test(t)) { msg.textContent = '영문·숫자·기호 64자까지 보낼 수 있습니다 (피코2 TYPE 범위).'; return; }
        inp.value = ''; send({ decision: 'type', text: t }, '입력값 전달');
      }));
    }
    card.append(msg);
    card.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }

  show();
})();
