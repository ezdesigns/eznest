'use strict';
const NS = 'http://www.w3.org/2000/svg';
const $ = id => document.getElementById(id);
const PREF = 'eznest-placeholders';
const PIECE_CAP = 5000;
let token = '';
let localSave = false;
let choosingSaveLocation = false;
function browserSaveAvailable() { return window.isSecureContext && typeof window.showSaveFilePicker === 'function'; }
let folderView = null;
let browsingFolders = false;
let kits = [];
let stickers = [];
let stickerMixes = [], stickerMixBusy = false;
let loadedStickerMix = null;
let fillPanelOpened = false;
let fileSerial = 0;
let current = null;
let busy = false;
let importing = false;
let saving = false;
let activeSheet = 0;
let ignoreFileChange = false;
let blockReason = '';
let pendingRenest = false;
let leaving = false;
let nestTimer = 0;
let illustratorHandoff = null;
let illustratorLoading = false;
let materialProfiles = {};
let shopInventory = {materials: [], reservations: []};
let inventoryReady = false;
let inventoryBusy = false;
let inventoryGen = 0; // bumped on every inventory change so an older poll answer is ignored
let presetEditor = null;
let activeMaterial = '';
let draftRevision = null, draftEnabled = false, draftDirty = false, draftPending = null, draftError = null;
const draftAssets = new Set();
const DRAFT_FIELDS = ['material','unit','preset-name','roll','width','nest-width','mark-margin','gap','margin','rotations','sheet','print-layout','roll-length','roll-cost','available-length','low-stock','auto-bleed','bleed','cost','sets','nesting-effort','generic-cut','thru-name','kiss-name','cut-preset','draw-marks','sticker-mix-limit','sticker-mix-skip','sticker-mix-material'];

function draftNotice(message, error = false) {
  $('draft-status').hidden = !message;
  $('draft-message').textContent = message;
  $('draft-status').classList.toggle('error', error);
  $('draft-retry').hidden = !error || draftError?.code === 'draft_conflict';
}

function draftSnapshot(entries = [...kits, ...stickers], fields = {}, handoff = illustratorHandoff) {
  return {
    entries: entries.map(entry => ({id:entry.id, name:entry.name, sourceFile:entry.sourceFile || entry.name,
      revision:entry.revision, role:entry.role, sets:entry.sets, selected:entry.selected !== false, unresolved:!!entry.unresolved,
      raw:JSON.stringify(entry.data)})),
    fields: {...Object.fromEntries(DRAFT_FIELDS.map(id => [id, $(id).type === 'checkbox' ? $(id).checked : $(id).value])), ...fields},
    illustrator: handoff ? {id:handoff.id, documentId:handoff.documentId} : null
  };
}

async function persistDraft(snapshot) {
  if (!draftEnabled) throw Error('Refresh to load your saved job before making changes.');
  const entries = [], assets = {};
  for (const item of snapshot.entries) {
    const {raw, ...entry} = item;
    const dataKey = await sha256(new TextEncoder().encode(raw));
    if (!draftAssets.has(dataKey)) assets[dataKey] = raw;
    entries.push({...entry, dataKey});
  }
  // Several large files must not become one oversized metadata request.
  // Staging artwork never replaces the old job; only the final commit does.
  if (new Blob([JSON.stringify(assets)]).size > 24_000_000) {
    for (const [dataKey, raw] of Object.entries(assets)) {
      await api('/api/work/draft/artwork', {revision:draftRevision, dataKey, raw, role:entries.find(entry => entry.dataKey === dataKey).role});
      draftAssets.add(dataKey);
      delete assets[dataKey];
    }
  }
  const saved = await api('/api/work/draft', {revision:draftRevision, entries, fields:snapshot.fields, illustrator:snapshot.illustrator, assets});
  draftRevision = saved.revision;
  entries.forEach(entry => draftAssets.add(entry.dataKey));
}

function queueDraftSave() {
  if (!draftEnabled || !kits.length || current?.result || busy || importing || leaving || presetEditor) return;
  draftDirty = true;
  drainDraft();
}

function drainDraft() {
  if (draftError?.code === 'draft_conflict' || draftPending) return;
  draftError = null;
  draftNotice('Saving…');
  draftPending = (async () => {
    try {
      while (draftDirty) {
        draftDirty = false;
        await persistDraft(draftSnapshot());
      }
      draftNotice('Saved · You can come back later');
    } catch (error) {
      draftError = error;
      draftNotice(error.code === 'draft_conflict' ? error.message : 'Changes not saved. Keep this tab open and retry.', true);
    } finally { draftPending = null; }
  })();
}

async function flushDraft() {
  if (draftPending) await draftPending;
  if (draftError) throw draftError;
  if (draftDirty) { drainDraft(); if (draftPending) await draftPending; }
  if (draftError) throw draftError;
}

function restoreDraft(record) {
  const draft = record.draft;
  const entries = draft.entries.map(entry => ({...entry, data:record.assets[entry.dataKey], origin:'files', selected:entry.selected !== false, status:'ready', materialId:'web-roll'}));
  kits = entries.filter(entry => entry.role === 'required');
  stickers = entries.filter(entry => entry.role === 'fill');
  for (const entry of draft.entries) draftAssets.add(entry.dataKey);
  fileSerial = Math.max(entries.length, ...entries.map(entry => Number(entry.id.match(/^web-[^-]+-(\d+)/)?.[1] || 0) + 1));
  for (const [id, value] of Object.entries(draft.fields)) {
    if (!DRAFT_FIELDS.includes(id)) continue;
    if ($(id).type === 'checkbox') $(id).checked = value === true;
    else $(id).value = value;
  }
  $('unit').dataset.current = $('unit').value;
  for (const node of document.querySelectorAll('span[data-unit]')) node.textContent = $('unit').value;
  setNestingEffort(draft.fields['nesting-effort']);
  activeMaterial = $('material').value;
  illustratorHandoff = draft.illustrator;
  current = null;
  renderMaterialButtons(); renderFiles(); renderStickers(); showWidth();
  showScreen('configure'); renderActions();
  draftNotice('Saved · You can come back later');
  status('Your job is ready. Click Start nesting.');
}
// OUTPUT browser approval stays closed until its receiving endpoint is available.
// EZ39-9: OUTPUT has no stock-summary receiving endpoint yet; keep sharing off until it ships.
const STOCK_SHARE_ENDPOINT_READY = false;
const MATERIAL_FIELDS = ['preset-name', 'roll', 'width', 'mark-margin', 'gap', 'margin', 'rotations', 'unit', 'sheet', 'print-layout', 'roll-length', 'roll-cost', 'available-length', 'low-stock', 'auto-bleed', 'bleed', 'cost'];

function status(message, failed) {
  const el = $('status');
  el.textContent = message || '';
  el.classList.toggle('error', !!failed);
  if (importing && !failed) $('import-detail').textContent = message || 'Preparing artwork and cut lines…';
}

function prefs() {
  try { return JSON.parse(localStorage.getItem(PREF) || '{}'); }
  catch { return {}; }
}

function savePrefs(patch) {
  try { localStorage.setItem(PREF, JSON.stringify({...prefs(), ...patch})); return true; }
  catch { status('This browser could not save your preferences. Check its storage settings.', true); return false; }
}

// Explain effects beside the controls, without adding instructions to the job flow.
function installSettingsHelp() {
  const help = {
    'nesting-effort': ['Nesting effort', 'Quick finds a layout sooner. Best fit spends longer trying arrangements and may use less material. These are search budgets; preparation and checking take extra time. Your artwork, bleed, spacing and allowed turns stay the same. Try tighter fit keeps your best valid result.'],
    'cut-preset': ['Printer cut names', 'Use the exact spot names your RIP recognizes as cuts. An unrecognized line may print as ink.'],
    'thru-name': ['Through-cut default', 'Use the name your RIP expects for through cuts. This does not set blade depth. Existing PDF and AI spot names and colors are preserved when you choose Keep original names.'],
    'kiss-name': ['Kiss-cut default', 'Use the name your RIP expects for kiss cuts. This does not set blade depth. Existing PDF and AI spot names and colors are preserved when you choose Keep original names.'],
    'generic-cut': ['If a cut type is missing', 'Choose how to treat lines named only CutContour in the next file you add. Ask me keeps you in control when the cut type is unclear.'],
    'hot-folder': ['Default print folder', 'The folder selected automatically when you save. Choose My computer to save somewhere else. A folder watched by your print software may start processing saved files.'],
    'printer': ['Printer label (optional)', 'A label for your shop setup. Changing it does not connect a printer or change print quality.'],
    'staging-on': ['Keep an extra copy', 'Also save the finished pack in the extra copy folder when you send it.'],
    'staging-folder': ['Extra copy folder', 'Choose where the extra copy is saved. This does not replace the main destination.'],
    'onyx-pc': ['This PC runs ONYX', 'Changes the suggested output folder for this PC. It does not install ONYX or move your files.'],
    'lan': ['Other computers can connect', 'Shows whether this app was started with --lan. The box is disabled because the startup task controls it. A saved setting cannot open the shop network. The installer applies Shop network only on a fresh install. Change it later by running install-shop.ps1 again with -Lan 1 or -Lan 0 and -StartAtBoot 1, then restart.'],
    'updates': ['Look for app updates', 'Check for new releases. Nothing installs until you choose to update on the host PC. Your shop inventory and settings stay here.'],
    'test-channel': ['Include test versions', 'When update checks are enabled, also show releases still being tested. Leave off for normal shop use.'],
    'allow-undo': ['Undo send', 'Lets you remove a sent pack while it is still in the output folder. This cannot stop a job that ONYX has already picked up.'],
    'preset-name': ['Material name', 'The name on the material button. Save separate materials when rolls need different widths or spacing.'],
    'unit': ['Units (inches or metric)', 'Shows these dimensions in inches, millimeters or centimeters. Existing values are converted, so the artwork stays the same size.'],
    'roll': ['Roll width', 'The full width of the material. Printable width must fit inside it. Increasing this alone does not make the layout wider.'],
    'width': ['Printable width', 'How much of the roll your printer can use. A smaller width can make the layout longer. Pieces keep their original size.'],
    'gap': ['Space between pieces', 'Space between the outer artwork edges, including existing bleed. More space keeps pieces farther apart and usually uses more material.'],
    'margin': ['Space at roll edges', 'Keeps pieces away from the sides. More space leaves less room for pieces and may make the layout longer.'],
    'roll-length': ['Full roll length', 'The length of a new roll. This is a reference for your material list. Material left on roll is the amount available for this job.'],
    'roll-cost': ['Full roll cost ($)', 'What you paid for a full roll, in US dollars. Enter its full length and roll width too. Savings divide this cost by the full length. The pack estimate uses the same price spread over the roll area. Ink and labor are not included. Save material to remember this.'],
    'available-length': ['Length left on roll', 'Enter the physical length left, including reserved jobs. Confirmed material use subtracts stock; reservations reduce what is available. Leave blank if unknown.'],
    'low-stock': ['Low-stock alert at', 'Show a red Low stock notice when the saved material left is at or below this length. Leave blank to use 10% of the full roll length, when known. Update material left after printing.'],
    'sheet': ['Longest print section', 'Splits a long layout into sections no longer than this. A lower number can create more sections. Every piece must fit within one section.'],
    'print-layout': ['Print layout', 'Continuous nests all requested pieces onto one long PDF page. Shorter sections use the section length below. Neither changes artwork size or bleed.'],
    'rotations': ['Allowed turns', 'Lets pieces turn to fit closer together. Keep orientation leaves them facing the original direction. Consider material grain and artwork direction.'],
    'mark-margin': ['Room for cutter marks', 'Reserves extra space at the edges, in addition to edge spacing. This does not draw marks; your print software can add them.'],
    'auto-bleed': ['Enlarge artwork at edges', 'Enlarges the artwork slightly around unchanged cut lines. It can change the design near the edges. Leave off for prepared print files and inspect any changed preview.'],
    'bleed': ['Existing color beyond cuts', 'How far the artwork already extends beyond its cut lines, in millimeters. Set this before adding files. It preserves that area during import; it does not create new color.'],
    'draw-marks': ['Add cutter marks', 'Draws registration marks in the output. Leave off if ONYX adds its own marks, so you do not get two sets.']
  };
  for (const [setup, main] of Object.entries({'setup-hot': 'hot-folder', 'setup-onyx': 'onyx-pc', 'setup-printer': 'printer', 'setup-thru': 'thru-name', 'setup-kiss': 'kiss-name', 'setup-units': 'unit'})) help[setup] = help[main];
  help['setup-hot'] = ['Where finished files are saved', 'This is the folder used when you save. You can pick a different folder for each job.'];
  const tip = document.createElement('div');
  tip.id = 'setting-help'; tip.className = 'setting-help'; tip.role = 'tooltip'; tip.hidden = true;
  document.body.append(tip);
  let active = null, pinned = false, timer = 0;
  function close() {
    clearTimeout(timer);
    if (active) { active.setAttribute('aria-expanded', 'false'); active.removeAttribute('aria-describedby'); }
    active = null; pinned = false; tip.hidden = true;
  }
  function show(button, message) {
    clearTimeout(timer);
    if (active !== button) close();
    (button.closest('dialog') || document.body).append(tip);
    active = button; tip.textContent = message; tip.hidden = false;
    button.setAttribute('aria-expanded', 'true'); button.setAttribute('aria-describedby', tip.id);
    const r = button.getBoundingClientRect();
    const box = tip.getBoundingClientRect();
    tip.style.left = Math.max(12, Math.min(r.left, innerWidth - box.width - 12)) + 'px';
    tip.style.top = Math.max(12, r.bottom + box.height + 8 < innerHeight ? r.bottom + 8 : r.top - box.height - 8) + 'px';
  }
  const later = () => { if (!pinned) timer = setTimeout(close, 180); };
  tip.addEventListener('mouseenter', () => clearTimeout(timer));
  tip.addEventListener('mouseleave', later);
  function bindHelp(button, message) {
    button.classList.add('help-label');
    button.setAttribute('aria-expanded', 'false');
    button.setAttribute('aria-controls', tip.id);
    button.addEventListener('mouseenter', () => show(button, message));
    button.addEventListener('mouseleave', later);
    button.addEventListener('focus', () => show(button, message));
    button.addEventListener('blur', () => { if (!pinned) close(); });
    button.addEventListener('click', () => {
      if (active === button && pinned) close();
      else { show(button, message); pinned = true; }
    });
  }
  for (const [id, [name, message]] of Object.entries(help)) {
    const input = $(id);
    if (!input || input.type === 'hidden') continue;
    const original = input.closest('label');
    if (!original) continue;
    input.setAttribute('aria-label', name);
    // The effort heading itself explains the select; avoid repeating its title.
    if (id === 'nesting-effort') {
      bindHelp($('effort-help'), message);
      original.classList.add('effort-field');
      for (const node of [...original.childNodes]) if (node.nodeType === Node.TEXT_NODE) node.textContent = '';
      continue;
    }
    const field = document.createElement('div');
    for (const attr of original.attributes) field.setAttribute(attr.name, attr.value);
    field.classList.add('setting-field');
    const heading = document.createElement('span'); heading.className = 'setting-heading';
    const button = document.createElement('button');
    button.type = 'button'; button.textContent = name;
    button.setAttribute('aria-label', 'About ' + name);
    heading.append(button);
    for (const child of [...original.childNodes]) {
      if (child.nodeType === Node.TEXT_NODE && child.textContent.trim()) field.append(heading);
      else field.append(child);
    }
    original.replaceWith(field);
    bindHelp(button, message);
  }
  document.querySelectorAll('[data-help]').forEach(button => bindHelp(button, button.dataset.help));
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && !tip.hidden) { event.preventDefault(); close(); }
  });
  document.addEventListener('pointerdown', event => { if (!event.target.closest('.help-label, .setting-help')) close(); });
  document.addEventListener('scroll', close, true);
  window.addEventListener('resize', close);
  $('settings').addEventListener('close', close);
  $('output-settings').addEventListener('close', close);
  $('material-dialog').addEventListener('close', close);
}

async function sha256(data) {
  return EZNCrypto.sha256(data);
}

function networkError(error) {
  const text = String(error && error.message || error || '');
  if (/Failed to fetch|NetworkError|Load failed/i.test(text)) return Error("Can't reach Ez Nest. Check the connection and try again.");
  return error instanceof Error ? error : Error(text || "Can't reach Ez Nest. Check the connection and try again.");
}

function fetchJson(path, ms) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), ms);
  return fetch(path, {signal: controller.signal}).then(async response => {
    clearTimeout(timer);
    if (!response.ok) {
      const body = await response.json().catch(() => ({}));
      if (body.code === 'connect_required') {
        showOutputRequired(true);
        throw Error('Connect to OUTPUT in Settings. Nesting works without it.');
      }
      if (body.error === 'Your access was removed.') throw Error(body.error);
      throw Error('Request failed.');
    }
    return response.json();
  }, error => {
    clearTimeout(timer);
    throw networkError(error);
  });
}

async function fetchJsonRetry(path) {
  let last = Error('Request failed.');
  for (let attempt = 0; attempt < 3; attempt++) {
    try { return await fetchJson(path, 4000); }
    catch (error) { last = error; }
  }
  throw last;
}

function stylesApplied() {
  return getComputedStyle(document.documentElement).getPropertyValue('--alarm').toLowerCase().includes('d92f00');
}

function loadStylesheet() {
  return new Promise((resolve, reject) => {
    const link = document.createElement('link');
    link.rel = 'stylesheet';
    link.href = '/web.css?ts=' + Date.now();
    const timer = setTimeout(() => { link.remove(); reject(Error('The shop stylesheet did not load.')); }, 4000);
    link.onload = () => { clearTimeout(timer); resolve(); };
    link.onerror = () => { clearTimeout(timer); link.remove(); reject(Error('The shop stylesheet did not load.')); };
    document.head.appendChild(link);
  });
}

function loadScript(src) {
  return new Promise((resolve, reject) => {
    const script = document.createElement('script');
    script.src = src + '?ts=' + Date.now();
    const timer = setTimeout(() => { script.remove(); reject(Error(src + ' did not load.')); }, 4000);
    script.onload = () => { clearTimeout(timer); resolve(); };
    script.onerror = () => { clearTimeout(timer); script.remove(); reject(Error(src + ' did not load.')); };
    document.head.appendChild(script);
  });
}

async function ensureLibraries() {
  const need = [['EZNQueue', '/queue-core.js'], ['EZNCuts', '/cut-mapping.js'], ['EZNProfiles', '/shop-profiles.js'], ['EZNResults', '/tester-results.js']];
  for (const [name, src] of need) {
    for (let attempt = 0; attempt < 3 && typeof window[name] === 'undefined'; attempt++) {
      try { await loadScript(src); }
      catch { /* Ask for the script again. */ }
    }
    if (typeof window[name] === 'undefined') throw Error(name + ' did not load.');
  }
}

async function ensureStyles() {
  if (stylesApplied()) return;
  for (let attempt = 0; attempt < 3 && !stylesApplied(); attempt++) {
    try { await loadStylesheet(); }
    catch { /* Ask for the stylesheet again. */ }
  }
  if (!stylesApplied()) throw Error('The shop stylesheet did not load.');
}

function withToken(headers) {
  const copy = Object.assign({}, headers);
  if (token) copy['X-EZ-Token'] = token;
  return copy;
}

async function api(path, data, file) {
  let response;
  try {
    response = await fetch(path, {
      method: 'POST',
      headers: file ? withToken({'Content-Type': 'application/pdf', 'X-EZ-Import': encodeURIComponent(JSON.stringify(data || {}))}) : withToken({'Content-Type': 'application/json'}),
      body: file || JSON.stringify(data || {})
    });
  } catch (error) {
    throw networkError(error);
  }
  const body = await response.json();
  if (!response.ok) {
    const gated = body.code === 'connect_required' && !path.startsWith('/api/telemetry/output/');
    if (gated) showOutputRequired(true);
    const error = Error(gated ? 'Connect to OUTPUT in Settings. Nesting works without it.' : body.error || 'Request failed.');
    error.code = body.code;
    error.reason = body.reason;
    if (path === '/api/document/import' || path === '/api/document/import-file') {
      error.guideReview = body.guideReview; error.cutReview = body.cutReview;
    }
    throw error;
  }
  return body;
}

function sets() {
  const count = Number($('sets').value);
  if (!Number.isInteger(count) || count < 1 || count > PIECE_CAP) throw Error('Sets must be a whole number from 1 to ' + PIECE_CAP + '.');
  return count;
}

function scale() {
  return EZNQueue.unitScale($('unit').value);
}

const CUT_PRESETS = {
  ln: {thru: 'LNThru-cut', kiss: 'LNKiss-cut'},
  output: {thru: 'CutContour_Thru-cut', kiss: 'CutContour_Kiss-cut'}
};
const HOT_FOLDER_LABEL = 'Example RIP Input';

function autoBleedMm() {
  return 0; // Prepared artwork keeps its original size and bleed.
}

function cutNames() {
  const thru = $('thru-name').value.trim();
  const kiss = $('kiss-name').value.trim();
  if (!thru || !kiss || thru.length > 80 || kiss.length > 80) throw Error('Enter thru and kiss spot names.');
  return {thru, kiss};
}

function cutMapping() {
  const mapping = EZNCuts.defaults();
  const names = cutNames();
  mapping.genericOperation = $('generic-cut').value;
  mapping.outputs.thru.spot = names.thru;
  mapping.outputs.thru.layer = names.thru;
  mapping.outputs.kiss.spot = names.kiss;
  mapping.outputs.kiss.layer = names.kiss;
  if (illustratorHandoff || current?.job?.illustrator) {
    mapping.outputs.thru.layer = 'thru-cut';
    mapping.outputs.kiss.layer = 'kiss cut';
  }
  return EZNCuts.validate(mapping);
}

function chosenWidthInches() {
  return Number($('nest-width').value);
}

function maxPrintableMm() {
  const option = $('material').selectedOptions[0];
  if (option && option.dataset.width) {
    return Number(option.dataset.width) * EZNQueue.unitScale(option.dataset.unit || 'in');
  }
  const width = Number($('width').value);
  return Number.isFinite(width) ? width * scale() : NaN;
}

function marginsMm() {
  const factor = scale();
  const edge = Number($('margin').value) * factor;
  const mark = $('mark-margin').value.trim() ? Number($('mark-margin').value) * factor : 0;
  return {edge, mark, total: edge + mark};
}

function rotatedSpan(points, degrees) {
  const rad = degrees * Math.PI / 180;
  const c = Math.cos(rad);
  const s = Math.sin(rad);
  let minX = Infinity;
  let maxX = -Infinity;
  for (const point of points) {
    const x = point[0] * c - point[1] * s;
    if (x < minX) minX = x;
    if (x > maxX) maxX = x;
  }
  return maxX - minX;
}

function widestPieceMm() {
  const angles = $('rotations').value === 'free'
    ? Array.from({length: 36}, (_, index) => index * 5)
    : $('rotations').value.split(',').map(Number);
  let widest = 0;
  for (const entry of kits) {
    for (const part of entry.data?.parts || []) {
      if (!part.points || part.points.length < 2) continue;
      let best = Infinity;
      for (const angle of angles) best = Math.min(best, rotatedSpan(part.points, angle));
      if (best > widest) widest = best;
    }
  }
  return widest;
}

function widthLabel() {
  const width = chosenWidthInches();
  if (!Number.isFinite(width) || width <= 0) return 'on — wide';
  return 'on ' + String(Number(width.toFixed(4))) + '" wide';
}

function showWidth() {
  const node = $('used-width');
  if (node) node.textContent = widthLabel();
}

function shortProblem(message) {
  const text = message || '';
  if (/too large|wider than/i.test(text)) return 'A piece is wider than this width';
  if (/one sheet|sheet length|maximum sheet/i.test(text)) return 'Material is over the sheet length';
  return text;
}

// Savings use full roll cost divided by full length. The pack estimate uses that
// same purchase spread over roll width × full length. A saved per-m² price is
// kept only when those three values cannot produce one.


function preset() {
  if ($('available-length').value.trim() && Number($('available-length').value) === 0) throw Error('This material is out of stock. Update material left or choose another roll.');
  const factor = scale();
  const number = id => Number($(id).value) * factor;
  const printable = chosenWidthInches() * 25.4;
  const edge = number('margin');
  const mark = $('mark-margin').value.trim() ? number('mark-margin') : 0;
  // The operator's width is the sheet. Mark clearance (and the edge) is reserved
  // inside it, so pieces nest on that width minus the mark margins.
  const settings = {
    width: printable,
    maxLength: $('available-length').value.trim() ? number('available-length') : null,
    gap: number('gap'),
    margin: edge + mark,
    edgeMargin: edge,
    markMargin: mark,
    seconds: Number($('seconds').value) || 30,
    rotations: $('rotations').value === 'free' ? null : $('rotations').value.split(',').map(Number),
    seed: 42,
    autoBleedMm: autoBleedMm(),
    drawRegmarks: $('draw-marks').checked === true
  };
  if ($('roll').value.trim()) settings.rollWidth = number('roll');
  if ($('sheet').value.trim()) settings.sheetLength = Number($('sheet').value) * factor;
  settings.continuous = $('print-layout').value === 'continuous';
  if (settings.continuous) settings.sheetLength = 5000;
  const form = materialValues();
  const price = pricedMaterial(form);
  $('cost').value = form.cost;
  if (price != null) {
    settings.costPerSquareMeter = price;
    settings.currency = 'USD';
  }
  const name = ($('preset-name').value || $('material').selectedOptions[0].textContent).trim();
  const clean = EZNQueue.validatePreset({name, units: $('unit').value, settings});
  return {id: 'web-roll', ...clean};
}

function profileFor(entries) {
  const pdf = entries.some(entry => entry.data.format === 'pdf');
  const mapping = cutMapping();
  if (!pdf) {
    return EZNProfiles.validate({
      name: 'Generic SVG handoff', rip: 'Other / manual', format: 'svg', acceptedFormats: ['svg'],
      colorMode: 'preserve', iccProfile: '', bleedMm: 0, cutSpot: '', cutLayer: '',
      registrationOwner: 'none', finishingSoftware: '', mediaOwner: 'rip', jobLogOwner: 'rip',
      cutMapping: mapping
    });
  }
  return EZNProfiles.validate({
    name: 'PDF / CutContour', rip: 'ONYX', format: 'pdf', acceptedFormats: ['pdf', 'ai'],
    colorMode: 'preserve', iccProfile: '', bleedMm: 0,
    cutSpot: 'CutContour', cutLayer: 'CutContour', registrationOwner: 'rip',
    finishingSoftware: 'GoProduce', mediaOwner: 'rip', jobLogOwner: 'rip',
    cutMapping: mapping
  });
}

function namedCuts(markup) {
  const counts = {thru: 0, kiss: 0, contour: 0};
  const rules = EZNCuts.defaults().rules.filter(rule => rule.match === 'exact' && counts[rule.operation] !== undefined);
  const doc = new DOMParser().parseFromString('<svg xmlns="' + NS + '">' + markup + '</svg>', 'image/svg+xml');
  for (const node of doc.querySelectorAll('[id]')) {
    const rule = rules.find(item => item.name === node.id);
    if (rule) counts[rule.operation] += 1;
  }
  return counts;
}

function cutTotals() {
  const totals = {thru: 0, kiss: 0, contour: 0};
  for (const entry of [...kits, ...stickers].filter(e => e.selected !== false)) {
    if (entry.data.format === 'pdf') {
      for (const part of entry.data.parts) for (const key of Object.keys(totals)) totals[key] += part.cutCounts?.[key] || 0;
    } else {
      const counts = namedCuts(entry.data.parts.map(part => part.svg.markup).join(''));
      for (const key of Object.keys(totals)) totals[key] += counts[key];
    }
  }
  return totals;
}

function mappedOperation(source, name) {
  const thru = $('thru-name').value.trim();
  const kiss = $('kiss-name').value.trim();
  if (name === thru) return 'thru';
  if (name === kiss) return 'kiss';
  const rules = EZNCuts.defaults().rules.filter(rule => rule.source === source);
  const matches = rules.filter(rule => rule.match === 'exact' ? rule.name === name : name.startsWith(rule.name));
  const exact = matches.filter(rule => rule.match === 'exact');
  const chosen = exact.length ? exact : matches;
  if (chosen.length) return chosen[0].operation;
  const other = EZNCuts.defaults().rules.find(rule => rule.source !== source && rule.match === 'exact' && rule.name === name);
  return other ? other.operation : '';
}

function unknownRefs() {
  const found = [];
  for (const entry of [...kits, ...stickers].filter(e => e.selected !== false)) {
    for (const part of entry.data?.parts || []) {
      for (const ref of part.cutRefs || []) {
        const operation = mappedOperation(ref.source, ref.name);
        if (operation === 'thru' || operation === 'kiss' || operation === 'regmark') continue;
        found.push(ref);
      }
    }
  }
  return found;
}

function unresolved() {
  return unknownRefs().length > 0;
}

function renderKit() {
  renderActions();
}

function inputIssue() {
  const chosen = chosenWidthInches();
  const chosenMm = chosen * 25.4;
  const maxMm = maxPrintableMm();
  const {edge, mark, total} = marginsMm();
  const gap = Number($('gap').value);
  const count = Number($('sets').value);
  if (!Number.isFinite(chosen) || chosen <= 0) return 'Width must be greater than 0';
  if (!Number.isFinite(maxMm) || maxMm <= 0) return 'Enter a printable width';
  if (!Number.isFinite(gap) || gap < 0) return 'Check the spacing';
  if (!Number.isFinite(edge) || edge < 0) return 'Check the edge margin';
  if (!Number.isFinite(mark) || mark < 0) return 'Check the mark margin';
  if (chosenMm > maxMm + 0.05) return "Width is over this material's printable width";
  if (total * 2 >= chosenMm) return 'Mark margins leave no room on this width';
  const widest = widestPieceMm();
  if (widest > chosenMm - total * 2 + 0.2) return 'A piece is wider than this width';
  return quantityIssue() || (Number.isInteger(count) && count >= 1 && count <= PIECE_CAP ? '' : 'Sets must be from 1 to ' + PIECE_CAP);
}

function quantityIssue() {
  if (stickers.some(e => e.selected !== false) && $('sticker-mix-material').value && $('sticker-mix-material').value !== $('material').value) return 'These stickers were added for another material. Clear them or choose a matching mix.';
  if (stickers.length && (!Number.isInteger(Number($('sticker-mix-limit').value)) || Number($('sticker-mix-limit').value) < 1 || Number($('sticker-mix-limit').value) > PIECE_CAP)) return 'Enter a whole mix maximum from 1 to 5000';
  if (stickers.some(entry => !Number.isInteger(entry.sets) || entry.sets < 1 || entry.sets > PIECE_CAP)) return 'Enter a sticker quantity from 1 to ' + PIECE_CAP;
  if (!kits.length) return '';
  let total = 0;
  for (const entry of kits) {
    if (!Number.isInteger(entry.sets) || entry.sets < 1 || entry.sets > PIECE_CAP) return 'Quantity must be from 1 to ' + PIECE_CAP;
    const per = (entry.data?.parts || []).reduce((sum, part) => sum + (part.quantity || 1), 0);
    total += per * entry.sets;
  }
  if (total > PIECE_CAP) return 'This batch holds ' + PIECE_CAP + ' pieces';
  return '';
}

function pieceIssue(state) {
  if (!state?.manifest) return '';
  if (Object.values(state.job?.documentSources || {}).some(source => !source.artworkPreserved)) return 'Re-add the original PDF to preserve its artwork and bleed. This older layout was clipped at import.';
  const expected = (state.manifest.jobs || []).reduce((sum, job) => sum + (job.expected || 0), 0);
  const placed = state.manifest.totalPieces;
  if (expected && placed < expected) return placed + ' of ' + expected + ' pieces · missing pieces';
  if (state.manifest.complete === false) return 'Incomplete layout';
  return '';
}

function setNum(id, value, unit) {
  const node = $(id);
  const num = node.querySelector('.num');
  const unitNode = node.querySelector('.unit');
  if (!num) { node.textContent = value; return; }
  num.textContent = value;
  if (unitNode && unit != null) unitNode.textContent = unit;
}

function lengthOver(state) {
  if (state?.job?.settings?.continuous) return state.result?.usedLength > 5000;
  const raw = $('sheet').value.trim();
  if (!raw || !state?.result) return false;
  const limit = Number(raw) * scale();
  if (!Number.isFinite(limit) || limit <= 0) return false;
  const sheets = state.result.sheets;
  if (sheets && sheets.length) return sheets.some(sheet => sheet.usedLength > limit + 0.05);
  return state.result.usedLength > limit;
}

function clearReadout() {
  setNum('length', '–', 'ft');
  setNum('waste', '–', '%');
  setNum('sheets', '–');
  $('piece-count').textContent = '';
  $('length').classList.remove('over');
  $('readout').classList.add('pending');
  $('checks').textContent = '';
}

function setSentence(text, problem) {
  $('checks').textContent = text || '';
  $('gate').className = problem ? 'gate problem' : 'gate';
  $('gate').hidden = !text;
}

function plainContour() {
  const refs = unknownRefs();
  return refs.length > 0 && refs.every(ref => ref.name === 'CutContour');
}

function cutProblem() {
  const refs = unknownRefs();
  if (!refs.length) return null;
  if (plainContour()) return {line: 'Plain CutContour found: Kiss or Thru?', plain: true};
  const ref = refs.find(item => item.name !== 'CutContour' && item.source === 'layer')
    || refs.find(item => item.name !== 'CutContour')
    || refs[0];
  const kind = ref.source === 'layer' ? 'layer' : 'spot';
  return {line: 'Unknown cut ' + kind + ' "' + ref.name + '". Rename to thru or kiss.'};
}

function showSheetId(state) {
  const node = $('sheet-id');
  const id = state && state.id ? String(state.id) : '';
  node.textContent = id;
  node.hidden = !id;
}

function showScreen(name) {
  if (name !== 'check') $('nest-complete').hidden = true;
  document.body.dataset.step = name;
  const idle = name === 'drop';
  const configuring = name === 'configure';
  const empty = idle || configuring || (!current?.result && name === 'blocked');
  const confirming = name === 'confirm';
  $('drop-screen').hidden = !empty;
  $('upload-title').textContent = kits.length ? 'Files ready to nest' : 'Upload your print here';
  $('upload-hint').textContent = kits.length ? 'Choose your material, then click Start nesting.' : 'Click to choose files or drop them here';
  $('drop').querySelector('.upload-action').textContent = kits.length ? 'Upload new job' : 'Choose files';
  $('job-empty').hidden = kits.length > 0;
  $('sheet-frame').hidden = empty;
  $('preview-tools').hidden = empty;
  $('legend').hidden = empty;
  $('piece-review').hidden = empty || name === 'nest' || !current?.result;
  $('nest-savings').hidden = empty || name === 'nest' || !(EZNResults.comparison(current)?.savedFt >= .005);
  $('fill-result').hidden = empty || name === 'nest' || !current?.result?.fillSummary?.length;
  $('readout').hidden = empty;
  $('export').hidden = empty || confirming || name === 'nest';
  $('start-nesting').hidden = !!current?.result || !['drop', 'configure', 'blocked'].includes(name);
  $('nest-row').hidden = $('start-nesting').hidden;
  $('start-over-idle').disabled = kits.length === 0;
  if (empty) $('sheet-tabs').hidden = true;
  $('confirm').hidden = !confirming;
  $('start-over').hidden = idle || confirming || !$('nest-row').hidden;
  $('delivery-receipt').hidden = name !== 'sent';
  $('saved-heading').hidden = name !== 'sent';
  $('start-over').textContent = name === 'sent' ? 'Next job' : 'Start over';
  const steps = {drop: 1, nest: 2, blocked: 2, check: 2, confirm: 3, sent: 3};
  for (const node of document.querySelectorAll('[data-workflow-step]')) {
    if (Number(node.dataset.workflowStep) === steps[name]) node.setAttribute('aria-current', 'step');
    else node.removeAttribute('aria-current');
  }
  $('choice').hidden = name !== 'blocked' || !unresolved();
  if ($('choice').hidden) $('choose-confirm').hidden = true;
  if (idle) showSheetId(null);
  syncWelcome();
  syncFiles();
  if (idle) {
    clearReadout();
    $('sheet-tabs').hidden = true;
    $('preview').replaceChildren();
    setSentence('', false);
  }
}

function syncFiles() {
  const show = kits.length > 0 && !['drop', 'confirm', 'sent'].includes(document.body.dataset.step);
  $('upload-new-job').hidden = !kits.length;
  $('upload-new-job').disabled = busy || importing || saving || !!presetEditor;
  $('files').hidden = !show;
  $('copies-summary').textContent = kits.some(entry => entry.sets !== 1) ? kits.map(entry => entry.sets + '×').join(', ') : '';
  $('start-nesting').disabled = busy || importing || saving || !!presetEditor || !kits.length || !!inputIssue();
  $('stop').hidden = document.body.dataset.step !== 'nest';
  $('improve').hidden = document.body.dataset.step !== 'check' || busy || !current || current.released;
  $('improve').disabled = importing || saving;
  const locked = busy || importing || !!presetEditor || document.body.dataset.step === 'nest';
  $('nesting-effort').disabled = locked || saving || !!current?.released || ['confirm', 'sent'].includes(document.body.dataset.step);
  for (const node of $('files').querySelectorAll('input, button')) node.disabled = locked;
  const canFill = !illustratorHandoff && !['confirm', 'sent'].includes(document.body.dataset.step);
  $('sticker-fill').hidden = !canFill;
  $('fill-spare-open').hidden = true;
  $('fill-spare-open').disabled = locked || saving;
  for (const node of $('sticker-fill').querySelectorAll('input, button:not(#sticker-picker-close):not(#sticker-picker-done), select')) node.disabled = !kits.length || locked || saving || !!current?.released;
}

function renderStickers() {
  const list = $('sticker-files');
  list.replaceChildren();
  $('sticker-fill-count').textContent = stickers.length ? 'Optional · ' + stickers.length + (stickers.length === 1 ? ' design' : ' designs') : 'Optional';
  for (const entry of stickers) {
    const part = entry.data.parts[0];
    const row = document.createElement('li');
    const image = document.createElement('img');
    image.alt = ''; image.loading = 'lazy';
    if (part.preview) image.src = part.preview;
    const name = document.createElement('span'); name.className = 'sticker-name'; name.textContent = entry.name;
    const choose = document.createElement('input'); choose.type = 'checkbox'; choose.checked = entry.selected !== false;
    choose.setAttribute('aria-label', 'Include ' + entry.name);
    choose.addEventListener('change', () => { entry.selected = choose.checked; requestNest(); });
    const dimensions = document.createElement('small'); dimensions.className = 'hint';
    const bounds = part.points.reduce((b,p) => [Math.min(b[0],p[0]),Math.min(b[1],p[1]),Math.max(b[2],p[0]),Math.max(b[3],p[1])], [Infinity,Infinity,-Infinity,-Infinity]);
    dimensions.textContent = `${((bounds[2]-bounds[0])/25.4).toFixed(2)} × ${((bounds[3]-bounds[1])/25.4).toFixed(2)} in incl. bleed`;
    name.append(document.createElement('br'), dimensions);
    const remove = document.createElement('button'); remove.type = 'button'; remove.className = 'link sticker-remove'; remove.textContent = '×';
    remove.setAttribute('aria-label', 'Remove sticker ' + entry.name);
    remove.addEventListener('click', () => { stickers = stickers.filter(item => item.id !== entry.id); renderStickers(); requestNest(); });
    const label = document.createElement('label'); label.className = 'sticker-quantity';
    const perPiece = part.sourcePieceCount || 1;
    label.append(document.createTextNode(perPiece > 1 ? `Maximum groups (${perPiece} stickers each)` : 'Maximum this run'));
    const input = document.createElement('input'); input.type = 'number'; input.min = '1'; input.max = String(PIECE_CAP); input.step = '1'; input.inputMode = 'numeric'; input.value = String(entry.sets);
    input.setAttribute('aria-label', 'Sticker quantity for ' + entry.name);
    input.addEventListener('input', () => { entry.sets = Number(input.value); requestNest(); });
    input.addEventListener('change', () => { if (!input.checkValidity() || !Number.isInteger(entry.sets)) status('Enter a whole sticker quantity from 1 to ' + PIECE_CAP + '.', true); });
    label.append(input); row.append(choose, image, name, remove, label); list.append(row);
  }
  syncFiles();
}

function showFillResult(state) {
  const summaries = state.result?.fillSummary || [];
  const request = state.requestJob?.fillJobs || [];
  let total = 0;
  for (const item of summaries) {
    const parts = request.find(fill => fill.source.id === item.id)?.parts || state.job.parts.filter(part => part.sourceJobId === item.id);
    const per = parts.reduce((sum, part) => sum + (part.perSet || 1) * (part.sourcePieceCount || 1), 0) || 1;
    total += item.sets * per;
  }
  $('fill-result-heading').textContent = `+${total.toLocaleString()} ${total === 1 ? 'sticker' : 'stickers'} added`;
}

function stickerMixMessage(message) { $('sticker-mix-status').textContent = message; }

async function refreshStickerMixes() {
  const response = await fetch('/api/sticker-mixes', {headers:withToken({})});
  const data = await response.json();
  if (!response.ok) throw Error(data.error || 'Saved mixes are unavailable.');
  stickerMixes = data.mixes;
  const select = $('sticker-mix-select'), previous = select.value;
  select.replaceChildren(new Option('Choose a mix', ''));
  for (const mix of stickerMixes) {
    if (mix.material === $('material').value && (!kits.length || mix.format === kits[0].data.format)) {
      select.add(new Option(mix.name + (mix.automatic ? ' · automatic' : ''), mix.id));
    }
  }
  select.value = [...select.options].some(o => o.value === previous) ? previous : '';
}

async function useStickerMix(ident, automatic = false) {
  if (!ident || !kits.length || busy || importing || saving || stickerMixBusy || current?.released || illustratorHandoff) return;
  if (automatic && (stickers.length || $('sticker-mix-skip').checked || current?.result)) return;
  if (!automatic && stickers.length && !confirm('Replace the stickers in this run with the saved mix? Your main job stays.')) return;
  stickerMixBusy = importing = true; renderActions();
  stickerMixMessage('Loading saved stickers…');
  try {
    await flushDraft();
    const response = await api('/api/sticker-mixes/load', {id:ident, material:$('material').value, format:kits[0].data.format});
    const limit = String(response.mix.maxPieces);
    await persistDraft(draftSnapshot([...kits, ...response.entries], {'sticker-mix-limit':limit,'sticker-mix-material':response.mix.material}));
    stickers = response.entries;
    loadedStickerMix = response.mix;
    $('sticker-mix-limit').value = limit;
    $('sticker-mix-material').value = response.mix.material;
    $('sticker-mix-name').value = response.mix.name;
    $('sticker-mix-auto').checked = response.mix.automatic;
    $('sticker-mix-select').value = response.mix.id;
    current = null;
    fillPanelOpened = true;
    renderStickers();
    stickerMixMessage(`${response.mix.name} ready.`);
  } finally { stickerMixBusy = importing = false; renderActions(); }
  requestNest(false);
}

async function automaticStickerMix() {
  if (!kits.length || stickers.length || current?.result || busy || importing || saving || $('sticker-mix-skip').checked) return;
  await refreshStickerMixes();
  const mix = stickerMixes.find(m => m.automatic && m.material === $('material').value && m.format === kits[0].data.format);
  if (mix) await useStickerMix(mix.id, true);
}

async function saveStickerMix() {
  if (busy || importing || saving || stickerMixBusy || !stickers.length) return;
  const name = $('sticker-mix-name').value.trim(), material = $('material').value;
  const maxPieces = Number($('sticker-mix-limit').value);
  if ($('sticker-mix-material').value && $('sticker-mix-material').value !== material) { stickerMixMessage('Choose the material these stickers were added for.'); return; }
  if (!name || !material || !Number.isInteger(maxPieces) || maxPieces < 1 || maxPieces > PIECE_CAP || !stickers.some(e => e.selected !== false)) {
    stickerMixMessage('Name the mix, select at least one sticker, and enter a whole maximum from 1 to 5000.'); return;
  }
  stickerMixBusy = importing = true; renderActions();
  try {
    const entries = [];
    for (const entry of stickers) {
      const saved = await api('/api/sticker-mixes/artwork', {data:entry.data});
      entries.push({asset:saved.asset, name:entry.name, sets:entry.sets, selected:entry.selected !== false});
    }
    const previous = loadedStickerMix?.name === name && loadedStickerMix?.material === material ? loadedStickerMix : null;
    loadedStickerMix = await api('/api/sticker-mixes/save', {id:previous?.id, revision:previous?.revision,
      name, material, maxPieces, entries, automatic:$('sticker-mix-auto').checked});
    await refreshStickerMixes();
    $('sticker-mix-select').value = loadedStickerMix.id;
    stickerMixMessage('Mix saved for the shop. Original sizes and artwork kept.');
  } finally { stickerMixBusy = importing = false; renderActions(); }
}

async function importStickers(fileList) {
  if (!kits.length || busy || importing || saving || illustratorHandoff || current?.released) return;
  const files = [...fileList];
  if (!files.length) return;
  const format = kits[0].data.format;
  if (files.some(file => (/\.(pdf|ai)$/i.test(file.name) ? 'pdf' : 'svg') !== format)) throw Error('Use PDF or AI stickers with a PDF job, and SVG stickers with an SVG job.');
  importing = true; renderActions(); status('Reading stickers…');
  const added = [];
  try {
    await flushDraft();
    for (const file of files) added.push(...EZNQueue.stickerEntries(await readEntry(file)));
    if (stickers.length && $('sticker-mix-material').value && $('sticker-mix-material').value !== $('material').value) throw Error('Clear stickers from the previous material first.');
    if (stickers.length + added.length > 800) throw Error('Add up to 800 different sticker designs to one run.');
    draftNotice('Saving…');
    await persistDraft(draftSnapshot([...kits, ...stickers, ...added], {'sticker-mix-material':$('material').value}));
    $('sticker-mix-material').value = $('material').value;
    stickers.push(...added);
    current = null;
    renderStickers();
  } finally { importing = false; renderActions(); }
  requestNest(false);
  draftNotice('Saved · You can come back later');
}

function renderFiles() {
  const list = $('files');
  $('copies-label').textContent = kits.length > 1 ? 'Copies of every file' : 'Copies';
  list.replaceChildren();
  for (const entry of kits) {
    const row = document.createElement('li');
    const name = document.createElement('span');
    name.className = 'file-name';
    name.textContent = entry.name;
    const quantity = document.createElement('label'); quantity.className = 'file-copies';
    const quantityLabel = document.createElement('span'); quantityLabel.textContent = 'Copies of this file';
    const qty = document.createElement('input');
    qty.type = 'number';
    qty.min = '1';
    qty.max = String(PIECE_CAP);
    qty.step = '1';
    qty.value = String(entry.sets);
    qty.setAttribute('aria-label', 'Quantity for ' + entry.name);
    const countNote = document.createElement('span'); countNote.className = 'file-count';
    const perFile = (entry.data?.parts || []).reduce((sum, part) => sum + (part.quantity || 1) * (part.sourcePieceCount || 1), 0);
    const showCount = () => { countNote.textContent = `${perFile.toLocaleString()} pieces × ${entry.sets.toLocaleString()} = ${(perFile * entry.sets).toLocaleString()} total`; };
    showCount();
    const commitQty = () => {
      const count = Number(qty.value);
      if (!Number.isInteger(count) || count < 1 || count > PIECE_CAP) {
        if (document.activeElement !== qty) qty.value = String(entry.sets);
        return;
      }
      if (count === entry.sets) return;
      entry.sets = count;
      showCount();
      if (kits.every(item => item.sets === count)) $('sets').value = String(count);
      requestNest();
    };
    qty.addEventListener('input', commitQty);
    qty.addEventListener('change', () => {
      if (!Number.isInteger(Number(qty.value)) || Number(qty.value) < 1) qty.value = String(entry.sets);
      commitQty();
    });
    const remove = document.createElement('button');
    remove.type = 'button';
    remove.className = 'link';
    remove.textContent = 'Remove';
    remove.setAttribute('aria-label', 'Remove ' + entry.name);
    remove.addEventListener('click', () => removeFile(entry.id));
    quantity.append(quantityLabel, qty);
    row.append(name, remove, quantity, countNote);
    list.append(row);
  }
  syncFiles();
}

function removeFile(id) {
  if (saving || busy || importing) return;
  if (kits.length === 1) { startOver(); return; }
  kits = kits.filter(entry => entry.id !== id);
  renderFiles();
  requestNest();
}

function applySetsToFiles() {
  let count = Number($('sets').value);
  if (!Number.isInteger(count) || count < 1 || count > PIECE_CAP) {
    $('sets').value = '1';
    count = 1;
    status('Sets must be from 1 to ' + PIECE_CAP + '.', true);
  }
  for (const entry of kits) entry.sets = count;
  if (kits.length) renderFiles();
}

function renderActions() {
  $('import-overlay').hidden = !importing;
  $('drop').setAttribute('aria-busy', String(importing));
  if (!importing) {
    $('import-filename').textContent = '';
    $('import-detail').textContent = 'Preparing artwork and cut lines…';
  }
  document.body.dataset.saving = String(saving);
  $('confirm').setAttribute('aria-busy', String(saving));
  if (saving) $('confirm-send').textContent = choosingSaveLocation ? 'Choose a save location…' : 'Preparing file…';
  else updateSaveChoice();
  const confirming = document.body.dataset.step === 'confirm';
  syncFiles();
  $('material').disabled = busy || saving || !!presetEditor || !!illustratorHandoff || confirming;
  $('confirm-send').disabled = saving || busy || !!presetEditor;
  $('confirm-back').disabled = saving;
  for (const id of ['save-name','save-format','save-destination','save-cuts']) $(id).disabled = saving;
  $('start-over').disabled = saving || !!presetEditor;
  $('nest-width').disabled = busy || saving || !!presetEditor || confirming;
  $('sets').disabled = busy || saving || !!presetEditor || confirming;
  $('sets-dec').disabled = busy || saving || !!presetEditor || confirming;
  $('sets-inc').disabled = busy || saving || !!presetEditor || confirming;
  $('file').disabled = busy || saving || !!presetEditor || confirming;
  $('edit-material').disabled = busy || saving || !!presetEditor || !!illustratorHandoff || confirming;
  if (importing) {
    for (const id of ['material', 'confirm-send', 'start-over', 'nest-width', 'sets', 'sets-dec', 'sets-inc', 'file', 'edit-material', 'improve', 'export']) $(id).disabled = true;
    return;
  }
  const badInput = inputIssue();
  const missing = current && current.result ? pieceIssue(current) : '';
  const cuts = current && current.result ? cutProblem() : null;
  const tooLong = current && current.result && lengthOver(current) ? 'Material is over the sheet length' : '';
  const step = document.body.dataset.step;
  const sent = step === 'sent' && current && current.released;
  $('export').textContent = sent ? 'Save again'
    : 'Review and save';
  $('export').classList.toggle('primary', !sent);
  $('export').classList.toggle('link', !!sent);
  $('start-over').classList.toggle('primary', !!sent);
  $('start-over').classList.toggle('link', !sent);
  $('length').classList.toggle('over', !!(current && current.result && lengthOver(current)));
  $('undo').hidden = !(sent && $('allow-undo').checked && current && current.savedPath);
  if (sent) {
    $('export').disabled = saving || !!presetEditor;
    return;
  }
  if (step === 'configure' || (step === 'blocked' && !current?.result)) {
    $('export').hidden = true; $('export').disabled = true;
    $('start-nesting').hidden = !kits.length;
    setSentence(badInput || blockReason, true);
    return;
  }
  const actionable = step !== 'drop' && step !== 'nest';
  const reason = blockReason || missing || (cuts ? cuts.line : '') || tooLong || (actionable ? badInput : '');
  $('export').disabled = busy || saving || !!presetEditor || !!reason || !current || !current.result;
  if (step === 'confirm') {
    $('export').hidden = true;
    $('confirm').hidden = false;
    $('choice').hidden = true;
    $('choose-confirm').hidden = true;
    return;
  }
  if (!actionable) return;
  if (reason) {
    document.body.dataset.step = 'blocked';
    const plain = !!(cuts && cuts.plain && reason === cuts.line);
    setSentence(reason, !plain);
    if (plain) {
      if ($('choose-confirm').hidden) cutChoice = 'kiss';
      $('choice').hidden = false;
      $('choose-confirm').hidden = false;
      $('choose-kiss').setAttribute('aria-pressed', cutChoice === 'kiss' ? 'true' : 'false');
      $('choose-thru').setAttribute('aria-pressed', cutChoice === 'thru' ? 'true' : 'false');
    } else if (cuts) {
      $('choice').hidden = false;
      $('choose-confirm').hidden = true;
      $('choose-kiss').setAttribute('aria-pressed', 'false');
      $('choose-thru').setAttribute('aria-pressed', 'false');
    } else {
      $('choice').hidden = true;
      $('choose-confirm').hidden = true;
    }
    return;
  }
  if (current && current.manifest) {
    document.body.dataset.step = 'check';
    setSentence(pieceSentence(current), false);
    $('job-checks').textContent = pieceSentence(current);
    $('gate').hidden = true;
    $('choice').hidden = true;
    $('choose-confirm').hidden = true;
  }
}

function pieceSentence(state) {
  const summary = placedCuts(state);
  const placed = state.manifest.totalPieces;
  const parts = new Map(state.job.parts.map(part => [part.id, part]));
  const sourcePieces = state.result.placements.reduce((sum, item) => sum + (parts.get(item.id)?.sourcePieceCount || 1), 0);
  const bits = [sourcePieces + (sourcePieces === 1 ? ' piece' : ' pieces')];
  if (sourcePieces > placed) bits.push(placed + ' groups keep artwork together');
  if (summary.thru) bits.push(summary.thru + ' thru');
  if (summary.kiss) bits.push(summary.kiss + ' kiss');
  const excluded = Object.values(state.job.documentSources || {}).reduce((sum, source) => sum + (source.excludedGuideCount || 0), 0);
  if (excluded) bits.push(excluded + ' guides excluded');
  return bits.join(' · ') + ' · cuts OK';
}

function sheetList(state) {
  return state.manifest?.sheets?.length ? state.manifest.sheets : [{index: 0, offset: 0, usedLength: state.result.usedLength}];
}

function placedCuts(state) {
  const summary = state.manifest?.cutSummary;
  if (summary && (summary.thru || summary.kiss || summary.contour)) return summary;
  const totals = {thru: 0, kiss: 0, contour: 0};
  const parts = new Map((state.job.parts || []).map(part => [part.id, part]));
  for (const placement of state.result.placements) {
    const markup = parts.get(placement.id)?.svg?.markup;
    if (!markup) continue;
    const counts = namedCuts(markup);
    for (const key of Object.keys(totals)) totals[key] += counts[key];
  }
  return totals;
}

function emphasizeCuts(svg) {
  for (const node of svg.querySelectorAll('[id]')) {
    node.setAttribute('vector-effect', 'non-scaling-stroke');
    if (/kiss-cut/i.test(node.id)) {
      node.setAttribute('stroke', '#E6007E');
      node.setAttribute('stroke-dasharray', '8 6');
      node.setAttribute('stroke-width', '3');
    } else if (/thru-cut/i.test(node.id)) {
      node.setAttribute('stroke', '#0000FF');
      node.setAttribute('stroke-width', '3');
      node.removeAttribute('stroke-dasharray');
    } else if (/regmark|reg-mark/i.test(node.id)) {
      node.setAttribute('stroke', '#111111');
      node.setAttribute('stroke-width', '3');
      node.removeAttribute('stroke-dasharray');
    }
  }
}

function stroke(node, color, dashed) {
  node.setAttribute('fill', 'none');
  node.setAttribute('stroke', color);
  node.setAttribute('stroke-width', '3');
  node.setAttribute('vector-effect', 'non-scaling-stroke');
  if (dashed) node.setAttribute('stroke-dasharray', '8 6');
  else node.removeAttribute('stroke-dasharray');
}

function documentPreview(state) {
  const out = document.createElementNS(NS, 'svg');
  const parts = new Map(state.job.parts.map(part => [part.id, part]));
  state.result.placements.forEach((placement, index) => {
    const part = parts.get(placement.id);
    const group = document.createElementNS(NS, 'g');
    group.setAttribute('transform', `translate(${placement.x} ${placement.y}) rotate(${placement.rotation})`);
    if (part.preview) {
      const image = document.createElementNS(NS, 'image');
      image.setAttribute('href', part.preview);
      image.setAttribute('width', part.previewWidth);
      image.setAttribute('height', part.previewHeight);
      group.append(image);
    }
    // Packing envelopes include bleed; only actual cuts get a coloured overlay.
    // Older cached imports retain their raster cut preview until re-imported.
    for (const cut of part.previewCuts || []) {
      const outline = document.createElementNS(NS, 'path');
      outline.setAttribute('d', cut.d);
      outline.setAttribute('class', 'preview-cut');
      outline.dataset.operation = cut.operation;
      const sourceColor = /^#[0-9a-f]{6}$/i.test(cut.color || '') ? cut.color : (cut.operation === 'kiss' ? '#E6007E' : '#0000FF');
      stroke(outline, sourceColor, cut.operation === 'kiss');
      outline.setAttribute('stroke-width', '1');
      group.append(outline);
    }
    group.dataset.index = String(index + 1);
    out.append(group);
  });
  return out;
}

function renderPieceReview() {
  const cards = $('piece-cards');
  cards.replaceChildren();
  if (!$('piece-review').open || !current?.result) return;
  const counts = new Map();
  for (const placement of current.result.placements) counts.set(placement.id, (counts.get(placement.id) || 0) + 1);
  const sources = new Map((current.job.productionJobs || []).map(source => [source.id, source.name]));
  current.job.parts.forEach((part, index) => {
    const card = document.createElement('article'); card.className = 'piece-card';
    const title = document.createElement('strong'); title.textContent = part.name || 'Piece ' + (index + 1);
    const quantity = document.createElement('span'); quantity.className = 'piece-quantity';
    quantity.textContent = (counts.get(part.id) || 0) + ' of ' + part.quantity + ' copies';
    const image = document.createElement('img'); image.loading = 'lazy'; image.alt = 'Artwork for piece ' + (index + 1);
    try {
      const points = part.points;
      const x = Math.min(...points.map(p => p[0])), y = Math.min(...points.map(p => p[1]));
      const w = Math.max(...points.map(p => p[0])) - x, h = Math.max(...points.map(p => p[1])) - y;
      const result = {width: w, usedLength: h, placements: [{id: part.id, x: 0, y: 0, rotation: 0}]};
      const art = current.job.documentSources ? documentPreview({job: current.job, result}) : EZNSVG.buildSVG(current.job, result);
      if (!current.job.documentSources) emphasizeCuts(art);
      art.setAttribute('xmlns', NS); art.setAttribute('viewBox', `${x - 1} ${y - 1} ${w + 2} ${h + 2}`);
      art.setAttribute('width', '180'); art.setAttribute('height', '120');
      image.src = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(new XMLSerializer().serializeToString(art));
    } catch { image.alt = 'Preview unavailable — check this piece in the layout'; }
    const source = document.createElement('span'); source.className = 'piece-source'; source.textContent = sources.get(part.sourceJobId) || '';
    const cuts = part.cutCounts || namedCuts(part.svg?.markup || '');
    const detail = document.createElement('span'); detail.className = 'piece-detail';
    const bits = [];
    if ((part.sourcePieceCount || 1) > 1) { if (!part.name) title.textContent = 'Piece ' + (index + 1); bits.push(part.sourcePieceCount + ' pieces kept together'); }
    if (cuts.thru) bits.push(cuts.thru + ' thru');
    if (cuts.kiss) bits.push(cuts.kiss + ' kiss');
    if (cuts.contour) bits.push(cuts.contour + ' cuts need a type');
    if (!cuts.thru && !cuts.kiss && !cuts.contour) bits.push('Check cut lines');
    detail.textContent = bits.join(' · ');
    const more = document.createElement('details'), summary = document.createElement('summary');
    summary.textContent = 'Details'; more.append(summary, quantity, detail, source);
    card.append(image, title, more); cards.append(card);
  });
}

function showNestSavings(state) {
  const comparison = EZNResults.comparison(state);
  $('nest-savings').hidden = !(comparison?.savedFt >= .005);
  if ($('nest-savings').hidden) return;
  $('nest-savings').dataset.saving = 'positive';
  $('savings-label').textContent = `${comparison.percent.toFixed(1)}% less material`;
  $('savings-value').textContent = comparison.savedDollars == null ? `${comparison.savedFt.toFixed(2)} ft saved` : `$${comparison.savedDollars.toFixed(2)} saved`;
  $('savings-context').textContent = `${comparison.savedDollars == null ? '' : comparison.savedFt.toFixed(2) + ' ft · '}vs. ${comparison.reference}${comparison.savedDollars == null ? '' : ' · material only'}`;
}

function feedbackText() {
  return EZNResults.feedback($('app-version').textContent, $('feedback-message').value, current, $('feedback-numbers').checked);
}

function updateFeedbackPreview() { $('feedback-preview').textContent = feedbackText(); }

function setNestingEffort(seconds) {
  const value = [5, 30, 90].includes(Number(seconds)) ? Number(seconds) : 30;
  $('nesting-effort').value = String(value);
  $('seconds').value = String(value);
  $('effort-summary').textContent = $('nesting-effort').selectedOptions[0].textContent;
}

function addRuler(frame, sheet, width) {
  const inch = 25.4;
  const scale = width / 42;
  const ruler = document.createElementNS(NS, 'g');
  ruler.setAttribute('id', 'ez-ruler');
  const top = sheet.offset;
  const across = Math.floor(width / inch);
  for (let mark = 0; mark <= across; mark++) {
    const x = mark * inch;
    const tick = document.createElementNS(NS, 'line');
    tick.setAttribute('x1', String(x));
    tick.setAttribute('x2', String(x));
    tick.setAttribute('y1', String(top - (mark % 6 === 0 ? scale * .7 : scale * .35)));
    tick.setAttribute('y2', String(top));
    tick.setAttribute('stroke', '#111');
    tick.setAttribute('stroke-width', String(mark % 6 === 0 ? scale * .08 : scale * .04));
    ruler.append(tick);
    if (mark % 6 === 0 || mark === across) {
      const label = document.createElementNS(NS, 'text');
      label.setAttribute('x', String(x));
      label.setAttribute('y', String(top - scale * .85));
      label.setAttribute('fill', '#111');
      label.setAttribute('font-size', String(scale));
      label.setAttribute('font-family', 'Rajdhani, sans-serif');
      label.setAttribute('text-anchor', mark === 0 ? 'start' : 'middle');
      label.textContent = String(mark) + '"';
      ruler.append(label);
    }
  }
  const down = Math.max(0, Math.floor(sheet.usedLength / inch));
  for (let mark = 0; mark <= down; mark++) {
    const y = top + mark * inch;
    const tick = document.createElementNS(NS, 'line');
    tick.setAttribute('x1', String(-(mark % 6 === 0 ? scale * .7 : scale * .35)));
    tick.setAttribute('x2', '0');
    tick.setAttribute('y1', String(y));
    tick.setAttribute('y2', String(y));
    tick.setAttribute('stroke', '#111');
    tick.setAttribute('stroke-width', String(mark % 6 === 0 ? scale * .08 : scale * .04));
    ruler.append(tick);
  }
  const feet = document.createElementNS(NS, 'text');
  feet.setAttribute('x', '0');
  feet.setAttribute('y', String(top + sheet.usedLength + scale * 1.3));
  feet.setAttribute('fill', '#111');
  feet.setAttribute('font-size', String(scale));
  feet.setAttribute('font-family', 'Rajdhani, sans-serif');
  feet.setAttribute('text-anchor', 'start');
  feet.textContent = (sheet.usedLength / 304.8).toFixed(2) + ' ft';
  ruler.append(feet);
  frame.append(ruler);
}

function fit(frame, width, height) {
  frame.setAttribute('viewBox', `0 0 ${width} ${height}`);
  frame.style.aspectRatio = width + ' / ' + height;
  frame.removeAttribute('width');
  frame.removeAttribute('height');
}

function badPartIds(state) {
  if (!unresolved() || !state?.job) return [];
  return state.job.parts.filter(part => (part.cutCounts?.contour || 0) > 0).map(part => part.id);
}

function renderSheet(frame, state, index) {
  const result = state.result;
  const sheets = sheetList(state);
  const sheet = sheets[index] || sheets[0];
  // Keep the selected section's global coordinates, but exclude other sections.
  // ViewBox padding alone can expose the next section below this one's edge.
  const sectionResult = {...result, placements: result.placements.filter(item => (item.sheet || 0) === (sheet.index || 0))};
  const art = state.job.documentSources ? documentPreview({...state, result: sectionResult}) : EZNSVG.buildSVG(state.job, sectionResult);
  if (!state.job.documentSources) {
    applyAutoBleed(art, state.job, sectionResult);
    emphasizeCuts(art);
  }
  frame.replaceChildren();
  const pad = Math.max(result.width, sheet.usedLength) / 18;
  const x = -pad;
  const y = sheet.offset - pad;
  const w = result.width + pad + 2;
  const h = sheet.usedLength + pad * 2 + 2;
  fit(frame, w, h);
  frame.setAttribute('viewBox', `${x} ${y} ${w} ${h}`);
  const roll = document.createElementNS(NS, 'rect');
  roll.setAttribute('x', '0');
  roll.setAttribute('y', String(sheet.offset));
  roll.setAttribute('width', result.width);
  roll.setAttribute('height', sheet.usedLength);
  roll.setAttribute('fill', '#fff');
  roll.setAttribute('stroke', '#bbc3ba');
  roll.setAttribute('stroke-width', '0.6');
  frame.append(roll);
  addRuler(frame, sheet, result.width);
  for (const child of [...art.children]) frame.append(child);
  const parts = new Map(state.job.parts.map(part => [part.id, part]));
  let number = 1;
  for (const placement of result.placements.filter(item => (item.sheet || 0) === (sheet.index || 0))) {
    if (!badPartIds(state).includes(placement.id)) continue;
    const part = parts.get(placement.id);
    if (!part?.points) continue;
    const halo = document.createElementNS(NS, 'polygon');
    halo.setAttribute('points', part.points.map(point => point.join(',')).join(' '));
    halo.setAttribute('transform', `translate(${placement.x} ${placement.y}) rotate(${placement.rotation})`);
    stroke(halo, '#D92F00', false);
    frame.append(halo);
    const label = document.createElementNS(NS, 'text');
    label.setAttribute('x', String(placement.x));
    label.setAttribute('y', String(placement.y));
    label.setAttribute('fill', '#D92F00');
    label.setAttribute('font-size', String(Math.max(result.width, sheet.usedLength) / 28));
    label.setAttribute('font-family', 'Rajdhani, sans-serif');
    label.textContent = String(number++);
    frame.append(label);
  }
}

function renderLoose(frame) {
  const parts = kits.flatMap(entry => entry.data.parts || []);
  frame.replaceChildren();
  if (!parts.length) { fit(frame, 100, 40); return; }
  let y = 8;
  let width = 40;
  const group = document.createElementNS(NS, 'g');
  parts.forEach((part, index) => {
    if (!part.points) return;
    const xs = part.points.map(point => point[0]);
    const ys = part.points.map(point => point[1]);
    const minX = Math.min(...xs);
    const minY = Math.min(...ys);
    const poly = document.createElementNS(NS, 'polygon');
    poly.setAttribute('points', part.points.map(point => point.join(',')).join(' '));
    poly.setAttribute('transform', `translate(${8 - minX} ${y - minY})`);
    stroke(poly, '#D92F00', false);
    group.append(poly);
    const label = document.createElementNS(NS, 'text');
    label.setAttribute('x', '8');
    label.setAttribute('y', String(y + 8));
    label.setAttribute('fill', '#D92F00');
    label.setAttribute('font-size', '8');
    label.setAttribute('font-family', 'Rajdhani, sans-serif');
    label.textContent = String(index + 1);
    group.append(label);
    width = Math.max(width, Math.max(...xs) - minX + 16);
    y += Math.max(...ys) - minY + 10;
  });
  frame.append(group);
  fit(frame, width, Math.max(40, y));
}

function renderPreview(index) {
  activeSheet = index;
  renderSheet($('preview'), current, index);
  for (const [tabIndex, button] of [...$('sheet-tabs').children].entries()) button.setAttribute('aria-pressed', String(tabIndex === index));
}

function showMetrics(state) {
  const result = state.result;
  const parts = new Map(state.job.parts.map(part => [part.id, part]));
  const count = result.placements.reduce((sum, item) => sum + (parts.get(item.id)?.sourcePieceCount || 1), 0);
  $('result-heading').hidden = true;
  $('piece-count').textContent = `${count.toLocaleString()} ${count === 1 ? 'piece' : 'pieces'}`;
  $('piece-review-title').textContent = `Check ${count.toLocaleString()} ${count === 1 ? 'piece' : 'pieces'}`;
  $('piece-review-count').textContent = (state.job.productionJobs || []).map(source => {
    const copies = source.sets || 1;
    const perFile = state.job.parts.filter(part => part.sourceJobId === source.id)
      .reduce((sum, part) => sum + part.quantity * (part.sourcePieceCount || 1), 0) / copies;
    return `${perFile.toLocaleString()} ${perFile === 1 ? 'piece' : 'pieces'} × ${copies.toLocaleString()} ${copies === 1 ? 'copy' : 'copies'}`;
  }).join(' + ');
  const coverage = Math.max(0, Math.min(100, result.utilization * 100));
  $('coverage-label').textContent = `${Math.round(coverage)}% occupied by pieces`;
  $('coverage-bar').style.width = coverage + '%';
  setNum('length', (result.usedLength / 304.8).toFixed(2), 'ft');
  setNum('waste', String(Math.round((1 - result.utilization) * 100)), '%');
  const sheets = sheetList(state);
  setNum('sheets', String(sheets.length));
  $('readout').classList.remove('pending');
  showWidth();
  $('length').classList.toggle('over', lengthOver(state));
  const tabs = $('sheet-tabs');
  tabs.replaceChildren();
  tabs.hidden = sheets.length < 2;
  sheets.forEach((sheet, index) => {
    const button = document.createElement('button');
    button.type = 'button';
    button.textContent = 'Sheet ' + (index + 1);
    button.addEventListener('click', () => renderPreview(index));
    tabs.append(button);
  });
}

function showLock(state) {
  const locked = !!state.released;
  $('layout-id').value = locked ? state.id : '';
  $('layout-hash').value = locked ? (state.sha256 || '') : '';
}

function showSent() {
  showScreen('sent');
  status('');
  $('delivery-receipt').textContent = current?.exportReceipt ? 'Saved to ' + current.exportReceipt.path : current?.savedPath
    ? 'Sent to the hot folder. Check the job in your RIP before printing.'
    : 'Pack downloaded. It has not been sent to a printer. Check your browser downloads.';
  if (current && current.manifest) { $('job-checks').textContent = pieceSentence(current); setSentence('', false); }
  renderActions();
}

function showBlocked(message) {
  status('');
  blockReason = shortProblem(message) || 'Nesting stopped. Change the width or the file and try again.';
  showScreen('blocked');
  showWidth();
  if (!current?.result) {
    setNum('length', '–', 'ft');
    setNum('waste', '–', '%');
    setNum('sheets', '–');
    $('readout').classList.add('pending');
    $('length').classList.remove('over');
    $('sheet-frame').hidden = false;
    renderLoose($('preview'));
  }
  renderActions();
}

function showResult(state) {
  if (current?.id !== state.id) { $('sticker-picker').close(); fillPanelOpened = false; }
  current = state;
  blockReason = '';
  document.body.dataset.nestWidth = state.result ? String(state.result.width) : '';
  showMetrics(state);
  showFillResult(state);
  showLock(state);
  showSheetId(state);
  showNestSavings(state);
  renderPieceReview();
  renderPreview(Math.min(activeSheet, sheetsIndex(state)));
  const missing = pieceIssue(state);
  const cuts = cutProblem();
  if (missing) showBlocked(missing);
  else if (state.exportReceipt || (state.deliveryCompleted && state.savedPath)) showSent();
  else if (cuts) showBlocked(cuts.line, cuts.detail);
  else {
    showScreen('check');
    renderActions();
  }
  status(state.nestSavings && ['Found a better layout.', 'Kept your best layout; this search did not improve it.'].includes(state.note) ? '' : (state.note || ''));
}

function sheetsIndex(state) {
  return Math.max(0, Math.min(activeSheet, sheetList(state).length - 1));
}

function showLive(state) {
  const live = state.live;
  const expected = (state.job?.parts || []).reduce((sum, part) => sum + (part.quantity || 1), 0);
  $('sheet-frame').hidden = false;
  $('live').hidden = true;
  if (!live || !live.usedLength) {
    setNum('length', '–', 'ft');
    setNum('waste', '–', '%');
    setNum('sheets', '–');
    $('readout').classList.add('pending');
    setSentence('Nesting…', false);
    return;
  }
  const placed = live.placements?.length || 0;
  setNum('length', (live.usedLength / 304.8).toFixed(1), 'ft');
  setNum('waste', String(Math.round((1 - (live.utilization || 0)) * 100)), '%');
  setNum('sheets', String(live.sheets?.length || 1));
  $('readout').classList.remove('pending');
  showWidth();
  setSentence('Nesting… ' + placed + ' of ' + (expected || placed), false);
  if (state.job) renderSheet($('preview'), {job: state.job, result: live, manifest: null}, 0);
}

async function poll() {
  if (!busy) return;
  try {
    const state = await fetchJson('/api/state', 4000);
    if (leaving || !kits.length) { busy = false; if (!kits.length) showScreen('drop'); return; }
    if (state.status === 'running') {
      showScreen('nest');
      showLive(state);
      renderActions();
      setTimeout(poll, 400);
      return;
    }
    busy = false;
    if (pendingRenest && kits.length && !leaving) {
      pendingRenest = false;
      requestNest();
      return;
    }
    if (state.status === 'ready' && state.manifest) {
      showResult(state);
      // Announce a newly finished run, never a restored result or blocked layout.
      if (document.body.dataset.step === 'check' && state.manifest.complete !== false) {
        $('nest-complete').hidden = false;
      }
    }
    else showBlocked(state.error || state.note || 'That file does not fit this roll.');
  } catch (error) {
    if (error && error.name === 'AbortError' && busy && !leaving) { setTimeout(poll, 300); return; }
    busy = false;
    if (pendingRenest && kits.length && !leaving) { pendingRenest = false; requestNest(); return; }
    showBlocked(error.message);
  }
  renderActions();
}

function requestNest(saveDraft = true) {
  clearTimeout(nestTimer);
  if (presetEditor || leaving || saving || !kits.length) return;
  if (busy || importing) { pendingRenest = true; return; }
  // A changed job has no saveable result until the operator starts a new search.
  current = null;
  blockReason = '';
  showScreen('configure');
  showSheetId(null);
  $('job-checks').textContent = '';
  status('');
  renderActions();
  if (saveDraft) queueDraftSave();
}

async function nest() {
  if (busy || importing || saving || !kits.length) return;
  // Lock immediately, including while inventory is being refreshed. A double
  // click must not submit two searches or allow an upload to change this job.
  busy = true;
  renderActions();
  try {
    await flushDraft();
    await refreshInventory().catch(() => {});
    const sharedStock = shopInventory.materials.find(item => item.id === $('material').value);
    if (inventoryReady && sharedStock) $('available-length').value = sharedStock.availableMm == null ? '' : String(sharedStock.availableMm / scale());
    if (inputIssue()) { busy = false; showBlocked(inputIssue()); return; }
    const roll = preset();
    const job = EZNQueue.compose([...kits, ...stickers], roll, 'combined');
    if (job.fillJobs.length) job.fillMaxPieces = Number($('sticker-mix-limit').value);
    if (inventoryReady && shopInventory.materials.some(item => item.id === $('material').value)) job.inventoryMaterialId = $('material').value;
    job.outputProfile = profileFor([...kits, ...stickers].filter(e => e.selected !== false));
    job.webOptions = {units: $('unit').value, material: $('material').value, sets: sets(), genericCut: $('generic-cut').value,
      sectionLengthMm: $('sheet').value.trim() ? Number($('sheet').value) * scale() : null,
      rollCost: $('roll-cost').value.trim() ? Number($('roll-cost').value) : null,
      fullRollLengthMm: $('roll-length').value.trim() ? Number($('roll-length').value) * scale() : null};
    if (illustratorHandoff) {
      if (kits.length !== 1 || kits[0].revision !== illustratorHandoff.documentId) throw Error('Start over before mixing an Illustrator handoff with other jobs.');
      job.illustrator = {id: illustratorHandoff.id};
    }
    job.settings.seed = 42;
    const option = $('material').selectedOptions[0];
    job.media = {
      name: option.dataset.name || roll.name,
      rollWidthMm: $('roll').value.trim() ? Number($('roll').value) * scale() : null,
      printableWidthMm: chosenWidthInches() * 25.4,
      maxPrintableMm: maxPrintableMm(),
      markMarginMm: $('mark-margin').value.trim() ? Number($('mark-margin').value) * scale() : 0,
      printer: $('printer').value.trim() || option.dataset.printer || '',
      quickSet: option.dataset.quickset || '',
      hotFolderLabel: HOT_FOLDER_LABEL
    };
    busy = true;
    current = null;
    showSheetId(null);
    blockReason = '';
    activeSheet = 0;
    showScreen('nest');
    showLive({job});
    renderActions();
    status('Finding a tighter fit… You can stop and keep the best layout.');
    const started = await api('/api/solve', {...job, draftRevision});
    draftRevision = started.draftRevision ?? draftRevision;
    draftNotice('');
    setTimeout(poll, 300);
  } catch (error) {
    busy = false;
    showBlocked(error.message);
  }
}

async function improve() {
  if (busy || importing || saving || !current || current.released) return;
  try {
    busy = true;
    showScreen('nest');
    status('Trying a better fit…');
    const started = await api('/api/improve', {id: current.id, seconds: Number($('nesting-effort').value)});
    draftRevision = started.draftRevision ?? draftRevision;
    setTimeout(poll, 300);
  } catch (error) {
    busy = false;
    status(error.message, true);
    renderActions();
  }
}

function sheetMap(state) {
  const svg = document.createElementNS(NS, 'svg');
  svg.setAttribute('xmlns', NS);
  svg.setAttribute('width', state.result.width + 'mm');
  svg.setAttribute('height', state.result.usedLength + 'mm');
  svg.setAttribute('viewBox', `0 0 ${state.result.width} ${state.result.usedLength}`);
  const parts = new Map(state.job.parts.map(part => [part.id, part]));
  for (const placement of state.result.placements) {
    const part = parts.get(placement.id);
    const shape = document.createElementNS(NS, 'polygon');
    shape.setAttribute('points', part.points.map(point => point.join(',')).join(' '));
    shape.setAttribute('transform', `translate(${placement.x} ${placement.y}) rotate(${placement.rotation})`);
    shape.setAttribute('fill', 'none');
    shape.setAttribute('stroke', '#182a25');
    shape.setAttribute('stroke-width', '0.4');
    svg.append(shape);
  }
  return svg;
}

function applyAutoBleed(svg, job, result) {
  const mm = autoBleedMm();
  if (!(mm > 0)) return svg;
  result.placements.forEach((placement, index) => {
    const part = job.parts.find(item => item.id === placement.id);
    const artwork = svg.querySelector('#ez-part-' + (index + 1));
    const node = artwork?.querySelector('[data-ezn-boundary="true"]');
    if (!node || node.closest('defs')) return;
    // A source viewBox or nested transform can make one source unit many mm.
    // Imported points already include those transforms. Draw their bleed in
    // output millimeters, cancelling the source-parent transform while keeping
    // its clipping and opacity ancestry. The original artwork/cut is untouched.
    let fill = null;
    for (let ancestor = node; ancestor && ancestor !== svg; ancestor = ancestor.parentElement) {
      if (ancestor.hasAttribute('fill')) { fill = ancestor.getAttribute('fill'); break; }
    }
    if (!fill || fill === 'none' || fill === 'transparent' || /^url\(/i.test(fill)) return;
    if (node.hasAttribute('clip-path')) throw Error('SVG auto bleed cannot preserve this boundary clip. Turn auto bleed off or export a PDF.');
    let parent = svg.createSVGMatrix();
    for (let ancestor = node.parentElement; ancestor && ancestor !== svg; ancestor = ancestor.parentElement) {
      const local = ancestor.transform?.baseVal.consolidate()?.matrix;
      if (local) parent = local.multiply(parent);
    }
    let inverse;
    try { inverse = parent.inverse(); }
    catch (_) { throw Error('SVG auto bleed cannot use this transform. Turn auto bleed off or export a PDF.'); }
    const values = [inverse.a, inverse.b, inverse.c, inverse.d, inverse.e, inverse.f];
    if (!values.every(Number.isFinite)) throw Error('SVG auto bleed cannot use this transform. Turn auto bleed off or export a PDF.');
    const bleed = document.createElementNS(NS, 'polygon');
    bleed.setAttribute('data-ezn-bleed', '1');
    bleed.setAttribute('points', part.points.map(point => point.join(',')).join(' '));
    bleed.setAttribute('transform', `matrix(${values.join(' ')}) translate(${placement.x} ${placement.y}) rotate(${placement.rotation})`);
    bleed.setAttribute('fill', fill);
    bleed.setAttribute('stroke', fill);
    bleed.setAttribute('stroke-width', String(2 * mm));
    bleed.setAttribute('stroke-linejoin', 'round');
    bleed.setAttribute('stroke-dasharray', 'none');
    bleed.setAttribute('stroke-opacity', '1');
    for (const name of ['fill-opacity', 'opacity', 'color']) {
      if (node.hasAttribute(name)) bleed.setAttribute(name, node.getAttribute(name));
    }
    node.parentNode.insertBefore(bleed, node);
  });
  return svg;
}

async function lock(downloadOnly = false) {
  if (!current || current.released || busy) return current;
  saving = true;
  renderActions();
  try {
    let artwork = null;
    if (!current.job.documentSources) {
      const art = EZNSVG.buildSVG(current.job, current.result);
      applyAutoBleed(art, current.job, current.result);
      artwork = EZNSVG.serialize(art);
    }
    const mapping = cutMapping();
    const released = await api('/api/release', {
      id: current.id,
      artwork,
      map: EZNSVG.serialize(sheetMap(current)),
      autoBleedMm: autoBleedMm(),
      drawRegmarks: $('draw-marks').checked === true,
      cutMapping: mapping,
      stagingFolder: downloadOnly ? '' : stagingPath(),
      downloadOnly
    });
    if (current.job.outputProfile) current.job.outputProfile.cutMapping = mapping;
    current.released = true;
    current.sha256 = released.sha256;
    current.savedPath = released.savedPath || '';
    current.deliveryCompleted = released.deliveryCompleted === true;
    showLock(current);
    showSheetId(current);
    return current;
  } finally { renderActions(); }
}

function openConfirm() {
  if (busy || saving || !current || !current.result || $('export').disabled) return;
  status('');
  const jobs = current.job.productionJobs || [];
  const sourceName = jobs[0]?.sourceFile || jobs[0]?.name || 'Print';
  const savedName = current.exportReceipt?.path?.split(/[\\/]/).pop()?.replace(/\.(pdf|zip)$/i, '');
  $('save-name').value = (current.downloadName || savedName || defaultPrintName(sourceName, jobs.length)).replace(/ - print only$/i, '');
  delete $('save-name').dataset.beforeInk;
  $('save-cuts').value = 'printer';
  $('save-destination').value = $('hot-folder').value.trim() ? 'folder' : localSave ? 'choose' : 'download';
  $('save-destination').querySelector('[value="folder"]').disabled = !$('hot-folder').value.trim();
  $('save-destination').querySelector('[value="choose"]').hidden = !localSave;
  $('save-destination').querySelector('[value="download"]').hidden = false;
  const onePdf = !!current.job.documentSources && (current.result.sheets || [1]).length === 1;
  $('save-format').querySelector('[value="pdf"]').disabled = !onePdf;
  $('save-format').value = onePdf ? 'pdf' : 'pack';
  $('save-summary').textContent = `${current.manifest.totalPieces.toLocaleString()} pieces · ${(current.result.usedLength / 304.8).toFixed(2)} ft · ${onePdf ? 'one PDF page' : sheetList(current).length + ' print sections'} · ${current.job.materialName}`;
  updateSaveChoice();
  showScreen('confirm');
  showSheetId(current);
  renderActions();
}

function closeConfirm() {
  if (document.body.dataset.step !== 'confirm') return;
  showScreen('check');
  showSheetId(current);
  renderActions();
}

function cleanPrintName(value) {
  let name = String(value).replace(/[<>:"/\\|?*\x00-\x1f]/g, '-').replace(/[. ]+$/g, '').trim().slice(0, 100);
  if (!name || /^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)/i.test(name)) name = 'Print';
  return name;
}

function defaultPrintName(sourceName, jobCount = 1) {
  const base = String(sourceName || 'Untitled').replace(/\.(pdf|ai|svg)$/i, '').trim();
  const prefixed = /^print(?:\s|[-_]|$)/i.test(base) ? base : 'print ' + base;
  return cleanPrintName(prefixed + (jobCount > 1 ? ' and ' + (jobCount - 1) + ' more' : ''));
}

function printOnlyName(name) {
  const suffix = ' - print only';
  const base = cleanPrintName(name.replace(/\.pdf$/i, '').replace(/(?: - print only)+$/i, ''));
  return base.slice(0, 100 - suffix.length).trimEnd() + suffix;
}

function selectedCutMode() {
  return $('save-format').value === 'pdf' && !$('save-cuts-row').hidden ? $('save-cuts').value : 'original';
}

function updateSaveChoice() {
  const pdf = $('save-format').value === 'pdf';
  const summary = current?.manifest?.cutSummary;
  const operations = ['thru', 'kiss', 'contour'].filter(op => summary?.[op] > 0);
  $('save-cuts-row').hidden = !pdf || !operations.length;
  const cuts = selectedCutMode();
  const note = $('save-cuts-note');
  note.hidden = !operations.length || !current?.job?.documentSources;
  if (!pdf) {
    note.textContent = 'The ZIP keeps the original cut names.';
  } else if (cuts === 'ink') {
    note.textContent = 'No cutter data. Save this copy to your computer for printing only.';
  } else if (cuts === 'original') {
    note.textContent = 'Check that ONYX recognizes the original cut names before printing.';
  } else {
    const profile = current.job?.outputProfile?.cutMapping?.outputs || current.manifest.outputProfile?.cutMapping?.outputs;
    const defaults = EZNCuts.defaults().outputs;
    // The first save applies any settings edited after nesting. Later saves
    // reuse the locked profile even if the shop changes its defaults.
    const names = operations.map(op => {
      const pending = !current.released && op !== 'contour' && $(op + '-name').value.trim();
      return pending || profile?.[op]?.spot || defaults[op].spot;
    });
    note.textContent = 'Before printing, check that ONYX recognizes ' + names.join(' and ') + ' as cuts.';
  }
  const destination = $('save-destination');
  destination.querySelector('[value="folder"]').disabled = cuts === 'ink' || !$('hot-folder').value.trim();
  if (cuts === 'ink' && destination.value === 'folder') destination.value = 'download';
  const input = $('save-name');
  if (cuts === 'ink' && input.dataset.beforeInk === undefined) {
    input.dataset.beforeInk = input.value;
    input.value = printOnlyName(input.value);
  } else if (cuts !== 'ink' && input.dataset.beforeInk !== undefined) {
    input.value = input.value === printOnlyName(input.dataset.beforeInk) ? input.dataset.beforeInk : input.value.replace(/ - print only$/i, '');
    delete input.dataset.beforeInk;
  }
  const mode = destination.value;
  $('save-name-row').hidden = mode === 'choose';
  $('save-location-note').textContent = mode === 'folder' ? $('hot-folder').value
    : mode === 'choose' ? '' : 'Your browser controls the download location.';
  $('confirm-send').textContent = mode === 'choose' ? 'Save to My Computer…' : mode === 'download' ? 'Download' : 'Save';
}

async function browseExportFolder(path) {
  if (browsingFolders) return;
  const dialog = $('folder-picker');
  if (!dialog.open) dialog.showModal();
  browsingFolders = true;
  $('folder-path').disabled = true;
  $('folder-go').disabled = true;
  $('folder-error').textContent = '';
  $('folder-use').disabled = true;
  try {
    folderView = await api('/api/export/folders', {path});
    $('folder-path').value = folderView.path;
    $('folder-up').disabled = folderView.parent === null;
    $('folder-list').replaceChildren();
    for (const entry of folderView.folders) {
      const button = document.createElement('button');
      button.type = 'button'; button.className = 'folder-entry'; button.textContent = entry.name;
      button.addEventListener('click', () => browseExportFolder(entry.path));
      $('folder-list').append(button);
    }
    if (!folderView.folders.length) $('folder-list').textContent = 'No subfolders';
    $('folder-use').disabled = !folderView.path;
  } catch (error) {
    $('folder-error').textContent = error.message;
  } finally {
    browsingFolders = false;
    $('folder-path').disabled = false;
    $('folder-go').disabled = false;
  }
}

async function exportFile(forceDownload) {
  if (!current || busy || saving) return;
  if (document.body.dataset.step !== 'confirm' && $('export').disabled) return;
  const mode = forceDownload === true ? 'download' : $('save-destination').value;
  const format = $('save-format').value;
  const pdf = format === 'pdf';
  const cutMode = selectedCutMode();
  if (cutMode === 'ink' && mode === 'folder') {
    status('Save a print-only PDF to your computer instead of the default print folder.', true);
    return;
  }
  const base = cutMode === 'ink' ? printOnlyName($('save-name').value)
    : cleanPrintName($('save-name').value.replace(pdf ? /\.pdf$/i : /\.zip$/i, ''));
  const name = base + (pdf ? '.pdf' : '.zip');
  saving = true;
  renderActions();
  try {
    let chosenPath = null, browserFile = null;
    if (mode === 'choose' && browserSaveAvailable()) {
      choosingSaveLocation = true; renderActions();
      status('Choose where to save your print file.');
      // Open directly from the click, before any network or PDF work, so the
      // browser keeps the user gesture and owns the window on this computer.
      browserFile = await window.showSaveFilePicker({suggestedName:name,
        types:[{description:pdf ? 'Print PDF' : 'Complete print pack',
          accept:pdf ? {'application/pdf':['.pdf']} : {'application/zip':['.zip']}}]});
      choosingSaveLocation = false; renderActions();
    } else if (mode === 'choose') {
      status('Choose a location in the Windows save window.');
      const selection = await api('/api/export/pick', {name: base, format});
      if (selection.cancelled) { status(''); return; }
      chosenPath = selection.path;
    }
    current.downloadName = base;
    status(cutMode === 'ink' ? 'Preparing your print-only PDF…' : pdf ? 'Preparing your PDF with the original artwork and cut lines…' : 'Preparing your print pack…');
    if (!current.released) await lock(true);
    if (mode !== 'download' && !browserFile) {
      status('Saving…');
      const request = {id: current.id, sha256: current.sha256, name: base, format, cutMode, destination: mode, path: chosenPath,
        stagingFolder: mode === 'folder' ? stagingPath() : ''};
      let saved = await api('/api/export/save', request);
      if (saved.exists) {
        if (!confirm('Replace the existing file?\n' + saved.path + '\nThe previous version will be kept in the app’s local backups.')) { status(''); return; }
        saved = await api('/api/export/save', {...request, replaceSha256: saved.existingSha256});
        if (saved.exists) throw Error('The file changed. Choose Save again to review the replacement.');
      }
      if (cutMode !== 'original' && saved.cutMode !== cutMode) {
        throw Error('The shop PC did not confirm the cut settings. Do not print this file. Update Ez Nest and save again.');
      }
      current.exportReceipt = {path: saved.path, destination: mode, format};
      current.downloadName = saved.path.split(/[\\/]/).pop().replace(/\.(pdf|zip)$/i, '');
      showSent();
      return;
    }
    const response = await fetch('/api/batch/' + current.id);
    if (!response.ok) {
      const error = await response.json().catch(() => null);
      throw Error(error?.error || 'The saved layout could not be downloaded. Try again.');
    }
    let bytes = await response.arrayBuffer();
    const hash = await sha256(bytes);
    if (current.sha256 && hash !== current.sha256) throw Error('The download does not match the locked layout.');
    if (pdf) {
      const printResponse = await fetch('/api/print/' + current.id + '?cutMode=' + cutMode);
      if (!printResponse.ok) {
        const error = await printResponse.json().catch(() => null);
        throw Error(error?.error || 'The PDF could not be prepared. Review the cut settings and try again.');
      }
      if (cutMode !== 'original' && printResponse.headers.get('X-EZ-Cut-Mode') !== cutMode) {
        throw Error('The shop PC did not confirm the cut settings. Update Ez Nest before downloading.');
      }
      bytes = await printResponse.arrayBuffer();
      if (new TextDecoder().decode(bytes.slice(0, 5)) !== '%PDF-') throw Error('No valid PDF was returned. Save again.');
    }
    if (browserFile) {
      const writable = await browserFile.createWritable();
      try { await writable.write(bytes); await writable.close(); }
      catch (error) { try { await writable.abort(); } catch {} throw error; }
      current.exportReceipt = {path:browserFile.name, destination:'browser', format};
      current.downloadName = browserFile.name.replace(/\.(pdf|zip)$/i, '');
      showSent();
      try {
        await api('/api/export/receipt', {id:current.id, sha256:current.sha256, name:current.downloadName, format});
      } catch {
        status('Your file is saved. Its receipt could not be kept in Ez Nest; keep the file you saved.');
      }
      return;
    }
    const link = document.createElement('a');
    link.href = URL.createObjectURL(new Blob([bytes], {type: pdf ? 'application/pdf' : 'application/zip'}));
    link.download = name;
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
    showSent();
    $('delivery-receipt').textContent = 'Downloaded ' + name;
  } catch (error) {
    if (error.name === 'AbortError') status('Save cancelled. Your layout is still ready.');
    else status(error.message + (mode === 'choose' ? ' You can also choose Browser download under Save to.' : ''), true);
  } finally {
    choosingSaveLocation = false;
    saving = false;
    renderActions();
  }
}

function nextKit() {
  draftNotice('');
  illustratorHandoff = null;
  $('illustrator-load').hidden = false;
  renderMaterialButtons();
  kits = [];
  stickers = [];
  loadedStickerMix = null;
  $('sticker-mix-material').value = '';
  $('sticker-mix-limit').value = '100';
  $('sticker-mix-skip').checked = false;
  stickerMixMessage('');
  fillPanelOpened = false;
  $('sticker-picker').close();
  renderStickers();
  current = null;
  blockReason = '';
  activeSheet = 0;
  $('sets').value = '1';
  $('job-options').open = false;
  $('job-checks').textContent = '';
  pendingRenest = false;
  renderKit();
  renderFiles();
  showScreen('drop');
  status('');
}

async function stopNest() {
  if (!busy) return;
  pendingRenest = false;
  try { await api('/api/cancel', {keepBest: true}); }
  catch (error) { status(error.message, true); }
}

async function startOver() {
  if (saving || importing) return;
  leaving = true;
  pendingRenest = false;
  if (busy) {
    try { await api('/api/cancel', {}); } catch { /* The next drop starts clean. */ }
  }
  busy = false;
  try {
    await flushDraft();
    const cleared = await api('/api/work/discard', {draftRevision});
    draftRevision = cleared.draftRevision;
    draftDirty = false; draftError = null;
  }
  catch (error) { leaving = false; status(error.message, true); return; }
  nextKit();
  leaving = false;
}

function convertUnit(next) {
  const previous = $('unit').dataset.current || next;
  const factor = EZNQueue.unitScale(previous) / EZNQueue.unitScale(next);
  for (const id of ['width', 'gap', 'margin', 'sheet', 'mark-margin', 'roll', 'roll-length', 'available-length', 'low-stock']) {
    if (!$(id).value.trim()) continue;
    $(id).value = String(Number((Number($(id).value) * factor).toFixed(4)));
  }
  $('unit').dataset.current = next;
  for (const node of document.querySelectorAll('span[data-unit]')) node.textContent = next;
}

function stagingPath() {
  if (!hostComputer || !$('staging-on').checked) return '';
  return $('staging-folder').value.trim();
}

function legacyRollUnconfirmed() {
  const stored = prefs();
  return stored.material === 'white-gloss' && stored.materialPicked !== true;
}

function syncMaterialChoice() {
  // An empty choice stays empty. The operator picks a roll; the first saved roll is not assumed.
  if (legacyRollUnconfirmed() && $('material').value === 'white-gloss') $('material').value = '';
  return false;
}

function renderMaterialButtons() {
  if (syncMaterialChoice()) return;
  const selected = $('material').value;
  $('material').disabled = !!illustratorHandoff || !!presetEditor || busy || saving || document.body.dataset.step === 'confirm';
  for (const option of $('material').options) {
    const stock = lowStock(materialProfiles[option.value]);
    const p = materialProfiles[option.value];
    const size = p ? ` · ${Number(p.roll)} ${p.unit} roll / ${Number(p.width)} ${p.unit} print` : '';
    option.textContent = (option.dataset.name || option.textContent.split(' · ')[0]) + size + (stock ? ' · ' + stock.split(' · ')[0] : '');
  }
  const prompt = [...$('material').options].find(option => option.value === '');
  const saved = [...$('material').options].filter(option => option.value && option.value !== 'custom');
  const picked = !!materialProfiles[selected];
  const hasRolls = saved.length > 0 || (inventoryReady && shopInventory.materials.length > 0);
  if (prompt) {
    if (!hasRolls) {
      prompt.hidden = false;
      prompt.textContent = 'Add your first material';
    } else if (!picked || legacyRollUnconfirmed()) {
      prompt.hidden = false;
      prompt.textContent = 'Pick a roll';
      if (!picked) $('material').value = '';
    } else prompt.hidden = true;
  }
  if ($('edit-material')) $('edit-material').textContent = picked ? 'Edit' : 'Add';
  const box = $('materials');
  box.replaceChildren();
  const stock = lowStock(materialProfiles[selected]);
  if (stock) {
    const notice = document.createElement('div');
    notice.className = 'stock-alert'; notice.setAttribute('role', 'status');
    notice.textContent = stock; box.append(notice);
  }
  const remaining = $('available-length').value.trim();
  const shared = shopInventory.materials.find(item => item.id === selected);
  $('material-summary').textContent = shared ? `${stockFeet(shared.availableMm)} available · ${stockFeet(shared.reservedMm)} reserved` : remaining && !stock ? `${Number(remaining)} ${$('unit').value} available · this browser only` : '';
}


function materialValues() {
  return {...Object.fromEntries(MATERIAL_FIELDS.map(id => [id, $(id).value])), drawMarks: $('draw-marks').checked};
}

function setMaterialValues(values) {
  $('print-layout').value = values['print-layout'] || 'sections';
  for (const id of ['roll-length', 'low-stock']) if (values[id] == null) $(id).value = '';
  for (const id of MATERIAL_FIELDS) if (values[id] != null) $(id).value = values[id];
  $('unit').dataset.current = $('unit').value;
  $('draw-marks').checked = values.drawMarks === true;
  for (const node of document.querySelectorAll('span[data-unit]')) node.textContent = $('unit').value;
}


function registerMaterial(id, values) {
  let option = [...$('material').options].find(item => item.value === id);
  if (!option) {
    option = new Option(values['preset-name'], id);
    $('material').insertBefore(option, $('material').querySelector('[value="custom"]'));
  }
  option.textContent = values['preset-name'];
  Object.assign(option.dataset, {name: values['preset-name'], width: values.width, roll: values.roll, unit: values.unit});
  materialProfiles[id] = values;
}

function loadMaterialProfiles(stored) {
  const hiddenLegacy = (id, values) => id === 'moto' || values['preset-name'] === 'Design PC test roll';
  const renamed = (id, values) => ({...values, 'preset-name': id === 'holographic' && values['preset-name'] === 'Holographic' ? 'Moto Holographic' : id === 'chrome' && values['preset-name'] === 'Chrome' ? 'Moto Chrome' : values['preset-name']});
  for (const [id, saved] of Object.entries(stored.presets || {})) {
    if (id === 'custom' && !saved.label) continue;
    const values = {...materialValues(), 'preset-name': saved.label?.split(' · ')[0] || 'Saved roll', width: saved.width || '51.5', unit: saved.unit || 'in'};
    if (id === 'white-gloss' && /^White gloss/.test(values['preset-name'])) values['preset-name'] = 'Moto Regular';
    if (hiddenLegacy(id, values)) continue;
    try { registerMaterial(id === 'custom' ? 'saved-custom' : id, validateMaterial(values)); } catch { /* Keep legacy preferences intact if they need correction. */ }
  }
  for (const [id, values] of Object.entries(stored.materialProfiles || {})) {
    if (!/^[a-zA-Z0-9-]{1,80}$/.test(id) || id === 'custom') continue;
    if (hiddenLegacy(id, values)) continue;
    try { registerMaterial(id, validateMaterial(renamed(id, values))); } catch { status('A saved preset needs to be set up again.', true); }
  }
}

function chooseMaterial(id) {
  if (busy || saving || presetEditor || document.body.dataset.step === 'confirm') return;
  if (id && id === activeMaterial && materialProfiles[id]) return;
  if (!id || id === 'custom' || !materialProfiles[id]) { openPreset(!id || id === 'custom' ? 'custom' : id); return; }
  $('material').value = id;
  savePrefs({material: id, materialPicked: true});
  applyMaterial();
  // A deliberate choice updates the shop-wide order, never stock or reservations.
  if (shopInventory.materials.some(item => item.id === id)) mutateInventory('/api/materials/touch', {id}).catch(() => {});
  requestNest();
}

async function openPreset(id) {
  if (!id) id = 'custom';
  if (busy || saving || presetEditor || illustratorHandoff || document.body.dataset.step === 'confirm') return;
  await refreshInventory().catch(() => {});
  if (presetEditor || busy || saving) return;
  clearTimeout(nestTimer);
  presetEditor = {id, values: materialValues(), selected: $('material').value, nestWidth: $('nest-width').value};
  presetEditor.revision = shopInventory.materials.find(item => item.id === id)?.revision || 0;
  if (materialProfiles[id]) setMaterialValues(materialProfiles[id]);
  else {
    $('preset-name').value = id === 'custom' ? '' : [...$('material').options].find(option => option.value === id).textContent;
    for (const field of ['roll-length', 'available-length', 'low-stock']) $(field).value = '';
  }
  const shared = shopInventory.materials.find(item => item.id === id);
  if (shared) $('available-length').value = shared.onHandMm == null ? '' : stockInput(shared.onHandMm, shared.profile.unit);
  presetEditor.savedValues = materialValues();
  $('inventory-status').textContent = inventoryReady ? '' : 'Shop stock is unavailable. Reconnect to update it.';
  $('material-usage').open = false;
  renderInventory();
  $('preset-title').textContent = id === 'custom' ? 'Add material' : 'Edit ' + $('preset-name').value;
  $('preset-error').hidden = true;
  $('preset-editor').hidden = false;
  $('material-dialog').showModal();
  $('preset-name').focus();
  $('material-advanced').open = false;
  renderMaterialButtons();
  renderActions();
}

function closePreset() {
  if (!presetEditor || $('save-material').disabled || inventoryBusy) return;
  const previous = presetEditor;
  presetEditor = null;
  setMaterialValues(previous.values);
  $('material').value = previous.selected;
  $('nest-width').value = previous.nestWidth;
  $('preset-editor').hidden = true;
  $('material-dialog').close();
  renderMaterialButtons();
  renderActions();
}

async function saveMaterial() {
  if (!presetEditor || inventoryBusy) return;
  $('save-material').disabled = true;
  try {
    const entered = materialValues();
    const shared = shopInventory.materials.find(item => item.id === presetEditor.id);
    if (shared && entered.unit === presetEditor.savedValues.unit && entered['available-length'] === presetEditor.savedValues['available-length']) {
      entered['available-length'] = shared.onHandMm == null ? '' : String(shared.onHandMm / EZNQueue.unitScale(entered.unit));
    }
    const values = validateMaterial(entered);
    const id = presetEditor.id === 'custom' ? 'material-' + EZNCrypto.randomUUID() : presetEditor.id;
    if (!(materialProfiles[id] && rollNameKey(materialProfiles[id]['preset-name']) === rollNameKey(values['preset-name'])) && Object.entries(materialProfiles).some(([key, item]) => key !== id && rollNameKey(item['preset-name']) === rollNameKey(values['preset-name']))) throw Error('A material with this name already exists.');
    await mutateInventory('/api/materials/save', {id, profile: values, revision: presetEditor.revision});
    savePrefs({material: id, nestWidth: String(Number(values.width) * EZNQueue.unitScale(values.unit) / 25.4)});
    presetEditor = null;
    $('preset-editor').hidden = true;
    $('material-dialog').close();
    $('material').value = id;
    applyMaterial(true);
    status('');
    renderActions();
    requestNest();
  } catch (error) {
    $('preset-error').textContent = error.message;
    $('preset-error').hidden = false;
    refreshInventory().catch(() => {});
  } finally {
    $('save-material').disabled = false;
  }
}

function applyMaterial(quiet) {
  const option = $('material').selectedOptions[0];
  activeMaterial = option.value;
  if (materialProfiles[option.value]) setMaterialValues(materialProfiles[option.value]);
  const named = option.dataset.name || (option.dataset.width ? option.textContent.split('·')[0].trim() : '');
  $('preset-name').value = named || ($('preset-name').value || 'Custom roll');
  if (option.dataset.width) {
    $('unit').value = option.dataset.unit || 'in';
    $('unit').dataset.current = $('unit').value;
    $('width').value = option.dataset.width;
    $('nest-width').value = String(Number((Number(option.dataset.width) * EZNQueue.unitScale(option.dataset.unit || 'in') / 25.4).toFixed(4)));
    $('roll').value = option.dataset.roll || option.dataset.width;
    for (const node of document.querySelectorAll('span[data-unit]')) node.textContent = $('unit').value;
  }
  renderMaterialButtons();
  if (!quiet) saveShop();
}

function saveShop() {
  return savePrefs({
    nestWidth: $('nest-width').value,
    material: $('material').value,
    thru: $('thru-name').value,
    kiss: $('kiss-name').value,
    cutPreset: $('cut-preset').value,
    genericCut: $('generic-cut').value,
    hotFolder: $('hot-folder').value,
    stagingOn: $('staging-on').checked,
    stagingFolder: $('staging-folder').value
  });
}

function applyCutPreset() {
  const names = CUT_PRESETS[$('cut-preset').value];
  if (!names) { renderCutLineNote(); return; }
  $('thru-name').value = names.thru;
  $('kiss-name').value = names.kiss;
  renderCutLineNote();
}

function matchCutPreset() {
  const thru = $('thru-name').value.trim();
  const kiss = $('kiss-name').value.trim();
  const match = Object.entries(CUT_PRESETS).find(([, names]) => names.thru === thru && names.kiss === kiss);
  $('cut-preset').value = match ? match[0] : 'custom';
  renderCutLineNote();
}

function watchWidth() {
  if (presetEditor) return;
  const width = $('width').value;
  const unit = $('unit').value;
  const match = [...$('material').options].find(option => option.dataset.unit === unit && option.dataset.width === width);
  $('material').value = match ? match.value : 'custom';
  renderMaterialButtons();
  renderActions();
}

function showLan(shop) {
  const on = $('lan').checked;
  $('lan-access').hidden = !on;
  $('lan-note').hidden = !on;
  $('lan-note').textContent = (shop && shop.warning) || 'Shop computers need the shop PIN before they can nest or send. Anyone on the shop LAN can Send to ONYX after that PIN. Do not share this network with guest WiFi.';
  const bits = [];
  if (shop && shop.url) bits.push(shop.url);
  if (shop && shop.addresses && shop.addresses.length) bits.push(shop.addresses[0]);
  $('lan-address').textContent = bits.filter(Boolean).join(' · ');
  $('lan-address').hidden = !on;
}

function showHotDefault(path) {
  $('hot-default').textContent = path ? 'Example shop preset: ' + path : '';
  if (!$('hot-folder').value && path) $('hot-folder').placeholder = path;
}

function outputUrlField() {
  const input = $('output-url');
  if (!input || input.disabled) return null;
  const value = input.value.trim();
  if (!value) return '';
  try {
    const url = new URL(value);
    if (url.protocol !== 'https:' || url.username || url.password || url.search || url.hash || (url.pathname && url.pathname !== '/')) return null;
    return url.origin;
  } catch {
    return null;
  }
}

function showOutputService(shop) {
  const input = $('output-url');
  if (!input || !shop) return;
  const locked = shop.outputUrlSource === 'environment';
  input.disabled = locked;
  if (document.activeElement !== input) input.value = shop.outputUrl || '';
  const destination = $('output-destination');
  if (destination) destination.textContent = shop.outputTelemetryUrl || 'https://output.jeezlabs.io/api/shop/telemetry';
  const note = $('output-url-note');
  if (note) {
    note.textContent = locked
      ? 'EZ_NEST_OUTPUT_URL is set for this run and overrides the saved address. Activity sharing stays off until you agree. Connecting to OUTPUT is optional.'
      : 'Leave blank for https://output.jeezlabs.io. Change it only on this computer. Another address has to match EZ_NEST_OUTPUT_URL, set when Ez Nest starts. Activity sharing stays off until you agree. Connecting to OUTPUT is optional.';
  }
}

function showRestart(shop) {
  const note = $('lan-restart');
  if (shop && shop.lanWaiting) {
    note.hidden = false;
    note.textContent = shop.shopCreated
      ? 'Your shop is ready. Restart the shop host to open its configured shop network.'
      : 'Create your shop on this computer, then restart the shop host. Existing shops can still use their shop PIN.';
    return;
  }
  if (!shop || !shop.restart) {
    note.hidden = true;
    note.textContent = '';
    return;
  }
  note.hidden = false;
  note.textContent = 'Shop network requires starting Ez Nest with --lan.';
}

function applyShop(shop) {
  $('app-version').textContent = (shop.version || '') + (shop.buildId ? ' · build ' + shop.buildId : '');
  $('onyx-pc').checked = shop.onyxPc === true;
  $('lan').checked = shop.runningLan === true;
  $('updates').checked = !!(shop && shop.updates === true);
  showOutputService(shop);
  $('update').hidden = !$('updates').checked;
  $('test-channel').checked = shop.channel === 'test';
  $('output-network').checked = shop.outputNetwork === true;
  const shareStock = $('share-stock-summary');
  const showNames = $('show-roll-names');
  if (shareStock && showNames) {
    shareStock.checked = STOCK_SHARE_ENDPOINT_READY && shop.shareStockSummary === true;
    showNames.checked = shop.showRollNames === true;
    shareStock.disabled = !hostComputer || !STOCK_SHARE_ENDPOINT_READY;
    const stockShare = $('settings-stock-share');
    if (stockShare) stockShare.hidden = !STOCK_SHARE_ENDPOINT_READY;
    showNames.disabled = !hostComputer;
  }
  if (shop.outputNote) $('output-note').textContent = shop.outputNote;
  if (shop.printer) $('printer').value = shop.printer;
  if (shop.setupComplete && !prefs().thru && shop.thru) $('thru-name').value = shop.thru;
  if (shop.setupComplete && !prefs().kiss && shop.kiss) $('kiss-name').value = shop.kiss;
  matchCutPreset();
  if (shop.setupComplete && shop.units) {
    $('unit').value = shop.units;
    convertUnit(shop.units);
  }
  showLan(shop);
  showRestart(shop);
  showHotDefault(shop.hotFolderDefault);
  showSetup(shop);
  renderCutLineNote();
  reportLink(shop);
}

function reportLink(shop) {
  const base = (shop && shop.issuesUrl) || $('report').getAttribute('href');
  try {
    const url = new URL(base);
    if (url.protocol !== 'https:' || url.username || url.password) return;
    $('report').href = url.toString();
    if ($('feedback-github')) $('feedback-github').textContent = url.hostname === 'github.com' ? 'Open GitHub' : 'Open report page';
  } catch { /* Keep the link that shipped with the page. */ }
  const email = shop && shop.supportEmail;
  if (typeof email === 'string' && email.includes('@') && !/\s/.test(email) && $('feedback-email')) {
    $('feedback-email').href = 'mailto:' + email;
    $('feedback-email').textContent = email;
  }
}

function showSetup(shop) {
  const panel = $('setup');
  if (!shop || shop.setupComplete || shop.setupDismissed) {
    panel.hidden = true;
    return;
  }
  // Optional printer/folder choices live in Settings, never a second onboarding gate.
  panel.hidden = true;
  if (!$('setup-thru').value) $('setup-thru').value = $('thru-name').value;
  if (!$('setup-kiss').value) $('setup-kiss').value = $('kiss-name').value;
  $('setup-units').value = $('unit').value || 'in';
  if (shop.hotFolder && !$('setup-hot').value) $('setup-hot').value = shop.hotFolder;
  if (shop.printer && !$('setup-printer').value) $('setup-printer').value = shop.printer;
  $('setup-onyx').checked = $('onyx-pc').checked;
}
function renderCutLineNote() {
  const short = name => String(name || '').replace(/^CutContour_/i, '') || 'not set';
  $('cut-line-names').textContent = short($('thru-name').value) + ', ' + short($('kiss-name').value);
  $('custom-cut-names').hidden = $('cut-preset').value !== 'custom';
  $('cut-preset-summary').textContent = $('cut-preset').selectedOptions[0]?.textContent || 'Your cut names';
  if (document.body.dataset.step === 'confirm' && !saving) updateSaveChoice();
}

function applyEzPreset(shop) {
  const preset = (shop && shop.preset) || {};
  $('onyx-pc').checked = $('setup-onyx').checked;
  $('setup-hot').value = $('setup-onyx').checked ? (preset.localHotFolder || '') : (preset.shareHotFolder || '');
  $('setup-printer').value = preset.printer || '';
  $('setup-thru').value = preset.thru || '';
  $('setup-kiss').value = preset.kiss || '';
  $('setup-units').value = preset.units || 'in';
  $('setup-error').hidden = true;
}

async function saveSetup(shop) {
  try {
    const previous = $('unit').dataset.current || $('unit').value;
    $('unit').value = $('setup-units').value;
    if ($('unit').value !== previous) convertUnit($('unit').value);
    $('thru-name').value = $('setup-thru').value.trim();
    $('kiss-name').value = $('setup-kiss').value.trim();
    matchCutPreset();
    $('printer').value = $('setup-printer').value.trim();
    $('onyx-pc').checked = $('setup-onyx').checked;
    $('hot-folder').value = $('setup-hot').value.trim();
    const result = await api('/api/setup', shopPayload({
      setupComplete: true,
      printer: $('printer').value,
      units: $('unit').value,
      thru: $('thru-name').value,
      kiss: $('kiss-name').value,
      hotFolder: $('hot-folder').value
    }));
    applyShop(result);
    saveShop();
    try {
      if ($('hot-folder').value.trim()) await saveHotFolder();
      else $('hot-error').hidden = true;
    } catch (error) {
      $('hot-error').hidden = false;
      $('hot-error').textContent = error.message;
    }
  } finally {
    // A folder problem is reported in Settings. The card does not stay over the job.
    $('setup').hidden = true;
    $('setup-error').hidden = true;
  }
  await autoLoadIllustrator();
}

function shopPayload(extra) {
  const payload = Object.assign({
    lan: $('lan').checked,
    onyxPc: $('onyx-pc').checked,
    updates: $('updates').checked,
    channel: $('test-channel').checked ? 'test' : 'stable',
    outputNetwork: $('output-network').checked,
    shareStockSummary: STOCK_SHARE_ENDPOINT_READY && $('share-stock-summary') ? $('share-stock-summary').checked : false,
    showRollNames: $('show-roll-names') ? $('show-roll-names').checked : false
  }, extra || {});
  const outputUrl = outputUrlField();
  if (outputUrl !== null) payload.outputUrl = outputUrl;
  return payload;
}

async function saveDeploy() {
  const result = await api('/api/shop', shopPayload({
    printer: $('printer').value.trim(),
    units: $('unit').value,
    thru: $('thru-name').value.trim(),
    kiss: $('kiss-name').value.trim()
  }));
  applyShop(result);
  if (result.restart && result.lan) status('Restart Ez Nest to open the shop network.');
  else if (result.restart) status('Shop network turns off after you restart Ez Nest.');
}

async function saveHotFolder() {
  const path = $('hot-folder').value.trim();
  $('hot-error').hidden = true;
  $('hot-error').textContent = '';
  try {
    const result = await api('/api/output/connect', {path});
    $('hot-folder').value = result.path || '';
    saveShop();
    status(result.path ? 'Default print folder saved.' : 'Choose a location when saving.');
    return true;
  } catch (error) {
    $('hot-error').hidden = false;
    $('hot-error').textContent = error.message;
    status(error.message, true);
    return false;
  }
}

async function prepareInsights() {
  const section = $('jl');
  if (!section) return;
  section.hidden = !hostComputer;
  if (!hostComputer) return;
  const fields = $('jl-fields'), status = $('jl-status'), errors = $('jl-errors'), offer = $('jl-offer');
  const keys = ['equipment','interest','width','team'];
  const boxes = [...section.querySelectorAll('[name="jl-material"]')];
  const generation = section.dataset.request = String(Number(section.dataset.request || 0)+1);
  fields.disabled = true;
  status.textContent = 'Checking sharing choices…';
  try {
    const saved = await api('/api/insights', {});
    if (section.dataset.request !== generation) return;
    errors.checked = saved.diagnostics;
    offer.checked = saved.capabilities;
    errors.disabled = !saved.available && !saved.diagnostics;
    offer.disabled = !saved.available && !saved.capabilities;
    for (const k of keys) $('jl-'+k).value = saved.profile?.[k] || (k==='interest'?'both':'unknown');
    boxes.forEach(b=>{b.checked=!!saved.profile?.materials.includes(b.value);});
    const read = () => ({diagnostics:errors.checked,profile:offer.checked ? {
      ...Object.fromEntries(keys.map(k=>[k,$('jl-'+k).value])),
      materials:boxes.filter(b=>b.checked).map(b=>b.value).sort()
    } : null});
    function preview(){
      $('jl-profile').hidden = !offer.checked;
      const v=read(), data=[];
      if (v.diagnostics) data.push(saved.preview.filter(p=>p.kind==='diagnostics').at(-1) ||
        {schema:'jeez-insights/1',product:'eznest',kind:'diagnostics',installation:'new random ID',day:'UTC day',os:'OS family',version:'app version',counts:Object.fromEntries('imports reviews importErrors timeouts under5s under30s over30s layouts nestErrors improvements gangRuns exports'.split(' ').map(k=>[k,0]))});
      if (v.profile) data.push({schema:'jeez-insights/1',product:'eznest',kind:'capabilities',installation:saved.preview.find(p=>p.kind==='capabilities')?.installation||'new random ID',revision:'profile revision',profile:v.profile});
      $('jl-preview').textContent=data.length?JSON.stringify(data,null,2):'Nothing shared through Jeez Labs.';
      $('jl-save').disabled=!!v.profile&&!v.profile.materials.length;
    }
    fields.onchange=()=>{preview();status.textContent=$('jl-save').disabled?'Choose at least one material.':'Apply to save these choices.';};
    $('jl-save').onclick=async()=>{
      fields.disabled=true;
      try {await api('/api/insights',read());await prepareInsights();}
      catch {status.textContent='Could not confirm changes. Reopen Settings to check.';fields.disabled=false;}
    };
    fields.disabled=false;
    preview();
    status.textContent=!saved.available?'Sending is paused on this computer.':saved.pending?'Saved. Reports waiting to sync.':'Saved choices shown above.';
  } catch {status.textContent='Sharing controls unavailable. Nesting is unaffected.';}
}

async function refreshCounterSharing() {
  const control = $('counter-sharing'), note = $('counter-sharing-status');
  control.disabled = true;
  try {
    const value = await fetchJsonRetry('/api/nest-counter');
    control.checked = value.sharingEnabled === true;
    control.disabled = !hostComputer;
    note.textContent = !hostComputer ? 'Change this on the shop host PC.' : (value.reporting === 'paused' && value.sharingEnabled ? 'Reporting is paused by this computer’s privacy settings.' : 'Changes save immediately.');
  } catch { note.textContent = 'Could not load sharing preferences. Try opening Settings again.'; }
}

async function saveCounterSharing() {
  const control = $('counter-sharing'), note = $('counter-sharing-status');
  control.disabled = true;
  try {
    const value = await api('/api/nest-counter/sharing', {enabled: control.checked});
    control.checked = value.sharingEnabled === true;
    note.textContent = value.reporting === 'automatic' ? 'Sharing on. Your local count is unchanged.' : 'Sharing paused. Your local count keeps working.';
  } catch (error) { await refreshCounterSharing(); note.textContent = error.message; }
  finally { control.disabled = !hostComputer; }
}

async function saveSettings() {
  const button = $('save-settings'), note = $('settings-saved');
  const controls = [...$('settings').querySelectorAll('input, select, button')].map(node => [node, node.disabled]);
  controls.forEach(([node]) => { node.disabled = true; });
  button.disabled = true; note.textContent = 'Saving…'; note.classList.remove('error');
  try {
    cutMapping();
    if (!await saveHotFolder()) throw Error($('hot-error').textContent);
    await saveDeploy();
    await refreshStockPreview();
    if (!saveShop() || !savePrefs({undo: $('allow-undo').checked})) throw Error('This browser could not save your preferences.');
    note.textContent = 'Saved.';
  } catch (error) {
    note.textContent = 'Could not save all settings. ' + error.message;
    note.classList.add('error');
  } finally { controls.forEach(([node, disabled]) => { node.disabled = disabled; }); }
}

function reviewCutOutlines(file, review) {
  const dialog = $('cut-review'), pages = $('cut-review-pages'), choice = $('cut-review-operation');
  const duplicate = review.kind === 'duplicate';
  const accept = $('cut-review-accept');
  $('cut-review-file').textContent = file.name;
  $('cut-review-title').textContent = duplicate ? 'Which cut should we keep?' : 'Are these the cut lines?';
  const summary = $('cut-review-summary'), count = review.count.toLocaleString();
  if (duplicate) {
    summary.textContent = review.count === 1
      ? 'The highlighted outline has both a through cut and a kiss cut. Choose one to keep.'
      : `Each of the ${count} highlighted outlines has both a through cut and a kiss cut. Choose one type for all highlighted outlines.`;
  } else {
    summary.textContent = review.filledCount
      ? review.filledCount === review.count
        ? 'Found ' + count + ' sticker outlines on the cut layer. Check the edges, then choose how to cut them.'
        : count + ' outlines, including ' + review.filledCount.toLocaleString() + ' from filled shapes on the cut layer. Check the edges and choose how to cut them.'
      : count + ' closed outlines have no cut name. Check the highlighted lines, then choose how they should cut.';
  }
  accept.textContent = duplicate ? 'Keep selected cut' : 'Use these cut lines';
  choice.value = ''; accept.disabled = true;
  pages.replaceChildren();
  for (const preview of review.pages) {
    const section = document.createElement('section'), svg = document.createElementNS(NS, 'svg');
    const title = document.createElement('h3'); title.textContent = 'Page ' + preview.page;
    svg.setAttribute('viewBox', preview.viewBox.join(' '));
    svg.setAttribute('role', 'img');
    svg.setAttribute('aria-label', duplicate ? 'Outlines with both cut types highlighted' : 'Artwork with proposed cut outlines highlighted');
    const image = document.createElementNS(NS, 'image');
    ['x', 'y', 'width', 'height'].forEach((key, index) => image.setAttribute(key, preview.viewBox[index]));
    image.setAttribute('href', preview.image); svg.append(image);
    for (const outline of preview.paths) {
      const path = document.createElementNS(NS, 'path'); path.setAttribute('d', outline.d);
      path.setAttribute('vector-effect', 'non-scaling-stroke'); svg.append(path);
    }
    const viewport = document.createElement('div'); viewport.className = 'cut-review-viewport'; viewport.append(svg);
    const label = document.createElement('label'); label.textContent = 'Zoom';
    const zoom = document.createElement('input'); zoom.type = 'range'; zoom.min = 1; zoom.max = 8; zoom.step = .5; zoom.value = 1;
    zoom.setAttribute('aria-label', 'Zoom page ' + preview.page);
    zoom.oninput = () => { svg.style.width = (zoom.value * 100) + '%'; svg.style.height = (zoom.value * 320) + 'px'; };
    label.append(zoom); section.append(title, viewport, label); pages.append(section);
  }
  return new Promise(resolve => {
    const finish = accepted => {
      const operation = choice.value;
      if (accepted && !['kiss', 'thru'].includes(operation)) return;
      dialog.removeEventListener('cancel', cancel); choice.onchange = null;
      $('cut-review-cancel').onclick = null; accept.onclick = null;
      dialog.close(); pages.replaceChildren();
      if (!accepted) return resolve(null);
      const approval = {id:review.id, sourceHash:review.sourceHash, operation};
      if (!duplicate) approval.pages = review.pages.map(preview => preview.page);
      resolve(approval);
    };
    const cancel = event => { event.preventDefault(); finish(false); };
    choice.onchange = () => { accept.disabled = !choice.value; pages.dataset.operation = choice.value; };
    pages.dataset.operation = '';
    dialog.addEventListener('cancel', cancel);
    $('cut-review-cancel').onclick = () => finish(false);
    accept.onclick = () => finish(true);
    dialog.showModal(); $('cut-review-cancel').focus();
  });
}

function reviewPreparation(file, data) {
  const dialog = $('preparation-review'), pieces = $('preparation-pieces');
  $('preparation-file').textContent = file.name;
  pieces.replaceChildren();
  for (const part of data.parts.filter(part => part.preparationNotes?.length)) {
    const card = document.createElement('article');
    const image = document.createElement('img'); image.src = part.preview; image.alt = part.name;
    const name = document.createElement('strong'); name.textContent = part.name;
    const note = document.createElement('p'); note.textContent = part.preparationNotes.join('. ') + '.';
    card.append(image, name, note); pieces.append(card);
  }
  return new Promise(resolve => {
    const finish = accepted => {
      dialog.removeEventListener('cancel', cancel);
      $('preparation-cancel').onclick = null; $('preparation-accept').onclick = null;
      dialog.close(); pieces.replaceChildren(); resolve(accepted);
    };
    const cancel = event => { event.preventDefault(); finish(false); };
    dialog.addEventListener('cancel', cancel);
    $('preparation-cancel').onclick = () => finish(false);
    $('preparation-accept').onclick = () => finish(true);
    dialog.showModal(); $('preparation-cancel').focus();
  });
}

function reviewGuides(file, review) {
  const dialog = $('guide-review');
  $('guide-file').textContent = file.name;
  const count = review.lines.length;
  $('guide-summary').textContent = count + ' dashed lines may be guides. Exclude them only if they are not intended cuts or perforations.';
  const pages = $('guide-pages'); pages.replaceChildren();
  for (const preview of review.pages) {
    const section = document.createElement('section');
    const title = document.createElement('h3'); title.textContent = 'Page ' + preview.page;
    const svg = document.createElementNS(NS, 'svg');
    svg.setAttribute('viewBox', preview.viewBox.join(' '));
    svg.setAttribute('role', 'img'); svg.setAttribute('aria-label', 'Cut outlines with possible guides highlighted');
    // Draw highlighted candidates last so crossings stay visible.
    for (const outline of [...preview.paths].sort((a,b) => Number(a.guide)-Number(b.guide))) {
      const path = document.createElementNS(NS, 'path'); path.setAttribute('d', outline.d);
      path.setAttribute('class', outline.guide ? 'possible-guide' : 'review-cut');
      path.setAttribute('vector-effect', 'non-scaling-stroke'); svg.append(path);
    }
    const note = document.createElement('p'); note.className = 'hint';
    note.textContent = review.lines.filter(line => line.page === preview.page).map(line => (line.lengthMm / 25.4).toFixed(2) + ' in').join(' · ');
    section.append(title, svg, note); pages.append(section);
  }
  $('guide-exclude').textContent = 'Exclude ' + count + ' lines and continue';
  return new Promise(resolve => {
    const finish = accepted => {
      dialog.removeEventListener('cancel', cancel);
      $('guide-cancel').onclick = null; $('guide-exclude').onclick = null;
      dialog.close(); pages.replaceChildren();
      resolve(accepted ? {id: review.id, sourceHash: review.sourceHash, excludedIds: review.lines.map(line => line.id)} : null);
    };
    const cancel = event => { event.preventDefault(); finish(false); };
    dialog.addEventListener('cancel', cancel);
    $('guide-cancel').onclick = () => finish(false);
    $('guide-exclude').onclick = () => finish(true);
    dialog.showModal(); $('guide-cancel').focus();
  });
}

function showImportError(error) {
  // A rejected new file must not invalidate a previously checked layout.
  if (current?.result) showResult(current);
  else if (!kits.length) { showScreen('drop'); renderActions(); }
  status(error.message, !error.importCancelled);
}

// Retry only one known spot vs. one known layer, using the original spot.
// No profile edits. Never infer a cut type from the display color.
function conflictingCutLabel(request, error) {
  if (request.cutApproval || request.duplicateApproval || request.guideApproval || error.cutReview || error.guideReview) return null;
  const match = /^Conflicting cut types for spot ([^/\r\n]+) on layer ([^/\r\n]+)\. Correct the shop mapping or source file\.$/.exec(error.message);
  if (!match) return null;
  const exact = (source, name) => request.cutMapping.rules.find(rule =>
    rule.source === source && rule.match === 'exact' && rule.name === name && ['thru', 'kiss'].includes(rule.operation));
  const spot = exact('spot', match[1]), layer = exact('layer', match[2]);
  if (!spot || !layer || spot.operation === layer.operation) return null;
  const rules = request.cutMapping.rules.map(rule => rule === layer ? {...rule, operation: spot.operation} : rule);
  return {spot, layer, mapping: EZNCuts.validate({...request.cutMapping, rules})};
}

function uniformSpotCuts(data, spot) {
  // Fail closed on mixed, unnamed, removed, or otherwise prepared paths.
  // Every single retained stroke must independently name this same spot.
  if (!data.artworkPreserved || data.preparationReview || data.excludedGuideCount !== 0 ||
      data.registrationPaintRemoved !== 0 || data.warnings?.length !== 1 ||
      !data.warnings[0].startsWith('Original artwork and existing bleed retained without resizing.') ||
      !Array.isArray(data.parts) || !data.parts.length) return 0;
  let count = 0;
  for (const part of data.parts) {
    const cuts = part.previewCuts;
    if (!Array.isArray(cuts) || !cuts.length || part.cutRefs?.length || part.preparationNotes?.length ||
        !['thru','kiss','contour'].every(op => part.cutCounts?.[op] === (op === spot.operation ? cuts.length : 0)) ||
        !cuts.every(cut => cut.sourceSpot === spot.name && cut.operation === spot.operation)) return 0;
    count += cuts.length;
  }
  return count;
}

async function reviewCutLabel(file, request, conflict, originalError) {
  const {spot, layer, mapping} = conflict;
  status('Checking the cut color on every outline…');
  // This is a single probe, never a loop through further mapping or review fallbacks.
  let data;
  try { data = await api('/api/document/import-file', {...request, cutMapping: mapping}, file); }
  catch (error) {
    if (error.cutReview || error.guideReview || /conflicting cut types|unspecified cut type/i.test(error.message)) throw originalError;
    throw error;
  }
  const count = uniformSpotCuts(data, spot);
  if (!count) throw originalError;
  const type = spot.operation === 'thru' ? 'through' : 'kiss';
  const effect = spot.operation === 'thru' ? 'Cut through the backing.' : 'Leave the backing intact.';
  const prompt = `Use ${count.toLocaleString()} ${type} ${count === 1 ? 'cut' : 'cuts'} for this file?\n\n` +
    `${file.name}\nEvery outline uses “${spot.name}”, but the layer is named “${layer.name}”.\n\n${effect} Your shop settings stay the same.`;
  if (!window.confirm(prompt)) {
    const cancelled = Error('File not added. Cut review cancelled.');
    cancelled.importCancelled = true;
    throw cancelled;
  }
  return data;
}

async function importPdf(file, operation) {
  const mapping = EZNCuts.defaults();
  mapping.rules.push(
    {source: 'layer', match: 'exact', name: 'thru-cut', operation: 'thru'},
    {source: 'layer', match: 'exact', name: 'kiss cut', operation: 'kiss'});
  mapping.genericOperation = operation;
  const request = {preserveArtwork: true, cutSpot: 'CutContour', cutMapping: EZNCuts.validate(mapping)};
  for (;;) {
    try { return await api('/api/document/import-file', request, file); }
    catch (error) {
      const conflict = conflictingCutLabel(request, error);
      if (conflict) return reviewCutLabel(file, request, conflict, error);
      const duplicate = error.cutReview?.kind === 'duplicate';
      const approvalKey = duplicate ? 'duplicateApproval' : 'cutApproval';
      if (error.cutReview && !request[approvalKey]) {
        const approval = await reviewCutOutlines(file, error.cutReview);
        if (!approval) { const cancelled = Error('File not added. Cut review cancelled.'); cancelled.importCancelled = true; throw cancelled; }
        request[approvalKey] = approval;
        status(duplicate ? 'Keeping the selected cut type…' : 'Preparing the reviewed stickers…');
      } else if (error.guideReview && !request.guideApproval) {
        const approval = await reviewGuides(file, error.guideReview);
        if (!approval) { const cancelled = Error('File not added. Guide review cancelled.'); cancelled.importCancelled = true; throw cancelled; }
        request.guideApproval = approval;
        status('Reading file with the reviewed guides excluded…');
      } else throw error;
    }
  }
}

async function readEntry(file) {
  $('import-filename').textContent = file.name;
  const pdf = /\.(pdf|ai)$/i.test(file.name);
  if (!pdf && !/\.svg$/i.test(file.name)) throw Error(file.name + ' is not SVG, PDF, or PDF-compatible AI.');
  if (!pdf && file.size > 8_000_000) throw Error(file.name + ' is too large for the SVG reader. Export it as a PDF to import large artwork.');
  let data, revision, unresolvedCut = false;
  if (pdf) {
    if (file.size > 32_000_000) status('Preparing large artwork… This can take a few minutes.');
    const chosen = $('generic-cut').value;
    try {
      data = await importPdf(file, chosen);
    } catch (error) {
      if (!chosen && /unspecified cut type/i.test(error.message)) {
        data = await importPdf(file, 'contour');
        unresolvedCut = true;
      } else throw error;
    }
    if (data.preparationReview && !await reviewPreparation(file, data)) throw Error('Import cancelled. Your original file is unchanged.');
    data.reviewed = true;
    data.format = 'pdf';
    revision = data.documentId;
  } else {
    const text = await file.text();
    data = EZNSVG.importSVG(text, file.name);
    data.format = 'svg';
    revision = await sha256(new TextEncoder().encode(text));
  }
  return {
    id: 'web-' + revision.slice(0, 12) + '-' + (fileSerial++), name: file.name, sourceFile: file.name, revision,
    origin: 'files', role: 'required', customer: '', order: '', kit: '', materialId: 'web-roll',
    sets: 1, selected: true, status: 'ready', data, file, unresolved: unresolvedCut
  };
}

async function importFiles(fileList, replace) {
  if (presetEditor) throw Error('Save or cancel the preset before adding files.');
  const files = [...fileList].filter(Boolean);
  if (!files.length || busy || importing || saving) return;
  if (illustratorHandoff && !replace) throw Error('Start over before adding files to another Illustrator attempt.');
  const incomingPdf = files.some(file => /\.(pdf|ai)$/i.test(file.name));
  const incomingSvg = files.some(file => /\.svg$/i.test(file.name));
  const havePdf = !replace && [...kits, ...stickers].some(entry => entry.data?.format === 'pdf');
  const haveSvg = !replace && [...kits, ...stickers].some(entry => entry.data?.format === 'svg');
  if ((incomingPdf && incomingSvg) || (incomingPdf && haveSvg) || (incomingSvg && havePdf)) {
    throw Error('Nest SVG files in one batch and PDF files in another. That keeps the original artwork.');
  }
  importing = true;
  renderActions();
  status('Reading ' + files.length + (files.length === 1 ? ' file…' : ' files…'));
  const entries = [];
  try {
    await flushDraft();
    for (const file of files) {
      status(files.length > 1 ? `Loading file ${entries.length + 1} of ${files.length}…` : 'Preparing artwork and cut lines…');
      try { entries.push(await readEntry(file)); }
      catch (error) {
        if (!error.importCancelled) error.message = file.name + ': ' + error.message + (files.length > 1 ? ' No files from this selection were added.' : '');
        throw error;
      }
    }
    // Commit the new draft before replacing the visible job. A failed save or
    // import keeps the previous draft and layout intact.
    draftNotice('Saving…');
    status('Saving your job…');
    await persistDraft(draftSnapshot(replace ? entries : [...kits, ...entries, ...stickers], replace ? {sets:'1','sticker-mix-limit':'100','sticker-mix-material':'','sticker-mix-skip':false} : {}, replace ? null : illustratorHandoff));
  } catch (error) {
    draftNotice(kits.length ? 'Previous job kept' : '');
    throw error;
  } finally {
    importing = false;
    renderActions();
    pendingRenest = false;
  }
  if (replace) nextKit();
  kits = replace ? entries : kits.concat(entries);
  current = null;
  blockReason = '';
  leaving = false;
  renderFiles();
  requestNest(false);
  draftError = null;
  draftNotice('Saved · You can come back later');
  status('File ready. Click Start nesting.');
  await automaticStickerMix().catch(error => stickerMixMessage(error.message));
}

function renameCut(markup, from, to) {
  const renamed = markup
    .replaceAll('data-name="' + from + '"', 'data-name="' + to + '"')
    .replaceAll('id="' + from + '"', 'id="' + to + '"');
  if (renamed !== markup) return renamed;
  const doc = new DOMParser().parseFromString('<svg xmlns="' + NS + '">' + markup + '</svg>', 'image/svg+xml');
  const group = doc.createElementNS(NS, 'g');
  group.setAttribute('id', to);
  group.setAttribute('data-name', to);
  while (doc.documentElement.firstChild) group.appendChild(doc.documentElement.firstChild);
  return new XMLSerializer().serializeToString(group).replace(/ xmlns="[^"]*"/, '');
}

let cutChoice = 'kiss';

function selectCut(operation) {
  if (busy || saving || !unresolved()) return;
  if (!plainContour()) {
    chooseCut(operation);
    return;
  }
  cutChoice = operation === 'thru' ? 'thru' : 'kiss';
  $('choose-kiss').setAttribute('aria-pressed', cutChoice === 'kiss' ? 'true' : 'false');
  $('choose-thru').setAttribute('aria-pressed', cutChoice === 'thru' ? 'true' : 'false');
}

function confirmCut() {
  if (busy || saving || !plainContour()) return;
  chooseCut(cutChoice === 'thru' ? 'thru' : 'kiss');
}

async function chooseCut(operation) {
  if (busy || saving || !unresolved()) return;
  const output = operation === 'kiss' ? $('kiss-name').value.trim() : $('thru-name').value.trim();
  const entries = [...kits, ...stickers];
  if (entries.some(entry => entry.data?.format === 'pdf')) {
    $('generic-cut').value = operation;
    importing = true; renderActions();
    let changed = false;
    try {
      const loaded = new Map(), replacements = [];
      for (const entry of entries) {
        if (!entry.data.parts.some(part => (part.cutRefs || []).length)) { replacements.push(entry); continue; }
        if (!entry.file) {
          const response = await fetch('/api/document/source/' + encodeURIComponent(entry.data.documentId), {headers:withToken({})});
          if (!response.ok) throw Error('Saved artwork is unavailable. Try again on the shop network.');
          entry.file = new File([await response.blob()], entry.sourceFile || entry.name, {type:'application/pdf'});
        }
        if (!loaded.has(entry.file)) loaded.set(entry.file, await readEntry(entry.file));
        const fresh = loaded.get(entry.file);
        let data = fresh.data;
        if (entry.data.selectedPieceIds) {
          const parts = data.parts.filter(part => entry.data.selectedPieceIds.includes(part.pdfPieceId || part.id));
          if (parts.length !== entry.data.parts.length) throw Error('The selected stickers changed. Re-add the sticker file.');
          data = {...data, parts: parts.map(part => ({...part, quantity:1})), selectedPieceIds: entry.data.selectedPieceIds};
        }
        replacements.push({...entry, revision:fresh.revision, data, unresolved:false});
      }
      kits = replacements.filter(entry => entry.role !== 'fill');
      stickers = replacements.filter(entry => entry.role === 'fill');
      renderFiles(); renderStickers();
      changed = true;
    } catch (error) {
      showImportError(error);
    } finally {
      $('generic-cut').value = '';
      importing = false; renderActions();
    }
    if (changed) requestNest();
    return;
  }
  for (const entry of entries) {
    for (const part of entry.data?.parts || []) {
      const unknowns = (part.cutRefs || []).filter(ref => !['thru', 'kiss', 'regmark'].includes(mappedOperation(ref.source, ref.name)));
      if (part.svg && part.svg.markup) {
        let markup = part.svg.markup;
        for (const ref of unknowns) markup = renameCut(markup, ref.name, output);
        part.svg.markup = markup;
      }
      if (!unknowns.length) continue;
      part.cutRefs = (part.cutRefs || []).filter(ref => !unknowns.includes(ref));
      part.cutRefs.push({source: 'spot', name: output});
    }
    entry.unresolved = false;
  }
  blockReason = '';
  requestNest();
}

function restoreJob(state) {
  const job = state.requestJob || state.job;
  if (!job?.productionJobs?.length || job.materialId !== 'web-roll') return;
  const allParts = [...job.parts, ...(job.fillJobs || []).flatMap(fill => fill.parts)];
  const entries = [...job.productionJobs, ...(job.fillJobs || []).map(fill => fill.source)].map(source => {
    const document = job.documentSources?.[source.id];
    const parts = allParts.filter(part => part.sourceJobId === source.id).map(part => ({
      ...part, id: part.originalPartId, quantity: part.perSet || 1
    }));
    return {...source, origin: 'files', selected: true, status: 'ready', data: {
      ...(document || {}), format: document ? 'pdf' : 'svg',
      svgSource: job.svgSources?.[source.id], parts, selectedPieceIds:source.selectedPieceIds
    }};
  });
  kits = entries.filter(entry => entry.role !== 'fill');
  stickers = entries.filter(entry => entry.role === 'fill');
  fileSerial = Math.max(entries.length, ...entries.map(entry => Number(entry.id.match(/^web-[^-]+-(\d+)/)?.[1] || 0) + 1));
  const options = job.webOptions || {};
  $('print-layout').value = job.settings?.continuous ? 'continuous' : 'sections';
  const settings = job.settings;
  if (['mm', 'in', 'cm'].includes(options.units)) $('unit').value = options.units;
  $('unit').dataset.current = $('unit').value;
  const factor = scale();
  $('roll-cost').value = options.rollCost ?? '';
  $('roll-length').value = options.fullRollLengthMm == null ? '' : options.fullRollLengthMm / factor;
  for (const node of document.querySelectorAll('span[data-unit]')) node.textContent = $('unit').value;
  if (options.material && [...$('material').options].some(option => option.value === options.material)) $('material').value = options.material;
  $('preset-name').value = job.materialName || job.media?.name || 'Custom roll';
  $('width').value = (job.media?.maxPrintableMm || settings.width) / factor;
  $('nest-width').value = settings.width / 25.4;
  for (const [id, key] of [['available-length', 'maxLength'], ['gap', 'gap'], ['roll', 'rollWidth'], ['sheet', 'sheetLength'], ['mark-margin', 'markMargin']]) {
    $(id).value = settings[key] == null ? '' : settings[key] / factor;
  }
  if (settings.continuous && options.sectionLengthMm != null) $('sheet').value = options.sectionLengthMm / factor;
  $('margin').value = (settings.edgeMargin ?? (settings.margin - (settings.markMargin || 0))) / factor;
  setNestingEffort(prefs().nestingSeconds ?? settings.seconds);
  $('rotations').value = settings.rotations == null ? 'free' : settings.rotations.join(',');
  $('auto-bleed').value = (settings.autoBleedMm || 0) / 25.4;
  $('draw-marks').checked = settings.drawRegmarks === true;
  $('cost').value = settings.costPerSquareMeter ?? '';
  $('bleed').value = job.outputProfile?.bleedMm || 0;
  $('sets').value = kits.every(entry => entry.sets === kits[0].sets) ? kits[0].sets : (options.sets || 1);
  const mapping = job.outputProfile?.cutMapping;
  if (mapping?.outputs) {
    $('thru-name').value = mapping.outputs.thru.spot;
    $('kiss-name').value = mapping.outputs.kiss.spot;
    matchCutPreset();
  }
  $('generic-cut').value = options.genericCut || '';
  $('sticker-mix-limit').value = String(job.fillMaxPieces || 100);
  if (job.illustrator) illustratorHandoff = {...job.illustrator, documentId: kits[0].revision};
  activeMaterial = $('material').value;
  renderMaterialButtons();
  renderFiles();
  renderStickers();
  $('sticker-picker').close();
  showWidth();
}

let outputSharing = null;
let hostComputer = false;
let lastCheckInText = '';
function renderOutputSharing(info) {
  outputSharing = info;
  $('output-settings').dataset.configured = String(!!info.configured);
  const source = info.connection;
  const paired = source === 'paired';
  const launch = source === 'environment' || source === 'environment-invalid';
  const connected = paired || launch;
  $('output-connect-shop').hidden = !paired;
  $('output-connect-shop').textContent = !paired ? '' : (info.shopName ? 'Connected to ' + info.shopName + '.' : 'Connected to OUTPUT');
  $('output-pair').hidden = paired || launch || source === 'disabled';
  $('output-disconnect').hidden = !paired;
  $('output-reconnect').hidden = !paired || info.paused;
  $('output-check-now').hidden = !connected || info.paused;
  $('output-pair').disabled = $('output-pair').hidden || info.paused;
  $('output-disconnect').disabled = !paired || info.paused;
  const connectStatus = $('output-connect-status');
  connectStatus.classList.remove('error');
  if (info.paused) connectStatus.textContent = 'Sharing is paused during installation or recovery.';
  else if (launch) connectStatus.textContent = 'This computer uses OUTPUT launch settings. A pairing code is not used while those settings are present.';
  else if (source === 'disabled') connectStatus.textContent = 'OUTPUT delivery is turned off for this run.';
  else if (paired) connectStatus.textContent = [lastCheckInText || 'Choose Check now to confirm the last check-in.', info.requiresConsent ? 'Review the sharing details below, then choose Enable sharing.' : ''].filter(Boolean).join(' ');
  else connectStatus.textContent = 'This computer is not connected. Choose Connect this computer to use your existing OUTPUT shop.';
  $('telemetry-agree').checked = false;
  $('telemetry-agree').disabled = !info.configured || info.enabled || info.paused;
  $('telemetry-enable').disabled = true;
  $('telemetry-stop').disabled = !info.enabled || info.paused;
  $('telemetry-kinds').textContent = info.eventTypes.join(', ');
  $('telemetry-bands').textContent = 'Measurement range widths (null means unknown; 0 means zero): ' + Object.entries(info.bands).map(([key, step]) => key + ': ' + step).join('; ') + '.';
  const bands = Object.fromEntries(Object.entries(info.bands).map(([key, step]) => [key, `[${step},${step * 2})`]));
  $('telemetry-preview').textContent = JSON.stringify({schema: info.schema, requestId: '00000000-0000-5000-8000-000000000001', kind: 'nest.created', instanceId: info.instanceId, nestId: '00000000000000000000000000000001', occurredAt: '2026-01-01T00:00:00.000000Z', appVersion: info.appVersion, materialClass: 'moto_regular', bands}, null, 2);
  $('telemetry-status').textContent = info.paused ? 'Sharing paused during installation or recovery. Refresh after the host restarts to change sharing settings.' : !info.configured ? 'Off. Connect this computer to OUTPUT, then review the fields below.' : info.enabled ? `Sharing new activity. ${info.pendingEvents} pending. ${info.withheldEvents} invalid observations kept only on this host. ${info.lastError || (info.lastDeliveredAt ? 'Last receipt: ' + info.lastDeliveredAt : 'No confirmed delivery yet.')}` : 'Off. Activity sharing stays off until you agree. The account connection stays in place.';
}
async function refreshOutputSharing() {
  try {
    const response = await fetch('/api/telemetry/output', {headers: {'X-EZ-Token': token}});
    if (!response.ok) throw Error('Review and manage OUTPUT sharing on the host computer.');
    renderOutputSharing(await response.json());
  } catch (error) {
    outputSharing = null;
    $('telemetry-agree').disabled = $('telemetry-enable').disabled = $('telemetry-stop').disabled = true;
    $('telemetry-status').textContent = error.message;
  }
}
async function disconnectOutput() {
  if (!window.confirm('Disconnect this computer from OUTPUT? Nesting, saving, and stock keep working on this computer.')) return;
  $('output-disconnect').disabled = true;
  try {
    renderOutputSharing(await api('/api/telemetry/output/disconnect', {}));
    await refreshOutputLink();
  } catch (error) {
    $('output-connect-status').textContent = error.message;
    $('output-connect-status').classList.add('error');
    refreshOutputSharing().catch(() => {});
  }
}
async function refreshStockPreview() {
  const preview = $('stock-output-preview');
  if (!preview) return;
  const names = $('show-roll-names') && $('show-roll-names').checked ? '1' : '0';
  try {
    const info = await fetchJsonRetry('/api/stock/output?names=' + names);
    preview.textContent = JSON.stringify(info.preview, null, 2);
    const note = $('stock-output-note');
    if (!note) return;
    if (!hostComputer) note.textContent = 'Change this on the shop computer.';
    else if (!$('share-stock-summary').checked) note.textContent = 'Sharing is off. Nothing is sent until you turn it on and this computer is paired.';
    else if (!info.paired) note.textContent = 'Sharing is on. Nothing is sent until this computer is paired.';
    else note.textContent = 'This is the stock summary sent to OUTPUT.';
  } catch {
    preview.textContent = '';
    if ($('stock-output-note')) $('stock-output-note').textContent = 'The preview is unavailable.';
  }
}

async function changeOutputSharing(enable) {
  if (enable && (!outputSharing || outputSharing.paused || !$('telemetry-agree').checked)) return;
  $('telemetry-enable').disabled = $('telemetry-stop').disabled = true;
  try {
    const data = enable ? {revision: outputSharing.revision, version: outputSharing.consentVersion, configurationId: outputSharing.configurationId, confirmed: true} : {};
    renderOutputSharing(await api('/api/telemetry/output/' + (enable ? 'consent' : 'revoke'), data));
  } catch (error) {
    $('telemetry-status').textContent = error.message + ' Refresh sharing status before trying again.';
    outputSharing = null;
    $('telemetry-agree').checked = false;
    $('telemetry-agree').disabled = true;
  }
}

async function boot() {
  closeSettingsFolds();
  await ensureLibraries();
  const stored = prefs();
  setNestingEffort(stored.nestingSeconds);
  loadMaterialProfiles(stored);
  if (stored.material && [...$('material').options].some(option => option.value === stored.material)) {
    $('material').value = stored.material;
    applyMaterial(true);
  }

  if (stored.thru) $('thru-name').value = stored.thru;
  if (stored.kiss) $('kiss-name').value = stored.kiss;
  if (stored.thru || stored.kiss) matchCutPreset();
  if (['', 'thru', 'kiss', 'contour'].includes(stored.genericCut)) $('generic-cut').value = stored.genericCut;
  $('staging-on').checked = stored.stagingOn === true;
  if (stored.stagingFolder) $('staging-folder').value = stored.stagingFolder;
  $('staging-row').hidden = !$('staging-on').checked;
  renderMaterialButtons();
  $('allow-undo').checked = stored.undo === true;
  $('allow-hold').checked = stored.hold === true;
  await ensureLibraries();
  await ensureStyles();
  let session = await EZNShop.start();
  hostComputer = session.localPC === true;
  $('settings-backup').hidden = !hostComputer;
  token = session.token || '';
  localSave = browserSaveAvailable();
  renderOutputLink(session.outputLink, session.localPC);
  renderOutputRequired(session);
  if (session.accessRemoved) status('Your access was removed.', true);
  if (session.localPC && session.pinWeak && !session.shopIdentity?.created) {
    await window.EZNStartup?.reveal();
    await requireHostPinReset();
    session = await fetchJsonRetry('/api/session');
  }
  if (session.localPC && $('shop-pin') && !session.shopIdentity?.created) {
    $('shop-pin').hidden = false;
    showPinNotices(session);
  } else if (!session.localPC && !session.authenticated) {
    await window.EZNStartup?.reveal();
    await requireShopPin(session);
    $('logout').hidden = false;
  } else if (!session.localPC) {
    $('logout').hidden = false;
  }
  await refreshInventory().catch(() => {});
  if (inventoryReady && !legacyRollUnconfirmed() && shopInventory.materials.some(item => item.id === stored.material)) $('material').value = stored.material;
  if (inventoryReady && shopInventory.materials.some(item => item.id === $('material').value)) applyMaterial(true);
  renderMaterialButtons();
  try {
    const folder = await fetchJson('/api/output', 5000);
    if (folder.path) $('hot-folder').value = folder.path;
    else if (stored.hotFolder) $('hot-folder').value = stored.hotFolder;
  } catch { /* The folder status is optional. */ }
  try {
    applyShop(await fetchJson('/api/shop', 5000));
  } catch { /* Shop network settings stay off when the lookup does not answer. */ }
  const state = await fetchJsonRetry('/api/state');
  const savedDraft = await fetchJsonRetry('/api/work/draft');
  draftRevision = savedDraft.revision;
  const resumeDraft = savedDraft.draft && !(savedDraft.runId === state.id && ['running','ready'].includes(state.status));
  if (['running', 'ready'].includes(state.status)) restoreJob(state);
  if (state.status === 'running') { busy = true; showScreen('nest'); renderActions(); setTimeout(poll, 300); }
  else if (state.status === 'ready' && state.manifest) showResult(state);
  else { showScreen('drop'); status(''); }
  if (resumeDraft) restoreDraft(savedDraft);
  draftEnabled = true;
  renderActions();
  refreshUpdate().catch(() => {});
  const handoffId = new URLSearchParams(location.search).get('illustrator');
  if (handoffId) {
    $('illustrator-handoff').hidden = false;
    if (!/^[a-f0-9]{32}$/.test(handoffId)) {
      $('illustrator-note').textContent = 'Invalid Illustrator link. Export again.';
      $('illustrator-load').disabled = true;
    }
  }
  await window.EZNStartup?.reveal();
  document.body.dataset.ready = '1';
  await autoLoadIllustrator();
  setInterval(() => { if (!document.hidden && !inventoryBusy && !inventoryPanel.isEditing() && !document.querySelector('dialog[open]:not(#stock)')) refreshInventory().catch(() => {}); }, 10000);
}

let outputRequired = false;
let outputRequiredLocal = true;
function renderOutputRequired(session) {
  outputRequiredLocal = session?.localPC !== false;
  showOutputRequired(session?.outputConnection?.ok === false);
  showOutputBanner(session);
}
let setupSkippedThisVisit = false, outputCompactHidden = false;
const OUTPUT_PROMOS = [
  ['Take on more work with OUTPUT', 'Keep the customer. Find the machines you need.'],
  ['Your printer has limits. Your ambition doesn’t.', 'OUTPUT is building a network for the jobs beyond your equipment.'],
  ['Too many jobs. Not enough clones.', 'Meet OUTPUT: a growing network of shops for those “can you do it by Friday?” jobs.'],
  ['That machine you don’t own? Someone does.', 'Explore OUTPUT and the shops that could help you say yes.'],
  ['Give your machines a side hustle.', 'Room on the schedule? Explore making work for other shops through OUTPUT.'],
];
let outputPromoIndex = null;
function renderOutputPromo() {
  if (outputPromoIndex === null) {
    let saved = 0;
    try { saved = Number(localStorage.getItem('eznest-output-promo-index')) || 0; } catch {}
    outputPromoIndex = Math.abs(Math.trunc(saved)) % OUTPUT_PROMOS.length;
    if (!Number.isFinite(outputPromoIndex)) outputPromoIndex = 0;
  }
  const [title, copy] = OUTPUT_PROMOS[outputPromoIndex];
  $('output-required-title').textContent = title;
  $('output-promo-copy').textContent = copy;
  try { localStorage.setItem('eznest-output-promo-index', String((outputPromoIndex + 1) % OUTPUT_PROMOS.length)); } catch {}
}
function rotateOutputPromo() {
  if ($('output-required').hidden || document.hidden || busy || saving || importing
      || document.querySelector('dialog[open]') || $('output-required').matches(':hover, :focus-within')
      || /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement?.tagName || '')) return;
  outputPromoIndex = ((outputPromoIndex ?? 0) + 1) % OUTPUT_PROMOS.length;
  renderOutputPromo();
}
// A new variation on the next visit; no timed advertising while a shop is working.
function setupSkipped() {
  if (setupSkippedThisVisit) return true;
  try { return localStorage.getItem('eznest-setup-skipped') === '1'
    && Number(localStorage.getItem('eznest-output-snooze-until')) > Date.now(); }
  catch { return false; }
}
function showOutputRequired() {
  // The matching-code dialog stays on the status dot and in Settings.
  // It does not sit on the home screen or block nesting.
  outputRequired = false;
  const box = $('output-required');
  if (box) box.hidden = true;
  $('output-promo-dismissed').hidden = true;
  document.body.classList.remove('output-required-on');
}
function showOutputBanner(session) {
  const banner = $('output-banner');
  if (!banner) return;
  const text = session && session.outputConnection && session.outputConnection.banner;
  banner.hidden = !text;
  banner.textContent = text || '';
}

function requireHostPinReset() {
  const gate = $('pin-gate');
  const note = $('pin-note');
  const input = $('pin-input');
  const submit = $('pin-submit');
  const error = $('pin-error');
  $('pin-title').textContent = 'Replace the shop PIN';
  note.textContent = 'This PIN is from before the current rule. Designer computers can keep using it until you save a new one here. Use 8 to 12 digits, or a passphrase of at least 10 characters with a letter.';
  input.hidden = false;
  input.value = '';
  submit.hidden = false;
  submit.textContent = 'Save new PIN';
  submit.disabled = false;
  error.hidden = true;
  gate.addEventListener('cancel', event => event.preventDefault());
  gate.showModal();
  input.focus();
  return new Promise(resolve => {
    $('pin-form').onsubmit = async event => {
      event.preventDefault();
      submit.disabled = true;
      try {
        await api('/api/pin', {pin: input.value});
        input.value = '';
        gate.close();
        resolve();
      } catch (err) {
        error.hidden = false;
        error.textContent = err.message;
        submit.disabled = false;
      }
    };
  });
}

function showPinNotices(session) {
  const box = $('pin-alert');
  const text = $('pin-alert-text');
  const ack = $('pin-alert-ack');
  if (!box || !session || !session.localPC) return;
  const parts = [];
  if (session.pinAlert && session.pinAlert.active) {
    parts.push('Shop PIN failures are arriving from the network (' + session.pinAlert.failures + ' since you last reviewed them). This does not lock anyone out. Each address still waits longer after repeated tries.');
  }
  if (session.pinWeak) parts.push('This shop PIN was saved before the current rule. Set a new one: 8 to 12 digits, or a passphrase of at least 10 characters with a letter.');
  box.hidden = parts.length === 0;
  text.textContent = parts.join(' ');
  ack.hidden = !(session.pinAlert && session.pinAlert.active);
}

function requireShopPin(session) {
  const gate = $('pin-gate');
  const note = $('pin-note');
  const input = $('pin-input');
  const submit = $('pin-submit');
  const error = $('pin-error');
  error.hidden = true;
  error.textContent = '';
  const pinLabel = input.closest('label');
  function showPinEntry(next) {
    note.textContent = next && next.pinWeak
      ? 'This PIN still works. The shop computer must replace it. You can keep nesting until then. You stay signed in on this browser until you log out, stay idle for an hour, or eight hours pass.'
      : 'Enter the shop PIN from the host PC. You stay signed in on this browser until you log out, stay idle for an hour, or eight hours pass.';
    if (pinLabel) pinLabel.hidden = false;
    input.hidden = false;
    submit.hidden = false;
    submit.disabled = false;
    input.focus();
  }
  if (!session.pinConfigured) {
    note.textContent = 'Set the shop PIN on the host PC. Open Settings on that computer and choose Shop PIN. This page updates on its own when the PIN is saved.';
    if (pinLabel) pinLabel.hidden = true;
    input.hidden = true;
    submit.hidden = true;
    gate.showModal();
    let waiting = 0;
    const watch = () => {
      waiting = setTimeout(async () => {
        try {
          const next = await fetchJson('/api/session', 4000);
          if (next.pinConfigured) {
            showPinEntry(next);
            return;
          }
        } catch { /* The host may still be saving the PIN. */ }
        watch();
      }, 1500);
    };
    watch();
    return new Promise(resolve => {
      $('pin-form').onsubmit = async event => {
        event.preventDefault();
        if (input.hidden) return;
        clearTimeout(waiting);
        submit.disabled = true;
        try {
          const response = await fetch('/api/login', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({pin: input.value})
          });
          const body = await response.json().catch(() => ({}));
          if (!response.ok) throw Error(body.error || 'Could not sign in.');
          input.value = '';
          gate.close();
          resolve();
        } catch (err) {
          error.hidden = false;
          error.textContent = err.message;
          submit.disabled = false;
          watch();
        }
      };
    });
  }
  if (pinLabel) pinLabel.hidden = false;
  note.textContent = session.pinWeak
    ? 'This PIN still works. The shop computer must replace it. You can keep nesting until then. You stay signed in on this browser until you log out, stay idle for an hour, or eight hours pass.'
    : 'Enter the shop PIN or passphrase from the computer that runs Ez Nest. You stay signed in on this browser until you log out, stay idle for an hour, or eight hours pass.';
  input.hidden = false;
  submit.hidden = false;
  gate.showModal();
  input.focus();
  return new Promise(resolve => {
    $('pin-form').onsubmit = async event => {
      event.preventDefault();
      submit.disabled = true;
      try {
        const response = await fetch('/api/login', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({pin: input.value})
        });
        const body = await response.json().catch(() => ({}));
        if (!response.ok) throw Error(body.error || 'Could not sign in.');
        input.value = '';
        gate.close();
        resolve();
      } catch (err) {
        error.hidden = false;
        error.textContent = err.message;
        submit.disabled = false;
      }
    };
  });
}

function stockInput(mm, unit) { return String(Number((mm / EZNQueue.unitScale(unit)).toFixed(3))); }

function stockFeet(mm) { return mm == null ? 'unknown' : (mm / 304.8).toFixed(2) + ' ft'; }

function acceptInventory(data) {
  const changed = JSON.stringify(data) !== JSON.stringify(shopInventory);
  if (changed) $('inventory-status').textContent = '';
  const selected = $('material').value;
  const incoming = new Set(data.materials.map(item => item.id));
  // Once the host answers, its inventory replaces stale browser-only presets too.
  // Keep the saved preferences intact; they are not an independent stock ledger.
  for (const id of Object.keys(materialProfiles)) {
    if (incoming.has(id)) continue;
    [...$('material').options].find(option => option.value === id)?.remove();
    delete materialProfiles[id];
  }
  shopInventory = data;
  inventoryReady = true;
  for (const item of data.materials) {
    const values = {...item.profile, 'available-length': item.availableMm == null ? '' : String(item.availableMm / EZNQueue.unitScale(item.profile.unit))};
    registerMaterial(item.id, values);
    const option = [...$('material').options].find(entry => entry.value === item.id);
    $('material').insertBefore(option, $('material').querySelector('[value="custom"]'));
  }
  $('material').value = [...$('material').options].some(option => option.value === selected) ? selected : '';
  renderMaterialButtons();
  renderInventory();
  if (changed && $('stock')?.open) inventoryPanel.render();
}

// Every inventory request gets a number when it starts. An answer older than the last one
// shown is dropped, so a slow poll can never put back an older picture of the shelf.
let inventorySeq = 0, inventoryShown = 0, inventoryPending = 0, inventoryRefetch = false;
function showInventory(seq, data) {
  if (seq < inventoryShown) return false;
  inventoryShown = seq;
  acceptInventory(data);
  return true;
}

// While a save or remove is on its way, a plain refresh may read the shelf from before it
// landed. Such a refresh is never shown; once every change has finished, the shelf is read again.
function settleInventory() {
  if (--inventoryPending > 0 || !inventoryRefetch) return;
  inventoryRefetch = false;
  refreshInventory().catch(() => {});
}

async function mutateInventory(path, payload) {
  inventoryGen++;
  inventoryPending++;
  const seq = ++inventorySeq;
  try {
    const data = await api(path, payload);
    inventoryGen++;
    // A change the server made is always newer than any snapshot that started before it.
    inventoryShown = Math.max(inventoryShown, seq - 1);
    if (!showInventory(seq, data)) inventoryRefetch = true;
    return data;
  } catch (error) { inventoryGen++; inventoryRefetch = true; throw error; }
  finally { settleInventory(); }
}

async function refreshInventory() {
  const gen = inventoryGen, seq = ++inventorySeq, overlapped = inventoryPending > 0;
  try {
    const data = await fetchJson('/api/materials', 5000);
    // A save or remove started or finished while this was in flight: its answer wins, and the
    // shelf is read again after it settles.
    if (overlapped || gen !== inventoryGen || inventoryPending > 0) {
      if (inventoryPending > 0) inventoryRefetch = true;
      return;
    }
    showInventory(seq, data);
  }
  catch (error) {
    inventoryReady = false;
    $('inventory-status').textContent = 'Shop stock is unavailable. Reconnect before reserving or confirming usage.';
    renderInventory();
    throw error;
  }
}

function materialStockDirty() {
  return !!presetEditor && JSON.stringify(materialValues()) !== JSON.stringify(presetEditor.savedValues);
}

function renderInventory() {
  for (const field of $('preset-editor').querySelectorAll('.fields, #material-advanced')) field.inert = inventoryBusy;
  const id = presetEditor?.id;
  const material = shopInventory.materials.find(item => item.id === id);
  const dirty = materialStockDirty();
  const box = $('inventory-materials'); box.replaceChildren();
  if (material) {
    for (const [label, value] of [['On roll', material.onHandMm], ['Reserved', material.reservedMm], ['Available', material.availableMm]]) {
      const metric = document.createElement('div');
      const name = document.createElement('span'); name.textContent = label;
      const amount = document.createElement('strong'); amount.textContent = stockFeet(value);
      metric.append(name, amount); box.append(metric);
    }
  }
  box.hidden = !material;
  const matches = !!material && current?.job?.inventoryMaterialId === id;
  const prior = shopInventory.reservations.find(row => row.id === current?.id && row.material === id);
  const reserve = $('inventory-reserve');
  reserve.hidden = !matches || !current?.result;
  reserve.disabled = !inventoryReady || inventoryBusy || busy || saving || dirty || !!prior || !!pieceIssue(current) || !!cutProblem();
  reserve.textContent = prior ? (prior.status === 'reserved' ? 'Reserved for this job' : prior.status === 'used' ? 'Material use recorded' : 'Reservation released') : 'Reserve for this job';
  $('inventory-job-note').textContent = dirty && material ? 'Save your changes before updating usage.' : current?.result && !matches && id === $('material').value ? 'Save this material, then nest again to reserve stock for this job.' : '';
  const history = shopInventory.reservations.filter(row => row.material === id);
  $('material-usage').hidden = !history.length;
  const rows = $('inventory-reservations'); rows.replaceChildren();
  for (const row of history) {
    const card = document.createElement('section'); card.className = 'inventory-row';
    const text = document.createElement('p');
    text.textContent = `${stockFeet(row.length)} · ${row.status === 'used' ? 'Used' : row.status === 'cancelled' ? 'Released' : 'Reserved'} · job ${row.id.slice(0, 8)}`;
    card.append(text);
    if (row.status === 'reserved') {
      for (const [action, label] of [['use','Confirm material used'], ['cancel','Release reservation']]) {
        const button = document.createElement('button'); button.type = 'button'; button.className = 'link'; button.textContent = label;
        button.disabled = !inventoryReady || inventoryBusy || dirty;
        button.addEventListener('click', () => inventoryAction('/api/materials/transition', {id: row.id, action})); card.append(button);
      }
    }
    rows.append(card);
  }
}

async function inventoryAction(path, payload) {
  if (inventoryBusy || !presetEditor || materialStockDirty()) return;
  inventoryBusy = true; $('save-material').disabled = true; renderInventory();
  try {
    await mutateInventory(path, payload);
    const updated = shopInventory.materials.find(item => item.id === presetEditor.id);
    if (updated) {
      presetEditor.revision = updated.revision;
      setMaterialValues({...updated.profile, 'available-length': updated.onHandMm == null ? '' : stockInput(updated.onHandMm, updated.profile.unit)});
      presetEditor.savedValues = materialValues();
      presetEditor.values['available-length'] = updated.availableMm == null ? '' : String(updated.availableMm / EZNQueue.unitScale(presetEditor.values.unit));
    }
    if (path.endsWith('/reserve')) $('material-usage').open = true;
    $('inventory-status').textContent = payload.action === 'use' ? 'Material use recorded. Stock updated.' : payload.action === 'cancel' ? 'Reservation released. Stock is available again.' : 'Material reserved. Physical stock is unchanged until you confirm usage.';
  } catch (error) {
    await refreshInventory().catch(() => {});
    $('inventory-status').textContent = error.message;
  } finally { inventoryBusy = false; $('save-material').disabled = false; renderInventory(); }
}

async function autoLoadIllustrator() {
  const id = new URLSearchParams(location.search).get('illustrator');
  if (!id || !/^[a-f0-9]{32}$/.test(id) || !$('setup').hidden) return;
  // Refreshing a handoff must not replace its reviewed/sent layout or another job.
  if (busy || saving || kits.length || current) {
    $('illustrator-note').textContent = 'A job is already open. Finish it before loading this selection.';
    return;
  }
  await openIllustrator();
}

async function openIllustrator() {
  if (illustratorLoading) return;
  illustratorLoading = true;
  $('illustrator-load').disabled = true;
  $('illustrator-note').textContent = 'Opening your production copy...';
  try { await loadIllustrator(); }
  catch (error) { $('illustrator-note').textContent = error.message + ' Use Load Illustrator selection to retry.'; }
  finally { illustratorLoading = false; $('illustrator-load').disabled = false; }
}

async function loadIllustrator() {
  if (busy || saving) throw Error('Finish the current operation first.');
  if ((kits.length || current) && !confirm('Replace the current preview with this Illustrator selection?')) return;
  const id = new URLSearchParams(location.search).get('illustrator');
  const response = await fetch('/api/illustrator/' + encodeURIComponent(id));
  const data = await response.json();
  if (!response.ok) throw Error(data.error);
  nextKit();
  // Loading a production copy does not create a Regular roll.
  $('nest-width').value = data.widthIn;
  $('width').value = data.widthIn;
  $('sets').value = data.sets;
  $('bleed').value = data.bleedMm;
  $('auto-bleed').value = '0';
  $('thru-name').value = 'CutContour_Thru-cut';
  $('kiss-name').value = 'CutContour_Kiss-cut';
  matchCutPreset();
  const bytes = Uint8Array.from(atob(data.content), c => c.charCodeAt(0));
  const file = new File([bytes], 'Illustrator production copy.pdf', {type: 'application/pdf'});
  const entry = await readEntry(file);
  entry.id = 'illustrator-' + data.id;
  illustratorHandoff = {...data, documentId: entry.revision};
  delete illustratorHandoff.content;
  renderMaterialButtons();
  kits = [entry];
  current = null;
  blockReason = '';
  leaving = false;
  renderFiles();
  $('illustrator-note').textContent = 'Choose nesting effort, then Start nesting. Review colors and cuts before saving. Your saved Illustrator PDF preset was used.';
  $('illustrator-load').hidden = true;
  requestNest();
}

let updateInfo = {};
let updateWasQueued = false;
let updateVersion = null;
let updateServerPid = null;
let updateInFlight = false;
let shopVersionChanged = false;
function updateRefreshNeedsReview() {
  return busy || saving || importing || kits.length > 0 || !!document.querySelector('dialog[open]')
    || /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement?.tagName || '');
}
function receiveUpdate(info) {
  if ((info.current && updateVersion && info.current !== updateVersion)
      || (updateWasQueued && info.serverPid && updateServerPid && info.serverPid !== updateServerPid)) {
    shopVersionChanged = true;
    if (!updateRefreshNeedsReview()) { location.reload(); return; }
  }
  showUpdate(info);
}
function showUpdate(info) {
  updateInfo = info || {};
  if (info?.current && !updateVersion) updateVersion = info.current;
  if (info?.serverPid && !updateServerPid) updateServerPid = info.serverPid;
  updateWasQueued = updateWasQueued || !!info?.queued;
  $('update-cancel').hidden = !info?.queued || !info?.localPC;
  $('update').disabled = !!info?.queued || !!info?.busy || updateInFlight || info?.localPC === false;
  const note = $('update-note');
  $('update').hidden = !$('updates').checked;
  $('update').textContent = info?.managedSupported && info?.staged ? 'Install when finished' : info?.applyOnRestart ? 'Install now' : 'Check for update';
  if (info?.updateAvailable && !info.staged) $('update').textContent = 'Download ' + info.latest;
  if (info?.platform === 'macos' && info?.staged) $('update').textContent = 'Open Mac installer';
  if (info?.busy) $('update').textContent = 'Checking update…';
  if (info?.portableSupported && (info.staged || info.updateAvailable)) $('update').textContent = 'Update shop';
  if (updateInFlight) $('update').textContent = 'Preparing update…';
  const notice = $('shop-update-notice');
  const action = $('shop-update-action');
  notice.hidden = !(shopVersionChanged || updateWasQueued || info?.rollback || info?.updateAvailable || info?.staged);
  action.hidden = !shopVersionChanged && (!info?.localPC || (!info?.portableSupported && !info?.managedSupported));
  action.disabled = !shopVersionChanged && $('update').disabled;
  action.textContent = shopVersionChanged ? 'Refresh app' : 'View update';
  action.title = 'Save your work, then update from this shop host. Everyone using its address gets the new version.';
  $('shop-update-message').textContent = shopVersionChanged
    ? 'Your shop has been updated. Refresh when you’re ready to use the new version.'
    : info?.rollback ? 'The update could not start. Your previous version has been restored.'
    : updateInFlight ? 'Preparing the shop update. This page will reconnect when it is ready.'
    : info?.queued || updateWasQueued ? 'Shop update in progress. This page will reconnect when it is ready.'
    : info?.required ? `Required update · ${info?.latest || 'Ez Nest'}`
    : info?.localPC ? `Update available · ${info?.stagedVersion || info?.latest || 'Ez Nest'}`
    : 'A shop update is available. Ask the person at the host PC to install it.';
  $('settings-open').title = info?.updateAvailable ? 'Settings - update available' : 'Settings';
  if (info?.localPC === false && (info.staged || info.updateAvailable)) {
    note.hidden = false;
    note.textContent = 'The update is ready. Approve installation on the PC running Ez Nest.';
    $('update').disabled = true;
    return;
  }
  if (info && info.rollback && info.rollback.reason) {
    note.hidden = false;
    note.textContent = info.rollback.reason;
    return;
  }
  if (info && (info.staged || info.applyOnRestart || info.updateAvailable || info.queued || info.managedResult || info.busy || info.error) && info.message) {
    note.hidden = false;
    note.textContent = info.message + (info.releaseNotes && !info.queued ? '\n' + info.releaseNotes.slice(0, 500) : '');
    return;
  }
  note.hidden = true;
  note.textContent = '';
}

async function refreshUpdate(remote) {
  try {
    const notes = await (await fetch('/api/changelog')).json();
    const entries = Array.isArray(notes.entries) ? notes.entries : [];
    const unreleased = entries.find(entry => entry.version === 'Unreleased');
    const current = entries.find(entry => entry.version === notes.version);
    const parts = [unreleased, current].filter(Boolean);
    $('notes-body').textContent = parts.map(entry => entry.body || '').filter(Boolean).join('\n\n');
  } catch { /* What's new stays empty if the changelog is missing. */ }
  try {
    const info = await fetchJson(remote ? '/api/update?refresh=1' : '/api/update', 30000);
    receiveUpdate(info);
    if (remote) status(info.message || (info.updateAvailable ? 'An update is available.' : 'You have the latest release.'), !!info.error);
  } catch (error) {
    if (remote) status(error.message || 'Could not check for updates. Try again.', true);
  }
}

async function refreshActivity() {
  try {
    const response = await fetch('/api/workload');
    const data = await response.json();
    if (!response.ok) throw Error(data.error);
    const prepared = data.events.prepared || {packs: 0};
    const sent = data.events.sent_to_folder || {packs: 0, pieces: 0, lengthMm: 0, materialM2: 0};
    const removed = data.events.removed_from_folder || {packs: 0};
    $('activity-summary').textContent = `${prepared.packs} packs prepared · ${sent.packs} sent · ${sent.pieces} pieces sent · ${(sent.lengthMm / 304.8).toFixed(1)} ft · ${sent.materialM2.toFixed(2)} m² of material. ${removed.packs} packs removed from the folder.`
      + (data.warning ? ' ' + data.warning : '');
  } catch (error) {
    $('activity-summary').textContent = error.message || 'Local activity is unavailable.';
  }
}

// Only dismiss a backdrop click that started and ended outside the dialog.
// Dragging from an input to the backdrop must not discard material edits.
function dismissOnBackdrop(dialog, dismiss) {
  let startedOutside = false;
  const outside = event => {
    const r = dialog.getBoundingClientRect();
    return event.target === dialog && (event.clientX < r.left || event.clientX > r.right || event.clientY < r.top || event.clientY > r.bottom);
  };
  dialog.addEventListener('pointerdown', event => { startedOutside = outside(event); });
  dialog.addEventListener('click', event => {
    if (startedOutside && outside(event)) dismiss();
    startedOutside = false;
  });
  dialog.addEventListener('pointercancel', () => { startedOutside = false; });
}

function closeSettingsFolds() {
  for (const id of ['settings-cuts', 'settings-delivery', 'settings-updates', 'settings-backup', 'settings-preview']) {
    const node = $(id);
    if (node) node.open = false;
  }
}

function syncWelcome() {
  // The inline introduction replaces the floating welcome bubble.
  $('feedback-welcome').hidden = true;
}

document.addEventListener('DOMContentLoaded', () => {
  closeSettingsFolds();
  $('inventory-open').addEventListener('click', () => openPreset($('material').value));
  $('preset-editor').addEventListener('input', renderInventory);
  $('preset-editor').addEventListener('change', renderInventory);
  $('inventory-reserve').addEventListener('click', () => inventoryAction('/api/materials/reserve', {id: current?.id}));
  installSettingsHelp();
  $('replay-walkthrough').addEventListener('click', () => { $('settings-support').open = false; EZNShop.showTour(); });
  $('help-close').addEventListener('click', () => { $('settings-support').open = false; $('settings-support').querySelector('summary').focus(); });
  document.addEventListener('keydown', event => { if (event.key === 'Escape') $('settings-support').open = false; });
  document.addEventListener('click', event => { if (!event.target.closest('#settings-support')) $('settings-support').open = false; });
  $('settings-open').addEventListener('click', () => {
    const dialog = $('settings');
    if (!dialog.open) dialog.showModal();
    dialog.scrollTop = 0;
    $('settings-title').focus({preventScroll:true});
    refreshStockPreview();
    refreshCounterSharing();
    $('jl').hidden = !hostComputer;
    $('jl').open = false;
    $('jl-fields').disabled = true;
  });
  $('jl').addEventListener('toggle', () => {
    if ($('jl').open && $('settings').open) prepareInsights();
  });
  $('counter-sharing').addEventListener('change', saveCounterSharing);
  $('settings-stock-share').addEventListener('toggle', () => { if ($('settings-stock-share').open) refreshStockPreview(); });
  $('show-roll-names').addEventListener('change', refreshStockPreview);
  $('share-stock-summary').addEventListener('change', refreshStockPreview);
  $('settings-close').addEventListener('click', () => $('settings').close());
  $('output-settings-open').addEventListener('click', () => {
    $('settings').close();
    $('output-settings').showModal();
    $('output-settings-title').focus({preventScroll:true});
    refreshOutputSharing();
  });
  $('output-settings-close').addEventListener('click', () => $('output-settings').close());
  $('output-settings-back').addEventListener('click', () => {
    $('output-settings').close(); $('settings-open').click();
  });
  dismissOnBackdrop($('output-settings'), () => $('output-settings').close());
  $('settings-telemetry').addEventListener('toggle', () => { if ($('settings-telemetry').open) refreshOutputSharing(); });
  $('telemetry-refresh').addEventListener('click', refreshOutputSharing);
  $('telemetry-agree').addEventListener('change', () => { $('telemetry-enable').disabled = !outputSharing || !outputSharing.configured || outputSharing.enabled || outputSharing.paused || !$('telemetry-agree').checked; });
  $('output-pair').addEventListener('click', openOutputLinkForm);
  $('output-disconnect').addEventListener('click', disconnectOutput);
  $('telemetry-enable').addEventListener('click', () => changeOutputSharing(true));
  $('telemetry-stop').addEventListener('click', () => changeOutputSharing(false));
  dismissOnBackdrop($('settings'), () => { if (!$('save-settings').disabled) $('settings').close(); });
  for (const id of ['max-output-waitlist', 'max-output-learn', 'output-explore', 'output-promo-reopen']) {
    $(id).href = EZNShop.waitlistUrl;
  }
  const choiceRow = document.querySelector('.output-modes');
  if (choiceRow && !window.matchMedia('(prefers-reduced-motion: reduce)').matches && 'IntersectionObserver' in window) {
    const watchChoices = new IntersectionObserver(entries => {
      if (!entries.some(entry => entry.isIntersecting)) return;
      requestAnimationFrame(() => requestAnimationFrame(() => choiceRow.classList.add('choice-seen')));
      watchChoices.disconnect();
    });
    watchChoices.observe($('layout-options'));
  }
  function selectOutputMode(id) {
    for (const button of [$('in-house'), $('max-output')]) {
      const on = button.id === id;
      button.classList.toggle('nest-mode', on);
      button.setAttribute('aria-pressed', on ? 'true' : 'false');
    }
  }
  $('max-output').addEventListener('click', () => {
    selectOutputMode('max-output');
    const dialog = $('max-output-dialog');
    if (!dialog.open) dialog.showModal();
    $('max-output-close').focus();
  });
  $('max-output-close').addEventListener('click', () => $('max-output-dialog').close());
  dismissOnBackdrop($('max-output-dialog'), () => $('max-output-dialog').close());
  $('save-settings').addEventListener('click', saveSettings);
  $('settings').addEventListener('input', () => { $('settings-saved').textContent = ''; });
  $('generic-cut').addEventListener('change', saveShop);
  $('illustrator-load').addEventListener('click', openIllustrator);
  $('preview-zoom').addEventListener('change', () => {
    const width = Number($('preview-zoom').value) * 100 + '%';
    for (const id of ['preview', 'live']) $(id).style.width = width;
  });
  $('local-activity').addEventListener('toggle', () => {
    if ($('local-activity').open) refreshActivity();
  });
  $('activity-refresh').addEventListener('click', refreshActivity);
  renderMaterialButtons();
  $('file').addEventListener('change', async event => {
    if (ignoreFileChange) { ignoreFileChange = false; event.target.value = ''; return; }
    try { await importFiles(event.target.files, true); }
    catch (error) { showImportError(error); }
    finally { event.target.value = ''; }
  });
  document.addEventListener('dragover', event => { event.preventDefault(); document.body.classList.add('dragging'); });
  document.addEventListener('dragleave', event => { if (!event.relatedTarget) document.body.classList.remove('dragging'); });
  document.addEventListener('drop', async event => {
    event.preventDefault();
    document.body.classList.remove('dragging');
    ignoreFileChange = true;
    try { await importFiles(event.dataTransfer.files); }
    catch (error) { showImportError(error); }
  });
  $('sets-dec').addEventListener('click', () => {
    $('sets').value = String(Math.max(1, (Number($('sets').value) || 1) - 1));
    applySetsToFiles();
    requestNest();
  });
  $('sets-inc').addEventListener('click', () => {
    $('sets').value = String(Math.min(PIECE_CAP, (Number($('sets').value) || 1) + 1));
    applySetsToFiles();
    requestNest();
  });
  const renestFromSets = () => {
    applySetsToFiles();
    requestNest();
  };
  $('sets').addEventListener('input', renestFromSets);
  $('sets').addEventListener('change', renestFromSets);
  $('unit').addEventListener('change', () => { convertUnit($('unit').value); watchWidth(); requestNest(); });
  $('material').addEventListener('change', () => { const id = $('material').value; $('material').value = activeMaterial; chooseMaterial(id); });
  $('edit-material').addEventListener('click', () => openPreset($('material').value));
  $('save-material').addEventListener('click', saveMaterial);
  $('cancel-material').addEventListener('click', closePreset);
  $('material-close').addEventListener('click', closePreset);
  dismissOnBackdrop($('material-dialog'), closePreset);
  $('material-dialog').addEventListener('cancel', event => { event.preventDefault(); closePreset(); });
  $('width').addEventListener('input', () => { watchWidth(); requestNest(); });
  $('nest-width').addEventListener('input', () => { showWidth(); saveShop(); requestNest(); });
  $('nest-width').addEventListener('change', () => { saveShop(); requestNest(); });
  for (const id of ['gap', 'margin', 'sheet', 'mark-margin']) $(id).addEventListener('input', requestNest);
  for (const id of ['width', 'gap', 'margin', 'sheet', 'mark-margin', 'rotations']) $(id).addEventListener('change', requestNest);
  $('cut-preset').addEventListener('change', () => { applyCutPreset(); saveShop(); });
  $('thru-name').addEventListener('input', () => { matchCutPreset(); saveShop(); });
  $('kiss-name').addEventListener('input', () => { matchCutPreset(); saveShop(); });
  $('auto-bleed').addEventListener('change', requestNest);
  $('save-destination').addEventListener('change', updateSaveChoice);
  $('save-format').addEventListener('change', updateSaveChoice);
  $('save-cuts').addEventListener('change', updateSaveChoice);
  $('folder-path').addEventListener('input', () => { $('folder-use').disabled = true; });
  $('folder-go').addEventListener('click', () => browseExportFolder($('folder-path').value.trim()));
  $('folder-path').addEventListener('keydown', event => { if (event.key === 'Enter') { event.preventDefault(); event.stopPropagation(); browseExportFolder($('folder-path').value.trim()); } });
  $('folder-up').addEventListener('click', () => browseExportFolder(folderView?.parent ?? ''));
  $('folder-drives').addEventListener('click', () => browseExportFolder(''));
  $('folder-cancel').addEventListener('click', () => $('folder-picker').close());
  $('folder-use').addEventListener('click', async () => {
    $('folder-use').disabled = true;
    $('hot-folder').value = folderView.path;
    if (!await saveHotFolder()) {
      $('folder-error').textContent = $('hot-error').textContent;
      $('folder-use').disabled = false;
      return;
    }
    $('folder-picker').close();
    updateSaveChoice();
  });
  $('browse-output').addEventListener('click', () => {
    browseExportFolder($('hot-folder').value.trim() || undefined);
  });
  $('hot-folder').addEventListener('change', saveHotFolder);
  $('staging-on').addEventListener('change', () => {
    $('staging-row').hidden = !$('staging-on').checked;
    saveShop();
  });
  $('staging-folder').addEventListener('change', saveShop);
  $('shop-pin-save').addEventListener('click', () => {
    const input = $('shop-pin-input');
    const error = $('shop-pin-error');
    api('/api/pin', {pin: input.value}).then(() => {
      input.value = '';
      error.hidden = true;
      status('Shop PIN saved on this computer.');
      return fetchJson('/api/session').then(showPinNotices);
    }).catch(err => {
      error.hidden = false;
      error.textContent = err.message;
    });
  });
  $('pin-alert-ack').addEventListener('click', () => {
    api('/api/pin/alert/ack', {}).then(() => fetchJson('/api/session').then(showPinNotices)).catch(err => status(err.message, true));
  });
  $('logout').addEventListener('click', () => {
    fetch('/api/logout', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}'}).finally(() => location.reload());
  });
  $('lan').addEventListener('change', () => { saveDeploy().catch(error => status(error.message, true)); });
  $('onyx-pc').addEventListener('change', () => { saveDeploy().catch(error => status(error.message, true)); });
  // The checkbox is saved in shop.json. The host reads that flag. It stays off until saved.
  $('updates').addEventListener('change', () => { saveDeploy().catch(error => status(error.message, true)); });
  if ($('output-url')) $('output-url').addEventListener('change', () => {
    if (outputUrlField() === null) {
      status('OUTPUT address must be an https URL with no path or password.', true);
      return;
    }
    saveDeploy().catch(error => status(error.message, true));
  });
  $('test-channel').addEventListener('change', () => { saveDeploy().catch(error => status(error.message, true)); });
  $('output-network').addEventListener('change', () => { saveDeploy().catch(error => status(error.message, true)); });
  $('printer').addEventListener('change', () => { saveDeploy().catch(error => status(error.message, true)); });
  $('setup-dismiss').addEventListener('click', async () => {
    $('setup').hidden = true;
    try { applyShop(await api('/api/shop', shopPayload({setupDismissed: true}))); }
    catch (error) {
      $('setup').hidden = false;
      status(error.message, true);
    }
  });
  $('output-check-now').addEventListener('click', async () => {
    $('output-check-now').disabled = true;
    try {
      await api('/api/telemetry/output/check-in', {});
      const session = await fetchJson('/api/session', 5000);
      lastCheckInText = 'Last check-in ' + (agoText(session.outputLink && session.outputLink.secondsSinceCheckIn) || 'just now') + '.';
      renderOutputLink(session.outputLink, session.localPC);
      await refreshOutputSharing();
    } catch (error) {
      $('output-connect-status').textContent = error.message;
      $('output-connect-status').classList.add('error');
    }
    $('output-check-now').disabled = false;
  });
  $('output-reconnect').addEventListener('click', openOutputLinkForm);
  $('setup-preset').addEventListener('click', async () => {
    try { applyEzPreset(await (await fetch('/api/shop')).json()); }
    catch (error) { status(error.message, true); }
  });
  $('setup-save').addEventListener('click', async () => {
    try { await saveSetup(); }
    catch (error) {
      $('setup-error').hidden = false;
      $('setup-error').textContent = error.message;
      status(error.message, true);
    }
  });
  $('update').addEventListener('click', async () => {
    if (updateInFlight || updateInfo.localPC === false) return;
    if (!updateInfo.staged && !updateInfo.updateAvailable) {
      updateInFlight = true;
      showUpdate(updateInfo);
      try { await refreshUpdate(true); }
      finally { updateInFlight = false; showUpdate(updateInfo); }
      return;
    }
    if (updateInfo.managedSupported && updateInfo.staged) {
      if (!updateInfo.localPC) return;
      updateWasQueued = true;
      window.location.href = 'eznest-update://install';
      $('update-note').hidden = false;
      $('update-note').textContent = updateInfo.platform === 'macos'
        ? 'Approve the Mac installer prompt. Finish or discard any unsent job first. If no installer opens, reopen Ez Nest and try again.'
        : 'Approve the Windows prompt. The helper will wait until work is finished. If no prompt opens, use Update eznest in the Windows Start menu.';
      return;
    }
    const installNow = !!updateInfo.portableSupported || $('update').textContent === 'Install now';
    const portableStaged = updateInfo.portableSupported && updateInfo.staged;
    updateInFlight = true;
    showUpdate(updateInfo);
    try {
      const result = await api(portableStaged ? '/api/update/install' : '/api/update', {when: installNow ? 'now' : 'restart'});
      // Mac verification/download continues in the background. Keep its
      // progress in Settings without replacing the current job's status.
      if (result.platform !== 'macos') status(result.message);
      updateWasQueued = updateWasQueued || !!result.restarting;
      showUpdate({...updateInfo, ...result});
      if (!result.restarting) await refreshUpdate();
      if (result.restarting) {
        $('update-note').hidden = false;
        $('update-note').textContent = result.message;
      }
    } catch (error) {
      const offline = /Failed to fetch|NetworkError|Can't reach Ez Nest/i.test(String(error.message || error));
      if (installNow && offline) {
        status('Ez Nest is restarting to install the update.');
        return;
      }
      status(error.message, true);
    } finally {
      updateInFlight = false;
      showUpdate(updateInfo);
    }
  });
  $('shop-update-action').addEventListener('click', () => {
    if (shopVersionChanged) {
      if (updateRefreshNeedsReview() && !window.confirm('Refresh to the updated app? Unsaved changes on this page will be lost.')) return;
      location.reload();
    } else {
      $('settings-open').click();
      $('settings-updates').open = true;
      $('settings-updates').scrollIntoView({block:'nearest'});
      $('update').focus();
    }
  });
  $('update-cancel').addEventListener('click', async () => {
    try { await api('/api/update/cancel', {}); updateWasQueued = false; await refreshUpdate(); }
    catch (error) { status(error.message, true); }
  });
  setInterval(async () => {
    try {
      const response = await fetch('/api/update');
      if (!response.ok) return;
      const info = await response.json();
      receiveUpdate(info);
    } catch {
      if (updateWasQueued) {
        $('update-note').hidden = false;
        $('update-note').textContent = 'Installing the update. This page will reconnect when Ez Nest is ready.';
      }
    }
  }, 5000);
  $('allow-undo').addEventListener('change', () => { savePrefs({undo: $('allow-undo').checked}); renderActions(); });
  $('allow-hold').addEventListener('change', () => savePrefs({hold: $('allow-hold').checked}));
  $('export').addEventListener('click', () => openConfirm());
  $('nest-complete-close').addEventListener('click', () => {
    $('nest-complete').hidden = true;
    $('export').focus({preventScroll: true});
  });
  $('confirm-send').addEventListener('click', () => exportFile());
  $('confirm-back').addEventListener('click', closeConfirm);
  $('choose-thru').addEventListener('click', () => selectCut('thru'));
  $('choose-kiss').addEventListener('click', () => selectCut('kiss'));
  $('choose-confirm').addEventListener('click', confirmCut);
  $('start-over').addEventListener('click', startOver);
  $('start-over-idle').addEventListener('click', startOver);
  $('upload-new-job').addEventListener('click', () => $('file').click());
  $('add-stickers').addEventListener('click', () => $('sticker-upload').click());
  const openStickerPicker = () => {
    if ($('sticker-picker-open').disabled) return;
    if (!$('sticker-picker').open) $('sticker-picker').showModal();
    refreshStickerMixes().catch(error => stickerMixMessage(error.message));
  };
  $('sticker-picker-open').addEventListener('click', openStickerPicker);
  $('sticker-picker-close').addEventListener('click', () => $('sticker-picker').close());
  $('sticker-picker-done').addEventListener('click', () => $('sticker-picker').close());
  dismissOnBackdrop($('sticker-picker'), () => $('sticker-picker').close());
  $('sticker-mix-load').addEventListener('click', () => useStickerMix($('sticker-mix-select').value).catch(error => stickerMixMessage(error.message)));
  $('sticker-mix-save').addEventListener('click', () => saveStickerMix().catch(error => stickerMixMessage(error.message)));
  $('clear-stickers').addEventListener('click', () => {
    stickers = []; loadedStickerMix = null; $('sticker-mix-material').value = '';
    $('sticker-mix-skip').checked = true; renderStickers(); requestNest(); stickerMixMessage('Stickers cleared for this run. Saved mixes stay in the shop.');
  });
  $('sticker-mix-limit').addEventListener('change', () => requestNest());
  $('sticker-mix-skip').addEventListener('change', () => {
    requestNest();
    if (!$('sticker-mix-skip').checked) automaticStickerMix().catch(error => stickerMixMessage(error.message));
  });
  $('material').addEventListener('change', () => {
    refreshStickerMixes().then(() => automaticStickerMix()).catch(error => stickerMixMessage(error.message));
  });
  $('fill-spare-open').addEventListener('click', () => {
    fillPanelOpened = true; syncFiles(); openStickerPicker();
  });
  $('sticker-upload').addEventListener('change', async event => {
    stickerMixMessage('');
    try { await importStickers(event.target.files); }
    catch (error) { stickerMixMessage(error.message); status(error.message, true); }
    finally { event.target.value = ''; }
  });
  $('stop').addEventListener('click', stopNest);
  $('improve').addEventListener('click', improve);
  $('piece-review').addEventListener('toggle', renderPieceReview);
  const dismissWelcome = () => { $('feedback-welcome').hidden = true; savePrefs({feedbackWelcomed: true}); };
  syncWelcome();
  $('feedback-dismiss').addEventListener('click', dismissWelcome);
  $('in-house').addEventListener('click', () => { selectOutputMode('in-house'); $('nesting-effort').focus(); });
  $('start-nesting').addEventListener('click', () => { dismissWelcome(); nest(); });
  for (const id of ['generic-cut', 'thru-name', 'kiss-name', 'cut-preset', 'draw-marks']) {
    $(id).addEventListener('change', queueDraftSave);
  }
  $('draft-retry').addEventListener('click', () => { draftError = null; queueDraftSave(); });
  window.addEventListener('beforeunload', event => {
    if (draftPending || draftDirty || draftError || importing) { event.preventDefault(); event.returnValue = ''; }
  });
  window.addEventListener('online', () => { if (draftError?.code !== 'draft_conflict' && !current?.result) { draftError = null; queueDraftSave(); } });
  $('feedback-open').addEventListener('click', () => {
    dismissWelcome();
    $('feedback-numbers').checked = false;
    $('feedback-version').textContent = 'App version: ' + $('app-version').textContent;
    updateFeedbackPreview();
    const dialog = $('feedback-dialog');
    if (!dialog.open) dialog.showModal();
    $('feedback-message').focus();
  });
  $('feedback-close').addEventListener('click', () => $('feedback-dialog').close());
  $('feedback-message').addEventListener('input', updateFeedbackPreview);
  $('feedback-numbers').addEventListener('change', updateFeedbackPreview);
  $('feedback-download').addEventListener('click', () => {
    const url = URL.createObjectURL(new Blob([feedbackText()], {type: 'text/plain;charset=utf-8'}));
    const link = document.createElement('a'); link.href = url; link.download = 'EZ-Nest-feedback.txt'; link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  });
  $('feedback-send').addEventListener('click', () => {
    // The report remains local. A mailto link may appear in browser and server logs.
    window.open($('feedback-email').href, '_blank', 'noopener,noreferrer');
  });
  $('feedback-github').addEventListener('click', () => {
    // The report remains local. A link may appear in browser and server logs.
    window.open($('report').href, '_blank', 'noopener,noreferrer');
  });
  $('nesting-effort').addEventListener('change', () => {
    setNestingEffort($('nesting-effort').value);
    savePrefs({nestingSeconds: Number($('nesting-effort').value)});
    queueDraftSave();
    // Changing effort affects the next search. It never discards a reviewed fit.
  });
  $('undo').addEventListener('click', async () => {
    if (!current?.savedPath) return;
    try {
      await api('/api/output/undo', {id: current.id});
      current.savedPath = '';
      current.deliveryCompleted = false;
      showResult(current);
      showScreen('check');
      renderActions();
      status('Removed the pack from the hot folder. The locked file is unchanged.');
    } catch (error) { status(error.message, true); }
  });
  document.addEventListener('keydown', event => {
    if (event.repeat || event.altKey || event.ctrlKey || event.metaKey) return;
    if (event.key === ' ' && event.target.id === 'export') { event.preventDefault(); return; }
    if (event.key !== 'Enter') return;
    if (document.querySelector('dialog[open]') || importing || $('guide-review').open || $('feedback-dialog').open || $('folder-picker').open || presetEditor || event.target.closest('input, select, textarea, summary, .help-label, #settings, #settings-open, #mode-switch, #top-actions, #stock, #in-house, #max-output, #nest-savings, #feedback-open, #feedback-dismiss, #nest-complete, #start-nesting, #choose-thru, #choose-kiss, #choose-confirm, #confirm-send, #confirm-back, #materials, #sets-dec, #sets-inc, #sheet-tabs, #files, #sticker-fill, #upload-new-job, #stop, #improve, #update, #setup, #edit-material')) return;
    if (document.body.dataset.step === 'blocked' || $('gate').classList.contains('problem')) { event.preventDefault(); return; }
    if (busy || saving) return;
    if (document.body.dataset.step === 'sent') { event.preventDefault(); startOver(); return; }
    if (document.body.dataset.step === 'confirm') { event.preventDefault(); exportFile(); return; }
    if (document.body.dataset.step === 'check' && current && current.result && !$('export').disabled) { event.preventDefault(); openConfirm(); }
  });
  boot().catch(error => { window.EZNStartup?.fail(); status(error.message, true); });
});


// --- OUTPUT link control (header). Connecting is optional; nothing here blocks nesting.
let outputLink = null;
let outputLinkLocal = true;
function agoText(seconds) {
  if (seconds == null) return '';
  if (seconds < 90) return 'just now';
  if (seconds < 5400) return Math.round(seconds / 60) + ' min ago';
  if (seconds < 172800) return Math.round(seconds / 3600) + ' h ago';
  return Math.round(seconds / 86400) + ' days ago';
}
function renderOutputLink(info, local) {
  outputLink = info || null;
  if (local !== undefined) outputLinkLocal = local !== false;
  const root = $('output-link');
  if (!root) return;
  const state = info?.state || 'unpaired';
  const paired = state === 'connected' || state === 'stale';
  root.dataset.state = state;
  root.hidden = !info;
  if (info?.connectUrl) $('output-link-open').href = info.connectUrl;
  $('output-link-connect').hidden = paired || $('setup-shop').open;
  $('output-link-connect').textContent = state === 'revoked' ? 'Reconnect to OUTPUT' : 'Connect to OUTPUT';
  $('output-link-connect').disabled = !info?.canPair;
  $('output-link-connect').title = info?.canPair ? '' : 'Connect from the shop computer.';
  $('output-link-status').hidden = !paired;
  const name = info?.shopName ? ' · ' + info.shopName : '';
  $('output-link-label').textContent = state === 'stale' ? 'Last seen ' + (agoText(info.secondsSinceCheckIn) || 'not yet') : 'Connected' + name;
  $('output-link-detail').textContent = state === 'stale'
    ? (info.secondsSinceCheckIn == null ? 'OUTPUT has not heard from this computer yet.' : 'Last check-in ' + agoText(info.secondsSinceCheckIn) + '. Nesting keeps working.')
    : 'Connected' + name + '. Last check-in ' + (agoText(info?.secondsSinceCheckIn) || 'not yet') + '.';
  for (const id of ['output-link-reconnect', 'output-link-disconnect']) $(id).disabled = !info?.canPair;
  const dot = $('output-dot');
  if (dot) {
    const live = state === 'connected' && info?.secondsSinceCheckIn != null;
    dot.classList.toggle('connected', live);
    const label = live ? 'Connected to OUTPUT' + name : paired ? $('output-link-label').textContent : 'Connect OUTPUT';
    dot.title = label; dot.setAttribute('aria-label', label);
  }
}
async function refreshOutputLink() {
  const session = await fetchJson('/api/session', 5000);
  const wasRequired = outputRequired;
  renderOutputLink(session.outputLink, session.localPC);
  renderOutputRequired(session);
  if (wasRequired && !outputRequired) location.reload();
}
function closeOutputLinkMenu() {
  $('output-link-menu').hidden = true;
  $('output-link-status').setAttribute('aria-expanded', 'false');
}
function openOutputLinkForm(event) {
  if ($('setup-shop').open) return;
  closeOutputLinkMenu();
  $('output-link-reconnect-note').hidden = !outputSharing?.configured;
  const connecting = ['output-pair', 'output-reconnect', 'output-link-reconnect', 'output-dot'].includes(event?.currentTarget?.id);
  const canConnect = connecting && outputLink?.canPair && !outputSharing?.paused;
  $('setup-shop').dataset.mode = connecting ? 'connect' : 'explore';
  $('output-connect-details').hidden = !connecting;
  $('output-browser-start').hidden = !canConnect;
  $('output-browser-error').hidden = true;
  $('output-connect-fields').hidden = !canConnect;
  $('output-connect-help').hidden = !!canConnect;
  $('output-connect-help').textContent = !outputLinkLocal ? 'Connect from the shop’s host PC. You can explore OUTPUT from here.' : 'OUTPUT is turned off for this run. You can still explore the pilot.';
  $('output-connect-details').open = connecting;
  if (!$('setup-shop').open) $('setup-shop').showModal();
  $('output-link-connect').hidden = true;
  $('output-link-error').hidden = true;
  $('output-link-code').value = '';
  if (canConnect && $('output-connect-details').open) $('output-link-code').focus();
  else (canConnect ? $('output-browser-start') : $('output-explore')).focus();
}
let browserAttempt = null, browserTimer = null, browserGeneration = 0;
function stopBrowserConnection() {
  browserGeneration++;
  clearTimeout(browserTimer);
  const old = browserAttempt; browserAttempt = null;
  $('output-browser-waiting').hidden = true;
  $('output-browser-start').disabled = false;
  $('output-browser-match').textContent = '';
  $('output-browser-open').hidden = true;
  $('output-link-submit').disabled = false;
  if (old) api('/api/telemetry/output/link/cancel', {attemptId: old}).catch(() => {});
}
async function startBrowserConnection() {
  if (!outputLink?.canPair || outputSharing?.paused || $('output-browser-start').disabled) return;
  stopBrowserConnection();
  const generation = browserGeneration;
  // Open during the click. If blocked, the explicit link below is the fallback.
  const popup = window.open('about:blank', '_blank');
  if (popup) popup.opener = null;
  $('output-browser-start').disabled = true;
  $('output-link-submit').disabled = true;
  $('output-browser-error').hidden = true;
  try {
    const info = await api('/api/telemetry/output/link/start', {});
    if (generation !== browserGeneration) {
      if (popup) popup.close();
      await api('/api/telemetry/output/link/cancel', {attemptId: info.attemptId}); return;
    }
    browserAttempt = info.attemptId;
    const url = new URL(info.approvalUrl);
    const origin = new URL(outputLink.connectUrl).origin;
    if (url.protocol !== 'https:' || url.origin !== origin || url.pathname !== '/outpost/ez-nest/approve' || !/^[0-9a-f-]{36}$/.test(url.searchParams.get('link') || '') || [...url.searchParams.keys()].some(key => key !== 'link') || url.hash || url.username || url.password) throw Error('OUTPUT returned an invalid connection address.');
    $('output-browser-match').textContent = info.userCode;
    $('output-browser-status').textContent = 'Waiting for your approval in OUTPUT. Sharing stays off.';
    $('output-browser-waiting').hidden = false;
    $('output-browser-open').href = url.href; $('output-browser-open').hidden = false;
    if (popup) popup.location.replace(url.href);
    else $('output-browser-status').textContent = 'Your browser blocked the window. Choose Open OUTPUT below to continue.';
    browserTimer = setTimeout(() => pollBrowserConnection(generation), 3000);
  } catch (error) {
    if (popup) popup.close();
    if (generation !== browserGeneration) return;
    stopBrowserConnection();
    $('output-browser-error').textContent = error.message;
    $('output-browser-error').hidden = false;
  }
}
async function pollBrowserConnection(generation) {
  if (!browserAttempt || generation !== browserGeneration) return;
  try {
    const info = await api('/api/telemetry/output/link/status', {attemptId: browserAttempt});
    if (generation !== browserGeneration) return;
    if (info.state === 'connected') {
      browserAttempt = null; stopBrowserConnection(); closeOutputLinkForm();
      await refreshOutputSharing(); await refreshOutputLink(); return;
    }
    if (!['pending', 'connecting'].includes(info.state)) throw Error(info.state === 'denied' ? 'Connection declined in OUTPUT. Nothing was connected.' : 'This request ended. Check your connection in Settings or start again.');
    const minutes = Math.ceil(info.expiresIn / 60);
    $('output-browser-status').textContent = info.state === 'connecting' ? 'Approved. Finishing your connection to OUTPUT…' : `Waiting for your approval in OUTPUT. About ${minutes} min left. Sharing stays off.`;
    browserTimer = setTimeout(() => pollBrowserConnection(generation), Math.max(3000, Number(info.pollAfter || 3) * 1000));
  } catch (error) {
    if (generation !== browserGeneration) return;
    stopBrowserConnection();
    $('output-browser-error').textContent = error.message;
    $('output-browser-error').hidden = false;
  }
}
$('output-browser-start').addEventListener('click', startBrowserConnection);
$('output-browser-cancel').addEventListener('click', stopBrowserConnection);
function closeOutputLinkForm() {
  if ($('setup-shop').open) $('setup-shop').close();
  $('output-link-code').value = '';
  renderOutputLink(outputLink);
}
async function submitOutputLink(event) {
  event.preventDefault();
  if ($('output-link-submit').disabled) return;
  const code = $('output-link-code').value.trim();
  const error = $('output-link-error');
  if (!code) { error.textContent = 'Enter the code from OUTPUT.'; error.hidden = false; return; }
  $('output-link-submit').disabled = true;
  try {
    const body = await api('/api/telemetry/output/pair', {code});
    $('output-link-code').value = '';
    if ($('setup-shop').open) $('setup-shop').close();
    renderOutputSharing(body);
    await refreshOutputLink();
    if ($('settings').open && body.requiresConsent && !$('telemetry-agree').disabled) $('telemetry-agree').focus();
  } catch (failure) {
    if (['invalid_code', 'expired', 'consumed', 'limit', 'replay', 'unexpected', 'rejected'].includes(failure.reason)) $('output-link-code').value = '';
    await refreshOutputSharing();
    error.textContent = failure.message;
    error.hidden = false;
  } finally {
    $('output-link-submit').disabled = false;
  }
}
async function checkOutputLink() {
  $('output-link-check').disabled = true;
  $('output-link-detail').textContent = 'Checking…';
  try {
    await api('/api/telemetry/output/check-in', {});
    await refreshOutputLink();
    if (outputLink?.state === 'stale') $('output-link-detail').textContent = 'OUTPUT did not answer. Nesting keeps working. Try again later.';
  } catch (failure) {
    $('output-link-detail').textContent = failure.message;
  } finally {
    $('output-link-check').disabled = false;
  }
}
async function disconnectOutputLink() {
  closeOutputLinkMenu();
  if (!window.confirm('Disconnect this computer from OUTPUT? Nesting, saving, and stock keep working on this computer.')) return;
  try {
    renderOutputSharing(await api('/api/telemetry/output/disconnect', {}));
  } catch (failure) {
    status(failure.message, true);
  }
  await refreshOutputLink().catch(() => {});
}
$('output-link-connect').addEventListener('click', openOutputLinkForm);
$('output-link-reconnect').addEventListener('click', openOutputLinkForm);
$('output-required-code').addEventListener('click', openOutputLinkForm);
$('output-promo-hide').addEventListener('click', () => {
  outputCompactHidden = true;
  try { localStorage.setItem('eznest-output-compact-hidden-until', String(Date.now() + 24 * 60 * 60 * 1000)); } catch {}
  $('output-promo-dismissed').hidden = true;
});
$('output-required-skip').addEventListener('click', () => {
  setupSkippedThisVisit = true;
  try {
    localStorage.setItem('eznest-setup-skipped', '1');
    localStorage.setItem('eznest-output-snooze-until', String(Date.now() + 24 * 60 * 60 * 1000));
  } catch { /* Dismissal still lasts for this visit if browser storage is blocked. */ }
  showOutputRequired(true);
  // Do not move focus or scroll away from the current job to the footer.
  $('settings-open').focus({preventScroll:true});
});
$('output-link-cancel').addEventListener('click', closeOutputLinkForm);
$('output-explore-close').addEventListener('click', closeOutputLinkForm);
$('output-link-form').addEventListener('submit', submitOutputLink);
$('output-link-check').addEventListener('click', checkOutputLink);
$('output-link-disconnect').addEventListener('click', disconnectOutputLink);
$('output-link-status').addEventListener('click', () => {
  const open = $('output-link-menu').hidden;
  $('output-link-menu').hidden = !open;
  $('output-link-status').setAttribute('aria-expanded', String(open));
  if (open) $('output-link-check').focus();
});
document.addEventListener('click', event => { if (!event.target.closest('#output-link')) closeOutputLinkMenu(); });
document.addEventListener('keydown', event => {
  if (event.key !== 'Escape') return;
  if (!$('output-link-menu').hidden) { closeOutputLinkMenu(); $('output-link-status').focus(); }
});
$('setup-shop').addEventListener('close', () => { stopBrowserConnection(); $('output-link-code').value = ''; renderOutputLink(outputLink); });

const inventoryPanel = EZNInventoryPanel.create({
  get profiles() { return materialProfiles; },
  get inventory() { return shopInventory; }, get ready() { return inventoryReady; },
  get busy() { return inventoryBusy; }, set busy(value) { inventoryBusy = value; },
  get current() { return current; }, selectedId: () => $('material').value,
  defaults: materialValues, validate: validateMaterial, refresh: refreshInventory, mutate: mutateInventory,
  choose: chooseMaterial,
  updated(id) { if (id === $('material').value) applyMaterial(true); },
  removed(id) {
    const option = [...$('material').options].find(entry => entry.value === id);
    const selected = $('material').value === id;
    option?.remove(); delete materialProfiles[id];
    if (selected) { $('material').selectedIndex = 0; applyMaterial(true); }
    renderMaterialButtons();
  }
});

for (const id of ['thru-name', 'kiss-name']) $(id).addEventListener('input', renderCutLineNote);
renderCutLineNote();

// An unlinked computer does not tell us whether its user has an OUTPUT account.
// Start at the waitlist, where existing users can choose the sign-in path.
// Opening either page must never start pairing or enable sharing.
$('output-dot')?.addEventListener('click', event => {
  event.stopPropagation();
  const paired = ['connected', 'stale'].includes(outputLink?.state);
  window.open(paired ? 'https://output.jeezlabs.io/outpost/ez-nest' : EZNShop.waitlistUrl, '_blank', 'noopener,noreferrer');
});
