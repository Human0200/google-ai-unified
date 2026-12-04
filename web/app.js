let stateCache = null;
let lastCatalogLen = -1;
const selectedKeys = new Set();
const accountList = [];
let deviceAccounts = [];

function switchTab(name) {
  document.querySelectorAll('.tab').forEach(b => b.classList.toggle('active', b.dataset.tab === name));
  document.querySelectorAll('.panel').forEach(p => p.classList.toggle('active', p.id === 'tab-' + name));
}

async function api(path, method = 'GET', body = null) {
  const opts = { method, headers: {} };
  if (body !== null) {
    opts.headers['Content-Type'] = 'application/json';
    opts.body = JSON.stringify(body);
  }
  const res = await fetch(path, opts);
  return res.json();
}

async function refreshAdb() {
  await api('/api/adb/refresh', 'POST', {});
  await pollState();
}

async function connectAdb() {
  const port = document.getElementById('adbPort').value.trim();
  const res = await api('/api/adb/connect', 'POST', { port });
  if (!res.ok) alert(res.error || 'Ошибка подключения ADB');
  await pollState();
}

async function openUrlInEmulator(url, label) {
  const res = await api('/api/open-url', 'POST', { url, label });
  if (!res.ok) alert(res.message || 'Ошибка ADB');
}

async function openAndroidAccounts() {
  const res = await api('/api/open-android-accounts', 'POST', {});
  if (!res.ok) alert(res.error || 'Ошибка ADB');
}

async function openReferral() {
  const res = await api('/api/open-referral', 'POST', {});
  if (!res.ok) alert(res.error || 'Ошибка ADB');
}

async function runCatalogScan() {
  const res = await api('/api/catalog/scan', 'POST', {});
  if (!res.ok) alert(res.message);
}

async function runUltraCheck() {
  const res = await api('/api/catalog/ultra-check', 'POST', {});
  if (!res.ok) alert(res.message);
}

async function openCatalogOffer(index) {
  const rows = getFilteredCatalog();
  const row = rows[index];
  if (!row) return;
  const ok = confirm(
    `Открыть окно оплаты Google Play?\n\nТариф: ${row.plan}\nТип: ${row.kind}\nЦена: ${row.ui_price} (${row.ui_time})\nДалее: ${row.ui_renew}\nSKU: ${row.product}\n\nФинальная сумма подтверждается в окне Google Play в эмуляторе.`
  );
  if (!ok) return;
  const res = await api('/api/catalog/open-offer', 'POST', { offer: row });
  if (!res.ok) alert(res.message);
}

function getFilteredCatalog() {
  const rows = (stateCache && stateCache.catalog) || [];
  const q = document.getElementById('catSearch').value.trim().toLowerCase();
  const kind = document.getElementById('catKind').value;
  const family = document.getElementById('catFamily').value;
  return rows.filter(r => {
    const plan = String(r.plan || '');
    if (family === 'pro' && !plan.includes('AI Pro')) return false;
    if (family === 'plus' && !plan.includes('AI Plus')) return false;
    if (family === 'ultra' && !plan.includes('AI Ultra')) return false;
    if (kind !== 'all' && r.kind !== kind) return false;
    if (q) {
      const hay = `${plan} ${r.product || ''} ${r.offer || ''} ${r.kind || ''}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
}

function rowKey(r) {
  return r.key || `${r.product || ''}::${r.base_plan || ''}::${r.offer || ''}`;
}

function toggleRowKey(key, checked) {
  if (checked) selectedKeys.add(key);
  else selectedKeys.delete(key);
  updateQueueBtn();
}

function toggleAllVisible(checked) {
  getFilteredCatalog().forEach(r => {
    const k = rowKey(r);
    if (checked) selectedKeys.add(k);
    else selectedKeys.delete(k);
  });
  renderCatalog();
}

function updateQueueBtn() {
  const btn = document.getElementById('btnRunQueue');
  if (btn) btn.textContent = `Открыть выбранные по очереди (${selectedKeys.size})`;
}

async function waitUntilIdle() {
  while (true) {
    await new Promise(r => setTimeout(r, 800));
    const st = await api('/api/state');
    if (!st.busy) return st;
  }
}

async function runSelectedQueue() {
  const all = (stateCache && stateCache.catalog) || [];
  const queue = all.filter(r => selectedKeys.has(rowKey(r)));
  if (!queue.length) {
    alert('Отметьте галочками хотя бы один тариф в таблице.');
    return;
  }
  for (let i = 0; i < queue.length; i++) {
    const row = queue[i];
    const ok = confirm(
      `Шаг очереди ${i + 1} из ${queue.length}\n\n` +
      `Тариф: ${row.plan}\nТип: ${row.kind}\nЦена: ${row.ui_price} (${row.ui_time})\nДалее: ${row.ui_renew}\nSKU: ${row.product}\n\n` +
      `Открыть окно оплаты Google Play? (Подтверждение и проверка условий — вручную в эмуляторе.)`
    );
    if (!ok) break;
    const res = await api('/api/catalog/open-offer', 'POST', { offer: row });
    if (!res.ok) {
      alert(res.message || 'Не удалось запустить');
      break;
    }
    await waitUntilIdle();
    if (i < queue.length - 1) {
      const nextOk = confirm(`Проверьте результат в Google Play в эмуляторе.\n\nПерейти к следующему выбранному тарифу (${i + 2} из ${queue.length})?`);
      if (!nextOk) break;
    }
  }
}

function renderCatalog() {
  const all = (stateCache && stateCache.catalog) || [];
  const rows = getFilteredCatalog();
  document.getElementById('catalogCount').textContent = `Показано: ${rows.length} из ${all.length}`;
  const tbody = document.getElementById('catalogBody');
  tbody.innerHTML = rows.map((r, i) => {
    const k = rowKey(r);
    const checked = selectedKeys.has(k) ? 'checked' : '';
    return `
      <tr>
        <td><input type="checkbox" ${checked} onchange="toggleRowKey('${esc(k)}', this.checked)" /></td>
        <td>${i + 1}</td>
        <td>${esc(r.plan)}</td>
        <td>${esc(r.kind)}</td>
        <td>${esc(r.ui_price)}</td>
        <td>${esc(r.ui_time)}</td>
        <td>${esc(r.ui_renew)}</td>
        <td>${esc(r.product)} (${esc(r.offer || 'base')})</td>
        <td><button class="btn btn-sm btn-primary" onclick="openCatalogOffer(${i})">Оплата</button></td>
      </tr>
    `;
  }).join('');
  updateQueueBtn();
}

async function runEplusStep(step) {
  if (step >= 2) {
    const ok = confirm(`Шаг ${step} может открыть оформление Google Play и инициировать реальное списание средств.\n\nПродолжить?`);
    if (!ok) return;
  }
  const res = await api('/api/eplus/run', 'POST', { step, confirmed: step >= 2 });
  if (!res.ok) alert(res.error || res.message);
}

function runSelectedEplusStep() {
  const checked = document.querySelector('input[name="eplusStep"]:checked');
  runEplusStep(checked ? parseInt(checked.value, 10) : 1);
}

async function runPlanA(stage) {
  const paid = ['initial', 'add-ultra', 'strip-base', 'auto'].includes(stage);
  if (paid) {
    const ok = confirm(`Этап Plan A «${stage}» открывает оформление платной помесячной подписки (P1M) в Google Play.\n\nПродолжить?`);
    if (!ok) return;
  }
  const res = await api('/api/plan-a/run', 'POST', { stage, confirmed: paid });
  if (!res.ok) alert(res.error || res.message);
}

async function fillCard(openPaymentFirst) {
  const card = document.getElementById('cardNum').value;
  const exp = document.getElementById('cardExp').value;
  const cvv = document.getElementById('cardCvv').value;
  const res = await api('/api/payment/card-fill', 'POST', { card, exp, cvv, open_payment_first: openPaymentFirst });
  if (!res.ok) alert(res.message || 'Ошибка');
}

function clearCardFields() {
  document.getElementById('cardNum').value = '';
  document.getElementById('cardExp').value = '';
  document.getElementById('cardCvv').value = '';
}

async function stopTask() { await api('/api/stop', 'POST', {}); }
async function clearLogs() { await api('/api/logs/clear', 'POST', {}); await pollState(); }

function copyLogs() {
  const txt = document.getElementById('logBox').textContent || '';
  navigator.clipboard.writeText(txt).then(() => {
    document.getElementById('busyLabel').textContent = 'Консоль скопирована в буфер обмена';
  });
}

function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

function addAccountRow() {
  const email = document.getElementById('accEmail').value.trim();
  const password = document.getElementById('accPass').value;
  const totp = document.getElementById('accTotp').value.trim();
  if (!email || !password) {
    alert('Введите email и пароль.');
    return;
  }
  accountList.push({ email, password, totp });
  document.getElementById('accEmail').value = '';
  document.getElementById('accPass').value = '';
  document.getElementById('accTotp').value = '';
  renderAccounts();
}

function importAccountsBulk() {
  const raw = document.getElementById('accBulk').value.trim();
  if (!raw) return;
  for (const part of raw.split(/[\n;]+/)) {
    const line = part.trim();
    if (!line) continue;
    const cols = line.split(/[:\t,]/);
    if (cols.length >= 2 && cols[0].includes('@')) {
      accountList.push({
        email: cols[0].trim(),
        password: cols[1].trim(),
        totp: (cols[2] || '').trim(),
      });
    }
  }
  document.getElementById('accBulk').value = '';
  renderAccounts();
}

async function refreshDeviceAccounts() {
  const res = await api('/api/accounts/device', 'POST', {});
  if (res.ok) {
    deviceAccounts = res.accounts || [];
    renderAccounts();
  }
}

async function loginAccountRow(idx) {
  const acc = accountList[idx];
  if (!acc) return;
  const res = await api('/api/accounts/login', 'POST', acc);
  if (!res.ok) alert(res.error || res.message || 'Ошибка');
}

async function logoutDeviceAccount(email) {
  const res = await api('/api/accounts/logout', 'POST', { email });
  if (!res.ok) alert(res.error || res.message || 'Ошибка');
}

function removeAccountRow(idx) {
  accountList.splice(idx, 1);
  renderAccounts();
}

function renderAccounts() {
  const tbody = document.getElementById('accountsBody');
  if (!tbody) return;
  tbody.innerHTML = accountList.map((acc, idx) => {
    const active = deviceAccounts.includes(acc.email.toLowerCase());
    const statusHtml = active
      ? '<span class="ok-text">Активен на эмуляторе</span>'
      : '<span class="muted">Не выполнен</span>';
    return `
      <tr>
        <td>${idx + 1}</td>
        <td>${esc(acc.email)}</td>
        <td>••••••••</td>
        <td>${acc.totp ? '••••' : '—'}</td>
        <td>${statusHtml}</td>
        <td class="btn-row">
          <button class="btn btn-sm btn-primary" onclick="loginAccountRow(${idx})">Авторизовать</button>
          <button class="btn btn-sm btn-warn" onclick="logoutDeviceAccount('${esc(acc.email)}')">Выйти</button>
          <button class="btn btn-sm" onclick="removeAccountRow(${idx})">✕</button>
        </td>
      </tr>
    `;
  }).join('');
}

async function pollState() {
  try {
    const st = await api('/api/state');
    stateCache = st;

    const badge = document.getElementById('adbBadge');
    if (st.current_serial) {
      badge.className = 'badge badge-ok';
      badge.textContent = `ADB: ${st.current_serial}`;
    } else {
      badge.className = 'badge badge-err';
      badge.textContent = 'ADB не подключён';
    }

    document.getElementById('busyLabel').textContent = st.task_label || 'Готово';
    document.getElementById('btnStop').disabled = !st.busy;
    document.getElementById('btnScan').disabled = st.busy;
    document.getElementById('btnUltra').disabled = st.busy;

    const logBox = document.getElementById('logBox');
    const atBottom = logBox.scrollTop + logBox.clientHeight >= logBox.scrollHeight - 20;
    if (logBox.textContent !== st.logs) {
      logBox.textContent = st.logs || '';
      if (atBottom) logBox.scrollTop = logBox.scrollHeight;
    }

    if (st.catalog && st.catalog.length !== lastCatalogLen) {
      lastCatalogLen = st.catalog.length;
      renderCatalog();
    }

    const er = st.eplus_result || {};
    document.getElementById('eplusDevice').textContent = `Устройство: ${er.device || '—'}`;
    document.getElementById('eplusAccount').textContent = `Аккаунт: ${er.account || '—'}`;
    document.getElementById('eplusOffer').textContent = `Выбранный оффер: ${er.selected_offer || '—'}`;
    document.getElementById('eplusWarn').textContent = er.warning || '';
    document.getElementById('eplusNext').textContent = er.next_step || '';
    document.getElementById('eplusBody').innerHTML = (er.offers || []).map(o => `
      <tr>
        <td>${esc(o.offer_id)}</td>
        <td>${esc(o.micros)}</td>
        <td>${esc(o.period)}</td>
        <td>${esc(o.status)}</td>
      </tr>
    `).join('');

    const pa = st.plan_a_state || {};
    document.getElementById('planAState').textContent = pa.last_stage
      ? `Последний этап: ${pa.last_stage} · Токен: ${pa.has_token ? 'сохранён' : 'нет'}`
      : 'Состояние: не запускалось';

    const cas = st.card_auth_status || {};
    const statusEl = document.getElementById('cardAuthStatus');
    statusEl.textContent = cas.text || '';
    statusEl.className = 'status-pill ' + (cas.level === 'ok' ? 'ok-text' : cas.level === 'err' ? 'err-text' : 'muted');
  } catch (e) {}
}

pollState();
renderAccounts();
refreshDeviceAccounts();
setInterval(pollState, 1000);
