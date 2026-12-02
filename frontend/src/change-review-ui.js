import { matchesReview, canVerify, displayValue, propertyLabel as friendlyPropertyLabel, propertyValue, createVerificationAction } from './change-review.js';
import { makeSearchableSelect } from './searchable-select.js';
import { mappingDisplayName } from './mapping-presentation.js';
import { roomCompatibility } from './room-resolution.js';

export function setupChangeReview({ capability, load, loadUnmapped = async () => [], verify, reloadSources, onRecords = () => {}, onManage = () => {}, resolutionCapability = async () => ({}), unlink, remap, candidates = () => ({ assets: [], elements: [] }) }) {
  const panel = document.querySelector('.review-panel');
  const normalContent = panel.querySelector('.review-content');
  const normalActions = panel.querySelector('.actions');
  const heading = panel.querySelector('h2');
  const kicker = panel.querySelector('.panel-kicker');
  const modeLabel = document.getElementById('mode-label');
  const mappingView = document.getElementById('mapping-review-view');
  const changeView = document.getElementById('change-review-view');
  const count = document.getElementById('change-review-count');
  const exitNotice = document.createElement('p'); exitNotice.setAttribute('role', 'status'); exitNotice.className = 'message'; exitNotice.hidden = true; panel.insertBefore(exitNotice, normalActions);
  const root = document.createElement('section'); root.className = 'change-review'; root.hidden = true; root.setAttribute('aria-label', 'Change review'); root.tabIndex = 0;
  root.innerHTML = `<div class="change-review-toolbar"><label><span class="sr-only">Filter changes</span><select data-filter aria-label="Filter detected changes"><option value="all">All changes</option><option value="modified">Modified properties</option><option value="deleted">Deleted assets</option><option value="unavailable">Data unavailable</option></select></label><label><span class="sr-only">Search assets</span><input type="search" data-search placeholder="Search assets..." /></label></div><p data-notice role="status" aria-live="polite"></p><div data-list class="change-review-list"></div><div data-detail class="change-review-detail"></div>`;
  panel.insertBefore(root, normalContent);
  const reviewBody = document.createElement('div'); reviewBody.className = 'change-review-body'; root.append(reviewBody);
  for (const child of [root.querySelector('[data-notice]'), root.querySelector('[data-list]'), root.querySelector('[data-detail]')]) reviewBody.append(child);
  const list = root.querySelector('[data-list]'), detail = root.querySelector('[data-detail]'), notice = root.querySelector('[data-notice]');
  const filter = root.querySelector('[data-filter]'), search = root.querySelector('[data-search]');
  const filterDropdown = makeSearchableSelect(filter, { searchable: false, portal: true, ariaLabel: 'Filter detected changes' });
  let rows = [], unmappedRows = [], warnings = [], sourceWarning = '', access = { can_read: false, can_verify: false }, resolutionAccess = {}, selected = null, active = false, loading = false, busy = false, error = '', feedback = '', loadVersion = 0, navigationVersion = 0, pendingOperation = null, currentLoad = null, countKnown = false;
  const key = row => `${row.model_key}\u0000${row.ifc_global_id}`;
  const node = (tag, value, className) => { const el = document.createElement(tag); if (value != null) el.textContent = value; if (className) el.className = className; return el; };
  const label = status => ({ VERIFIED: 'Verified', CONFIRMED: 'Confirmed', UNABLE_TO_VERIFY: 'Data unavailable', PENDING_VERIFICATION: 'Awaiting review', BASELINE_REQUIRED: 'Initial review required', IFC_DELETED: 'IFC element deleted', ITEMIT_DELETED: 'itemit asset deleted', BOTH_DELETED: 'Both sources deleted' }[status] || 'Review required');
  const propertyLabel = (field, source) => { const cell = node('th'); cell.append(node('span', friendlyPropertyLabel(field)), node('span', source === 'ifc' ? 'IFC' : 'ItemIT', 'review-property-source')); return cell; };
  function toggleRecord(recordKey) {
    const scrollTop = reviewBody.scrollTop;
    selected = selected === recordKey ? null : recordKey;
    feedback = '';
    render();
    reviewBody.scrollTop = scrollTop;
  }
  const room = model => ({ black: 'Black Room', white: 'White Room', foyer: 'Foyer', research: 'Research Room', building: 'Building Overview' }[model] || model || '');
  const date = value => { const parsed = new Date(value); return value && !Number.isNaN(parsed.getTime()) ? parsed.toLocaleString() : ''; };
  function render() {
    root.hidden = !active; normalContent.hidden = active; normalActions.hidden = active;
    if (!active) filterDropdown.close();
    heading.textContent = active ? 'Change Review' : 'Mapping review'; kicker.hidden = active; kicker.textContent = 'Pair'; modeLabel.hidden = active;
    mappingView.classList.toggle('active', !active); changeView.classList.toggle('active', active);
    mappingView.setAttribute('aria-pressed', String(!active)); changeView.setAttribute('aria-pressed', String(active));
    count.textContent = countKnown ? `(${rows.length + unmappedRows.length})` : '(—)';
    detail.remove(); list.replaceChildren(); detail.replaceChildren();
    const visible = rows.filter(row => matchesReview(row, filter.value, search.value));
    const visibleUnmapped = unmappedRows.filter(row => ['all', 'modified'].includes(filter.value) && [row.source_name, row.model_key, row.source_identity].join(' ').toLowerCase().includes(search.value.trim().toLowerCase()));
    const warningOnly = warnings.filter(row => !rows.some(item => key(item) === key(row)));
    const visibleWarnings = warningOnly.filter(row => ['all', 'unavailable'].includes(filter.value) && matchesReview(row, 'unavailable', search.value));
    const total = rows.length + unmappedRows.length;
    const filtered = filter.value !== 'all' || search.value.trim();
    const countText = `${total} ${total === 1 ? 'change' : 'changes'} to review`;
    notice.textContent = loading ? 'Loading pending reviews…' : error || feedback || (!access.can_read ? 'Change review is disabled or not authorized.' : total ? `${filtered ? `${visible.length + visibleUnmapped.length} ${visible.length + visibleUnmapped.length === 1 ? 'change' : 'changes'} shown · ` : ''}${countText}` : sourceWarning);
    if (!active || loading || error || !access.can_read) return;
    if (sourceWarning && total) list.append(node('p', sourceWarning, 'change-review-warning'));
    for (const row of visibleWarnings) { const warning = node('p', null, 'change-review-warning'); warning.append(document.createTextNode(`Data unavailable for ${mappingDisplayName(row, null, null)}. This does not mean the asset was deleted. `)); const manage = node('button', 'View mapping', 'secondary'); manage.type = 'button'; manage.addEventListener('click', () => { showMapping(); onManage(row); }); warning.append(manage); list.append(warning); }
    if (!sourceWarning && !warnings.length && !rows.length && !unmappedRows.length) { const empty = node('div', null, 'change-review-empty'); empty.append(node('span', '✓', 'change-review-empty-icon'), node('strong', "You're up to date"), node('p', 'No changes require review at the moment.')); list.append(empty); }
    let selectedCard = null;
    if (visible.length) list.append(node('h3', 'Mapped assets'));
    for (const row of visible) {
      const card = node('article', null, 'change-review-card'); const button = node('button', null, 'change-review-row'); button.type = 'button'; button.setAttribute('aria-expanded', String(selected === key(row))); button.setAttribute('aria-pressed', String(selected === key(row)));
      const name = mappingDisplayName(row, { name: row.itemit_name || row.detected_sources?.itemit?.name || row.verified_snapshots?.itemit?.name }, { name: row.ifc_name || row.detected_sources?.ifc?.ifc_name || row.verified_snapshots?.ifc?.ifc_name });
      const modified = (row.detected_changes || []).filter(change => change.type === 'MODIFIED').length;
      button.append(node('strong', name), node('span', `${room(row.model_key)} · ${row.room_issue === 'mismatch' ? 'Room mismatch' : row.room_issue === 'unknown' ? 'Location unavailable' : label(row.verification_status)}`), node('span', `${modified} modified ${modified === 1 ? 'property' : 'properties'}`), node('span', `Detected: ${date(row.detected_at) || 'Not available'}`));
      button.addEventListener('click', () => toggleRecord(key(row))); card.append(button); list.append(card); if (selected === key(row)) selectedCard = card;
    }
    if (!visible.length && !visibleUnmapped.length && !visibleWarnings.length && (total || warningOnly.length) && filtered) list.append(node('p', 'No matching changes. Try another filter.'));
    if (visibleUnmapped.length) list.append(node('h3', 'Unmapped assets'));
    for (const row of visibleUnmapped) {
      const rowKey = `unmapped\u0000${row.source_category}\u0000${row.model_key || ''}\u0000${row.source_identity}`;
      const card = node('article', null, 'change-review-card'); const button = node('button', null, 'change-review-row'); button.type = 'button'; button.setAttribute('aria-expanded', String(selected === rowKey)); button.setAttribute('aria-pressed', String(selected === rowKey));
      const modified = Object.keys(row.changed_fields || {}).length;
      button.append(node('strong', row.source_name || row.source_identity), node('span', row.source_category === 'ifc' ? 'IFC' : 'itemit'), node('span', `${modified} modified ${modified === 1 ? 'property' : 'properties'}`), node('span', `Detected: ${date(row.detected_at) || 'Not available'}`));
      button.addEventListener('click', () => toggleRecord(rowKey)); card.append(button); list.append(card); if (selected === rowKey) selectedCard = card;
    }
    if (!selectedCard) return;
    selectedCard.append(detail);
    const unmapped = unmappedRows.find(item => `unmapped\u0000${item.source_category}\u0000${item.model_key || ''}\u0000${item.source_identity}` === selected);
    if (unmapped) {
      detail.append(node('p', 'Informational only. No verification or mapping action is required.', 'change-review-warning'));
      const table = node('table', null, 'change-review-table'); const head = node('thead'); const header = node('tr');
      for (const title of ['Source / field', 'Previous', 'Latest']) header.append(node('th', title)); head.append(header); table.append(head); const body = node('tbody');
      for (const [field, change] of Object.entries(unmapped.changed_fields || {})) { const tr = node('tr'); tr.append(propertyLabel(field, unmapped.source_category), node('td', propertyValue(field, change.previous)), node('td', propertyValue(field, change.latest))); body.append(tr); }
      table.append(body); detail.append(table); return;
    }
    const row = rows.find(item => key(item) === selected); if (!row) return;
    const state = row.verification_status || 'BASELINE_REQUIRED';
    const roomState = row.room_issue || roomCompatibility(row.model_key, row.detected_sources?.itemit?.current_location);
    if (!state.includes('DELETED')) {
      const note = roomState === 'same' ? 'Current itemit location is in the same room.' : roomState === 'mismatch' ? 'The itemit asset is now in a different room. Manage this mapping before verification.' : 'The itemit room is unknown or unavailable. Resolve its location before verification.';
      detail.append(node('p', note, 'change-review-warning'));
      if (roomState !== 'same') { const manage = node('button', 'Manage mapping', 'secondary'); manage.type = 'button'; manage.addEventListener('click', () => { showMapping(); onManage(row); }); detail.append(manage); }
    }
    if (state === 'BASELINE_REQUIRED') detail.append(node('p', 'Historical source information is unavailable. Review current values before explicitly establishing a baseline.', 'change-review-warning'));
    if (state.includes('DELETED')) detail.append(node('p', 'A source is confirmed missing. The existing relationship stays intact until you explicitly resolve it.', 'change-review-warning'));
    if (state.includes('DELETED')) { const manage = node('button', 'Manage mapping', 'secondary'); manage.type = 'button'; manage.addEventListener('click', () => { showMapping(); onManage(row); }); detail.append(manage); }
    if (row.unavailable_sources?.length) detail.append(node('p', `Unable to retrieve: ${displayValue(row.unavailable_sources)}. This is not evidence of deletion.`, 'change-review-warning'));
    else if (state === 'UNABLE_TO_VERIFY') detail.append(node('p', 'Source information is unavailable. This is not evidence of deletion.', 'change-review-warning'));
    if ((row.restored_sources || []).length) detail.append(node('p', `Restored source: ${displayValue(row.restored_sources)}. Review and verify it manually.`, 'change-review-warning'));
    else if ((row.detected_changes || []).some(change => change.type === 'RESTORED')) detail.append(node('p', 'A source has been restored. Review and verify it manually.', 'change-review-warning'));
    const changes = row.detected_changes || [];
    if (changes.length) {
      const table = node('table', null, 'change-review-table'); const head = node('thead'); const header = node('tr');
      for (const title of ['Source / field', 'Last verified', 'Latest detected']) header.append(node('th', title)); head.append(header); table.append(head);
      const body = node('tbody');
      for (const change of changes) { const tr = node('tr'); tr.append(propertyLabel(change.field || change.type, change.source), node('td', propertyValue(change.field, change.previous)), node('td', propertyValue(change.field, change.latest))); body.append(tr); }
      table.append(body); detail.append(table);
    } else if (state === 'BASELINE_REQUIRED') {
      for (const source of ['ifc', 'itemit']) {
        const section = node('section', null, 'change-review-snapshot'); section.append(node('h4', `${source.toUpperCase()} source`));
        const table = node('table', null, 'change-review-table');
        const previous = row.verified_snapshots?.[source] || {}; const latest = row.detected_sources?.[source] || {};
        const fields = [...new Set([...Object.keys(previous), ...Object.keys(latest)])];
        if (!fields.length) section.append(node('p', 'No source information available.'));
        for (const field of fields) { const tr = node('tr'); tr.append(node('th', field.replaceAll('_', ' ')), node('td', displayValue(previous[field])), node('td', displayValue(latest[field]))); table.append(tr); }
        section.append(table); detail.append(section);
      }
    }
    const technical = node('details', null, 'mapping-details'); technical.append(node('summary', 'Mapping details'));
    const info = node('dl', null, 'change-review-info');
    for (const [name, value, copy] of [['IFC element name', row.detected_sources?.ifc?.ifc_name ?? row.verified_snapshots?.ifc?.ifc_name], ['itemit asset name', row.detected_sources?.itemit?.name ?? row.verified_snapshots?.itemit?.name], ['Mapping status', label(row.mapping_status || 'CONFIRMED')], ['Last verified', date(row.last_verified_at)], ['IFC GlobalId', row.ifc_global_id, true], ['itemit UUID', row.itemit_item_id, true]]) {
      const field = node('dd', displayValue(value));
      if (copy && value) { const button = node('button', '⧉', 'copy-id'); button.type = 'button'; button.setAttribute('aria-label', `Copy ${name}`); button.addEventListener('click', async () => { try { await navigator.clipboard.writeText(String(value)); button.setAttribute('aria-label', `${name} copied`); } catch { button.setAttribute('aria-label', `Unable to copy ${name}`); } }); field.append(button); }
      info.append(node('dt', name), field);
    }
    technical.append(info); detail.append(technical);
    const actions = node('div', null, 'change-review-actions');
    const later = node('button', 'Review later', 'secondary'); later.type = 'button'; later.disabled = busy; later.addEventListener('click', () => { const scrollTop = reviewBody.scrollTop; selected = null; feedback = 'Review saved for later.'; render(); reviewBody.scrollTop = scrollTop; }); actions.append(later);
    const submit = node('button', state === 'BASELINE_REQUIRED' ? 'Verify baseline' : 'Verify changes'); submit.type = 'button'; submit.disabled = busy || !canVerify(row, access) || roomState !== 'same';
    submit.addEventListener('click', async () => {
      if (busy || !canVerify(row, access)) return;
      busy = true; render();
      try {
        const result = await submitAction(row);
        if (result.status === 'verified') {
          selected = null; feedback = 'Verification saved. The mapping relationship is unchanged.';
          try { await reloadSources(); } catch { feedback += ' Source lists could not be reloaded.'; }
          if (!error && access.can_read && rows.length + unmappedRows.length === 0) { active = false; exitNotice.textContent = feedback; exitNotice.hidden = false; feedback = ''; }
        }
        if (result.status === 'stale') feedback = 'The source changed after this review opened. Review the updated values and confirm again.';
      } catch (cause) { feedback = `Verification failed: ${cause.message}`; }
      finally { busy = false; render(); }
    }); actions.append(submit); detail.append(actions);
    if (!access.can_verify) detail.append(node('p', 'Verification is not authorized for this session.'));
    if (['ITEMIT_DELETED', 'IFC_DELETED', 'BOTH_DELETED'].includes(state) && !row.unavailable_sources?.length && (resolutionAccess.can_unlink || resolutionAccess.can_remap)) {
      const box = node('section', null, 'change-review-snapshot'); box.append(node('h4', 'Manual resolution'));
      const reasonLabel = node('label', 'Resolution reason'); const reason = node('textarea'); reason.required = true; reason.maxLength = 2000; reasonLabel.append(reason); box.append(reasonLabel);
      const choice = node('select'); const blank = node('option', 'Choose a replacement'); blank.value = ''; choice.append(blank);
      const choices = candidates(row);
      const options = state === 'ITEMIT_DELETED' ? choices.assets.map(asset => ({ value: asset.id, label: `${asset.name || asset.id} · ${asset.id}`, name: asset.name || '', item: asset })) : state === 'IFC_DELETED' ? choices.elements.map(element => ({ value: JSON.stringify([element.identity.modelKey, element.identity.globalId]), label: `${element.identity.modelKey} · ${element.name || element.identity.globalId}`, name: element.name || '', element })) : [];
      for (const option of options) { const el = node('option', option.label); el.value = option.value; choice.append(el); }
      const policy = node('select'); for (const [value, title] of [['', 'Choose display-name handling'], ['retain', 'Retain custom display name'], ['regenerate', 'Generate a new display name']]) { const option = node('option', title); option.value = value; policy.append(option); }
      const preview = node('p', 'Select a replacement to preview the proposed name.');
      const remapFields = node('div'); remapFields.hidden = true;
      if (state !== 'BOTH_DELETED' && resolutionAccess.can_remap) {
        if (state === 'IFC_DELETED') {
          const modelLabel = node('label', 'Replacement model'); const modelFilter = node('select');
          const allModels = node('option', 'All room models'); allModels.value = ''; modelFilter.append(allModels);
          for (const model of [...new Set(options.map(option => option.element.identity.modelKey))]) { const item = node('option', model); item.value = model; modelFilter.append(item); }
          modelFilter.addEventListener('change', () => {
            choice.replaceChildren(blank);
            for (const option of options.filter(item => !modelFilter.value || item.element.identity.modelKey === modelFilter.value)) { const item = node('option', option.label); item.value = option.value; choice.append(item); }
            preview.textContent = 'Select a replacement to preview the proposed name.';
          });
          modelLabel.append(modelFilter); remapFields.append(modelLabel);
        }
        const replacementLabel = node('label', state === 'ITEMIT_DELETED' ? 'Replacement itemit asset' : 'Replacement IFC element'); replacementLabel.append(choice); remapFields.append(replacementLabel);
        if (row.display_name_source === 'CUSTOM') { const nameLabel = node('label', 'Custom display name'); nameLabel.append(policy); remapFields.append(nameLabel); }
        remapFields.append(preview);
        const updatePreview = () => {
          const selectedOption = options.find(option => option.value === choice.value);
          if (!selectedOption) { preview.textContent = 'Select a replacement to preview the proposed name.'; return; }
          const names = state === 'ITEMIT_DELETED' ? [row.detected_sources?.ifc?.ifc_name || '', selectedOption.name] : [selectedOption.name, row.detected_sources?.itemit?.name || ''];
          const valid = names.filter(name => name.trim()); const generated = valid.length === 2 ? (valid[0].length <= valid[1].length ? valid[0] : valid[1]) : valid[0] || 'Unnamed mapped asset';
          preview.textContent = `Proposed display name: ${row.display_name_source === 'CUSTOM' && policy.value === 'retain' ? row.display_name : generated}`;
        };
        choice.addEventListener('change', updatePreview); policy.addEventListener('change', updatePreview);
      }
      async function perform(action) {
        if (busy) return;
        const why = reason.value; if (!why.trim()) { feedback = 'A resolution reason is required.'; notice.textContent = feedback; reason.focus(); return; }
        const chosen = options.find(option => option.value === choice.value);
        if (action === 'REMAP' && (!chosen || (row.display_name_source === 'CUSTOM' && !policy.value))) { notice.textContent = 'Select a replacement and display-name handling.'; return; }
        const payload = { model_key: row.model_key, ifc_global_id: row.ifc_global_id, source_revision: row.source_revision, expected_version: row.verification_version || 0, expected_lifecycle: row.mapping_lifecycle_id, reason: why };
        if (action === 'REMAP') {
          if (state === 'ITEMIT_DELETED') payload.replacement_itemit_item_id = chosen.value;
          else { payload.replacement_model_key = chosen.element.identity.modelKey; payload.replacement_ifc_global_id = chosen.element.identity.globalId; }
          if (row.display_name_source === 'CUSTOM') payload.display_name_policy = policy.value;
        }
        const description = `${row.model_key}:${row.ifc_global_id} ↔ ${row.itemit_item_id}`;
        if (!window.confirm(`${action === 'UNLINK' ? 'Unlink' : 'Remap'} ${description}?\n${chosen && action === 'REMAP' ? `Replacement: ${chosen.label}\n${preview.textContent}\n` : ''}Reason: ${why}\nThe original mapping will be archived and ${action === 'UNLINK' ? 'the active relationship removed' : 'a new confirmed relationship created'}.`)) return;
        const signature = JSON.stringify({ action, payload });
        if (!pendingOperation || pendingOperation.signature !== signature) pendingOperation = { signature, id: crypto.randomUUID().replaceAll('-', '') };
        payload.operation_id = pendingOperation.id; busy = true; render();
        try {
          await (action === 'UNLINK' ? unlink(payload) : remap(payload));
          pendingOperation = null; selected = null; await reload(); feedback = action === 'UNLINK' ? 'Mapping unlinked and archived.' : 'Mapping replaced and archived.';
          try { await reloadSources(); } catch { feedback += ' Source lists could not be reloaded.'; }
          if (!error && access.can_read && rows.length + unmappedRows.length === 0) { active = false; exitNotice.textContent = feedback; exitNotice.hidden = false; feedback = ''; }
        } catch (cause) {
          if (cause.status === 409) { pendingOperation = null; await reload(); feedback = 'The mapping or sources changed. Refresh data, review the latest information, and confirm again.'; }
          else feedback = `Resolution failed: ${cause.message}`;
        } finally { busy = false; render(); }
      }
      const resolutionButtons = node('div', null, 'change-review-actions');
      const unlinkButton = node('button', 'Unlink mapping', 'secondary'); unlinkButton.type = 'button'; unlinkButton.disabled = busy || !resolutionAccess.can_unlink || !row.source_revision || !row.mapping_lifecycle_id; unlinkButton.addEventListener('click', () => void perform('UNLINK')); resolutionButtons.append(unlinkButton);
      if (state !== 'BOTH_DELETED' && resolutionAccess.can_remap) {
        const button = node('button', state === 'ITEMIT_DELETED' ? 'Remap asset' : 'Remap IFC element', 'secondary');
        button.type = 'button'; button.disabled = busy || !row.source_revision || !row.mapping_lifecycle_id; button.setAttribute('aria-expanded', 'false');
        button.addEventListener('click', () => { remapFields.hidden = !remapFields.hidden; button.setAttribute('aria-expanded', String(!remapFields.hidden)); });
        const confirmRemap = node('button', 'Confirm remap'); confirmRemap.type = 'button'; confirmRemap.disabled = button.disabled; confirmRemap.addEventListener('click', () => void perform('REMAP'));
        const confirmActions = node('div', null, 'change-review-actions'); confirmActions.append(confirmRemap);
        remapFields.append(confirmActions); resolutionButtons.append(button);
      }
      box.append(resolutionButtons, remapFields); detail.append(box);
    }
  }
  function reload() {
    const version = ++loadVersion;
    loading = true; error = ''; render();
    const request = (async () => { try {
      const nextAccess = await capability();
      const nextResolutionAccess = nextAccess.can_read ? await resolutionCapability().catch(() => ({})) : {};
      const [result, unmapped] = nextAccess.can_read ? await Promise.all([load(), loadUnmapped()]) : [[], []];
      if (version !== loadVersion) return;
      access = nextAccess;
      resolutionAccess = nextResolutionAccess;
      if (!access.can_read) { countKnown = false; error = 'Change review is disabled or not authorized.'; }
      else { if (!Array.isArray(result) || !Array.isArray(unmapped)) throw new Error('Invalid review response'); const allRows = [...new Map(result.map(row => [key(row), row])).values()]; warnings = allRows.filter(row => row.unavailable_sources?.length); rows = allRows.filter(row => row.room_issue || ['PENDING_VERIFICATION', 'IFC_DELETED', 'ITEMIT_DELETED', 'BOTH_DELETED', 'UNABLE_TO_VERIFY'].includes(row.verification_status)); unmappedRows = [...new Map(unmapped.map(row => [`${row.source_category}\u0000${row.model_key || ''}\u0000${row.source_identity}`, row])).values()]; countKnown = true; if (selected && !rows.some(row => key(row) === selected) && !unmappedRows.some(row => `unmapped\u0000${row.source_category}\u0000${row.model_key || ''}\u0000${row.source_identity}` === selected)) selected = null; onRecords(allRows); }
    } catch (cause) { if (version === loadVersion) { countKnown = false; error = cause.status === 403 ? 'Change review is not authorized.' : `Unable to load pending reviews: ${cause.message}`; } }
    finally { if (version === loadVersion) { loading = false; render(); } }
    })();
    currentLoad = request;
    return request;
  }
  const submitAction = createVerificationAction({ verify, confirm: text => window.confirm(text), reload });
  function showMapping() { navigationVersion++; active = false; feedback = ''; render(); }
  mappingView.addEventListener('click', showMapping);
  changeView.addEventListener('click', () => { navigationVersion++; active = true; exitNotice.hidden = true; render(); void reload(); });
  filter.addEventListener('change', render); search.addEventListener('input', render);
  void reload();
  return { reload, setSourceWarning(value) { sourceWarning = value || ''; render(); }, navigationVersion: () => navigationVersion, async refreshCompleted(startVersion = navigationVersion) { let pending = reload(); do { await pending; if (pending === currentLoad) break; pending = currentLoad; } while (pending); if (error || !access.can_read || startVersion !== navigationVersion) return; active = rows.length + unmappedRows.length > 0; if (active) exitNotice.hidden = true; render(); } };
}
