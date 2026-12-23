// CRM console: contacts, segments, SMS campaigns, the approval queue,
// message history, tasks and appointments, and indicators.
//
// Everything shown comes from /api/crm/* and is escaped before it reaches the
// page. Nothing here sends a message: there is no send control, and approving
// a campaign only records the approval.

const LINE_LABEL = {
  aca: 'ACA individual y familiar', medicare_advantage: 'Medicare Advantage',
  medicare_supplement: 'Medicare Supplement', medicare_complementary: 'Complementarios de Medicare',
  UNKNOWN: 'Sin línea de interés',
};
const STAGE_LABEL = {
  received: 'Solicitud recibida', contacted: 'Contactado', appointment: 'Cita', quoted: 'Cotizado',
  enrolled: 'Inscrito', closed_won: 'Cerrado: inscrito', closed_lost: 'Cerrado: no',
};
const RELATION_LABEL = { unknown: 'Desconocido', prospect: 'Prospecto', client: 'Cliente', former_client: 'Ex cliente' };
const STATUS_LABEL = {
  excluded_do_not_contact: ['bad', 'No contactar'],
  withdrawn_by_import_revert: ['bad', 'Retirado'],
  missing_provenance: ['bad', 'Falta origen'],
  needs_line_of_interest: ['warn', 'Falta línea de interés'],
  needs_state_verification: ['warn', 'Falta verificar estado'],
  out_of_market: ['bad', 'Fuera de mercado'],
  needs_licensed_agent: ['ok', 'Lista para agente con licencia'],
};
const CAMPAIGN_LABEL = {
  DRAFT: ['info', 'Borrador'], VALIDATING: ['info', 'Validando'],
  PENDING_APPROVAL: ['warn', 'Pendiente de aprobación'], APPROVED: ['ok', 'Aprobada'],
  SENDING: ['info', 'Enviando'], COMPLETED: ['ok', 'Completada'], REJECTED: ['bad', 'Rechazada'],
  CANCELLED: ['bad', 'Cancelada'], FAILED: ['bad', 'Fallida'],
};
const DECISION_LABEL = { eligible: 'Elegible', excluded: 'Excluido' };
const MSG_KIND_LABEL = {
  stop: 'Pidió no recibir más', call_request: 'Pidió una llamada', info_request: 'Pide información',
  reply: 'Respuesta', delivery_confirmed: 'Entrega confirmada', delivery_error: 'Error de entrega',
};
const TASK_KIND_LABEL = { task: ['info', 'Tarea'], appointment: ['warn', 'Cita'] };
const LINES = ['aca', 'medicare_advantage', 'medicare_supplement', 'medicare_complementary'];
const SEGMENT_LABEL = {
  A: 'A · ACA vigente', B: 'B · Sin seguro', C: 'C · Protección suplementaria',
  SIN_SEGMENTAR: 'Sin segmentar', PENDIENTE_CONFIGURACION: 'Pendiente de configuración',
};
const COVERAGE_LABEL = {
  UNKNOWN: 'Sin registrar', aca_vigente: 'ACA vigente', otro_seguro: 'Otro seguro',
  sin_seguro: 'Sin seguro', no_sabe: 'No sabe',
};
const NEED_LABEL = {
  NOT_IDENTIFIED: 'No identificada', ayuda_citas: 'Ayuda con citas médicas', info_aca: 'Información sobre ACA',
  revision_cobertura: 'Revisión de cobertura', proteccion_accidentes: 'Protección por accidentes',
  hospitalizacion: 'Hospitalización', enfermedades_especificas: 'Enfermedades específicas', otro: 'Otro',
};
const TEMPLATE_STATUS_LABEL = {
  draft: 'Borrador', pending_review: 'Pendiente de revisión', approved: 'Aprobada', retired: 'Retirada',
};

function esc(value) {
  return String(value == null ? '' : value).replace(/[&<>"']/g, (c) => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}
function badge(map, key, fallback) {
  const [tone, label] = map[key] || ['', fallback || key || '—'];
  return `<span class="crm-badge ${tone}">${esc(label)}</span>`;
}
function options(map, selected, withEmpty) {
  const rows = Object.entries(map).map(([k, v]) =>
    `<option value="${esc(k)}"${k === selected ? ' selected' : ''}>${esc(typeof v === 'string' ? v : v[1])}</option>`);
  return (withEmpty ? '<option value="">Todas</option>' : '') + rows.join('');
}
function fmtDate(iso) {
  if (!iso) return '';
  return String(iso).replace('T', ' ').slice(0, 16);
}
function toast(message, isError) {
  const el = document.getElementById('toast');
  el.textContent = message;
  el.className = 'crm-toast show' + (isError ? ' err' : '');
  clearTimeout(toast._t);
  toast._t = setTimeout(() => { el.className = 'crm-toast' + (isError ? ' err' : ''); }, 4200);
}

const NO_LINK = 'La sesión de esta pestaña no es válida. Cierre la pestaña y abra el enlace que imprime la demo (cada arranque genera uno nuevo).';

async function api(path, body) {
  const opts = body === undefined ? {} : {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  };
  if (!authToken()) throw new Error(NO_LINK);
  const res = await authFetch(path, opts);
  let data = {};
  try { data = await res.json(); } catch (e) { data = {}; }
  if (res.status === 401) {
    // A token saved by an earlier run of the demo: it can never work again.
    // Forget it in this tab, so the next link opened starts clean.
    clearAuthToken();
    throw new Error(NO_LINK);
  }
  if (!res.ok) throw new Error(data.message || data.detail || `Error ${res.status}`);
  return data;
}
async function act(path, body, okMessage) {
  try {
    const data = await api(path, body);
    if (okMessage) toast(okMessage);
    return data;
  } catch (e) {
    toast(e.message, true);
    return null;
  }
}

const view = () => document.getElementById('view');
function setNav(name) {
  document.querySelectorAll('.crm-nav a').forEach((a) => {
    if (a.dataset.view === name) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
  });
}
function show(html) { view().innerHTML = html; }

// ── Indicators ───────────────────────────────────────────────────────

async function renderIndicators() {
  const o = await api('/api/crm/overview');
  const panel = await api('/api/crm/panel');
  const cons = panel.consent_by_channel || {};
  const consRow = (ch, label) => { const c = cons[ch] || {}; return `<tr><td>${label}</td><td>${c.documentado || 0}</td><td>${c.evidencia_insuficiente || 0}</td><td>${c.ausencia_de_evidencia || 0}</td><td>${c.bloqueado_sin_canal || 0}</td></tr>`; };
  const metric = (n, k) => `<div class="crm-metric"><div class="n">${esc(n)}</div><div class="k">${esc(k)}</div></div>`;
  const byStatus = o.by_status || {};
  const pending = (o.campaigns_by_status || {}).PENDING_APPROVAL || 0;
  const inbound = (o.messages || []).filter((m) => m.direction === 'in').reduce((a, m) => a + m.n, 0);
  const bars = (entries, labelFn) => {
    const max = Math.max(1, ...entries.map((e) => e[1]));
    return entries.map(([k, n]) => `<div class="row"><span>${esc(labelFn(k))}</span>
      <span class="track"><span class="fill" style="display:block;width:${(100 * n / max).toFixed(1)}%"></span></span>
      <span>${esc(n)}</span></div>`).join('');
  };
  const statusEntries = Object.entries(byStatus).sort((a, b) => b[1] - a[1]);
  const stageRows = Object.entries(o.stages || {}).map(([line, stages]) => {
    const total = Object.values(stages).reduce((a, n) => a + n, 0);
    const detail = Object.entries(stages).filter(([, n]) => n).map(([s, n]) => `${STAGE_LABEL[s] || s}: ${n}`).join(' · ');
    return `<tr><td>${esc(LINE_LABEL[line] || line)}</td><td>${total}</td><td class="crm-muted">${esc(detail) || 'Sin movimientos'}</td></tr>`;
  }).join('');
  show(`
    <h1>Indicadores</h1>
    <p class="lede">Lo que hay que atender hoy. Los números salen de la base local; no se envía nada desde esta pantalla.</p>
    <div class="crm-grid">
      ${metric(o.records, 'Fichas de consumidores')}
      ${metric(byStatus.needs_state_verification || 0, 'Falta verificar estado')}
      ${metric(byStatus.needs_line_of_interest || 0, 'Falta línea de interés')}
      ${metric(byStatus.needs_licensed_agent || 0, 'Listas para agente con licencia')}
      ${metric(pending, 'Campañas pendientes de aprobación')}
      ${metric(inbound, 'Mensajes recibidos')}
      ${metric(o.suppressed_numbers, 'Números que pidieron no recibir más')}
      ${metric(o.open_tasks, 'Tareas abiertas')}
      ${metric(o.upcoming_appointments, 'Citas próximas')}
    </div>
    <div class="crm-cols">
      <section class="crm-panel"><h2>Estado de las fichas</h2>
        <div class="crm-bars">${bars(statusEntries, (k) => (STATUS_LABEL[k] || [])[1] || k)}</div></section>
      <section class="crm-panel"><h2>Campañas por estado</h2>
        <div class="crm-bars">${bars(Object.entries(o.campaigns_by_status || {}), (k) => (CAMPAIGN_LABEL[k] || [])[1] || k)
          || '<span class="crm-muted">Todavía no hay campañas.</span>'}</div></section>
    </div>
    <section class="crm-panel"><h2>Pipeline por línea</h2>
      <table class="crm-table"><thead><tr><th>Línea</th><th>Personas</th><th>Etapas</th></tr></thead>
      <tbody>${stageRows}</tbody></table></section>
    <section class="crm-panel"><h2>Panel operativo</h2>
      <div class="crm-grid">
        ${metric(panel.operational_consumers, 'Consumidores operativos')}
        ${metric(panel.pending_classification, 'Pendientes de clasificación')}
        ${metric(panel.coverage_confirmed, 'Cobertura confirmada')}
        ${metric(panel.coverage_unknown, 'Cobertura desconocida')}
        ${metric(panel.call_requests, 'Solicitudes de llamada')}
        ${metric(panel.open_tasks, 'Tareas pendientes')}
        ${metric(panel.explicit_interest, 'Interés explícito')}
      </div>
      <table class="crm-table"><thead><tr><th>Canal</th><th>Documentado</th><th>Evidencia insuficiente</th><th>Ausencia de evidencia</th><th>Bloqueado sin canal</th></tr></thead>
      <tbody>${consRow('sms', 'SMS')}${consRow('call', 'Llamadas')}${consRow('whatsapp', 'WhatsApp')}${consRow('email', 'Correo')}</tbody></table>
      <p class="crm-muted">Sin consentimiento guardado no se contacta por ese canal. El consentimiento se recogerá al inscribir.</p>
    </section>
    <p class="crm-muted">Estados licenciados configurados: ${esc((o.licensed_states || []).join(', ') || 'ninguno')}.</p>
  `);
}

// ── Contacts ─────────────────────────────────────────────────────────

const filters = { q: '', line: '', relation: '', status: '', segment: '' };
// The name of the person recording, kept between screens so a save does not clear it.
const rememberedBy = { name: '' };
async function renderContacts() {
  const params = new URLSearchParams(Object.entries(filters).filter(([, v]) => v));
  const data = await api('/api/crm/contacts?' + params.toString());
  const rows = data.contacts.map((c) => `
    <tr class="click" data-href="#contacto/${esc(c.id)}">
      <td>${esc(c.full_name || '(sin nombre)')}${c.possible_duplicate_of ? ' <span class="crm-badge warn">posible duplicado</span>' : ''}</td>
      <td>${esc(c.phone)}</td>
      <td>${esc(LINE_LABEL[c.interest_line] || c.interest_line)}</td>
      <td>${esc(RELATION_LABEL[c.relation] || c.relation)}</td>
      <td>${esc(c.state || '—')}</td>
      <td>${badge(STATUS_LABEL, c.status)} <span class="crm-badge">${esc(SEGMENT_LABEL[c.segment] || c.segment)}</span></td>
    </tr>`).join('');
  show(`
    <h1>Contactos</h1>
    <p class="lede">Personas de la base de consumidores. Cada ficha conserva su origen; los duplicados se señalan, nunca se fusionan.</p>
    <div class="crm-bar">
      <input id="f-q" type="search" placeholder="Nombre, teléfono o correo" value="${esc(filters.q)}">
      <select id="f-line">${options(LINE_LABEL, filters.line, true)}</select>
      <select id="f-relation">${options(RELATION_LABEL, filters.relation, true)}</select>
      <select id="f-status">${options(Object.fromEntries(Object.entries(STATUS_LABEL).map(([k, v]) => [k, v[1]])), filters.status, true)}</select>
      <select id="f-segment">${options(SEGMENT_LABEL, filters.segment, true)}</select>
      <span class="crm-muted">${data.total_shown} mostrados</span>
    </div>
    <section class="crm-panel flush"><table class="crm-table">
      <thead><tr><th>Nombre</th><th>Teléfono</th><th>Línea</th><th>Relación</th><th>Estado</th><th>Situación</th></tr></thead>
      <tbody>${rows || '<tr><td colspan="6" class="crm-muted">Ningún contacto coincide con el filtro.</td></tr>'}</tbody>
    </table></section>`);
  document.querySelectorAll('tr.click').forEach((tr) => tr.onclick = () => { location.hash = tr.dataset.href.slice(1); });
  const bind = (id, key) => document.getElementById(id).addEventListener('change', (e) => {
    filters[key] = e.target.value; renderContacts();
  });
  const q = document.getElementById('f-q');
  q.addEventListener('change', (e) => { filters.q = e.target.value.trim(); renderContacts(); });
  bind('f-line', 'line'); bind('f-relation', 'relation'); bind('f-status', 'status'); bind('f-segment', 'segment');
}

const CONSENT_CHANNEL_LABEL = { sms: 'SMS', call: 'Llamadas', whatsapp: 'WhatsApp', email: 'Correo electrónico' };
const CONSENT_SOURCE_LABEL = { de_palabra: 'De palabra', llamada: 'En una llamada', formulario: 'Formulario', otro: 'Otro' };
const CONSENT_TONE = { 'Autorizado': 'ok', 'Pendiente de verificación': 'warn', 'No autorizado': 'bad', 'Sin dato de contacto': '' };
function renderConsentCard(cs) {
  const rows = (cs.channels || []).map((c) => {
    const ev = c.evidence;
    const detail = ev
      ? `Fuente: ${esc(CONSENT_SOURCE_LABEL[ev.source] || ev.source || '—')} · Obtenido por: ${esc(ev.obtained_by || '—')} · Documentado por: ${esc(ev.documented_by || '—')} · ${esc(fmtDate(ev.date))} · Alcance: ${esc(ev.scope || '—')}${ev.words ? `<br>Palabras: «${esc(ev.words)}»` : ''}`
      : '<span class="crm-muted">Sin registro</span>';
    return `<tr><td>${esc(CONSENT_CHANNEL_LABEL[c.channel])}</td><td><span class="crm-badge ${CONSENT_TONE[c.label] || ''}">${esc(c.label)}</span></td><td>${detail}</td></tr>`;
  }).join('');
  const hist = (cs.history || []).map((h) => `<li>${esc(CONSENT_CHANNEL_LABEL[h.channel])} · ${esc(h.status === 'granted' ? 'Sí' : h.status === 'revoked' ? 'Revocado' : 'STOP')} · ${esc(fmtDate(h.date))} · ${esc(h.documented_by)}${h.words ? ' · «' + esc(h.words) + '»' : ''}</li>`).join('');
  const chOpts = Object.entries(CONSENT_CHANNEL_LABEL).map(([k, v]) => `<option value="${k}">${esc(v)}</option>`).join('');
  const srcOpts = Object.entries(CONSENT_SOURCE_LABEL).map(([k, v]) => `<option value="${k}">${esc(v)}</option>`).join('');
  return `<section class="crm-panel"><h2>Consentimiento por canal</h2>
    <table class="crm-table"><thead><tr><th>Canal</th><th>Estado</th><th>Evidencia</th></tr></thead><tbody>${rows}</tbody></table>
    <h3>Registrar consentimiento</h3>
    <div class="crm-form">
      <label>Canal <select id="c-channel">${chOpts}</select></label>
      <label>Acción <select id="c-action"><option value="grant">Sí, autoriza</option><option value="revoke">Revoca su sí</option><option value="stop">STOP (no recibir más)</option></select></label>
      <label>Obtenido por <input id="c-obtained" placeholder="Quien habló con la persona"></label>
      <label>Cómo lo dio <select id="c-source">${srcOpts}</select></label>
      <label>Palabras exactas de la persona <textarea id="c-words" rows="2" placeholder="Escriba literalmente lo que dijo"></textarea></label>
      <label>Alcance (qué cubre el sí) <input id="c-scope" placeholder="Ej.: mensajes sobre planes ACA"></label>
      <button class="btn btn-sm btn-secondary" id="c-review">Revisar antes de guardar</button>
    </div>
    <div id="c-summary"></div>
    <p class="crm-muted">Cada canal se registra por separado. Nada se envía al registrar.</p>
    <details><summary>Historial de consentimientos</summary><ul>${hist || '<li class="crm-muted">Sin registros.</li>'}</ul></details>
  </section>`;
}

async function renderContact(id) {
  const c = await api('/api/crm/contacts/' + encodeURIComponent(id));
  const consent = await api('/api/crm/consent/' + encodeURIComponent(id));
  const consentCard = renderConsentCard(consent);
  const r = c.record;
  const stageOf = Object.fromEntries((c.lines || []).map((l) => [l.line, l.stage]));
  const stageRows = LINES.map((line) => `
    <div class="crm-form-inline"><span style="min-width:220px">${esc(LINE_LABEL[line])}</span>
      <select data-stage-line="${esc(line)}">${options(STAGE_LABEL, stageOf[line] || 'received')}</select></div>`).join('');
  const tasks = (c.tasks || []).map((t) => `<li>${badge(TASK_KIND_LABEL, t.kind)} ${esc(t.due)} · ${esc(t.text)}
    ${t.done ? '<span class="crm-badge ok">hecha</span>' : `<button class="btn btn-sm btn-secondary" data-done="${esc(t.id)}">Marcar hecha</button>`}</li>`).join('');
  const msgs = (c.messages || []).map((m) => `<div class="crm-msg ${m.direction === 'in' ? 'in' : 'out'}">
    <div class="meta">${esc(m.direction === 'in' ? 'Recibido' : 'Enviado')} · ${esc(MSG_KIND_LABEL[m.kind] || m.kind)} · ${esc(fmtDate(m.created_at))}${m.campaign_name ? ' · ' + esc(m.campaign_name) : ''}</div>
    ${esc(m.body)}</div>`).join('');
  const camps = (c.campaigns || []).map((x) => `<li><a href="#campana/${esc(x.id)}">${esc(x.name)}</a>
    ${badge(CAMPAIGN_LABEL, x.status)} · ${esc(DECISION_LABEL[x.decision] || x.decision)}${x.reason ? ' · ' + esc(x.reason) : ''}</li>`).join('');
  const sameNumber = r.possible_duplicate_of ? `<p class="crm-badge warn">Posible duplicado de otra ficha (${esc(r.possible_duplicate_of)}). No se ha fusionado.</p>` : '';
  show(`
    <p><a href="#contactos">← Contactos</a></p>
    <h1>${esc(r.full_name || '(sin nombre)')}</h1>
    <p class="lede">${badge(STATUS_LABEL, c.status)} ${r.do_not_contact ? '<span class="crm-badge bad">No contactar</span>' : ''}</p>
    ${sameNumber}
    <div class="crm-cols">
      <section class="crm-panel"><h2>Datos</h2>
        <dl class="crm-kv">
          <dt>Teléfono</dt><dd>${esc(r.phone || '—')}</dd>
          <dt>Correo</dt><dd>${esc(r.email || '—')}</dd>
          <dt>Estado (EE. UU.)</dt><dd>${esc(r.state_verified || 'Sin verificar')}</dd>
          <dt>Origen de la lista</dt><dd>${esc(r.source_segment || 'Sin asignar')}</dd>
          <dt>Referencia de origen</dt><dd>${esc(r.source_file)} · ${esc(r.source_sheet || '—')} · fila ${esc(r.source_row != null ? r.source_row : r.source_ref)}</dd>
          <dt>Fecha de la solicitud</dt><dd>${esc(r.source_date || '—')}</dd>
          <dt>Cómo llegó</dt><dd>${esc(r.channel || '—')} ${r.provenance ? '· ' + esc(r.provenance) : ''}</dd>
          <dt>Solicitud</dt><dd>${esc(r.request_text || '—')}</dd>
        </dl>
        <h2 style="margin-top:14px">Clasificación</h2>
        <div class="crm-form-inline">
          <label>Línea de interés <select id="interest">${options(LINE_LABEL, r.interest_line)}</select></label>
          <button class="btn btn-sm btn-secondary" id="save-interest">Guardar</button>
        </div>
        <div class="crm-form-inline">
          <label>Relación <select id="relation">${options(RELATION_LABEL, r.relation)}</select></label>
          <button class="btn btn-sm btn-secondary" id="save-relation">Guardar</button>
        </div>
      </section>
      ${consentCard}
      <section class="crm-panel"><h2>Segmento comercial</h2>
        <p>${esc(SEGMENT_LABEL[c.segment] || c.segment)}</p>
        <p class="crm-muted">Solo se registra lo que la persona confirma. Nada se infiere de nombre, teléfono, nacionalidad u origen de la lista.</p>
        <div class="crm-form-inline"><label>Cobertura <select id="coverage">${options(COVERAGE_LABEL, r.coverage_status || 'UNKNOWN')}</select></label></div>
        <div class="crm-form-inline"><label>Necesidad <select id="need">${options(NEED_LABEL, r.need_identified || 'NOT_IDENTIFIED')}</select></label></div>
        <div class="crm-form-inline"><label>Registrado por <input id="recorded-by" placeholder="Nombre de quien registra" value="${esc(rememberedBy.name)}"></label>
          <button class="btn btn-sm btn-secondary" id="save-commercial">Guardar</button></div>
        <div class="crm-form-inline"><button class="btn btn-sm btn-secondary" id="enrol-nurture">Inscribir en nutrición</button>
          <span class="crm-muted">Pide el sí de la persona y sus palabras exactas. Nada se envía al inscribir.</span></div>
      </section>
      <section class="crm-panel"><h2>Etapa en cada línea</h2>${stageRows}
        <p class="crm-muted">Cada línea tiene su propio pipeline.</p></section>
    </div>
    <div class="crm-cols">
      <section class="crm-panel"><h2>Tareas y citas</h2>
        <ul>${tasks || '<li class="crm-muted">Sin tareas.</li>'}</ul>
        <div class="crm-form">
          <label>Tipo</label><select id="t-kind"><option value="task">Tarea</option><option value="appointment">Cita</option></select>
          <label>Fecha y hora (opcional)</label><input id="t-due" type="datetime-local">
          <label>Descripción</label><input id="t-text" placeholder="Llamar para revisar la solicitud">
          <div class="crm-actions"><button class="btn btn-primary btn-sm" id="add-task">Agregar</button></div>
        </div>
      </section>
      <section class="crm-panel"><h2>Campañas</h2><ul>${camps || '<li class="crm-muted">No está en ninguna campaña.</li>'}</ul>
        <h2 style="margin-top:14px">Mensajes</h2>${msgs || '<p class="crm-muted">Sin mensajes.</p>'}</section>
    </div>`);

  document.getElementById('save-interest').onclick = async () => {
    if (await act(`/api/crm/contacts/${encodeURIComponent(id)}/interest`, { line: document.getElementById('interest').value }, 'Línea guardada.')) renderContact(id);
  };
  document.getElementById('save-commercial').onclick = async () => {
    const by = document.getElementById('recorded-by').value.trim();
    if (!by) { toast('Escriba el nombre de quien registra.', true); return; }
    rememberedBy.name = by;
    const cov = document.getElementById('coverage').value;
    const need = document.getElementById('need').value;
    const okCov = await act(`/api/crm/contacts/${encodeURIComponent(id)}/coverage`, { status: cov, by }, 'Cobertura guardada.');
    const okNeed = okCov && await act(`/api/crm/contacts/${encodeURIComponent(id)}/need`, { need, by }, 'Necesidad guardada.');
    if (okCov && okNeed) renderContact(id);
  };
  document.getElementById('enrol-nurture').onclick = async () => {
    const by = document.getElementById('recorded-by').value.trim();
    if (!by) { toast('Escriba el nombre de quien inscribe, en «Registrado por».', true); return; }
    rememberedBy.name = by;
    if (await act(`/api/crm/nurture/${encodeURIComponent(id)}/enroll`, { by }, 'Inscrito en nutrición. No se ha enviado nada.')) location.hash = '#nutricion';
  };
  document.getElementById('c-review').onclick = () => {
    const v = (x) => document.getElementById(x).value.trim();
    const action = v('c-action');
    const chLabel = CONSENT_CHANNEL_LABEL[v('c-channel')];
    const by = document.getElementById('recorded-by').value.trim();
    if (!by) { toast('Escriba en «Registrado por» quién documenta este consentimiento.', true); return; }
    if (action === 'grant' && (!v('c-obtained') || !v('c-words') || !v('c-scope'))) {
      toast('Para autorizar, indique quién lo obtuvo, las palabras exactas y el alcance.', true); return;
    }
    const box = document.getElementById('c-summary');
    const what = action === 'grant' ? 'Sí, autoriza' : action === 'revoke' ? 'Revoca su sí' : 'STOP';
    box.innerHTML = `<div class="crm-panel"><h3>Confirmar antes de guardar</h3>
      <p>Canal: <strong>${esc(chLabel)}</strong> · Acción: <strong>${esc(what)}</strong></p>
      ${action === 'grant' ? `<p>Obtenido por: ${esc(v('c-obtained'))} · Cómo: ${esc(CONSENT_SOURCE_LABEL[v('c-source')])}</p><p>Palabras: «${esc(v('c-words'))}»</p><p>Alcance: ${esc(v('c-scope'))}</p>` : ''}
      <p>Documentado por: ${esc(by)}. Se guarda como evidencia y no se envía nada.</p>
      <button class="btn btn-sm btn-primary" id="c-confirm">Confirmar y guardar</button>
      <button class="btn btn-sm btn-secondary" id="c-cancel">Cancelar</button></div>`;
    document.getElementById('c-cancel').onclick = () => { box.innerHTML = ''; };
    document.getElementById('c-confirm').onclick = async () => {
      const body = { channel: v('c-channel'), action, obtained_by: v('c-obtained'), documented_by: by,
                     source: v('c-source'), words: v('c-words'), scope: v('c-scope') };
      rememberedBy.name = by;
      if (await act(`/api/crm/consent/${encodeURIComponent(id)}`, body, 'Consentimiento guardado.')) renderContact(id);
    };
  };
  document.getElementById('save-relation').onclick = async () => {
    if (await act(`/api/crm/contacts/${encodeURIComponent(id)}/relation`, { relation: document.getElementById('relation').value }, 'Relación guardada.')) renderContact(id);
  };
  document.querySelectorAll('[data-stage-line]').forEach((sel) => {
    sel.onchange = async () => {
      if (await act(`/api/crm/contacts/${encodeURIComponent(id)}/stage`, { line: sel.dataset.stageLine, stage: sel.value }, 'Etapa guardada.')) renderContact(id);
    };
  });
  document.getElementById('add-task').onclick = async () => {
    const due = document.getElementById('t-due').value.replace('T', ' ');
    const body = { kind: document.getElementById('t-kind').value, due: due, text: document.getElementById('t-text').value.trim() };
    if (await act(`/api/crm/contacts/${encodeURIComponent(id)}/tasks`, body, 'Guardado.')) renderContact(id);
  };
  document.querySelectorAll('[data-done]').forEach((b) => {
    b.onclick = async () => { if (await act(`/api/crm/tasks/${encodeURIComponent(b.dataset.done)}/done`, {}, 'Marcada como hecha.')) renderContact(id); };
  });
}

// ── Segments ─────────────────────────────────────────────────────────

async function renderSegments() {
  const data = await api('/api/crm/segments');
  const pills = (obj, map) => Object.entries(obj).sort((a, b) => b[1] - a[1])
    .map(([k, n]) => `<span class="crm-badge">${esc(map && map[k] ? map[k] : k)}: ${n}</span>`).join(' ');
  const rows = data.segments.map((s) => `<tr>
    <td><strong>${esc(LINE_LABEL[s.line] || s.line)}</strong></td>
    <td>${s.total}</td>
    <td>${pills(s.by_status, Object.fromEntries(Object.entries(STATUS_LABEL).map(([k, v]) => [k, v[1]])))}</td>
    <td>${pills(s.by_relation, RELATION_LABEL)}</td>
    <td>${pills(s.by_state)}</td></tr>`).join('');
  show(`
    <h1>Segmentos ACA y Medicare</h1>
    <p class="lede">Cómo se reparte la base por línea de interés, situación, relación y estado. Solo cuenta; no segmenta por nacionalidad, origen étnico ni otros atributos de grupo.</p>
    <section class="crm-panel flush"><table class="crm-table">
      <thead><tr><th>Línea</th><th>Fichas</th><th>Situación</th><th>Relación</th><th>Estado</th></tr></thead>
      <tbody>${rows}</tbody></table></section>
    <p class="crm-muted">Estados con licencia configurados: ${esc((data.licensed_states || []).join(', ') || 'ninguno (ninguna ficha sale de «fuera de mercado» hasta confirmar la licencia)')}.</p>`);
}

// ── SMS campaigns ────────────────────────────────────────────────────

async function renderCampaigns() {
  const data = await api('/api/crm/campaigns');
  const rows = data.campaigns.map((c) => `<tr class="click" data-href="#campana/${esc(c.id)}">
    <td>${esc(c.name)}</td><td>${esc(LINE_LABEL[c.line] || c.line)}</td><td>${badge(CAMPAIGN_LABEL, c.status)}</td>
    <td>${c.recipient_count || 0}</td><td class="crm-muted">${esc(fmtDate(c.updated_at))}</td></tr>`).join('');
  show(`
    <h1>Campañas SMS</h1>
    <p class="lede">Una campaña pasa por borrador, audiencia, revisión y aprobación. Aprobar no envía: no hay proveedor SMS conectado.</p>
    <section class="crm-panel flush"><table class="crm-table">
      <thead><tr><th>Nombre</th><th>Línea</th><th>Estado</th><th>Destinatarios</th><th>Actualizada</th></tr></thead>
      <tbody>${rows || '<tr><td colspan="5" class="crm-muted">Todavía no hay campañas.</td></tr>'}</tbody></table></section>
    <section class="crm-panel"><h2>Nueva campaña (borrador)</h2>
      <div class="crm-form">
        <label>Nombre</label><input id="c-name" placeholder="ACA: recordatorio de consulta">
        <label>Línea</label><select id="c-line">${options(LINE_LABEL, LINES[0])}</select>
        <label>Objetivo</label><input id="c-objective" placeholder="Qué se quiere conseguir">
        <label>Texto del mensaje (incluya «Reply STOP to opt out.»)</label><textarea id="c-body"></textarea>
        <div class="crm-actions"><button class="btn btn-primary btn-sm" id="c-create">Crear borrador</button></div>
      </div></section>`);
  document.querySelectorAll('tr.click').forEach((tr) => tr.onclick = () => { location.hash = tr.dataset.href.slice(1); });
  document.getElementById('c-create').onclick = async () => {
    const body = {
      name: document.getElementById('c-name').value, line: document.getElementById('c-line').value,
      objective: document.getElementById('c-objective').value, body: document.getElementById('c-body').value,
    };
    const res = await act('/api/crm/campaigns', body, 'Borrador creado.');
    if (res && res.id) location.hash = 'campana/' + res.id;
  };
}

async function renderCampaign(id) {
  const data = await api('/api/crm/campaigns/' + encodeURIComponent(id));
  const c = data.campaign, p = data.preview;
  const decisions = Object.entries(c.decisions || {}).map(([k, n]) => `<span class="crm-badge">${esc(DECISION_LABEL[k] || k)}: ${n}</span>`).join(' ');
  const excluded = Object.entries(p.excluded_by_reason || {}).map(([k, n]) => `<li>${esc(k)}: ${n}</li>`).join('');
  const recipients = (p.recipients || []).map((r) => `<tr><td>${esc(r.phone)}</td><td>${esc(DECISION_LABEL[r.decision] || r.decision)}</td>
    <td class="crm-muted">${esc(r.reason || '')}</td><td>${esc(r.source_sheet)} · ${esc(r.source_row)}</td></tr>`).join('');
  const problems = (p.body_problems || []).map((x) => `<li>${esc(x)}</li>`).join('');
  const approvals = (data.approvals || []).map((a) => `<li>${esc(fmtDate(a.created_at))} · ${esc(a.decision)} · ${esc(a.approved_by)}${a.reason ? ' · ' + esc(a.reason) : ''}${a.invalidated_at ? ' · invalidada: ' + esc(a.invalidated_reason) : ''}</li>`).join('');
  show(`
    <p><a href="#campanas">← Campañas</a></p>
    <h1>${esc(c.name)}</h1>
    <p class="lede">${badge(CAMPAIGN_LABEL, c.status)} · ${esc(LINE_LABEL[c.line] || c.line)} · versión del texto ${c.body_version} · remitente: ${esc(c.sender)}</p>
    <div class="crm-cols">
      <section class="crm-panel"><h2>Texto</h2>
        <textarea id="body" style="width:100%;min-height:120px;box-sizing:border-box;font:inherit;padding:8px;border:1px solid var(--line2,#C9D1D6);border-radius:8px">${esc(c.body)}</textarea>
        <p class="crm-muted">${p.segments_per_message} segmento(s) por mensaje · ${esc(String((c.body || '').length))} caracteres</p>
        ${problems ? `<ul class="crm-muted">${problems}</ul>` : ''}
        <div class="crm-actions"><button class="btn btn-secondary btn-sm" id="save-body">Guardar texto</button></div>
        <p class="crm-muted">Cambiar el texto quita cualquier aprobación anterior.</p>
      </section>
      <section class="crm-panel"><h2>Audiencia</h2>
        <p>${decisions || '<span class="crm-muted">Sin audiencia todavía.</span>'}</p>
        <ul>${excluded}</ul>
        <div class="crm-actions">
          <button class="btn btn-secondary btn-sm" id="prep">Preparar audiencia</button>
          <button class="btn btn-secondary btn-sm" id="review">Marcar destinatarios como revisados</button>
          <button class="btn btn-primary btn-sm" id="submit">Enviar a aprobación</button>
        </div>
        <p class="crm-muted">Orden: preparar audiencia, enviar a aprobación y, después, revisar destinatarios. Enviar a aprobación vuelve a preparar la audiencia.</p>
        <p class="crm-muted">Costo estimado: ${esc(p.cost_estimate)}. ${esc(data.send_note)}</p>
      </section>
    </div>
    <section class="crm-panel flush"><table class="crm-table">
      <thead><tr><th>Teléfono</th><th>Decisión</th><th>Motivo</th><th>Origen (hoja · fila)</th></tr></thead>
      <tbody>${recipients || '<tr><td colspan="4" class="crm-muted">Prepare la audiencia para verla.</td></tr>'}</tbody></table></section>
    <section class="crm-panel"><h2>Aprobación manual</h2>
      <div class="crm-form-inline">
        <label>Nombre de quien aprueba <input id="by" placeholder="Nombre de una persona"></label>
        <label>Motivo <input id="reason" placeholder="Opcional"></label>
      </div>
      <div class="crm-actions">
        <button class="btn btn-primary btn-sm" id="approve">Aprobar texto y audiencia</button>
        <button class="btn btn-secondary btn-sm" id="reject">Rechazar</button>
        <button class="btn btn-danger btn-sm" id="cancel">Cancelar campaña</button>
      </div>
      <p class="crm-muted">Aprobar registra la decisión. Ningún mensaje sale desde aquí.</p>
      <ul>${approvals}</ul>
    </section>`);

  // Only the steps that make sense now are enabled; the server still checks each one.
  const st = c.status;
  const enable = {
    'save-body': st === 'DRAFT', prep: st === 'DRAFT', submit: st === 'DRAFT',
    review: st === 'DRAFT' || st === 'PENDING_APPROVAL',
    approve: st === 'PENDING_APPROVAL', reject: st === 'PENDING_APPROVAL',
    cancel: ['DRAFT', 'PENDING_APPROVAL', 'APPROVED'].includes(st),
  };
  Object.entries(enable).forEach(([elId, on]) => { document.getElementById(elId).disabled = !on; });
  const by = () => document.getElementById('by').value.trim();
  const reason = () => document.getElementById('reason').value.trim();
  const base = `/api/crm/campaigns/${encodeURIComponent(id)}`;
  const run = async (path, body, msg) => { if (await act(base + path, body, msg)) renderCampaign(id); };
  document.getElementById('save-body').onclick = () => run('/body', { body: document.getElementById('body').value, by: by() }, 'Texto guardado.');
  document.getElementById('prep').onclick = () => run('/audience', {}, 'Audiencia preparada.');
  document.getElementById('review').onclick = () => run('/review', { by: by() }, 'Revisión registrada.');
  document.getElementById('submit').onclick = () => run('/submit', { by: by() }, 'Enviada a aprobación.');
  document.getElementById('approve').onclick = () => run('/approve', { by: by(), reason: reason() }, 'Aprobación registrada. Nada se ha enviado.');
  document.getElementById('reject').onclick = () => run('/reject', { by: by(), reason: reason() || 'Rechazada desde el CRM' }, 'Campaña rechazada.');
  document.getElementById('cancel').onclick = () => run('/cancel', { by: by(), reason: reason() || 'Cancelada desde el CRM' }, 'Campaña cancelada.');
}

// ── Approval queue ───────────────────────────────────────────────────

async function renderApprovals() {
  const data = await api('/api/crm/approvals');
  const cards = data.queue.map((item) => {
    const p = item.preview, s = item.summary;
    const excluded = Object.entries(p.excluded_by_reason || {}).map(([k, n]) => `${esc(k)}: ${n}`).join(' · ');
    const sample = (p.recipients || []).filter((r) => r.decision === 'eligible').slice(0, 5)
      .map((r) => `<li>${esc(r.phone)} <span class="crm-muted">${esc(r.source_sheet)} · ${esc(r.source_row)}</span></li>`).join('');
    return `<section class="crm-panel">
      <h2><a href="#campana/${esc(item.campaign_id)}">${esc(s.name)}</a> ${badge(CAMPAIGN_LABEL, s.status)}</h2>
      <p class="crm-audience">${esc(LINE_LABEL[s.line] || s.line)} · ${p.recipient_count} destinatarios · revisada: ${p.reviewed ? 'sí' : 'no'} · ${p.segments_per_message} segmento(s)</p>
      <p class="crm-msg">${esc(s.body)}</p>
      <p class="crm-muted">Excluidos: ${excluded || 'ninguno'}</p>
      <ul class="crm-audience">${sample}</ul>
      <div class="crm-form-inline">
        <input data-by="${esc(item.campaign_id)}" placeholder="Nombre de quien aprueba">
        <button class="btn btn-primary btn-sm" data-approve="${esc(item.campaign_id)}">Aprobar</button>
        <button class="btn btn-secondary btn-sm" data-reject="${esc(item.campaign_id)}">Rechazar</button>
      </div>
    </section>`;
  }).join('');
  show(`
    <h1>Aprobaciones</h1>
    <p class="lede">Cada campaña espera una persona. Se aprueba el texto y la audiencia exactos que se ven aquí. Aprobar no envía nada.</p>
    ${cards || '<section class="crm-panel"><p class="crm-muted">No hay campañas esperando aprobación.</p></section>'}`);
  document.querySelectorAll('[data-approve]').forEach((b) => b.onclick = async () => {
    const id = b.dataset.approve;
    const by = document.querySelector(`[data-by="${id}"]`).value.trim();
    if (await act(`/api/crm/campaigns/${encodeURIComponent(id)}/approve`, { by }, 'Aprobación registrada. Nada se ha enviado.')) renderApprovals();
  });
  document.querySelectorAll('[data-reject]').forEach((b) => b.onclick = async () => {
    const id = b.dataset.reject;
    const by = document.querySelector(`[data-by="${id}"]`).value.trim();
    if (await act(`/api/crm/campaigns/${encodeURIComponent(id)}/reject`, { by, reason: 'Rechazada desde la bandeja' }, 'Campaña rechazada.')) renderApprovals();
  });
}

// ── Message history ──────────────────────────────────────────────────

async function renderMessages() {
  const data = await api('/api/crm/messages');
  const items = data.messages.map((m) => `<div class="crm-msg ${m.direction === 'in' ? 'in' : 'out'}">
    <div class="meta">${esc(m.direction === 'in' ? 'Recibido' : 'Enviado')} · ${esc(MSG_KIND_LABEL[m.kind] || m.kind)} · ${esc(m.phone)} · ${esc(fmtDate(m.created_at))}${m.campaign_name ? ' · ' + esc(m.campaign_name) : ''}</div>
    ${esc(m.body)}</div>`).join('');
  const supp = data.suppressed.map((s) => `<tr><td>${esc(s.phone)}</td><td>${esc(s.reason)}</td><td class="crm-muted">${esc(fmtDate(s.created_at))}</td></tr>`).join('');
  show(`
    <h1>Mensajes y respuestas</h1>
    <p class="lede">Lo que las personas han escrito, y lo que se ha enviado en campañas aprobadas. Un «no recibir más» bloquea el número para todas las campañas.</p>
    <section class="crm-panel">${items || '<p class="crm-muted">Sin mensajes todavía.</p>'}</section>
    <section class="crm-panel flush"><h2 style="padding:12px 16px 0">Números que pidieron no recibir más</h2>
      <table class="crm-table"><thead><tr><th>Teléfono</th><th>Motivo</th><th>Fecha</th></tr></thead>
      <tbody>${supp || '<tr><td colspan="3" class="crm-muted">Ninguno.</td></tr>'}</tbody></table></section>`);
}

// ── Interested prospects ─────────────────────────────────────────────
// Who answered a text showing interest. Interest is not permission to call:
// the "Llamada" column shows only an explicit request.

const TRACKING_LABEL = {
  PENDIENTE_DE_LLAMADA: 'Pendiente de llamada', LLAMADO: 'Llamado', NO_CONTESTA: 'No contesta',
  CITA_AGENDADA: 'Cita agendada', CLIENTE: 'Cliente', NO_INTERESADO: 'No interesado',
};
const LINE_LABEL = { aca: 'ACA', medicare: 'Medicare', unknown: 'Sin definir' };
const CLASS_LABEL = { INTERESADO: 'Interesado', INTERESADO_POR_CONFIRMAR: 'Interés por confirmar' };

async function renderProspects() {
  const data = await api('/api/crm/prospects');
  if (data.pending_migration) {
    show(`<h1>Prospectos interesados</h1>
      <section class="crm-panel"><p>${esc('La tabla de prospectos todavía no existe en esta base. Sellbird la crea al arrancar, tras aplicar la migración v31.')}</p></section>`);
    return;
  }
  const rows = data.prospects.map((p) => `<tr>
    <td>${esc(p.full_name || 'Sin nombre')}</td>
    <td>${esc(p.phone)}</td>
    <td>${esc(LINE_LABEL[p.line] || p.line)}</td>
    <td>${esc(CLASS_LABEL[p.classification] || p.classification)}</td>
    <td>${esc(p.original_message)}</td>
    <td>${esc(fmtDate(p.first_received))}</td>
    <td>${p.call_requested ? 'Pidió que le llamen' : 'Sin petición de llamada'}</td>
    <td><select data-track="${esc(p.id)}">${data.tracking_states.map((s) =>
      `<option value="${esc(s)}"${s === p.tracking_status ? ' selected' : ''}>${esc(TRACKING_LABEL[s] || s)}</option>`).join('')}</select></td>
  </tr>`).join('');
  show(`
    <h1>Prospectos interesados</h1>
    <p class="lede">Personas que han respondido a un SMS mostrando interés. Interés no es permiso para llamar: la columna «Llamada» solo marca lo que la persona ha pedido expresamente. Esta pantalla no envía nada.</p>
    <p><label>Quién cambia el estado <input id="pr-by" value="Ana Ejemplo"></label>
       <button type="button" id="pr-refresh">Revisar respuestas nuevas</button></p>
    <section class="crm-panel flush"><table class="crm-table">
      <thead><tr><th>Nombre</th><th>Teléfono</th><th>Servicio</th><th>Clasificación</th><th>Mensaje recibido</th><th>Fecha de respuesta</th><th>Llamada</th><th>Seguimiento</th></tr></thead>
      <tbody>${rows || '<tr><td colspan="8" class="crm-muted">Ningún prospecto todavía. Revise las respuestas nuevas.</td></tr>'}</tbody>
    </table></section>`);
  document.getElementById('pr-refresh').onclick = async () => {
    const r = await act('/api/crm/prospects/refresh', {}, null);
    if (r) { toast(r.message); renderProspects(); }
  };
  document.querySelectorAll('[data-track]').forEach((sel) => {
    sel.onchange = async () => {
      const by = document.getElementById('pr-by').value.trim();
      const r = await act(`/api/crm/prospects/${encodeURIComponent(sel.dataset.track)}/tracking`,
        { status: sel.value, by }, 'Seguimiento actualizado.');
      if (!r) renderProspects();
    };
  });
}

// ── Tasks and appointments ───────────────────────────────────────────

async function renderTasks() {
  const data = await api('/api/crm/tasks');
  const open = data.tasks.filter((t) => !t.done);
  const done = data.tasks.filter((t) => t.done);
  const row = (t) => `<tr>
    <td>${esc(t.due || 'Sin fecha')}</td><td>${badge(TASK_KIND_LABEL, t.kind)}</td>
    <td><a href="#contacto/${esc(t.consumer_id)}">${esc(t.name || '(sin nombre)')}</a></td>
    <td>${esc(t.text)}</td><td>${esc(LINE_LABEL[t.line] || t.line || '')}</td>
    <td>${t.done ? '<span class="crm-badge ok">hecha</span>' : `<button class="btn btn-sm btn-secondary" data-done="${esc(t.id)}">Marcar hecha</button>`}</td></tr>`;
  show(`
    <h1>Tareas y citas</h1>
    <p class="lede">Lo pendiente con cada persona. Para añadir una, abra su ficha.</p>
    <section class="crm-panel flush"><table class="crm-table">
      <thead><tr><th>Fecha</th><th>Tipo</th><th>Persona</th><th>Descripción</th><th>Línea</th><th></th></tr></thead>
      <tbody>${open.map(row).join('') || '<tr><td colspan="6" class="crm-muted">No hay tareas abiertas.</td></tr>'}</tbody></table></section>
    ${done.length ? `<section class="crm-panel flush"><h2 style="padding:12px 16px 0">Hechas</h2><table class="crm-table"><tbody>${done.map(row).join('')}</tbody></table></section>` : ''}`);
  document.querySelectorAll('[data-done]').forEach((b) => b.onclick = async () => {
    if (await act(`/api/crm/tasks/${encodeURIComponent(b.dataset.done)}/done`, {}, 'Marcada como hecha.')) renderTasks();
  });
}

// ── Router ───────────────────────────────────────────────────────────

// ── Commercial segments and templates ────────────────────────────────

function areaBlock(title, data, note) {
  const row = (label, n) => `<tr><td>${esc(label)}</td><td>${n || 0}</td></tr>`;
  return `<section class="crm-panel"><h2>${esc(title)}</h2>
    ${note ? `<p class="crm-muted">${esc(note)}</p>` : ''}
    <table class="crm-table"><tbody>
      ${row('Total de contactos', data.total)}
      ${row('Pendientes de seguimiento', data.pendientes_seguimiento)}
      ${row('Interesados', data.interesados)}
      ${row('Llamadas solicitadas', data.llamadas_solicitadas)}
      ${row('Renovados o inscritos', data.renovados_o_inscritos)}
      ${row('No interesados', data.no_interesados)}
    </tbody></table></section>`;
}

async function renderCommercial() {
  const c = await api('/api/crm/commercial');
  const areas = await api('/api/crm/comercial-areas');
  const metric = (n, k) => `<div class="crm-metric"><div class="n">${esc(n)}</div><div class="k">${esc(k)}</div></div>`;
  const seg = c.segments || {};
  const table = (obj, map) => Object.entries(obj).sort((a, b) => b[1] - a[1])
    .map(([k, n]) => `<tr><td>${esc(map[k] || k || '(vacío)')}</td><td>${n}</td></tr>`).join('');
  const blocks = Object.entries((c.templates || {}).blocked_segments || {})
    .map(([k, why]) => `<li><strong>${esc(SEGMENT_LABEL[k] || k)}</strong>: ${esc(why)}</li>`).join('');
  show(`
    <h1>Segmentos comerciales</h1>
    <p class="lede">Solo cuenta lo que una persona ha registrado. Nada se envía desde esta pantalla.</p>
    ${c.licensed_states_configured ? '' : '<p class="crm-badge warn">Estados con licencia sin configurar: ningún segmento comercial está habilitado.</p>'}
    <div class="crm-grid">
      ${metric(c.records, 'Registros')}
      ${metric(c.distinct_people, 'Personas distintas')}
      ${metric(c.duplicate_records, 'Registros duplicados (no fusionados)')}
      ${metric(seg.A || 0, 'Segmento A · ACA vigente')}
      ${metric(seg.B || 0, 'Segmento B · Sin seguro')}
      ${metric(seg.C || 0, 'Segmento C · Protección suplementaria')}
      ${metric(seg.SIN_SEGMENTAR || 0, 'Sin segmentar')}
    </div>
    <h2>Panel comercial ACA: nuevos prospectos</h2>
    ${areaBlock('Nuevos prospectos ACA', areas.nuevos_prospectos_aca || {}, 'Solo personas con relación de prospecto y línea ACA registradas. Lo que no está confirmado no entra.')}
    <section class="crm-panel"><h2>Vistas de trabajo</h2>
      <p class="crm-muted">Cada vista necesita un dato registrado por una persona. Lo que no está confirmado no entra.</p>
      <table class="crm-table"><tbody>
        <tr><td>Prospectos ACA</td><td>${(c.work_views || {}).aca_prospectos || 0}</td></tr>
        <tr><td>Personas sin seguro confirmado</td><td>${(c.work_views || {}).sin_seguro_confirmado || 0}</td></tr>
        <tr><td>Interesadas en Medicare</td><td>${(c.work_views || {}).interes_medicare || 0}</td></tr>
        <tr><td>Interesadas en protección complementaria</td><td>${(c.work_views || {}).interes_complementario || 0}</td></tr>
        <tr><td>Interés o llamada pedida (atender primero)</td><td>${(c.work_views || {}).interes_explicito || 0}</td></tr>
        <tr><td>Pendientes de clasificación</td><td>${(c.work_views || {}).sin_clasificar || 0}</td></tr>
      </tbody></table>
      <p><a href="#contactos">Abrir contactos y filtrar por línea, relación o segmento →</a></p>
    </section>
    <div class="crm-cols">
      <section class="crm-panel"><h2>Cobertura registrada</h2>
        <table class="crm-table"><tbody>${table(c.by_coverage || {}, COVERAGE_LABEL)}</tbody></table></section>
      <section class="crm-panel"><h2>Necesidad registrada</h2>
        <table class="crm-table"><tbody>${table(c.by_need || {}, NEED_LABEL)}</tbody></table></section>
    </div>
    <section class="crm-panel"><h2>Plantillas</h2>
      <p>Total: ${(c.templates || {}).total || 0}. ${Object.entries((c.templates || {}).by_status || {}).map(([k, n]) => `${esc(TEMPLATE_STATUS_LABEL[k] || k)}: ${n}`).join(' · ') || 'Ninguna todavía.'}</p>
      <p class="crm-muted">Segmentos bloqueados (ninguna plantilla de estos puede aprobarse):</p>
      <ul>${blocks}</ul>
      <p><a href="#plantillas">Ver la biblioteca de plantillas →</a></p>
    </section>
    <p class="crm-muted">Las cifras de respuesta, citas y conversiones llegarán cuando existan envíos reales aprobados.</p>`);
}

async function renderTemplates() {
  const data = await api('/api/crm/templates');
  const rows = data.templates.map((t) => `<tr>
    <td>${esc(t.name)}</td>
    <td>${esc(SEGMENT_LABEL[t.segment] || t.segment)} · ${esc(t.variant)}</td>
    <td>${esc(TEMPLATE_STATUS_LABEL[t.status] || t.status)}</td>
    <td>${esc(t.approver || '—')}</td>
    <td class="crm-muted">${esc(t.body)}</td></tr>`).join('');
  show(`
    <h1>Plantillas SMS</h1>
    <p class="lede">Textos de cada segmento. Todos empiezan como borradores bloqueados. Aquí solo se leen: no se aprueban ni se envían desde esta pantalla.</p>
    <section class="crm-panel flush"><table class="crm-table">
      <thead><tr><th>Nombre</th><th>Segmento</th><th>Estado</th><th>Responsable</th><th>Texto</th></tr></thead>
      <tbody>${rows || '<tr><td colspan="5" class="crm-muted">No hay plantillas todavía.</td></tr>'}</tbody></table></section>`);
}

// ── Lead nurturing ───────────────────────────────────────────────────

const PROPOSAL_REASON = {
  waiting: 'Todavía no toca el siguiente paso: hay que esperar la pausa mínima entre pasos.',
  paused: 'Secuencia pausada: tres pasos sin respuesta. Una persona debe decidir antes de continuar.',
  stopped: 'Secuencia detenida: la persona pidió no recibir más mensajes.',
  completed: 'Secuencia completada.',
  blocked: 'No se puede proponer: falta un sí de contacto válido o la persona pidió no ser contactada.',
  needs_authorisation: 'El paso 6 requiere una autorización nombrada para este lead.',
  no_approved_content: 'No hay texto aprobado para este paso y segmento.',
};
const NURTURE_STATUS = { active: 'Activa', paused: 'Pausada', completed: 'Completada', stopped: 'Detenida (STOP)' };
const INTEREST_LABEL = {
  NOT_IDENTIFIED: 'Sin identificar', ACA: 'ACA', MEDICARE_ADVANTAGE: 'Medicare Advantage',
  MEDICARE_SUPPLEMENT: 'Medicare Supplement', SUPPLEMENTAL: 'Protección suplementaria', LIFE: 'Vida',
  NO_INTEREST: 'Sin interés', OTHER: 'Otro',
};
const CALL_LABEL = { none: 'Sin llamada', requested: 'Llamada solicitada', scheduled: 'Llamada programada', done: 'Llamada realizada' };
const SIGNAL_LABEL = {
  precio: 'pregunta por precio', informacion_personalizada: 'pide información personal',
  pregunta_si_califica: 'pregunta si califica', interes: 'manifiesta interés', pide_agente: 'pide hablar con un agente',
};

async function renderNurture() {
  const data = await api('/api/crm/nurture');
  const rows = data.tracks.map((t) => `<tr>
    <td>${esc(t.name || '(sin nombre)')}</td>
    <td>${esc(SEGMENT_LABEL[t.segment] || t.segment)}</td>
    <td>Paso ${t.stage} de 6 · ${esc(NURTURE_STATUS[t.status] || t.status)}</td>
    <td>${esc(t.last_step_at ? fmtDate(t.last_step_at) : '—')}</td>
    <td>${esc(t.last_reply_at ? fmtDate(t.last_reply_at) : 'Sin respuesta')}</td>
    <td>${esc(INTEREST_LABEL[t.interest_topic] || t.interest_topic)}</td>
    <td>${esc(CALL_LABEL[t.call_status] || t.call_status)}</td>
    <td>${(t.signals || []).map((x) => `<span class="crm-badge warn">${esc(SIGNAL_LABEL[x] || x)}</span>`).join(' ')}
        <div class="crm-muted">${esc(t.recommendation)}</div></td>
    <td>${t.status === 'active' ? `<button class="btn btn-sm btn-secondary" data-propose="${esc(t.consumer_id)}">Proponer paso</button>` : ''}
        <button class="btn btn-sm btn-secondary" data-reply="${esc(t.consumer_id)}">Registrar respuesta</button></td>
  </tr>`).join('');
  const counts = data.event_counts || {};
  const cnt = (k, label) => `<div class="crm-metric"><div class="n">${counts[k] || 0}</div><div class="k">${esc(label)}</div></div>`;
  show(`
    <h1>Nutrición de leads</h1>
    <p class="lede">Mensajes de valor progresivos. Cada paso lo propone el sistema y lo aprueba una persona. Nada se envía desde esta pantalla.</p>
    <div class="crm-grid">
      ${cnt('enrolled', 'Leads en secuencia')}
      ${cnt('step_approved', 'Pasos aprobados')}
      ${cnt('reply_received', 'Respuestas registradas')}
      ${cnt('call_requested', 'Llamadas solicitadas')}
      ${cnt('call_done', 'Llamadas realizadas')}
      ${cnt('sale_recorded', 'Ventas registradas')}
      ${cnt('sent', 'Enviados (desde el canal de envío)')}
    </div>
    <p class="crm-muted">Entregados y leídos: solo cuando el proveedor lo informe. Para SMS no hay estado «leído».
      Máximo ${data.max_unanswered} pasos sin respuesta; espera mínima ${data.min_gap_days} días.</p>
    <section class="crm-panel flush"><table class="crm-table">
      <thead><tr><th>Lead</th><th>Segmento</th><th>Etapa</th><th>Último paso</th><th>Última respuesta</th>
      <th>Interés</th><th>Llamada</th><th>Sugerencia para el agente</th><th></th></tr></thead>
      <tbody>${rows || '<tr><td colspan="9" class="crm-muted">Ningún lead está en secuencia. Un lead entra solo con un sí guardado y segmento asignado.</td></tr>'}</tbody>
    </table></section>
    <section class="crm-panel" id="nurture-result" hidden></section>`);

  document.querySelectorAll('[data-propose]').forEach((b) => {
    b.onclick = async () => {
      const r = await api(`/api/crm/nurture/${encodeURIComponent(b.dataset.propose)}/propose`, {});
      const box = document.getElementById('nurture-result');
      box.hidden = false;
      if (r.status === 'proposed') {
        box.innerHTML = `<h2>Propuesta de paso ${r.step} · ${esc(r.topic)}</h2>
          <p>${esc(r.text)}</p><p class="crm-muted">Esta propuesta no se envía. Para aprobarla, use «Aprobar paso».</p>
          <button class="btn btn-sm btn-primary" data-approve="${esc(b.dataset.propose)}" data-step="${r.step}">Aprobar paso ${r.step}</button>`;
        box.querySelector('[data-approve]').onclick = () => approveStep(b.dataset.propose, r.step);
      } else {
        box.innerHTML = `<h2>Sin propuesta</h2><p>${esc(PROPOSAL_REASON[r.status] || r.reason || r.message || r.status)}</p>`;
      }
    };
  });
  document.querySelectorAll('[data-reply]').forEach((b) => {
    b.onclick = async () => {
      const text = window.prompt('Texto de la respuesta que recibió (tal como llegó):');
      if (!text) return;
      const by = window.prompt('Nombre de quien registra:');
      if (!by) return;
      await act(`/api/crm/nurture/${encodeURIComponent(b.dataset.reply)}/event`, { kind: 'reply_received', detail: text, by }, 'Respuesta registrada.');
      renderNurture();
    };
  });
}

async function approveStep(consumerId, step) {
  const by = window.prompt('Nombre de la persona que aprueba este paso:');
  if (!by) return;
  if (await act(`/api/crm/nurture/${encodeURIComponent(consumerId)}/approve`, { step, by }, 'Paso aprobado. No se ha enviado nada.')) renderNurture();
}

// ── Leads ACA: the main working view ─────────────────────────────────

const LEAD_QUALITY = { completo: 'Nombre y teléfono', solo_telefono: 'Solo teléfono', solo_nombre: 'Solo nombre', sin_contacto: 'Sin contacto' };
const LEAD_NEED = { confirmar_cobertura: 'Confirmar cobertura', confirmar_interes: 'Confirmar interés',
  confirmar_relacion: 'Confirmar relación', confirmar_estado: 'Confirmar estado' };
const LEAD_CONTACT = { llamada_solicitada: 'Llamada solicitada', interesado: 'Interesado', contactado: 'Contactado', sin_contacto: 'Sin contacto registrado' };
let leadFilter = { quality: '', need: '', contact: '', source_group: '' };
const SOURCE_GROUP = { consolidado: 'Archivo CONSOLIDADO2026 (Hoja1)', clinica: 'Archivos de clínica (51-100, 151-200, 251-289)' };

async function renderLeads() {
  const qs = new URLSearchParams(Object.entries(leadFilter).filter(([, v]) => v)).toString();
  const d = await api(`/api/crm/leads${qs ? '?' + qs : ''}`);
  const c = d.counts || {};
  const ct = c.contact || {}, nd = c.needs || {}, li = c.listos || {}, src = c.source_file || {}, seg = c.segment || {};
  const metric = (n, k) => `<div class="crm-metric"><div class="n">${esc(n || 0)}</div><div class="k">${esc(k)}</div></div>`;
  const opts = (map, value, any) => `<option value="">${any}</option>` +
    Object.entries(map).map(([k, v]) => `<option value="${k}"${value === k ? ' selected' : ''}>${esc(v)}</option>`).join('');
  const bars = (obj, map) => Object.entries(obj).sort((a, b) => b[1] - a[1])
    .map(([k, n]) => `<tr><td>${esc(map[k] || k || '(vacío)')}</td><td>${n}</td></tr>`).join('');
  const rows = (d.leads || []).map((l) => `
    <tr class="click" data-href="#contacto/${esc(l.id)}">
      <td>${esc(l.name || '(sin nombre)')}</td>
      <td>${esc(l.phone || '—')}</td>
      <td>${esc(LEAD_CONTACT[l.contact] || l.contact)}</td>
      <td>${esc(l.source_file || '—')}</td>
      <td>${esc(LEAD_QUALITY[l.quality] || l.quality)}</td>
      <td>${l.needs.map((n) => esc(LEAD_NEED[n] || n)).join(' · ') || '—'}</td>
      <td>${l.possible_duplicate ? 'Sí (no fusionado)' : '—'}</td>
    </tr>`).join('');
  show(`
    <h1>LEADS TRABAJABLES</h1>
    <p class="lede">Personas con nombre y teléfono válido: ${esc(c.total || 0)}. Sin renovaciones ni clientes anteriores. Desde aquí no se envía nada ni se llama.</p>
    <p class="crm-muted">Fuera de esta fase, sin tocar: ${esc(c.fuera_de_esta_fase || 0)} registros (sin teléfono utilizable, rechazados y pruebas).</p>
    <div class="crm-grid">
      ${metric(c.total, 'Leads trabajables')}
      ${metric(c.duplicados_marcados, 'Duplicados marcados (no fusionados)')}
      ${metric(ct.llamada_solicitada, 'Llamadas solicitadas')}
      ${metric(ct.interesado, 'Interesados')}
      ${metric(ct.contactado, 'Contactados')}
      ${metric(ct.sin_contacto, 'Sin contacto registrado')}
    </div>
    <section class="crm-panel"><h2>Dos grupos por archivo de origen</h2>
      <p class="crm-muted">Mismas reglas y prioridades para los dos. El archivo solo indica de dónde viene el dato.</p>
      <table class="crm-table"><thead><tr><th>Grupo</th><th>Leads</th><th>Duplicados marcados</th></tr></thead><tbody>
        ${Object.keys(SOURCE_GROUP).map((g) => `<tr><td>${esc(SOURCE_GROUP[g])}</td><td>${(c.por_grupo || {})[g] || 0}</td><td>${(c.duplicados_por_grupo || {})[g] || 0}</td></tr>`).join('')}
      </tbody></table>
    </section>
    <section class="crm-panel"><h2>Listos para cada etapa</h2>
      <table class="crm-table"><tbody>
        <tr><td>Registro de interés y solicitudes de información</td><td>${li.registro_de_interes || 0}</td></tr>
        <tr><td>SMS (consentimiento documentado por persona)</td><td>${li.sms_con_consentimiento || 0}</td></tr>
        <tr><td>Llamada (consentimiento documentado por persona)</td><td>${li.llamada_con_consentimiento || 0}</td></tr>
      </tbody></table>
      <p class="crm-muted">Un lead solo pasa a SMS o llamada con un consentimiento documentado. Ninguno se asume.</p>
    </section>
    <section class="crm-panel"><h2>Necesitan información adicional</h2>
      <div class="crm-grid">
        ${metric(nd.confirmar_cobertura, 'Cobertura')}
        ${metric(nd.confirmar_interes, 'Interés')}
        ${metric(nd.confirmar_relacion, 'Relación con el negocio')}
        ${metric(nd.confirmar_estado, 'Estado verificado')}
      </div>
    </section>
    <div class="crm-cols">
      <section class="crm-panel"><h2>Por estado de contacto</h2>
        <table class="crm-table"><tbody>${bars(ct, LEAD_CONTACT)}</tbody></table></section>
      <section class="crm-panel"><h2>Por archivo de origen</h2>
        <table class="crm-table"><tbody>${bars(src, {})}</tbody></table></section>
    </div>
    <section class="crm-panel">
      <div class="crm-filters">
        <label>Grupo <select id="lf-group">${opts(SOURCE_GROUP, leadFilter.source_group, 'Todos')}</select></label>
        <label>Falta confirmar <select id="lf-need">${opts(LEAD_NEED, leadFilter.need, 'Cualquiera')}</select></label>
        <label>Situación <select id="lf-contact">${opts(LEAD_CONTACT, leadFilter.contact, 'Todas')}</select></label>
      </div>
      <p class="crm-muted">Mostrando ${d.shown || 0} de ${c.total || 0}. Máximo 300 por pantalla. Orden: llamadas solicitadas, interesados, contactados y después el resto.</p>
    </section>
    <section class="crm-panel flush"><table class="crm-table">
      <thead><tr><th>Nombre</th><th>Teléfono</th><th>Estado</th><th>Archivo de origen</th><th>Calidad</th><th>Falta confirmar</th><th>Duplicado</th></tr></thead>
      <tbody>${rows || '<tr><td colspan="7" class="crm-muted">Ningún lead cumple este filtro.</td></tr>'}</tbody>
    </table></section>`);

  document.getElementById('lf-group').onchange = (e) => { leadFilter.source_group = e.target.value; renderLeads(); };
  document.getElementById('lf-need').onchange = (e) => { leadFilter.need = e.target.value; renderLeads(); };
  document.getElementById('lf-contact').onchange = (e) => { leadFilter.contact = e.target.value; renderLeads(); };
  document.querySelectorAll('tr.click').forEach((tr) => tr.onclick = () => { location.hash = tr.dataset.href.slice(1); });
}

const routes = {
  leads: renderLeads,
  nutricion: renderNurture,
  comercial: renderCommercial,
  plantillas: renderTemplates,
  indicadores: renderIndicators,
  contactos: renderContacts,
  segmentos: renderSegments,
  campanas: renderCampaigns,
  aprobaciones: renderApprovals,
  mensajes: renderMessages,
  prospectos: renderProspects,
  tareas: renderTasks,
};

async function route() {
  const raw = (location.hash || '#leads').slice(1);
  const [name, arg] = raw.split('/');
  setNav(name === 'contacto' ? 'contactos' : name === 'campana' ? 'campanas' : name);
  view().innerHTML = '<p class="crm-muted">Cargando…</p>';
  try {
    if (name === 'contacto' && arg) await renderContact(decodeURIComponent(arg));
    else if (name === 'campana' && arg) await renderCampaign(decodeURIComponent(arg));
    else if (routes[name]) await routes[name]();
    else await renderIndicators();
  } catch (e) {
    show(`<section class="crm-panel"><p>No se pudo cargar esta pantalla: ${esc(e.message)}</p>
      <p class="crm-muted">Si la sesión ha caducado, abra de nuevo el enlace que muestra Sellbird.</p></section>`);
  }
}

window.addEventListener('hashchange', route);
route();
