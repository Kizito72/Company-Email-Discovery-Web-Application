let activeSearchId = null;
let page = 1;

const el = (id) => document.getElementById(id);

async function api(path, opts = {}) {
  const res = await fetch(path, opts);
  if (!res.ok) throw new Error(await res.text());
  return res;
}

async function refreshHistory() {
  const scans = await (await api('/api/scans')).json();
  const history = el('history');
  history.innerHTML = '';
  scans.forEach((s) => {
    const opt = document.createElement('option');
    opt.value = s.id;
    opt.textContent = `${s.name} (${s.status})`;
    history.appendChild(opt);
  });
  if (scans[0]) activeSearchId = scans[0].id;
}

function renderRows(items) {
  const body = el('resultsBody');
  body.innerHTML = '';
  items.forEach((item) => {
    const tr = document.createElement('tr');
    tr.className = item.status;
    tr.innerHTML = `<td>${item.company_name}</td><td><a href="${item.website || '#'}" target="_blank">${item.website || '-'}</a></td><td>${item.email || '-'}</td><td>${item.country || '-'}</td><td>${item.city || '-'}</td>`;
    body.appendChild(tr);
  });
}

async function loadResults() {
  if (!activeSearchId) return;
  const data = await (await api(`/api/scans/${activeSearchId}/results?page=${page}&page_size=50`)).json();
  renderRows(data.items);
  const totalPages = Math.max(1, Math.ceil(data.total / data.page_size));
  el('pageState').textContent = `${data.page} / ${totalPages}`;
}

function attachSSE(searchId) {
  const source = new EventSource(`/api/scans/${searchId}/progress`);
  source.onmessage = async (event) => {
    const p = JSON.parse(event.data);
    el('progressText').textContent = `Businesses: ${p.total_businesses} | Visited: ${p.websites_visited} | Emails: ${p.emails_extracted} | Failed/Skipped: ${p.failed_or_skipped}`;
    await loadResults();
    if (p.event === 'done') {
      source.close();
      await refreshHistory();
    }
  };
}

el('startScan').onclick = async () => {
  const payload = {
    keyword: el('keyword').value,
    country: el('country').value,
    city: el('city').value,
    scope: document.querySelector('input[name="scope"]:checked').value,
  };
  const data = await (await api('/api/scans', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  })).json();
  activeSearchId = data.search_id;
  page = 1;
  attachSSE(activeSearchId);
  await refreshHistory();
};

el('loadSearch').onclick = async () => {
  activeSearchId = el('history').value;
  page = 1;
  await loadResults();
};

el('prevPage').onclick = async () => { if (page > 1) { page--; await loadResults(); } };
el('nextPage').onclick = async () => { page++; await loadResults(); };

el('exportXlsx').onclick = () => activeSearchId && window.open(`/api/scans/${activeSearchId}/export.xlsx`, '_blank');
el('exportPdf').onclick = () => activeSearchId && window.open(`/api/scans/${activeSearchId}/export.pdf`, '_blank');

el('deleteSearch').onclick = async () => {
  const id = el('history').value;
  if (!id) return;
  await api(`/api/scans/${id}`, { method: 'DELETE' });
  activeSearchId = null;
  el('resultsBody').innerHTML = '';
  await refreshHistory();
};

refreshHistory();
