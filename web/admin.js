const $ = id => document.getElementById(id);
const number = value => new Intl.NumberFormat('en').format(value || 0);
const value = (data, metric) => data[metric] || 0;
let snapshot;

function formatBytes(bytes) {
  if (bytes >= 1e9) return `${(bytes / 1e9).toFixed(2)} GB`;
  if (bytes >= 1e6) return `${(bytes / 1e6).toFixed(1)} MB`;
  if (bytes >= 1e3) return `${(bytes / 1e3).toFixed(1)} KB`;
  return `${number(bytes)} B`;
}

function formatTime(ms) {
  const seconds = Math.round(ms / 1000);
  if (seconds < 60) return `${seconds} s`;
  return `${Math.floor(seconds / 60)}m ${seconds % 60}s`;
}

function breakdown(id, totals, entries) {
  const container = $(id);
  const count = entries.reduce((sum, [metric]) => sum + value(totals, metric), 0);
  container.replaceChildren(...entries.map(([metric, label]) => {
    const row = document.createElement('div');
    row.className = 'breakdown-row';
    const name = document.createElement('span');
    name.textContent = label;
    const amount = document.createElement('strong');
    amount.textContent = number(totals[metric]);
    const progress = document.createElement('progress');
    progress.max = count || 1;
    progress.value = value(totals, metric);
    progress.setAttribute('aria-label', label);
    row.append(name, amount, progress);
    return row;
  }));
}

function chart(id, days, metrics) {
  const max = Math.max(...days.map(day => metrics.reduce((sum, [metric]) => sum + value(day, metric), 0)));
  $(id).classList.toggle('empty', max === 0);
  if (max === 0) {
    $(id).textContent = 'No activity in this period';
    return;
  }
  $(id).replaceChildren(...days.map(day => {
    const column = document.createElement('div');
    column.className = 'column';
    column.title = `${day.day} · ${metrics.map(([metric, label]) => `${label || 'Views'}: ${number(day[metric])}`).join(' · ')}`;
    for (const [metric, label] of metrics) {
      const bar = document.createElement('span');
      bar.className = `bar ${label.toLowerCase()}`;
      bar.style.height = `${value(day, metric) * 100 / max}%`;
      column.append(bar);
    }
    return column;
  }));
}

function renderPeriod() {
  if (!snapshot) return;
  const days = snapshot.daily.slice(-Number($('period').value));
  const sum = metric => days.reduce((total, day) => total + value(day, metric), 0);
  $('traffic-total').textContent = `${number(sum('page_views'))} views`;
  $('results-total').textContent = `${number(sum('success'))} successful · ${number(sum('failed'))} failed`;
  chart('traffic-chart', days, [['page_views', '']]);
  chart('results-chart', days, [['failed', 'Failed'], ['success', 'Success']]);
  for (const id of ['traffic-dates', 'results-dates']) {
    const first = document.createElement('span');
    const last = document.createElement('span');
    first.textContent = days[0].day;
    last.textContent = days[days.length - 1].day;
    $(id).replaceChildren(first, last);
  }
  $('daily').replaceChildren(...days.slice().reverse().map(day => {
    const row = document.createElement('tr');
    for (const content of [day.day, ...['page_views', 'started', 'success', 'failed', 'download_requests'].map(metric => number(day[metric]))]) {
      const cell = document.createElement('td');
      cell.textContent = content;
      row.append(cell);
    }
    return row;
  }));
}

function render(data) {
  snapshot = data;
  const totals = data.totals;
  for (const metric of ['total', 'free', 'pro', 'pending']) $('users-' + metric).textContent = number(data.users[metric]);
  const success = value(totals, 'success');
  const completed = success + value(totals, 'failed');
  for (const metric of ['success', 'page_views', 'failed', 'started', 'download_requests']) {
    $(metric).textContent = number(totals[metric]);
  }
  $('rate').textContent = completed ? `${(success / completed * 100).toFixed(1)}%` : '—';
  $('average').textContent = success ? formatTime(value(totals, 'success_ms') / success) : '—';
  $('upload_bytes').textContent = formatBytes(value(totals, 'upload_bytes'));
  $('worker').textContent = data.busy ? 'Worker busy' : 'Worker idle';
  $('worker').className = `worker ${data.busy ? 'busy' : 'idle'}`;
  breakdown('mode-breakdown', totals, [['mode_auto', 'Auto Reframe'], ['mode_light', 'Light'], ['mode_balanced', 'Balanced'], ['mode_strong', 'Strong']]);
  breakdown('resolution-breakdown', totals, [['resolution_source', 'Original size'], ['resolution_uhd', 'UHD (4K)']]);
  breakdown('rejections', totals, [['busy_rejected', 'Worker busy'], ['oversized', 'Over 500 MB'], ['quota_rejected', 'Quota reached']]);
  renderPeriod();
  $('dashboard').hidden = false;
  $('status').classList.remove('error');
  $('status').textContent = `Updated ${new Date().toLocaleTimeString()} · Auto refresh every 30 seconds`;
}

async function refresh() {
  if ($('refresh').disabled) return;
  $('refresh').disabled = true;
  try {
    const response = await fetch('/api/admin/metrics', {cache: 'no-store'});
    if (!response.ok) throw new Error('Metrics unavailable');
    render(await response.json());
    await refreshAccounts();
  } catch (error) {
    $('status').classList.add('error');
    $('status').textContent = 'Could not load metrics. Refresh to retry.';
    $('worker').textContent = 'Worker status unavailable';
    $('worker').className = 'worker';
  } finally {
    $('refresh').disabled = false;
  }
}

async function refreshAccounts() {
  try {
    const response = await fetch('/api/admin/accounts', {cache: 'no-store'});
    if (!response.ok) throw new Error('Accounts unavailable');
    const accounts = await response.json();
    $('accounts-status').textContent = accounts.length ? '' : 'No accounts yet.';
    $('accounts').replaceChildren(...accounts.map(account => {
      const row = document.createElement('tr');
      for (const content of [account.email + (account.is_admin ? ' (Admin)' : ''), new Date(account.created_at).toLocaleDateString(), account.pro ? 'Pro' : 'Free', account.pro_until ? new Date(account.pro_until).toLocaleDateString() : '—', account.upgrade_requested_at ? 'Pending' : '—']) {
        const cell = document.createElement('td');
        cell.textContent = content;
        row.append(cell);
      }
      const cell = document.createElement('td');
      for (const active of account.pro ? [true, false] : [true]) {
        const button = document.createElement('button');
        button.className = 'compare';
        button.textContent = active ? account.pro ? 'Extend 1 month' : 'Activate Pro' : 'End Pro';
        button.onclick = async () => {
          if (!confirm(active ? 'Confirm payment of Rp59,000 and add one month of Pro?' : 'End Pro access immediately?')) return;
          button.disabled = true;
          try {
            const result = await fetch('/api/admin/plan', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({id: account.id, active})});
            if (!result.ok) throw new Error((await result.json()).error || 'Plan change failed.');
            await refresh();
          } catch (error) { $('accounts-status').textContent = error.message; button.disabled = false; }
        };
        cell.append(button);
      }
      row.append(cell);
      return row;
    }));
  } catch (error) { $('accounts-status').textContent = 'Could not load accounts. Refresh to retry.'; }
}

$('refresh').addEventListener('click', refresh);
$('period').addEventListener('change', renderPeriod);
refresh();
setInterval(refresh, 30000);
