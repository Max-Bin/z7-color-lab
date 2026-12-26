const $ = id => document.getElementById(id);
const S = {photos: [], filters: [], shown: [], photo: null, filter: null, view: 'split', split: 50, checked: new Set(), tiles: {}, stars: new Set(), shots: new Map(), queue: null, left: 0, turn: 0};

const native = window.webkit?.messageHandlers?.z7;

async function api(path, body) {
  const response = await fetch(path, body === undefined ? {} : {method: 'POST', body: JSON.stringify(body)});
  const data = await response.json();
  if (!response.ok) throw new Error(data.error);
  return data;
}
let toastTimer;
function toast(text) {
  $('toast').textContent = text;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => $('toast').textContent = '', 6000);
}
const attempt = work => work().catch(error => toast(error instanceof TypeError ? t('Z7 Color Lab has quit. Open it again') : told(error.message)));

/* Words. English is written here; other languages are files in languages/. */
let words = {}, patterns = [];
const fill = (text, values) => text.replace(/\{(\w+)\}/g, (all, key) => values[key] ?? all);
const t = (text, values = {}) => fill(words[text] ?? text, values);
const count = (n, one, many) => t(n === 1 ? one : many, {n});
/* Messages from the program arrive in English with names and numbers filled in. */
function told(text) {
  if (words[text]) return words[text];
  for (const {test, names, to} of patterns) {
    const found = text.match(test);
    if (found) return fill(to, Object.fromEntries(names.map((name, i) => [name, found[i + 1]]))).trim();
  }
  return text;
}
const page = [];
for (const element of document.querySelectorAll('body *')) {
  for (const name of ['title', 'placeholder', 'aria-label', 'alt']) if (element.getAttribute(name)) page.push([element.getAttribute(name), text => element.setAttribute(name, text)]);
  for (const node of element.childNodes) if (node.nodeType === 3 && node.data.trim()) page.push([node.data.trim(), text => node.data = text]);
}
async function speak(language) {
  words = language === 'en' ? {} : await (await fetch(`/languages/${language}.json`)).json();
  patterns = Object.entries(words).filter(([from]) => from.includes('{')).map(([from, to]) => ({
    to, names: [...from.matchAll(/\{(\w+)\}/g)].map(m => m[1]),
    test: new RegExp('^' + from.split(/\{\w+\}/).map(part => part.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('(.*)') + '$', 's')}));
  document.documentElement.lang = language; native?.postMessage({language});
  for (const [text, write] of page) write(t(text));
}
/* The library's folders have Chinese names on disk. */
const FOLDERS = {'尼康云创摄影师配方': 'Nikon Imaging Cloud creators', '尼康云创调色': 'Nikon Imaging Cloud by Nikon', '独立创作者': 'Independent creators', '社区合集': 'Community collections', '电脑生成未实测': 'Computer-generated, untested', '我导入的': 'My imports', '我仿的色': 'My matches'};
function folderName(folder) {
  const name = folder.replace(/^\d+-/, '');
  return t(FOLDERS[name] ?? name);
}

/* File names carry the author after an underscore in Nikon's own recipes. */
function label(filter) {
  if (!filter) return {name: t('Original'), from: t('Colors from the camera')};
  const source = [folderName(filter.category), filter.group].filter(Boolean).join(t(', '));
  if (filter.category.startsWith('1-') && filter.name.includes('_')) {
    const cut = filter.name.lastIndexOf('_');
    return {name: filter.name.slice(0, cut).replace(/_/g, ' '), from: filter.name.slice(cut + 1) + t(', ') + source};
  }
  return {name: filter.name.replace(/^ZRelay_/, '').replace(/_+/g, ' '), from: source};
}
/* Filters. Only visible tiles exist in the page, and only those are rendered. */
const ROW = 128;
const columns = () => Math.max(2, Math.floor($('tiles').clientWidth / 140));
function filterList() {
  S.alike = null;
  const wanted = $('search').value.trim().toLowerCase().split(/\s+/).filter(Boolean), category = $('category').value, trait = $('trait').value;
  S.shown = [null, ...S.filters.filter(f => (!trait || S.traits?.[f.id]?.includes(trait)) && (!category || (category === 'stars' ? S.stars.has(f.id) : f.category === category)) && wanted.every(w => `${f.name} ${f.group} ${f.category} ${folderName(f.category)}`.toLowerCase().includes(w)))];
  filterCount();
  $('tiles').scrollTop = 0;
  drawTiles();
}
/* What the filters look like is measured by the program; new filters are included as soon as that is done. */
const LOOKS = {mono: 'Black and white', warm: 'Warm', cool: 'Cool', vivid: 'Vivid', muted: 'Muted', strong: 'High contrast', soft: 'Low contrast', faded: 'Faded blacks'};
function looks() {
  const chosen = $('trait').value;
  $('trait').replaceChildren(new Option(t('Any look'), ''), ...Object.entries(LOOKS).map(([value, name]) => new Option(t(name), value)));
  $('trait').value = chosen;
}
$('trait').onchange = () => attempt(async () => {
  filterList();
  if ($('trait').value) { S.traits = (await api('/api/traits')).traits; filterList(); }
});
const findSimilar = filter => attempt(async () => {
  const {filters} = await api('/api/similar', {filter: filter.id});
  $('search').value = ''; $('trait').value = ''; filterList();
  S.alike = filter; S.shown = [null, ...filters.map(id => S.filters.find(f => f.id === id)).filter(Boolean)];
  filterCount(); drawTiles();
});
$('closeAlike').onclick = () => { filterList(); $('tiles').focus(); };
function filterCount() {
  $('alike').hidden = !S.alike;
  if (S.alike) $('alikeName').textContent = t('Similar to “{name}”', {name: label(S.alike).name});
  const n = S.shown.length - 1;
  $('count').textContent = n ? count(n, '1 filter', '{n} filters') : $('category').value === 'stars' && !$('search').value.trim() && !$('trait').value ? t('No favorites yet. Click the star on a thumbnail') : t('Nothing found. Try another word');
}
/* Until a folder is open, an example photo shows what the filters do. */
const shown = () => S.photo ?? (S.example ? 'example' : null);
function drawTiles(scrolled) {
  const n = columns(), box = $('tiles'), room = $('room'), wide = (box.clientWidth - 14) / n, focus = document.activeElement?.dataset?.index;
  room.style.height = Math.ceil(S.shown.length / n) * ROW + 8 + 'px';
  const first = Math.max(0, Math.floor(box.scrollTop / ROW) - 1) * n, last = Math.ceil((box.scrollTop + box.clientHeight) / ROW + 1) * n;
  if (scrolled === true && S.drawn === first + ' ' + last) return;
  S.drawn = first + ' ' + last;
  room.replaceChildren(...S.shown.slice(first, last).map((filter, offset) => {
    const index = first + offset, id = filter?.id ?? null, tile = document.createElement('button');
    tile.className = 'tile'; tile.role = 'option'; tile.tabIndex = -1; tile.dataset.index = index; tile.id = 'tile' + index;
    tile.ariaSelected = id === S.filter; tile.title = `${label(filter).name}\n${label(filter).from}`;
    tile.style.left = 12 + index % n * wide + 'px'; tile.style.width = wide - 10 + 'px'; tile.style.top = 5 + Math.floor(index / n) * ROW + 'px';
    const picture = document.createElement('span'), name = document.createElement('span');
    picture.className = 'pic'; name.className = 'name'; name.textContent = label(filter).name;
    const url = filter ? S.tiles[id] : shown() && `/thumb/${shown()}`;
    if (url) picture.style.backgroundImage = `url("${url}")`; else if (shown()) picture.classList.add('wait');
    tile.append(picture, name);
    if (filter) {
      const star = document.createElement('span'), on = S.stars.has(id);
      star.className = on ? 'star on' : 'star'; star.textContent = on ? '★' : '☆'; star.title = on ? t('Remove from favorites') : t('Add to favorites');
      star.onclick = event => { event.stopPropagation(); toggleStar(id); };
      tile.append(star);
    }
    tile.onclick = () => chooseFilter(id);
    return tile;
  }));
  const chosen = room.querySelector('[aria-selected=true]');
  if (chosen) box.setAttribute('aria-activedescendant', chosen.id); else box.removeAttribute('aria-activedescendant');
  if (focus !== undefined) room.querySelector(`[data-index="${focus}"]`)?.focus({preventScroll: true});
}
async function askTiles() {
  const box = $('tiles'), n = columns();
  if (!shown() || document.hidden || !S.shown.length) return;
  const first = Math.floor(box.scrollTop / ROW) * n, last = Math.ceil((box.scrollTop + box.clientHeight) / ROW) * n;
  const seen = S.shown.slice(first, last).filter(Boolean).map(f => f.id), request = shown() + seen + S.lighting;
  if (seen.every(id => S.tiles[id]) && S.asked === request) return;
  S.asked = request;
  const photo = shown(), {ready, lighting} = await api('/api/focus', {photo, filters: seen}), fresh = ready.filter(id => !S.tiles[id]);
  if (S.asked !== request) return;
  $('lighting').hidden = !lighting;
  if (!fresh.length) return;
  fresh.forEach(id => S.tiles[id] = `/tile/${photo}/${id}?${S.lighting}`);
  drawTiles();
}
function chooseFilter(id) {
  S.filter = id;
  nameFilter(); drawTiles(); show();
}
function nameFilter() {
  const id = S.filter;
  const filter = S.filters.find(f => f.id === id);
  $('filterName').textContent = label(filter).name; $('filterFrom').textContent = label(filter).from;
  $('star').hidden = !filter; $('more').hidden = !filter && !S.filters.some(f => f.own); $('star').ariaPressed = S.stars.has(id);
  $('dial').classList.toggle('off', !filter); $('strength').disabled = !filter;
}

const toggleStar = id => attempt(async () => {
  if (!id) return;
  S.stars = new Set((await api('/api/favorite', {filter: id, on: !S.stars.has(id)})).favorites);
  $('star').ariaPressed = S.stars.has(S.filter);
  const chosen = $('category').value; categories(); $('category').value = chosen;
  if (chosen === 'stars') filterList(); else drawTiles();
});
$('star').onclick = () => toggleStar(S.filter);

/* Preview. The page mixes both pictures exactly as the exporter does, so strength is live. */
async function show() {
  const turn = ++S.turn, {photo, filter} = S;
  if (!photo) return;
  const note = setTimeout(() => { $('working').textContent = t('Refining preview'); }, 250);
  try {
    if (S.base !== photo) {
      $('base').src = `/large/${photo}`; await $('base').decode();
      if (turn !== S.turn) return;
      S.base = photo; $('effect').removeAttribute('src'); $('photo').hidden = false; fit(); layers();
    }
    if (filter && S.tiles[filter]) {
      const quick = Object.assign(new Image(), {src: `/quick/${photo}/${filter}?${S.lighting}`});
      await quick.decode().then(() => { if (turn === S.turn) { $('effect').src = quick.src; layers(); } }, () => {});
      if (turn !== S.turn) return;
      // Skimming through filters should not queue an engine render for each one.
      await new Promise(done => setTimeout(done, 250));
      if (turn !== S.turn) return;
    }
    if (!filter) { $('effect').removeAttribute('src'); layers(); }
    // Each picture appears as soon as it is ready; the camera's own JPEG stands in for the original until then.
    const exact = async (place, request) => {
      const {url} = await api('/api/preview', request), image = Object.assign(new Image(), {src: url});
      await image.decode();
      if (turn === S.turn) { $(place).src = url; fit(); layers(); }
    };
    const effect = filter && exact('effect', {photo, filter});
    if (filter) await new Promise(done => setTimeout(done, 100));  // so the filtered picture is first in line
    await Promise.all([effect, exact('base', {photo})]);
  } catch (error) { if (turn === S.turn) toast(told(error.message)); }
  finally { clearTimeout(note); if (turn === S.turn) $('working').textContent = ''; }
}
function layers() {
  const effect = $('effect').hasAttribute('src'), split = S.view === 'split' && effect;
  $('over').hidden = !effect || S.view === 'before' || S.holding;
  $('over').style.clipPath = split ? `inset(0 0 0 ${S.split}%)` : 'none';
  $('effect').style.opacity = $('strength').value / 100;
  $('divider').hidden = $('tagBefore').hidden = $('tagAfter').hidden = !split || S.holding; $('tagBefore').style.opacity = S.split > 12 ? 1 : 0; $('tagAfter').style.opacity = S.split < 88 ? 1 : 0; $('divider').style.left = S.split + '%'; $('divider').ariaValueNow = Math.round(S.split);
  $('amount').textContent = S.filter ? $('strength').value : '';
  document.querySelectorAll('#views button').forEach(b => b.ariaPressed = b.dataset.view === S.view);
}
function fit() {
  const image = $('base'), stage = $('stage');
  if (!image.naturalWidth) return;
  const scale = Math.min((stage.clientWidth - 32) / image.naturalWidth, (stage.clientHeight - 12) / image.naturalHeight);
  $('photo').style.width = image.naturalWidth * scale + 'px'; $('photo').style.height = image.naturalHeight * scale + 'px';
}

const nameLighting = () => { $('lighting').textContent = S.lighting ? t('D-Lighting on') : t('D-Lighting off'); };
$('lighting').onclick = () => attempt(async () => {
  S.lighting = (await api('/api/lighting', {on: !S.lighting})).lighting;
  nameLighting(); S.tiles = {}; drawTiles(); show(); await askTiles();
});

/* Photos */
function loadPhotos({folder, photos}) {
  const same = folder === S.folder, still = id => same && photos.some(photo => photo.id === id), current = S.photo;
  S.photos = photos; S.checked = new Set([...S.checked].filter(still)); S.photo = S.base = S.lastMark = null; S.turn++; S.tiles = {}; S.shots = new Map();
  $('photo').hidden = true; $('welcome').hidden = photos.length > 0 || !$('setup').hidden; $('dial').hidden = $('strip').hidden = $('views').hidden = !photos.length;
  S.folder = folder; nameFolder();
  $('strip').replaceChildren(...photos.map(photo => {
    const shot = document.createElement('div'), image = new Image(), check = document.createElement('input');
    shot.className = 'shot'; shot.dataset.id = photo.id; shot.title = photo.name; shot.role = 'button'; shot.tabIndex = 0;
    image.loading = 'lazy'; image.src = `/thumb/${photo.id}`; image.alt = photo.name;
    check.type = 'checkbox'; check.ariaLabel = t('Select {name}', {name: photo.name});
    check.onclick = event => { event.stopPropagation(); mark(photo.id, check.checked, event.shiftKey); };
    shot.onclick = () => choosePhoto(photo.id);
    shot.onkeydown = event => { if (event.target === shot && event.key === 'Enter') choosePhoto(photo.id); };
    check.checked = S.checked.has(photo.id);
    shot.append(image, check); S.shots.set(photo.id, shot);
    return shot;
  }));
  if (photos.length) choosePhoto(still(current) ? current : photos[0].id); else drawTiles();
  exportLabel();
}
function nameFolder() {
  $('folder').textContent = S.folder ? S.folder.split('/').filter(Boolean).pop() + t(', ') + count(S.photos.length, '1 photo', '{n} photos') : ''; $('folder').hidden = !S.folder;
}
const tick = () => S.shots.forEach((shot, id) => { if (shot.lastChild.checked !== S.checked.has(id)) shot.lastChild.checked = !shot.lastChild.checked; });
function mark(id, on, range) {
  const ids = S.photos.map(p => p.id), from = range && S.lastMark ? ids.indexOf(S.lastMark) : ids.indexOf(id), to = ids.indexOf(id);
  for (const each of ids.slice(Math.min(from, to), Math.max(from, to) + 1)) on ? S.checked.add(each) : S.checked.delete(each);
  S.lastMark = id;
  tick();
  exportLabel();
}
function choosePhoto(id) {
  S.shots.get(S.photo)?.removeAttribute('aria-current');
  S.photo = id; S.tiles = {};
  S.shots.get(id).ariaCurrent = 'true';
  S.shots.get(id).scrollIntoView({block: 'nearest', inline: 'nearest'});
  drawTiles(); show(); attempt(askTiles); exportLabel();
}
$('all').onclick = () => pickAll(S.checked.size < S.photos.length);
function pickAll(on) {
  S.checked = new Set(on ? S.photos.map(p => p.id) : []);
  tick();
  exportLabel();
}
const exporting = () => S.checked.size ? [...S.checked] : S.photo ? [S.photo] : [];
function exportLabel() {
  const n = exporting().length;
  $('openExport').textContent = S.checked.size ? count(n, 'Export 1 photo', 'Export {n} photos') : t('Export this photo'); $('openExport').hidden = !n;
  $('all').hidden = S.photos.length < 2; $('all').textContent = S.checked.size === S.photos.length ? t('Clear selection') : t('Select all');
  document.body.classList.toggle('picking', S.checked.size > 0);
}

/* Export */
function exportNote() {
  const tiff = $('exportForm').format.value === 'tiff', n = exporting().length, edge = +$('edge').value;
  $('qualityRow').hidden = tiff;
  const megabytes = tiff ? (edge ? edge * edge * 4 / 1e6 : 273) * n : 0;
  $('exportNote').textContent = t('Existing files are kept; a number is added to the new name.') + (tiff ? t(' About {size} is needed.', {size: megabytes > 1000 ? (megabytes / 1000).toFixed(1) + ' GB' : Math.round(megabytes) + ' MB'}) : '');
}
$('openExport').onclick = () => {
  const n = exporting().length;
  $('exportTitle').textContent = $('start').textContent = count(n, 'Export 1 photo', 'Export {n} photos'); $('exportError').textContent = '';
  $('exportWhat').textContent = S.filter ? t('{name}, strength {n}', {name: $('filterName').textContent, n: $('strength').value}) : t('No filter, colors as they came from the camera');
  exportNote(); $('sheet').showModal();
};
$('exportForm').onchange = exportNote;
$('exportForm').onsubmit = async event => {
  event.preventDefault(); $('start').disabled = true;
  try {
    queue(await api('/api/export', {photos: exporting(), filter: S.filter, strength: $('strength').value / 100, format: $('exportForm').format.value, quality: $('quality').value, edge: $('edge').value, folder: $('target').value.trim()}));
    $('sheet').close();
  } catch (error) { $('exportError').textContent = told(error.message); }
  $('start').disabled = false;
};
$('closeSheet').onclick = () => $('sheet').close();
$('pickTarget').onclick = () => attempt(async () => {
  const folder = native ? await native.postMessage({pick: 'export'}) : (await api('/api/pick', {kind: 'export'})).folder;
  if (folder) $('target').value = folder;
});
let queueTimer;
function queue(status) {
  S.queue = status;
  const {counts: c, total, paused, notice, failures} = status, left = c.pending + c.running, finished = total - left;
  const title = left ? t(paused ? 'Paused {n}/{total}' : 'Exporting {n}/{total}', {n: finished, total}) : c.failed ? count(c.failed, '1 photo failed', '{n} photos failed') : count(c.done, '1 photo exported', '{n} photos exported');
  $('progress').hidden = !total; $('progress').textContent = $('queueTitle').textContent = title;
  $('bar').value = total ? finished / total : 0;
  $('queueNote').textContent = notice ? told(notice) : c.cancelled ? count(c.cancelled, '1 photo cancelled', '{n} photos cancelled') : status.folder;
  $('failures').replaceChildren(...failures.map(f => Object.assign(document.createElement('li'), {textContent: f.photo + t(': ') + told(f.error)})));
  const visible = {pause: left && !paused, resume: left && paused, cancel: c.pending, retry: c.failed && !left};
  document.querySelectorAll('[data-action]').forEach(b => b.hidden = !visible[b.dataset.action]);
  $('reveal').hidden = !c.done;
  const busy = paused ? 0 : left;
  if (busy !== S.left) native?.postMessage({left: busy, finished: !left});
  S.left = busy;
  // Nothing changes by itself between exports, so then only show that the page is still open.
  clearTimeout(queueTimer); queueTimer = setTimeout(watchQueue, busy || c.running ? 1000 : 60000);
}
const watchQueue = () => api('/api/queue').then(queue).catch(() => { queueTimer = setTimeout(watchQueue, 5000); });
$('progress').onclick = () => $('queue').showModal();
$('closeQueue').onclick = () => $('queue').close();
$('reveal').onclick = () => attempt(() => api('/api/reveal', {}));
document.querySelectorAll('[data-action]').forEach(b => b.onclick = () => attempt(async () => queue(await api('/api/queue', {action: b.dataset.action}))));

/* Controls */
$('strength').oninput = layers;
$('strength').ondblclick = () => { $('strength').value = 100; layers(); };
document.querySelectorAll('#views button').forEach(b => b.onclick = () => { S.view = b.dataset.view; layers(); });
$('divider').onpointerdown = event => { $('divider').setPointerCapture(event.pointerId); event.preventDefault(); $('divider').focus(); };
$('divider').onpointermove = event => {
  if (!$('divider').hasPointerCapture(event.pointerId)) return;
  const box = $('photo').getBoundingClientRect();
  S.split = Math.min(100, Math.max(0, (event.clientX - box.left) / box.width * 100)); layers();
};
/* The Mac app provides its own dialogs and menus, and calls the functions below. */
const openPath = path => attempt(async () => loadPhotos(await api('/api/folder', {path})));
const openFolder = () => attempt(async () => {
  if (!native) { const r = await api('/api/pick', {kind: 'photos'}); if (r.photos) loadPhotos(r); return; }
  const path = await native.postMessage({pick: 'photos'});
  if (path) loadPhotos(await api('/api/folder', {path}));
});
const openExport = () => { if (!$('openExport').hidden && !document.querySelector('dialog[open]')) $('openExport').click(); };
const dropFilters = files => addFilters(files.map(({name, data}) => new File([Uint8Array.from(atob(data), c => c.charCodeAt(0))], name)));
const selectEverything = () => document.activeElement.matches('input[type=text],input[type=search]') ? document.activeElement.select() : pickAll(true);
const importFilters = () => $('import').click();
async function unfinished() {
  await watchQueue();  // the count on screen can be a second old
  return S.left;
}
const reloadFolder = () => S.folder ? openPath(S.folder) : openFolder();
$('pickPhotos').onclick = $('folder').onclick = openFolder;
$('trySamples').onclick = () => attempt(async () => loadPhotos(await api('/api/samples', {})));
$('checkAgain').onclick = () => attempt(async () => { if (!engine((await api('/api/state')).engine)) toast(t('NX Studio is still not installed')); });
function engine({available}) {
  $('setup').hidden = available; $('welcome').hidden = !available || S.photos.length > 0;
  for (const id of ['dial', 'strip', 'views']) $(id).hidden = !available || !S.photos.length;
  $('photo').hidden = !available || !S.base; $('openExport').disabled = $('openMatch').disabled = !available;
  return available;
}
$('welcome').onsubmit = event => { event.preventDefault(); openPath($('path').value.trim()); };
$('import').onchange = () => addFilters([...$('import').files]);
const addFilters = files => attempt(async () => {
  let last, presets = 0; const bad = [];
  for (const file of files) {
    const response = await fetch('/api/import', {method: 'POST', body: file, headers: {'X-File-Name': encodeURIComponent(file.name)}}), data = await response.json();
    if (!response.ok) { bad.push({name: file.name, error: data.error}); continue; }
    if (data.presets) { presets++; continue; }
    S.stars = new Set(data.favorites);
    for (const filter of data.filters) if (!filter.known) S.filters.unshift(filter);
    last = data.filters.at(-1) ?? last;
    if (data.filters.length === 1 && last.known) toast(t('Already in the library: {name}', {name: label(last).name}));
    if (data.filters.length > 1) toast(count(data.filters.length, '1 filter imported', '{n} filters imported'));
  }
  $('import').value = '';
  if (last) { categories(); reveal(last); }
  if (presets) { P.bad = bad; P.shown = 0; $('presets').open || document.querySelector('dialog[open]') || $('presets').showModal(); await watchPresets(); }
  else if (bad.length) toast(bad.length === 1 ? bad[0].name + t(': ') + told(bad[0].error) : count(bad.length, '1 file could not be imported', '{n} files could not be imported'));
});
function reveal(filter) {
  $('category').value = filter.category; $('trait').value = ''; $('search').value = ''; filterList(); chooseFilter(filter.id);
}
/* Lightroom presets are converted one after another; every result says what a filter cannot carry over. */
const P = {bad: [], shown: 0, watching: false};
const LEFT_OUT = {'camera profile': () => t('camera profile'), 'white balance': () => t('white balance'), masks: () => t('masks'), grain: () => t('grain'), vignette: () => t('vignette')};
async function watchPresets() {
  if (P.watching) return;
  P.watching = true;
  try {
    for (;;) {
      const status = await api('/api/presets');
      for (const {filter} of status.done.slice(P.shown)) if (filter && !S.filters.some(f => f.id === filter.id)) S.filters.unshift(filter);
      if (status.done.length > P.shown) { const chosen = $('category').value; categories(); $('category').value = chosen; filterCount(); }
      P.shown = status.done.length; P.last = status.done.findLast(item => item.filter)?.filter;
      drawPresets(status);
      if (!status.busy) {
        if (!$('presets').open && status.finished) toast(count(status.done.filter(item => item.filter).length, '1 preset converted', '{n} presets converted'));
        return;
      }
      await new Promise(done => setTimeout(done, 500));
    }
  } finally { P.watching = false; }
}
function drawPresets({busy, total, finished, now, share, done}) {
  const good = done.filter(item => item.filter).length;
  $('presetsTitle').textContent = busy ? t('Converting presets, {n} of {total}', {n: Math.min(finished + 1, total), total}) : count(good, '1 preset converted', '{n} presets converted');
  $('presetsBar').hidden = !busy; $('presetsBar').value = share;
  $('presetsNote').textContent = busy ? now : good ? t('They are in My imports. The filters come close to Lightroom, but are not identical.') + (S.lighting && !$('lighting').hidden ? ' ' + t('Lightroom ignores the D-Lighting of your photo. Turn it off at the top for the same brightness.') : '') : '';
  $('presetsList').replaceChildren(...[...done, ...P.bad].map(({name, left_out: left = [], error}) => {
    const row = document.createElement('li'), note = document.createElement('span');
    row.textContent = name; row.className = error ? 'bad' : '';
    note.textContent = error ? told(error) : left.length ? t('Not carried over: {names}', {names: left.map(item => LEFT_OUT[item]()).join(t(', '))}) : '';
    if (note.textContent) row.append(note);
    return row;
  }));
  $('stopPresets').hidden = !busy; $('hidePresets').textContent = busy ? t('Continue in background') : t('Close'); $('showPresets').hidden = busy || !P.last;
}
$('stopPresets').onclick = () => attempt(() => api('/api/presets/cancel', {}));
$('hidePresets').onclick = () => $('presets').close();
$('showPresets').onclick = () => { $('presets').close(); reveal(P.last); };

/* What can be done with the chosen filter. */
$('actions').onbeforetoggle = event => {
  const open = event.newState === 'open', filter = S.filters.find(f => f.id === S.filter);
  $('more').ariaExpanded = open;
  if (!open) return;
  for (const button of $('actions').children) button.hidden = button.dataset.do === 'backup' ? !S.filters.some(f => f.own) : !filter || ['rename', 'remove'].includes(button.dataset.do) && !filter.own;
  const box = $('more').getBoundingClientRect();
  $('actions').style.right = Math.max(8, innerWidth - box.right) + 'px'; $('actions').style.bottom = innerHeight - box.top + 6 + 'px';
};
$('actions').ontoggle = event => { if (event.newState === 'open') $('actions').querySelector('button:not([hidden])')?.focus(); };
$('actions').onkeydown = event => {
  const step = {ArrowDown: 1, ArrowUp: -1}[event.key];
  if (!step) return;
  event.preventDefault(); event.stopPropagation();
  const items = [...$('actions').querySelectorAll('button:not([hidden])')];
  items[(items.indexOf(document.activeElement) + step + items.length) % items.length].focus();
};
$('actions').onclick = event => {
  const action = event.target.dataset.do, filter = S.filters.find(f => f.id === S.filter);
  if (!action) return;
  $('actions').hidePopover();
  if (action === 'similar') findSimilar(filter);
  else if (action === 'rename') { $('newName').value = filter.name; $('renameError').textContent = ''; $('rename').showModal(); $('newName').select(); }
  else if (action === 'remove') attempt(async () => {
    const at = S.shown.findIndex(f => f?.id === filter.id);
    S.stars = new Set((await api('/api/remove', {filter: filter.id})).favorites);
    S.filters = S.filters.filter(f => f.id !== filter.id);
    refilter(); chooseFilter(S.shown[Math.min(at, S.shown.length - 1)]?.id ?? null);
    toast(t('“{name}” is in the Trash', {name: label(filter).name}));
  });
  else attempt(async () => {
    const folder = native ? await native.postMessage({pick: 'save'}) : (await api('/api/pick', {kind: 'save'})).folder;
    if (!folder) return;
    if (action === 'xmp') toast(t('Finding the sliders that come closest…'));
    const saved = await api('/api/save', {kind: action, folder, filter: filter?.id});
    toast(t('Saved “{name}” in {folder}', saved));
  });
};
/* The list again after a change, in the same folder and place. */
function refilter() {
  const chosen = $('category').value, top = $('tiles').scrollTop;
  categories(); $('category').value = chosen; if (!$('category').value) $('category').value = '';
  filterList(); $('tiles').scrollTop = top; drawTiles();
}
$('closeRename').onclick = () => $('rename').close();
$('renameForm').onsubmit = async event => {
  event.preventDefault(); $('renameError').textContent = '';
  try {
    const old = S.filter, {filter, favorites} = await api('/api/rename', {filter: old, name: $('newName').value});
    S.filters = S.filters.map(f => f.id === old ? filter : f); S.stars = new Set(favorites);
    if (S.tiles[old]) delete S.tiles[old];
    $('rename').close(); refilter(); chooseFilter(filter.id);
  } catch (error) { $('renameError').textContent = told(error.message); }
};
/* Making a filter from pictures. "style" pictures can come from anywhere; "pairs" are compared with their NEFs. */
const M = {pictures: [], adding: 0, state: 'idle'};
const matchKind = () => $('matchForm').kind.value;
function drawMatch() {
  const pairs = matchKind() === 'pairs', working = M.state === 'working', done = M.state === 'done', mixed = M.state === 'mixed', n = M.pictures.length;
  $('matchHelp').textContent = pairs ? t('Add pictures you finished in Lightroom or another app. Each one is compared with its NEF in the open folder, so the filter comes very close.')
    : t('Add 1 to 10 pictures that share a look, from anywhere and in any format. More pictures give a closer match. The filter will be similar in style, not identical.');
  $('picks').replaceChildren(...M.pictures.map(picture => {
    const box = document.createElement('div'), image = document.createElement('i'), name = document.createElement('span'), remove = document.createElement('button');
    box.className = 'pick'; image.style.backgroundImage = `url("/picture/${picture.id}")`; box.title = picture.name;
    name.textContent = !pairs ? picture.name : picture.photo || t('Photo on screen');
    remove.type = 'button'; remove.textContent = '×'; remove.ariaLabel = t('Remove {name}', {name: picture.name});
    remove.onclick = () => attempt(async () => { await api('/api/match/remove', {id: picture.id}); M.pictures = M.pictures.filter(p => p !== picture); M.state = 'idle'; drawMatch(); });
    box.append(image, name, remove); return box;
  }), ...Array.from({length: M.adding}, () => Object.assign(document.createElement('div'), {className: 'pick busy', innerHTML: '<i></i>'})), $('addPicture'));
  $('addPicture').hidden = n + M.adding >= 10;
  $('matchSetup').hidden = working || done; $('skinRow').hidden = pairs; $('matchBar').hidden = !working; $('matchBar').value = M.progress || 0;
  $('matchNote').textContent = working ? t('Comparing colors and checking the result with the NX Studio engine. This takes up to a minute.')
    : mixed ? t('These pictures differ a lot in style, so the filter would be a mix that resembles none of them. Remove the odd ones, or continue anyway.') : done ? matchResult(M) : '';
  $('makeFilter').textContent = mixed ? t('Continue anyway') : done ? t('Show the filter') : t('Make filter');
  $('makeFilter').hidden = working; $('makeFilter').disabled = !n || M.adding > 0;
  $('closeMatch').textContent = done ? t('Close') : working ? t('Stop') : t('Cancel');
}
function matchResult({kind, filter, used, skipped, before, after, unseen}) {
  const {name} = label(filter), parts = [t('“{name}” is ready, in My matches.', {name})];
  if (kind === 'style') parts.push(t('It imitates the style of your pictures. Compare it on a few photos, and use the strength slider if it is too strong.'));
  else {
    parts.push(t('The average color difference to your edited photos fell from {before} to {after} (ΔE2000; below 2 is hard to see).', {before, after}));
    if (unseen !== null) parts.push(t('On photos that were left out as a test it was about {unseen}.', {unseen}));
    if (skipped.length) parts.push(t('Not used, because no matching NEF was found: {names}', {names: skipped.join(t(', '))}));
  }
  return parts.join('\n');
}
async function addPictures(items, send) {
  if (!$('match').open) openMatch();
  $('matchError').textContent = ''; M.state = 'idle';
  const free = 10 - M.pictures.length;
  if (items.length > free) $('matchError').textContent = t('Ten pictures are the most that can be used at once');
  items = items.slice(0, free); M.adding += items.length; drawMatch();
  for (const item of items) {
    try { M.pictures.push(await send(item)); }
    catch (error) { $('matchError').textContent = (item.name ?? item.split('/').pop()) + t(': ') + told(error.message); }
    M.adding--; drawMatch();
  }
}
const addFiles = files => addPictures(files, async file => {
  const response = await fetch('/api/match/upload', {method: 'POST', body: file, headers: {'X-File-Name': encodeURIComponent(file.name)}}), data = await response.json();
  if (!response.ok) throw new Error(data.error);
  return data;
});
const dropPictures = paths => M.state !== 'working' && addPictures(paths, path => api('/api/match/add', {path}));
const openMatch = () => {
  if (document.querySelector('dialog[open]')) return;
  if (M.state !== 'working') M.state = 'idle';
  if (!$('matchName').value) {
    let n = 1; const taken = new Set(S.filters.map(f => f.name));
    while (taken.has(t('My look {n}', {n}))) n++;
    $('matchName').value = t('My look {n}', {n});
  }
  $('matchError').textContent = ''; drawMatch(); $('match').showModal();
};
async function watchMatch() {
  const status = await api('/api/match'), was = M.state;
  Object.assign(M, status); drawMatch();
  if (status.state === 'working') { setTimeout(() => watchMatch().catch(() => {}), 400); return; }
  if (status.state === 'failed') $('matchError').textContent = told(status.error);
  if (status.state === 'done' && was === 'working') {
    if (!S.filters.some(f => f.id === status.filter.id)) S.filters.unshift(status.filter);
    const chosen = $('category').value; categories(); $('category').value = chosen; filterList();
    if (!$('match').open) toast(matchResult(status));
  }
}
$('openMatch').onclick = openMatch;
$('matchForm').onchange = event => { if (event.target.name === 'kind') { M.state = 'idle'; drawMatch(); } };
$('matchForm').onsubmit = async event => {
  event.preventDefault(); $('matchError').textContent = '';
  if (M.state === 'done') {
    $('match').close(); $('category').value = M.filter.category; $('trait').value = ''; $('search').value = ''; filterList(); chooseFilter(M.filter.id); $('matchName').value = ''; M.state = 'idle';
    return;
  }
  try {
    await api('/api/match/start', {kind: matchKind(), name: $('matchName').value, skin: $('skin').checked, anyway: M.state === 'mixed', photo: S.photo});
    M.state = 'working'; M.progress = 0; await watchMatch();
  } catch (error) { $('matchError').textContent = told(error.message); }
};
$('match').oncancel = event => { if (M.state === 'working') event.preventDefault(); };
$('closeMatch').onclick = () => {
  if (M.state === 'working') { attempt(() => api('/api/match/cancel', {})); return; }
  if (M.state === 'done') $('matchName').value = '';
  $('match').close();
};
$('addPicture').onclick = event => {
  if (!native) return;  // the Mac app has its own file dialog
  event.preventDefault(); attempt(async () => { const paths = await native.postMessage({pick: 'pictures'}); if (paths?.length) dropPictures(paths); });
};
$('pictures').onchange = () => { const files = [...$('pictures').files]; $('pictures').value = ''; addFiles(files); };
$('match').ondragover = event => { event.preventDefault(); $('match').classList.add('over'); };
$('match').ondragleave = () => $('match').classList.remove('over');
$('match').ondrop = event => { event.preventDefault(); $('match').classList.remove('over'); if (M.state !== 'working') addFiles([...event.dataTransfer.files]); };
function categories() {
  const counts = new Map();
  S.filters.forEach(f => counts.set(f.category, (counts.get(f.category) || 0) + 1));
  $('category').replaceChildren(...[[t('My favorites'), S.stars.size, 'stars'], [t('All filters'), S.filters.length, ''], ...[...counts].sort().map(([name, n]) => [folderName(name), n, name])].map(([name, n, value]) => new Option(t('{name} ({n})', {name, n}), value)));
}
/* An empty choice follows the system. */
function languages({chosen, all}) {
  $('language').replaceChildren(new Option(t('System language'), ''), ...Object.entries(all).map(([code, name]) => new Option(name, code)));
  $('language').value = chosen;
}
$('language').onchange = () => attempt(async () => {
  const now = await api('/api/language', {language: $('language').value}), chosen = $('category').value;
  await speak(now.current); looks();
  languages(now); categories(); $('category').value = chosen; filterCount(); nameFilter(); nameFolder(); nameLighting(); exportLabel(); drawTiles(); queue(S.queue); $('matchName').value = '';
  S.shots.forEach(shot => shot.lastChild.ariaLabel = t('Select {name}', {name: shot.title}));
});
$('search').oninput = $('category').onchange = filterList;
let scrolling;
$('tiles').onscroll = () => { cancelAnimationFrame(scrolling); scrolling = requestAnimationFrame(() => drawTiles(true)); };
addEventListener('resize', () => { fit(); drawTiles(); });
addEventListener('keydown', event => {
  if (document.querySelector('dialog[open]') || event.target.matches('input:not([type=checkbox]),select,#divider') && event.target !== $('divider')) return;
  if (event.target === $('divider') && ['ArrowLeft', 'ArrowRight'].includes(event.key)) {
    S.split = Math.min(100, Math.max(0, S.split + (event.key === 'ArrowLeft' ? -2 : 2))); layers(); event.preventDefault(); return;
  }
  const step = {ArrowLeft: -1, ArrowRight: 1, ArrowUp: -1, ArrowDown: 1}[event.key];
  if (event.key === ' ' && !event.target.matches('button,input')) { event.preventDefault(); if (!S.holding) { S.holding = true; layers(); } }
  if (event.key.toLowerCase() === 'f' && !event.metaKey && !event.ctrlKey) toggleStar(S.filter);
  if (event.key.toLowerCase() === 'a' && (event.metaKey || event.ctrlKey)) { event.preventDefault(); pickAll(true); }
  if (event.key === 'Escape') pickAll(false);
  if (!step || !S.photo) return;
  event.preventDefault();
  if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
    const next = S.photos[S.photos.findIndex(p => p.id === S.photo) + step]; if (next) choosePhoto(next.id);
  } else {
    const at = S.shown.findIndex(f => (f?.id ?? null) === S.filter) + step;
    if (at < 0 || at >= S.shown.length) return;
    const top = Math.floor(at / columns()) * ROW, box = $('tiles');
    if (top < box.scrollTop) box.scrollTop = top; else if (top + ROW > box.scrollTop + box.clientHeight) box.scrollTop = top + ROW - box.clientHeight;
    chooseFilter(S.shown[at]?.id ?? null);
  }
});
addEventListener('keyup', event => { if (event.key === ' ' && S.holding) { S.holding = false; layers(); } });

document.documentElement.classList.toggle('native', !!native); $('dropHint').hidden = !native;
for (let i = 0; i <= 40; i++) $('ticks').append(Object.assign(document.createElement('i'), {className: i % 10 ? '' : 'big'}));
attempt(async () => {
  await speak(document.documentElement.lang).finally(() => document.documentElement.classList.remove('loading'));
  const state = await api('/api/state');
  languages(state.languages); looks();
  S.filters = state.filters; S.stars = new Set(state.favorites.filter(id => state.filters.some(f => f.id === id))); categories();
  $('category').value = [...$('category').options].map(o => o.value).find(v => v.startsWith('1-')) || '';
  if (state.export.folder) { $('target').value = state.export.folder; $('exportForm').format.value = state.export.format; $('quality').value = state.export.quality; $('edge').value = state.export.edge || ''; }
  M.pictures = (await api('/api/match')).pictures;
  if (state.converting) attempt(watchPresets);
  S.lighting = state.lighting; nameLighting();
  queue(state.queue); filterList(); chooseFilter(null); S.example = state.example; loadPhotos(state); engine(state.engine); layers();
  native?.postMessage({ready: true});
  if (native) addEventListener('contextmenu', event => { if (!event.target.matches('input')) event.preventDefault(); });
  setInterval(() => askTiles().catch(() => {}), 400);
});
