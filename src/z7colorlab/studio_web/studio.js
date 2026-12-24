const $ = id => document.getElementById(id);
const S = {photos: [], filters: [], shown: [], photo: null, filter: null, view: 'split', split: 50, checked: new Set(), tiles: {}, stars: new Set(), queue: null, turn: 0};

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
const attempt = work => work().catch(error => toast(error instanceof TypeError ? '程序已关闭，请重新打开 Z7 Color Lab' : error.message));

/* File names carry the author after an underscore in Nikon's own recipes. */
function label(filter) {
  if (!filter) return {name: '原样', from: '相机原来的颜色'};
  const source = [filter.category.replace(/^\d+-/, ''), filter.group].filter(Boolean).join('，');
  if (filter.category.startsWith('1-') && filter.name.includes('_')) {
    const cut = filter.name.lastIndexOf('_');
    return {name: filter.name.slice(0, cut).replace(/_/g, ' '), from: `${filter.name.slice(cut + 1)}，${source}`};
  }
  return {name: filter.name.replace(/^ZRelay_/, '').replace(/_+/g, ' '), from: source};
}
/* Filters. Only visible tiles exist in the page, and only those are rendered. */
const ROW = 124;
const columns = () => Math.max(2, Math.floor($('tiles').clientWidth / 140));
function filterList() {
  const words = $('search').value.trim().toLowerCase().split(/\s+/).filter(Boolean), category = $('category').value;
  S.shown = [null, ...S.filters.filter(f => (!category || (category === 'stars' ? S.stars.has(f.id) : f.category === category)) && words.every(w => `${f.name} ${f.group} ${f.category}`.toLowerCase().includes(w)))];
  $('count').textContent = S.shown.length > 1 ? `${S.shown.length - 1} 款` : category === 'stars' && !words.length ? '还没有收藏，点小样右上角的星标' : '没有找到，换个词试试';
  $('tiles').scrollTop = 0;
  drawTiles();
}
function drawTiles() {
  const n = columns(), box = $('tiles'), room = $('room'), wide = (box.clientWidth - 14) / n, focus = document.activeElement?.dataset?.index;
  room.style.height = Math.ceil(S.shown.length / n) * ROW + 'px';
  const first = Math.max(0, Math.floor(box.scrollTop / ROW) - 1) * n, last = Math.ceil((box.scrollTop + box.clientHeight) / ROW + 1) * n;
  room.replaceChildren(...S.shown.slice(first, last).map((filter, offset) => {
    const index = first + offset, id = filter?.id ?? null, tile = document.createElement('button');
    tile.className = 'tile'; tile.role = 'option'; tile.tabIndex = -1; tile.dataset.index = index;
    tile.ariaSelected = id === S.filter; tile.title = `${label(filter).name}\n${label(filter).from}`;
    tile.style.left = 12 + index % n * wide + 'px'; tile.style.width = wide - 10 + 'px'; tile.style.top = 2 + Math.floor(index / n) * ROW + 'px';
    const picture = document.createElement('span'), name = document.createElement('span');
    picture.className = 'pic'; name.className = 'name'; name.textContent = label(filter).name;
    const url = filter ? S.tiles[id] : S.photo && `/thumb/${S.photo}`;
    if (url) picture.style.backgroundImage = `url("${url}")`;
    tile.append(picture, name);
    if (filter) {
      const star = document.createElement('span'), on = S.stars.has(id);
      star.className = on ? 'star on' : 'star'; star.textContent = on ? '★' : '☆'; star.title = on ? '取消收藏' : '收藏';
      star.onclick = event => { event.stopPropagation(); toggleStar(id); };
      tile.append(star);
    }
    tile.onclick = () => chooseFilter(id);
    return tile;
  }));
  if (focus !== undefined) room.querySelector(`[data-index="${focus}"]`)?.focus({preventScroll: true});
}
async function askTiles() {
  const box = $('tiles'), n = columns();
  if (!S.photo || document.hidden || !S.shown.length) return;
  const first = Math.floor(box.scrollTop / ROW) * n, last = Math.ceil((box.scrollTop + box.clientHeight) / ROW) * n;
  const seen = S.shown.slice(first, last).filter(Boolean).map(f => f.id), request = S.photo + seen;
  if (seen.every(id => S.tiles[id]) && S.asked === request) return;
  S.asked = request;
  const photo = S.photo, {ready} = await api('/api/focus', {photo, filters: seen}), fresh = ready.filter(id => !S.tiles[id]);
  if (photo !== S.photo || !fresh.length) return;
  fresh.forEach(id => S.tiles[id] = `/tile/${photo}/${id}`);
  drawTiles();
}
function chooseFilter(id) {
  S.filter = id;
  const filter = S.filters.find(f => f.id === id);
  $('filterName').textContent = label(filter).name; $('filterFrom').textContent = label(filter).from;
  $('star').hidden = !filter; $('star').ariaPressed = S.stars.has(id);
  $('dial').classList.toggle('off', !filter); $('strength').disabled = !filter;
  drawTiles(); show();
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
  const note = setTimeout(() => { $('working').textContent = '快速预览，准确图马上到'; }, 250);
  try {
    if (S.base !== photo) {
      $('base').src = `/large/${photo}`; await $('base').decode();
      if (turn !== S.turn) return;
      $('effect').removeAttribute('src'); $('photo').hidden = false; fit(); layers();
    }
    if (filter && S.tiles[filter]) {
      const quick = Object.assign(new Image(), {src: `/quick/${photo}/${filter}`});
      await quick.decode().then(() => { if (turn === S.turn) { $('effect').src = quick.src; layers(); } }, () => {});
      if (turn !== S.turn) return;
      // Skimming through filters should not queue an engine render for each one.
      await new Promise(done => setTimeout(done, 250));
      if (turn !== S.turn) return;
    }
    const [base, effect] = await Promise.all([api('/api/preview', {photo}), filter ? api('/api/preview', {photo, filter}) : null]);
    if (turn !== S.turn) return;
    const images = [base, effect].filter(Boolean).map(({url}) => Object.assign(new Image(), {src: url}));
    await Promise.all(images.map(image => image.decode()));
    if (turn !== S.turn) return;
    $('base').src = base.url; S.base = photo;
    if (effect) $('effect').src = effect.url; else $('effect').removeAttribute('src');
    fit(); layers();
  } catch (error) { if (turn === S.turn) toast(error.message); }
  finally { clearTimeout(note); if (turn === S.turn) $('working').textContent = ''; }
}
function layers() {
  const effect = $('effect').hasAttribute('src'), split = S.view === 'split' && effect;
  $('over').hidden = !effect || S.view === 'before' || S.holding;
  $('over').style.clipPath = split ? `inset(0 0 0 ${S.split}%)` : 'none';
  $('effect').style.opacity = $('strength').value / 100;
  $('divider').hidden = !split || S.holding; $('divider').style.left = S.split + '%'; $('divider').ariaValueNow = Math.round(S.split);
  $('amount').textContent = S.filter ? $('strength').value : '';
  document.querySelectorAll('#views button').forEach(b => b.ariaChecked = b.dataset.view === S.view);
}
function fit() {
  const image = $('base'), stage = $('stage');
  if (!image.naturalWidth) return;
  const scale = Math.min((stage.clientWidth - 32) / image.naturalWidth, (stage.clientHeight - 12) / image.naturalHeight);
  $('photo').style.width = image.naturalWidth * scale + 'px'; $('photo').style.height = image.naturalHeight * scale + 'px';
}

/* Photos */
function loadPhotos({folder, photos}) {
  S.photos = photos; S.checked.clear(); S.photo = S.base = null; S.turn++; S.tiles = {};
  $('photo').hidden = true; $('welcome').hidden = photos.length > 0; $('dial').hidden = $('strip').hidden = !photos.length;
  $('folder').textContent = folder ? `${folder.split('/').filter(Boolean).pop()}，${photos.length} 张` : ''; $('folder').hidden = !folder;
  $('strip').replaceChildren(...photos.map(photo => {
    const shot = document.createElement('div'), image = new Image(), check = document.createElement('input');
    shot.className = 'shot'; shot.dataset.id = photo.id; shot.title = photo.name; shot.role = 'button'; shot.tabIndex = 0;
    image.loading = 'lazy'; image.src = `/thumb/${photo.id}`; image.alt = photo.name;
    check.type = 'checkbox'; check.ariaLabel = `选中 ${photo.name}`;
    check.onclick = event => { event.stopPropagation(); mark(photo.id, check.checked, event.shiftKey); };
    shot.onclick = () => choosePhoto(photo.id);
    shot.onkeydown = event => { if (event.target === shot && event.key === 'Enter') choosePhoto(photo.id); };
    shot.append(image, check);
    return shot;
  }));
  if (photos.length) choosePhoto(photos[0].id); else drawTiles();
  exportLabel();
}
function mark(id, on, range) {
  const ids = S.photos.map(p => p.id), from = range && S.lastMark ? ids.indexOf(S.lastMark) : ids.indexOf(id), to = ids.indexOf(id);
  for (const each of ids.slice(Math.min(from, to), Math.max(from, to) + 1)) on ? S.checked.add(each) : S.checked.delete(each);
  S.lastMark = id;
  document.querySelectorAll('.shot').forEach(shot => shot.lastChild.checked = S.checked.has(shot.dataset.id));
  exportLabel();
}
function choosePhoto(id) {
  S.photo = id; S.tiles = {};
  document.querySelectorAll('.shot').forEach(shot => {
    shot.ariaCurrent = shot.dataset.id === id;
    if (shot.dataset.id === id) shot.scrollIntoView({block: 'nearest', inline: 'nearest'});
  });
  drawTiles(); show(); attempt(askTiles); exportLabel();
}
const exporting = () => S.checked.size ? [...S.checked] : S.photo ? [S.photo] : [];
function exportLabel() {
  const n = exporting().length;
  $('openExport').textContent = S.checked.size ? `导出 ${n} 张` : '导出这张'; $('openExport').hidden = !n;
}

/* Export */
function exportNote() {
  const tiff = $('exportForm').format.value === 'tiff', n = exporting().length, edge = +$('edge').value;
  $('qualityRow').hidden = tiff;
  const megabytes = tiff ? (edge ? edge * edge * 4 / 1e6 : 273) * n : 0;
  $('exportNote').textContent = '同名文件会自动加序号，不会覆盖。' + (tiff ? `约需 ${megabytes > 1000 ? (megabytes / 1000).toFixed(1) + ' GB' : Math.round(megabytes) + ' MB'}。` : '');
}
$('openExport').onclick = () => {
  const n = exporting().length;
  $('exportTitle').textContent = `导出 ${n} 张照片`; $('start').textContent = `导出 ${n} 张`; $('exportError').textContent = '';
  $('exportWhat').textContent = S.filter ? `${$('filterName').textContent}，强度 ${$('strength').value}` : '不套滤镜，保留相机原来的颜色';
  exportNote(); $('sheet').showModal();
};
$('exportForm').onchange = exportNote;
$('exportForm').onsubmit = async event => {
  event.preventDefault(); $('start').disabled = true;
  try {
    queue(await api('/api/export', {photos: exporting(), filter: S.filter, strength: $('strength').value / 100, format: $('exportForm').format.value, quality: $('quality').value, edge: $('edge').value, folder: $('target').value.trim()}));
    $('sheet').close();
  } catch (error) { $('exportError').textContent = error.message; }
  $('start').disabled = false;
};
$('closeSheet').onclick = () => $('sheet').close();
$('pickTarget').onclick = () => attempt(async () => { const r = await api('/api/pick', {kind: 'export'}); if (r.folder) $('target').value = r.folder; });
function queue(status) {
  S.queue = status;
  const {counts: c, total, paused, notice, failures} = status, left = c.pending + c.running, finished = total - left;
  const words = left ? `${paused ? '已暂停' : '正在导出'} ${finished}/${total}` : c.failed ? `${c.failed} 张没导出` : `已导出 ${c.done} 张`;
  $('progress').hidden = !total; $('progress').textContent = $('queueTitle').textContent = words;
  $('bar').value = total ? finished / total : 0;
  $('queueNote').textContent = notice || (c.cancelled ? `已取消 ${c.cancelled} 张` : status.folder);
  $('failures').replaceChildren(...failures.map(f => Object.assign(document.createElement('li'), {textContent: `${f.photo}：${f.error}`})));
  const visible = {pause: left && !paused, resume: left && paused, cancel: c.pending, retry: c.failed && !left};
  document.querySelectorAll('[data-action]').forEach(b => b.hidden = !visible[b.dataset.action]);
  $('reveal').hidden = !c.done;
}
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
$('pickPhotos').onclick = $('folder').onclick = () => attempt(async () => { const r = await api('/api/pick', {kind: 'photos'}); if (r.photos) loadPhotos(r); });
$('welcome').onsubmit = event => { event.preventDefault(); attempt(async () => loadPhotos(await api('/api/folder', {path: $('path').value.trim()}))); };
$('import').onchange = () => attempt(async () => {
  let last;
  for (const file of $('import').files) {
    const response = await fetch('/api/import', {method: 'POST', body: file, headers: {'X-File-Name': encodeURIComponent(file.name)}}), data = await response.json();
    if (!response.ok) { toast(`${file.name}：${data.error}`); continue; }
    S.filters.unshift(last = data);
  }
  $('import').value = '';
  if (last) { categories(); $('category').value = last.category; $('search').value = ''; filterList(); chooseFilter(last.id); }
});
function categories() {
  const counts = new Map();
  S.filters.forEach(f => counts.set(f.category, (counts.get(f.category) || 0) + 1));
  $('category').replaceChildren(new Option(`我的收藏（${S.stars.size}）`, 'stars'), new Option(`全部滤镜（${S.filters.length}）`, ''), ...[...counts].sort().map(([name, n]) => new Option(`${name.replace(/^\d+-/, '')}（${n}）`, name)));
}
$('search').oninput = $('category').onchange = filterList;
$('tiles').onscroll = drawTiles;
addEventListener('resize', () => { fit(); drawTiles(); });
addEventListener('keydown', event => {
  if (document.querySelector('dialog[open]') || event.target.matches('input:not([type=checkbox]),select,#divider') && event.target !== $('divider')) return;
  if (event.target === $('divider') && ['ArrowLeft', 'ArrowRight'].includes(event.key)) {
    S.split = Math.min(100, Math.max(0, S.split + (event.key === 'ArrowLeft' ? -2 : 2))); layers(); event.preventDefault(); return;
  }
  const step = {ArrowLeft: -1, ArrowRight: 1, ArrowUp: -1, ArrowDown: 1}[event.key];
  if (event.key === ' ' && !event.target.matches('button,input')) { event.preventDefault(); if (!S.holding) { S.holding = true; layers(); } }
  if (event.key.toLowerCase() === 'f' && !event.metaKey && !event.ctrlKey) toggleStar(S.filter);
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

for (let i = 0; i <= 40; i++) $('ticks').append(Object.assign(document.createElement('i'), {className: i % 10 ? '' : 'big'}));
attempt(async () => {
  const state = await api('/api/state');
  S.filters = state.filters; S.stars = new Set(state.favorites.filter(id => state.filters.some(f => f.id === id))); categories();
  $('category').value = [...$('category').options].map(o => o.value).find(v => v.startsWith('1-')) || '';
  if (state.export.folder) { $('target').value = state.export.folder; $('exportForm').format.value = state.export.format; $('quality').value = state.export.quality; $('edge').value = state.export.edge || ''; }
  queue(state.queue); filterList(); chooseFilter(null); loadPhotos(state); layers();
  if (!state.engine.available) toast(state.engine.detail);
  setInterval(() => askTiles().catch(() => {}), 400);
  setInterval(() => api('/api/queue').then(queue).catch(() => {}), 1000);
});
