import './searchable-select.css';

// Set searchable to false for compact custom selects that still need the
// familiar expanding chevron but should not render a search field.
export function makeSearchableSelect(select, { placeholder = 'All collections', searchable = true, portal = false, ariaLabel = '' } = {}) {
  const shell = document.createElement('div'); shell.className = 'searchable-select';
  const trigger = document.createElement('button'); trigger.type = 'button'; trigger.className = 'searchable-select-trigger';
  const popover = document.createElement('div'); popover.className = 'searchable-select-popover'; popover.hidden = true;
  const query = searchable ? document.createElement('input') : null;
  if (query) { query.type = 'search'; query.placeholder = 'Find a collection…'; query.setAttribute('aria-label', 'Find a collection'); }
  const list = document.createElement('div'); list.className = 'searchable-select-list'; list.setAttribute('role', 'listbox');
  popover.append(...(query ? [query] : []), list); select.classList.add('searchable-select-native'); select.tabIndex = -1; select.setAttribute('aria-hidden', 'true'); select.after(shell); shell.append(select, trigger); (portal ? document.body : shell).append(popover);
  trigger.setAttribute('aria-haspopup', 'listbox'); if (ariaLabel) trigger.setAttribute('aria-label', ariaLabel);
  if (portal) popover.classList.add('searchable-select-portal');
  const label = option => option?.textContent || placeholder;
  function updateTrigger() { trigger.textContent = label(select.selectedOptions[0]); trigger.setAttribute('aria-expanded', String(!popover.hidden)); }
  function render() {
    const term = query?.value.trim().toLowerCase() || ''; list.replaceChildren();
    const options = [...select.options].filter(option => !term || option.text.toLowerCase().includes(term));
    for (const option of options) { const row = document.createElement('button'); row.type = 'button'; row.setAttribute('role', 'option'); row.className = 'searchable-select-option'; row.textContent = option.text; row.setAttribute('aria-selected', String(option.value === select.value)); row.addEventListener('click', () => { select.value = option.value; select.dispatchEvent(new Event('change', { bubbles: true })); close(); trigger.focus({ preventScroll: true }); }); list.append(row); }
    if (!options.length) list.textContent = searchable ? 'No collections found.' : 'No options found.';
  }
  function close() { popover.hidden = true; if (query) query.value = ''; updateTrigger(); }
  function position() { if (!portal || popover.hidden) return; const rect = trigger.getBoundingClientRect(); const available = window.innerHeight - rect.bottom - 10; popover.style.left = `${rect.left}px`; popover.style.width = `${rect.width}px`; popover.style.top = `${available < 180 && rect.top > available ? Math.max(4, rect.top - Math.min(250, rect.top - 4)) : rect.bottom + 5}px`; popover.style.maxHeight = `${Math.max(80, available < 180 && rect.top > available ? Math.min(245, rect.top - 8) : available)}px`; }
  function open() { popover.hidden = false; render(); position(); updateTrigger(); if (query) query.focus(); else (list.querySelector('[aria-selected="true"]') || list.querySelector('button'))?.focus({ preventScroll: true }); }
  trigger.addEventListener('click', () => { if (popover.hidden) open(); else close(); });
  trigger.addEventListener('keydown', event => { if (['ArrowDown', 'ArrowUp'].includes(event.key)) { event.preventDefault(); if (popover.hidden) open(); else (list.querySelector('[aria-selected="true"]') || list.querySelector('button'))?.focus(); } });
  popover.addEventListener('keydown', event => { if (event.key === 'Escape') { event.preventDefault(); close(); trigger.focus({ preventScroll: true }); return; } if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key) || event.target === query) return; const options = [...list.querySelectorAll('[role="option"]')]; if (!options.length) return; event.preventDefault(); const index = options.indexOf(document.activeElement); const next = event.key === 'Home' ? 0 : event.key === 'End' ? options.length - 1 : event.key === 'ArrowDown' ? Math.min(options.length - 1, index + 1) : Math.max(0, index - 1); options[next].focus(); });
  query?.addEventListener('input', render); select.addEventListener('change', updateTrigger);
  document.addEventListener('click', event => { if (!shell.contains(event.target) && !popover.contains(event.target)) close(); });
  if (portal) { window.addEventListener('resize', position); window.addEventListener('scroll', position, true); }
  new MutationObserver(() => { updateTrigger(); if (!popover.hidden) render(); }).observe(select, { childList: true, subtree: true });
  updateTrigger(); return { refresh: updateTrigger, close };
}
