// The signals: labels on the left and the canvas.  The waveform arrives in tiles, like a map: each one has 1024 columns of 2^k samples, with the AND and
// the OR of the samples of the column, so at any zoom what is drawn is exact to the pixel and costs the same.
import {$, clamp, h, act, fmtT, fmtHz, fmtN, menu, item, closeMenu, trigIcon, TRIG} from './util.js';
import {t, tr} from './i18n.js';

const TILE = 1024, RULER = 40, CH = 46, ANN = matchMedia('(pointer:coarse)').matches ? 32 : 24, GAP = 8, SNAP = 9;
const SW = ['#c08a5a', '#ff6b6b', '#ffb84d', '#f2e35c', '#3ddc97', '#4cc2ff', '#c792ea', '#b8c1cf'];
const HUES = [205, 150, 35, 280, 0, 95, 325, 180, 55, 240, 15, 125];

export class View {
  constructor(app) {
    this.app = app;
    this.cv = $('cv'); this.g = this.cv.getContext('2d'); this.stage = $('stage'); this.labels = $('labels'); this.tip = $('tip');
    this.views = new Map();                     // per tab: {off, spp, mode, top}
    this.tiles = new Map(); this.waiting = new Set();
    this.ann = null; this.annBusy = false;
    this.rows = []; this.edges = null; this.hover = null; this.mark = null;
    this.w = this.h = 0; this.texts = new Map();
    new ResizeObserver(() => this.resize()).observe(this.stage);
    this.resize();
    this.events();
    const loop = () => { if (this.dirty) { this.dirty = false; this.draw(); } requestAnimationFrame(loop); };
    requestAnimationFrame(loop);
  }

  get s() { return this.app.s; }
  get cap() { return this.s?.cap; }
  get rate() { return this.cap?.rate || 0; }
  get zero() { return this.cap?.trigger ?? 0; }
  get v() {
    const id = this.s.id;
    if (!this.views.has(id)) this.views.set(id, {off: 0, spp: 1000, mode: 'fit', top: 0});
    return this.views.get(id);
  }
  redraw() { this.dirty = true; }
  resize() {
    const r = this.stage.getBoundingClientRect(), d = devicePixelRatio || 1;
    this.w = r.width; this.h = r.height; this.dpr = d;
    this.cv.width = Math.round(r.width * d); this.cv.height = Math.round(r.height * d);
    if (this.s) this.follow();
    this.redraw();
  }

  // ---- time
  x(s) { return (s - this.v.off) / this.v.spp; }
  at(x) { return this.v.off + x * this.v.spp; }
  time(s, res) { return this.rate ? fmtT((s - this.zero) / this.rate, res) : fmtN(s - this.zero); }
  span(n) { return this.rate ? fmtT(n / this.rate, 0.1 / this.rate) : t('{n} samples', {n: fmtN(n)}); }

  /** Samples that the capture is expected to have, to give it the whole width from the start. */
  total() {
    const c = this.cap;
    if (!c) return 0;
    return this.s.running && this.s.setup.limit ? Math.max(c.count, this.s.setup.limit) : c.count;
  }
  follow() {
    const v = this.v, n = this.total();
    if (!n) return;
    if (v.mode === 'fit') { v.spp = Math.max(n / Math.max(50, this.w), 1 / 64); v.off = 0; }
    else if (v.mode === 'end') v.off = this.cap.count - this.w * v.spp;
  }
  fit() { this.v.mode = 'fit'; this.follow(); this.moved(); }
  moved() {
    this.app.showZoom(); this.redraw();
    // without cursors the Measure panel is about what is on screen
    clearTimeout(this.movedT); this.movedT = setTimeout(() => { if (this.app.panels?.tab === 'meas' && !this.s?.ui.cursors) this.app.panels.refresh(); }, 250);
  }
  zoom(f, x = this.w / 2) {
    const v = this.v, s = this.at(x), max = Math.max(2 * this.total() / this.w, 1);
    v.spp = clamp(v.spp * f, 1 / 64, max);
    v.off = s - x * v.spp;
    v.mode = 'free';
    this.limit(); this.moved();
  }
  pan(px) { const v = this.v; v.off += px * v.spp; v.mode = 'free'; this.limit(); this.moved(); }
  limit() { const v = this.v, m = this.w * v.spp * 0.9; v.off = clamp(v.off, -m, Math.max(0, this.total() - this.w * v.spp + m)); }
  show(a, b) {                                   // bring [a, b] to the middle, without zooming if it already looks right
    const v = this.v, n = Math.max(1, b - a), px = n / v.spp;
    if (px < 24 || px > this.w * 0.8) v.spp = clamp(n / (this.w * 0.3), 1 / 64, 1e12);
    v.off = (a + b) / 2 - this.w / 2 * v.spp;
    v.mode = 'free'; this.moved();
  }

  // ---- rows
  layout() {
    const s = this.s, ui = s.ui, keys = [...s.channels.filter(c => c.on).map(c => 'c' + c.i), ...s.decoders.map(d => 'd' + d.id)];
    const order = (ui.order || []).filter(k => keys.includes(k));
    // a decoder that is not in the order yet goes below the last channel it uses
    for (const k of keys) if (!order.includes(k)) {
      const d = k[0] === 'd' && s.decoders.find(d => 'd' + d.id === k), used = d ? Object.values(d.stack[0].channels).map(i => order.indexOf('c' + i)) : [];
      if (used.some(i => i >= 0)) order.splice(Math.max(...used) + 1, 0, k); else order.push(k);
    }
    this.order = order;
    const rows = [];
    let y = 0;
    const size = ui.size || 1;
    for (const k of order) {
      if (k[0] === 'c') { const c = s.channels[+k.slice(1)]; rows.push({key: k, type: 'c', c, y, h: Math.round(CH * size)}); y += Math.round(CH * size); }
      else {
        const d = s.decoders.find(d => 'd' + d.id === k);
        const list = d.stack.flatMap((x, i) => (this.app.cat[x.id]?.rows || []).map((r, j) => ({id: `${i}.${j}`, name: r.name, dec: this.app.cat[x.id]}))).filter(r => !d.hidden.includes(r.id));
        // while there is nothing in a row it is not worth its space, except the first one, which is the title
        const some = list.filter(r => d.run?.counts[r.id]);
        y += GAP / 2;
        (some.length ? some : [{id: '', name: '', dec: this.app.cat[d.stack.at(-1).id]}]).forEach((r, i) => { rows.push({key: k, type: 'd', d, r, first: !i, y, h: ANN}); y += ANN; });
        y += GAP / 2;
      }
    }
    this.rows = rows; this.height = y;
    this.v.top = clamp(this.v.top, 0, Math.max(0, y - (this.h - RULER)));
    this.drawLabels();
    this.redraw();
  }

  drawLabels() {
    if (this.dragging) return;
    const sig = JSON.stringify(this.rows.map(r => [r.key, r.y, r.h, r.type === 'c' ? r.c : [r.r.name, r.d.run?.error, r.d.run?.done, r.first]])) + this.v.top + this.s.id;
    if (sig === this.labSig) return;
    this.labSig = sig;
    this.labels.replaceChildren(...this.rows.map(r => {
      const top = RULER + r.y - this.v.top + 'px';
      if (r.type === 'c') {
        const c = r.c, trig = TRIG.find(x => x[0] === c.trig)[1];
        return h('div', {class: 'lab', 'data-k': r.key, style: {top, height: r.h + 'px', '--c': c.color}},
          h('div', {class: 'bar2', title: t('Drag to move'), onpointerdown: e => this.dragRow(e, r)}),
          h('button', {class: 'nm', title: t('Name, colour, hide'), onclick: e => this.channelMenu(e.currentTarget, c)}, c.name),
          c.name !== 'D' + c.i && h('span', {class: 'pin', title: t('Input of the analyzer')}, 'D' + c.i),
          h('button', {class: 'trg' + (c.trig ? ' on' : ''), title: t('Trigger: {what}', {what: trig}), 'aria-label': t('Trigger of {name}: {what}', {name: c.name, what: trig}), onclick: e => this.triggerMenu(e.currentTarget, c)}, trigIcon(c.trig)));
      }
      const st = r.first && r.d.run && (r.d.run.error ? h('span', {class: 'st err', title: tr(r.d.run.error)}, '⚠') : !r.d.run.done && h('span', {class: 'st', title: t('Decoding')}, '…'));
      const name = r.dec === undefined && r.first ? r.d.stack.map(x => this.app.cat[x.id].name).join(' › ') : '';
      return h('div', {class: 'lab dec' + (r.first ? ' first' : ''), 'data-k': r.key, style: {top, height: r.h + 'px', '--c': '#5a6b80'}},
        h('div', {class: 'bar2', title: t('Drag to move'), onpointerdown: e => this.dragRow(e, r)}),
        h('button', {class: 'nm', title: `${r.d.stack.map(x => this.app.cat[x.id].name).join(' › ')}${r.r.name ? ' · ' + r.r.name : ''}`, onclick: () => this.app.editDecoder(r.d.id)},
          name ? name + (r.r.name ? ' · ' + r.r.name : '') : (r.r.dec === this.app.cat[r.d.stack[0].id] || r.d.stack.length < 2 ? '' : r.r.dec.name + ' · ') + r.r.name), st);
    }));
  }
  triggerMenu(at, c) {
    menu(at, TRIG.map(([k, n]) => item(n, () => act('channel', {sid: this.s.id, i: c.i, trig: k}), {icon: trigIcon(k), sel: k === c.trig})));
  }
  channelMenu(at, c) {
    const put = o => act('channel', {sid: this.s.id, i: c.i, ...o});
    const name = h('input', {value: c.name, maxlength: 40, 'aria-label': t('Name'), onkeydown: e => { if (e.key === 'Enter') closeMenu(); }, onchange: e => put({name: e.target.value})});
    const m = menu(at, h('div', {class: 'pop'}, name,
      h('div', {class: 'sws'}, SW.map(x => h('button', {class: x === c.color ? 'on' : '', style: {'--c': x}, 'aria-label': t('Colour {code}', {code: x}), onclick: () => { put({color: x}); closeMenu(); }}))),
      h('button', {class: 'btn', onclick: () => { closeMenu(); put({on: false}); }}, t('Hide this channel'))));
    if (m) name.select();
  }
  dragRow(e, r) {
    e.preventDefault();
    const el = e.currentTarget, y0 = e.clientY, mine = [...this.labels.children].filter(x => x.dataset.k === r.key), tops = mine.map(x => parseFloat(x.style.top));
    el.setPointerCapture(e.pointerId);
    this.dragging = true;
    mine.forEach(x => x.classList.add('drag'));
    let y = e.clientY;
    el.onpointermove = ev => { y = ev.clientY; mine.forEach((x, i) => x.style.top = tops[i] + y - y0 + 'px'); };
    el.onpointerup = el.onpointercancel = () => {
      el.onpointermove = el.onpointerup = el.onpointercancel = null;
      this.dragging = false; this.labSig = '';
      const to = y - this.labels.getBoundingClientRect().top - RULER + this.v.top, order = this.order.filter(k => k !== r.key);
      let i = 0;
      for (const k of order) { const b = this.rows.filter(q => q.key === k); if (to > (b[0].y + b.at(-1).y + b.at(-1).h) / 2) i++; }
      order.splice(i, 0, r.key);
      if (Math.abs(y - y0) > 4) this.app.ui({order});
      this.layout();
    };
  }
  rowAt(y) { y += this.v.top - RULER; return this.rows.find(r => y >= r.y && y < r.y + r.h); }

  // ---- tiles
  tile(k, t, c) { return this.tiles.get(`${c.id}|${k}|${t}`); }
  need(k, a, b, s) {
    const c = s.cap, last = Math.ceil(c.count / (TILE * 2 ** k)) - 1, now = performance.now(), want = [];
    for (let t = Math.max(0, a); t <= Math.min(b, last); t++) {
      const key = `${c.id}|${k}|${t}`, x = this.tiles.get(key);
      if (this.waiting.has(key) || x && (x.final || x.count === c.count || now - x.t < 120)) continue;
      want.push(t);
    }
    for (let i = 0; i < want.length; i += 16) this.fetchTiles(k, want.slice(i, i + 16), s);
  }
  async fetchTiles(k, list, s) {
    const c = s.cap, count = c.count, keys = list.map(t => `${c.id}|${k}|${t}`);
    keys.forEach(x => this.waiting.add(x));
    try {
      const r = await fetch(`api/s/${s.id}/tiles?cap=${c.id}&k=${k}&t=${list}`);
      if (!r.ok) return;
      const b = await r.arrayBuffer(), A = {1: Uint8Array, 2: Uint16Array, 4: Uint32Array}[c.unit], size = 8 + 2 * TILE * c.unit;
      keys.forEach((key, i) => {
        const [n, final] = new Uint32Array(b, i * size, 2);
        this.tiles.delete(key);
        this.tiles.set(key, {n, final, a: new A(b, i * size + 8, n), o: new A(b, i * size + 8 + TILE * c.unit, n), count, t: performance.now()});
      });
      while (this.tiles.size > 4000) this.tiles.delete(this.tiles.keys().next().value);
    } catch { await new Promise(r => setTimeout(r, 500)); }
    finally { keys.forEach(x => this.waiting.delete(x)); this.redraw(); }
  }

  /** The columns to draw: [x of the left edge, AND, OR], from the best tiles there are. */
  columns(s = this.s, v = this.v) {
    const c = s.cap, x = p => (p - v.off) / v.spp, k = Math.max(0, Math.floor(Math.log2(v.spp) + 1e-9));
    const a = Math.max(0, v.off), b = Math.min(c.count, v.off + this.w * v.spp), span = TILE * 2 ** k;
    if (b <= a) return null;
    const t0 = Math.floor(a / span), t1 = Math.floor((b - 1e-6) / span), X = [], A = [], O = [];
    this.need(k, t0 - 1, t1 + 1, s);
    for (let t = t0; t <= t1; t++) {
      let kk = k, tt = t, d = this.tile(k, t, c);
      while (!d && kk < k + 12) { kk++; tt = Math.floor(t / 2 ** (kk - k)); d = this.tile(kk, tt, c); }      // meanwhile, a coarser one
      const st = 2 ** kk, base = tt * TILE * st, from = Math.max(a, t * span), to = Math.min(b, (t + 1) * span);
      if (!d) { X.push(x(from)); A.push(-1); O.push(0); X.push(x(to)); A.push(-1); O.push(0); continue; }
      const i1 = Math.min(d.n, Math.ceil((to - base) / st));
      for (let i = Math.floor((from - base) / st); i < i1; i++) { X.push(x(base + i * st)); A.push(d.a[i]); O.push(d.o[i]); }
      if (i1 === d.n && base + i1 * st < to) { X.push(x(base + i1 * st)); A.push(-1); O.push(0); }
    }
    return {X, A, O, end: x(b), k};
  }

  // ---- annotations
  async needAnn() {
    const v = this.v, c = this.cap, s = this.s, d = this.ann;
    if (this.annBusy || !s.decoders.length) return;
    const a = v.off, b = v.off + this.w * v.spp, ver = s.decoders.map(x => x.id + ':' + (x.run?.version ?? 0)).join();
    const same = d && d.cap === c.id && d.sid === s.id;
    if (same && d.ver === ver && d.a <= Math.max(0, a) && d.b >= Math.min(b, c.count) && v.spp / d.spp < 1.5 && v.spp / d.spp > 0.6) return;
    if (same && d.ver !== ver && performance.now() - d.t < 150) { setTimeout(() => this.redraw(), 160); return; }
    this.annBusy = true;
    const q = {a: Math.max(0, a - (b - a) / 2), b: b + (b - a) / 2, spp: v.spp};
    try {
      const r = await fetch(`api/s/${s.id}/ann?cap=${c.id}&a=${q.a}&b=${q.b}&spp=${q.spp}`);
      if (r.ok) this.ann = {...q, cap: c.id, sid: s.id, ver, t: performance.now(), d: await r.json()};
      else await new Promise(r => setTimeout(r, 200));
    } catch { await new Promise(r => setTimeout(r, 500)); }
    this.annBusy = false;
    this.redraw();
  }

  // ---- drawing
  draw() {
    const g = this.g;
    g.setTransform(this.dpr, 0, 0, this.dpr, 0, 0);
    g.clearRect(0, 0, this.w, this.h);
    if (!this.s) return;
    this.ruler();
    const c = this.cap;
    g.save();
    g.beginPath(); g.rect(0, RULER, this.w, this.h - RULER); g.clip();
    g.translate(0, RULER - this.v.top);
    const ready = c && c.count > 0, cols = ready ? this.columns() : null, gh = ready ? this.app.cmp.ghost() : null;
    const other = gh && this.columns(gh.s, {off: gh.zb + (this.v.off - gh.za) * gh.k, spp: this.v.spp * gh.k});
    if (ready) {
      const x = this.x(c.count);
      if (x < this.w) { g.fillStyle = '#ffffff06'; g.fillRect(Math.max(0, x), 0, this.w - x, this.height); }
      if (this.x(0) > 0) { g.fillStyle = '#ffffff06'; g.fillRect(0, 0, this.x(0), this.height); }
    }
    for (const r of this.rows) {
      if (r.y + r.h < this.v.top || r.y > this.v.top + this.h) continue;
      g.fillStyle = '#ffffff0a'; g.fillRect(0, r.y + r.h - 1, this.w, 1);
      if (r.type === 'c' && cols) this.signal(r, cols);
      if (r.type === 'c' && other && gh.s.channels[r.c.i]) this.ghost(r, other);
      if (r.type === 'd') this.annotations(r);
    }
    if (this.edges) this.pulse();
    g.restore();
    this.lines();
    if (ready) this.needAnn();
    this.app.guide?.lost();
  }

  ruler() {
    const g = this.g, v = this.v, r = this.rate || 1, per = v.spp / r * 110;
    const p = 10 ** Math.floor(Math.log10(per)), step = [1, 2, 5, 10].map(x => x * p).find(x => x >= per);
    g.fillStyle = '#171d25'; g.fillRect(0, 0, this.w, RULER);
    g.fillStyle = '#2a3441'; g.fillRect(0, RULER - 1, this.w, 1);
    if (!this.cap?.count && !this.s.running) return;
    g.font = '11px system-ui,sans-serif'; g.textBaseline = 'alphabetic'; g.textAlign = 'center';
    const t0 = (v.off - this.zero) / r, n0 = Math.floor(t0 / step);
    for (let n = n0; ; n++) {
      const x = ((n * step) - t0) * r / v.spp;
      if (x > this.w + 60) break;
      g.fillStyle = '#ffffff0d'; g.fillRect(Math.round(x), RULER, 1, this.h);
      g.fillStyle = '#5a6b80'; g.fillRect(Math.round(x), RULER - 7, 1, 7);
      for (let i = 1; i < 5; i++) g.fillRect(Math.round(x + i * step * r / v.spp / 5), RULER - 4, 1, 4);
      g.fillStyle = '#8b97a8'; const s = this.rate ? fmtT(n * step, step) : fmtN(n * step), m = g.measureText(s).width / 2 + 3;
      if (x > -1 && x < this.w + 1) g.fillText(s, clamp(x, m, this.w - m), RULER - 11);
    }
  }

  signal(r, {X, A, O, end}) {
    const g = this.g, bit = r.c.i, y1 = r.y + 9, y0 = r.y + r.h - 9, n = X.length, lw = 1.5;
    const st = i => A[i] === -1 && O[i] === 0 ? 3 : (A[i] >>> bit & 1) ? 1 : (O[i] >>> bit & 1) ? 2 : 0;        // 1 high, 0 low, 2 it changes inside, 3 not here yet
    const line = new Path2D(), fill = new Path2D(), busy = new Path2D(), wait = new Path2D();
    let i = 0, prev = 3;
    while (i < n) {
      const s = st(i);
      let j = i + 1;
      while (j < n && st(j) === s) j++;
      const a = X[i], b = j < n ? X[j] : end, w = b - a;
      if (s === 2) {
        if (w < 2.5) line.rect(a, y1, Math.max(lw, w), y0 - y1);
        else { busy.rect(a, y1, w, y0 - y1); line.rect(a, y1, w, lw); line.rect(a, y0 - lw, w, lw); }
      } else if (s === 3) wait.rect(a, (y0 + y1) / 2, w, 1);
      else {
        line.rect(a, s ? y1 : y0 - lw, w + (s ? 0 : 0), lw);
        if (s) fill.rect(a, y1, w, y0 - y1);
        if (prev !== 3 && prev !== 2 && prev !== s) line.rect(a - lw / 2, y1, lw, y0 - y1);
      }
      prev = s; i = j;
    }
    g.fillStyle = r.c.color;
    g.globalAlpha = 0.1; g.fill(fill);
    g.globalAlpha = 0.42; g.fill(busy);
    g.globalAlpha = 0.25; g.fill(wait);
    g.globalAlpha = 1; g.fill(line);
    if (this.v.spp < 1 / 9) for (let q = 0; q < n; q++) if (A[q] !== -1 || O[q]) { g.beginPath(); g.arc(X[q] + 0.5 / this.v.spp, (A[q] >>> bit & 1) ? y1 + 0.7 : y0 - 0.7, 2.3, 0, 7); g.fill(); }
  }

  /** The same channel of the capture that is being compared: dotted, a bit lower and to be seen over this one. */
  ghost(r, {X, A, O, end}) {
    const g = this.g, bit = r.c.i, y1 = r.y + 12.5, y0 = r.y + r.h - 5.5, n = X.length, p = new Path2D(), busy = new Path2D();
    const st = i => A[i] === -1 && O[i] === 0 ? 3 : (A[i] >>> bit & 1) ? 1 : (O[i] >>> bit & 1) ? 2 : 0;
    let i = 0, prev = 3;
    while (i < n) {
      const s = st(i);
      let j = i + 1;
      while (j < n && st(j) === s) j++;
      const a = X[i], b = j < n ? X[j] : end, y = s ? y1 : y0;
      if (s === 2) { if (b - a < 2.5) { p.moveTo(a, y1); p.lineTo(a, y0); } else busy.rect(a, y1, b - a, y0 - y1); }
      else if (s !== 3) { if (prev !== 3 && prev !== 2 && prev !== s) { p.moveTo(a, prev ? y1 : y0); p.lineTo(a, y); } else p.moveTo(a, y); p.lineTo(b, y); }
      prev = s; i = j;
    }
    g.strokeStyle = '#ffffffd0'; g.lineWidth = 1; g.setLineDash([2, 2]); g.stroke(p); g.setLineDash([]);
    g.fillStyle = '#ffffff30'; g.fill(busy);
  }

  text(list, w) {                                  // the longest text that fits
    for (const t of list) {
      let m = this.texts.get(t);
      if (m === undefined) { m = this.g.measureText(t).width; if (this.texts.size > 20000) this.texts.clear(); this.texts.set(t, m); }
      if (m <= w) return t;
    }
    const s = list.at(-1) || '';
    const n = Math.floor(w / 7) - 1;
    return n >= 2 && s.length > n ? s.slice(0, n) + '…' : '';
  }

  annotations(r) {
    const g = this.g, d = this.ann, y = r.y + 2, hh = r.h - 5;
    if (r.first && r.d.run?.error && !r.r.id) { g.font = '12px system-ui,sans-serif'; g.textAlign = 'left'; g.textBaseline = 'middle'; g.fillStyle = '#ffb84d'; g.fillText(tr(r.d.run.error), 10, y + hh / 2); return; }
    const x = d && d.sid === this.s.id && d.cap === this.cap?.id && d.d[r.d.id]?.rows[r.r.id];
    if (!x) return;
    g.font = '12px system-ui,sans-serif'; g.textAlign = 'center'; g.textBaseline = 'middle';
    for (const [a, b, n, c] of x.b) {
      const xa = this.x(a), w = Math.max(1.5, this.x(b) - xa);
      if (xa > this.w || xa + w < 0) continue;
      g.fillStyle = `hsl(${HUES[c % 12]} 45% 42% / .75)`; g.fillRect(xa, y + 3, w, hh - 6);
      if (w > 70 && n > 1) { const l = Math.max(xa, 0), q = Math.min(xa + w, this.w); if (q - l > 60) { g.fillStyle = '#ffffffb0'; g.fillText(fmtN(n) + '×', (l + q) / 2, y + hh / 2); } }
    }
    for (const [a, b, c, t] of x.a) {
      const xa = this.x(a), xb = Math.max(this.x(b), xa + 2);
      if (xa > this.w || xb < 0) continue;
      const hue = HUES[c % 12], w = xb - xa, hot = this.mark && this.mark.dec === r.d.id && this.mark.row === r.r.id && this.mark.a === a && this.mark.b === b;
      g.beginPath();
      if (w > 6) g.roundRect(xa + 0.5, y, w - 1, hh, 4); else g.rect(xa, y + 2, w, hh - 4);
      g.fillStyle = `hsl(${hue} 50% ${hot ? 48 : 30}%)`; g.fill();
      g.strokeStyle = hot ? '#fff' : `hsl(${hue} 60% 55%)`; g.lineWidth = hot ? 1.5 : 1; if (w > 6) g.stroke();
      if (w > 10) {
        const l = Math.max(xa, 0) + 4, q = Math.min(xb, this.w) - 4, s = this.text(t, q - l);        // the text stays in sight while its box is
        if (s) { g.fillStyle = '#fff'; g.fillText(s, (l + q) / 2, y + hh / 2 + 0.5); }
      }
    }
  }

  pulse() {                                       // measures of the pulse under the mouse
    const g = this.g, e = this.edges, r = this.rows.find(r => r.type === 'c' && r.c.i === e.ch);
    if (!r || e.p == null || e.n == null) return;
    const a = this.x(e.p), b = this.x(e.n), y = r.y + r.h / 2;
    if (b - a < 12) return;
    g.strokeStyle = '#ffffffc0'; g.lineWidth = 1; g.beginPath(); g.moveTo(Math.max(a, 0), y); g.lineTo(Math.min(b, this.w), y);
    for (const [x, s] of [[a, 1], [b, -1]]) { g.moveTo(x + 5 * s, y - 4); g.lineTo(x, y); g.lineTo(x + 5 * s, y + 4); }
    g.stroke();
  }

  lines() {
    const g = this.g, ui = this.s.ui, c = this.cap;
    g.font = '11px system-ui,sans-serif'; g.textBaseline = 'middle';
    const flag = (s, text, color, dash) => {
      const x = Math.round(this.x(s)) + 0.5;
      if (x < -60 || x > this.w + 60) return;
      g.strokeStyle = color; g.lineWidth = 1; g.setLineDash(dash || []); g.beginPath(); g.moveTo(x, 14); g.lineTo(x, this.h); g.stroke(); g.setLineDash([]);
      const w = g.measureText(text).width + 10;
      g.fillStyle = color; g.beginPath(); g.roundRect(x - w / 2, 1, w, 15, 4); g.fill();
      g.fillStyle = '#0b0f14'; g.textAlign = 'center'; g.fillText(text, x, 9);
    };
    if (c?.trigger != null) flag(c.trigger, 'T', '#ffb84d', [4, 4]);
    for (const m of ui.markers || []) flag(m.s, m.name, '#3ddc97');
    if (ui.cursors) {
      const [a, b] = [...ui.cursors].sort((p, q) => p - q), xa = this.x(a), xb = this.x(b);
      g.fillStyle = '#4cc2ff14'; g.fillRect(xa, RULER, xb - xa, this.h - RULER);
      flag(ui.cursors[0], 'A', '#4cc2ff'); flag(ui.cursors[1], 'B', '#4cc2ff');
      const s = this.span(b - a) + (this.rate && b > a ? '  ·  ' + fmtHz(this.rate / (b - a)) : ''), w = g.measureText(s).width + 16;
      if (xb > 0 && xa < this.w) {
        const x = clamp((Math.max(xa, 0) + Math.min(xb, this.w)) / 2, w / 2 + 2, this.w - w / 2 - 2), y = this.h - 16;
        g.fillStyle = '#0b0f14e8'; g.strokeStyle = '#4cc2ff'; g.beginPath(); g.roundRect(x - w / 2, y - 11, w, 21, 6); g.fill(); g.stroke();
        g.fillStyle = '#e6ebf2'; g.textAlign = 'center'; g.fillText(s, x, y);
      }
    }
  }

  // ---- mouse, touch and keys
  async fetchEdges(ch, s) {
    const c = this.cap;
    s = Math.floor(s);
    if (!c || s < 0 || s >= c.count) return null;
    try {
      const r = await fetch(`api/s/${this.s.id}/edges?cap=${c.id}&ch=${ch}&s=${s}`);
      if (!r.ok) return null;
      const d = await r.json(), [pp, p, n, nn] = d.edges;
      return {ch, s, pp, p, n, nn, level: d.level};
    } catch { return null; }
  }
  async snap(s, y) {                              // the nearest edge of the channel under the mouse, if it is close
    const r = this.rowAt(y);
    if (r?.type === 'c') {
      const e = await this.fetchEdges(r.c.i, s);
      const best = e && [e.p, e.n].filter(x => x != null).sort((a, b) => Math.abs(a - s) - Math.abs(b - s))[0];
      if (best != null && Math.abs(best - s) / this.v.spp <= SNAP) return best;
    }
    return clamp(Math.round(s), 0, this.cap?.count || 0);
  }
  grab(x) {                                       // the line under the mouse
    const ui = this.s.ui, near = s => Math.abs(this.x(s) - x) < (this.touch ? 18 : 6);
    if (ui.cursors) { const i = ui.cursors.findIndex(near); if (i >= 0) return {kind: 'cursor', i}; }
    const i = (ui.markers || []).findIndex(m => near(m.s));
    return i >= 0 ? {kind: 'marker', i} : null;
  }
  put(what, s) {
    const ui = this.s.ui;
    if (what.kind === 'cursor') { const c = [...ui.cursors]; c[what.i] = s; this.app.ui({cursors: c}); }
    else this.app.ui({markers: ui.markers.map((m, i) => i === what.i ? {...m, s} : m)});
  }
  addMarker(s) {
    const m = this.s.ui.markers || [];
    let n = 1;
    while (m.some(x => x.name === String(n))) n++;
    this.app.ui({markers: [...m, {s, name: String(n)}]});
  }
  toggleCursors() {
    const v = this.v;
    this.app.ui({cursors: this.s.ui.cursors ? null : [0.35, 0.65].map(f => clamp(Math.round(v.off + this.w * v.spp * f), 0, this.cap?.count || 0))});
  }

  events() {
    const cv = this.cv, at = e => { const r = cv.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; };
    const pts = new Map();
    let drag = null, pinch = null, hold = 0;
    // a finger that stays still: measure from there (drag), or on a line, remove it
    const press = (id, x, y) => {
      if (!pts.has(id) || pts.size !== 1 || !drag || drag.moved || !this.cap?.count) return;
      navigator.vibrate?.(20);
      const l = this.grab(x);
      if (l) { drag = null; this.lineMenu(l, cv.getBoundingClientRect().left + x, cv.getBoundingClientRect().top + y); return; }
      const s = this.at(x);
      drag = {range: this.snap(s, y), a: s, x, y, held: true};
    };
    cv.addEventListener('pointerdown', e => {
      if (e.button > 1 || !this.s) return;
      const [x, y] = at(e);
      this.touch = e.pointerType === 'touch';
      clearTimeout(hold);
      cv.focus(); cv.setPointerCapture(e.pointerId);
      pts.set(e.pointerId, [x, y]);
      if (pts.size === 2) { drag = null; const p = [...pts.values()]; pinch = {d: Math.abs(p[0][0] - p[1][0]) || 1, m: (p[0][0] + p[1][0]) / 2}; return; }
      const line = this.grab(x);
      if (line) drag = {line, x, y};
      else if (e.shiftKey && this.cap?.count) { const s = this.at(x); drag = {range: this.snap(s, y), a: s, x, y}; }
      else drag = {x, y, off: this.v.off, top: this.v.top};
      this.hideTip();
      if (this.touch) hold = setTimeout(press, 450, e.pointerId, x, y);
    });
    cv.addEventListener('pointermove', e => {
      if (!this.s) return;
      const [x, y] = at(e);
      this.mouse = [x, y];
      if (pts.has(e.pointerId)) pts.set(e.pointerId, [x, y]);
      if (pinch && pts.size === 2) {
        const p = [...pts.values()], d = Math.abs(p[0][0] - p[1][0]) || 1, m = (p[0][0] + p[1][0]) / 2;
        this.pan(pinch.m - m); if (d > 20) this.zoom(pinch.d / d, m); pinch = {d, m}; return;
      }
      if (drag && Math.hypot(x - drag.x, y - drag.y) >= 8) clearTimeout(hold);
      if (!drag) { if (e.pointerType !== 'touch') this.onHover(x, y); return; }
      if (drag.line) this.put(drag.line, clamp(Math.round(this.at(x)), 0, this.cap?.count || 0));
      else if (drag.range) this.app.ui({cursors: [Math.round(drag.a), clamp(Math.round(this.at(x)), 0, this.cap.count)]});
      else {
        if (!drag.moved && Math.hypot(x - drag.x, y - drag.y) < (this.touch ? 8 : 4)) return;
        drag.moved = true; cv.style.cursor = 'grabbing';
        this.v.off = drag.off - (x - drag.x) * this.v.spp;
        if (Math.abs(x - drag.x) > 3) this.v.mode = 'free';
        this.v.top = clamp(drag.top - (y - drag.y), 0, Math.max(0, this.height - (this.h - RULER)));
        this.limit(); this.drawLabels(); this.moved();
      }
    });
    const up = async e => {
      const [x, y] = at(e), d = drag;
      pts.delete(e.pointerId); drag = null; clearTimeout(hold);
      if (pts.size < 2) pinch = null;
      cv.style.cursor = '';
      if (e.type === 'pointercancel' || !d) return;
      if (d.line && Math.abs(x - d.x) > 2) this.put(d.line, await this.snap(this.at(x), y));
      else if (d.range && Math.abs(x - d.x) > 3) this.app.ui({cursors: [await d.range, await this.snap(this.at(x), y)]});
      else if (d.held) {
        const s = await d.range, r = cv.getBoundingClientRect();
        menu({x: r.left + x, y: r.top + y}, item(t('Marker here'), () => this.addMarker(s)), item(this.s.ui.cursors ? t('Remove the cursors') : t('Cursors'), () => this.toggleCursors()));
      }
      else if (!d.line && !d.range && !d.moved) { this.click(x, y); if (this.touch) this.onHover(x, y); }          // a tap shows what hovering does
    };
    cv.addEventListener('pointerup', up);
    cv.addEventListener('pointercancel', up);
    cv.addEventListener('pointerleave', e => {
      if (e.pointerType === 'touch') return; this.mouse = null; this.hideTip(); this.app.showPos(null); });
    cv.addEventListener('dblclick', async e => { const [x, y] = at(e); if (this.cap?.count && !this.grab(x)) this.addMarker(await this.snap(this.at(x), y)); });
    cv.addEventListener('contextmenu', e => {
      if (this.touch) { e.preventDefault(); return; }                // the long press does it
      const [x] = at(e), l = this.grab(x);
      if (l) { e.preventDefault(); this.lineMenu(l, e.clientX, e.clientY); }
    });
    const wheel = (e, labels) => {
      if (!this.s) return;
      e.preventDefault();
      const u = e.deltaMode === 1 ? 32 : e.deltaMode === 2 ? 400 : 1, dx = e.deltaX * u, dy = e.deltaY * u;
      if (labels || e.altKey) { this.v.top = clamp(this.v.top + dy, 0, Math.max(0, this.height - (this.h - RULER))); this.drawLabels(); this.redraw(); }
      else if (e.shiftKey) this.pan(dy || dx);
      else if (Math.abs(dx) > Math.abs(dy)) this.pan(dx);
      else this.zoom(1.0022 ** clamp(dy, -300, 300), at(e)[0]);
      this.hideTip();
    };
    cv.addEventListener('wheel', e => wheel(e, false), {passive: false});
    this.labels.addEventListener('wheel', e => wheel(e, true), {passive: false});
    // and a finger over the names moves up and down
    let slide = null;
    this.labels.addEventListener('pointerdown', e => { if (e.pointerType === 'touch' && !e.target.closest('.bar2') && this.s) slide = {y: e.clientY, top: this.v.top, id: e.pointerId}; });
    this.labels.addEventListener('pointermove', e => {
      if (!slide || slide.id !== e.pointerId || !slide.on && Math.abs(e.clientY - slide.y) < 8) return;
      if (!slide.on) { slide.on = true; this.labels.setPointerCapture(e.pointerId); }
      this.v.top = clamp(slide.top - (e.clientY - slide.y), 0, Math.max(0, this.height - (this.h - RULER)));
      this.drawLabels(); this.redraw();
    });
    for (const t of ['pointerup', 'pointercancel']) this.labels.addEventListener(t, () => { slide = null; });
  }

  lineMenu(l, x, y) {
    menu({x, y}, l.kind === 'marker' ? item(t('Remove the marker'), () => this.app.ui({markers: this.s.ui.markers.filter((_, i) => i !== l.i)})) : item(t('Remove the cursors'), () => this.toggleCursors()));
  }
  hideTip() { this.tip.hidden = true; if (this.edges) { this.edges = null; this.redraw(); } clearTimeout(this.hoverT); this.hoverN = (this.hoverN || 0) + 1; }
  annAt(x, y) {
    const r = this.rowAt(y), d = r?.type === 'd' && this.ann?.sid === this.s.id && this.ann.d[r.d.id]?.rows[r.r.id];
    if (!d) return null;
    const s = this.at(x), a = d.a.find(a => s >= a[0] && s < Math.max(a[1], a[0] + 3 * this.v.spp));
    return a && {r, a};
  }
  onHover(x, y) {
    this.cv.style.cursor = this.grab(x) ? 'ew-resize' : '';
    this.app.showPos(this.at(x));
    const r = y > RULER ? this.rowAt(y) : null, hit = this.annAt(x, y);
    if (hit) {
      const [a, b, c, t] = hit.a, info = hit.r.r.dec;
      this.hideTip();
      this.showTip(x, y, `${t[0]}\n${info.annotations[c]?.name || ''} · ${this.span(b - a)}`);
      return;
    }
    if (!r || r.type !== 'c' || !this.cap?.count) { this.hideTip(); return; }
    const s = this.at(x), e = this.edges;
    if (e && e.ch === r.c.i && s >= (e.p ?? 0) && s < (e.n ?? this.cap.count)) { this.pulseTip(x, y); return; }
    this.hideTip();
    const n = this.hoverN;
    this.hoverT = setTimeout(async () => {
      const q = await this.fetchEdges(r.c.i, s);
      if (n !== this.hoverN || !q) return;
      this.edges = q; this.redraw(); this.pulseTip(x, y);
    }, 25);
  }
  pulseTip(x, y) {
    const e = this.edges, out = [];
    const level = e.level ? t('High') : t('Low');
    if (e.p == null && e.n == null) out.push(e.level ? t('Always high') : t('Always low'));
    else if (e.p == null) out.push(t('{level}, from before the start', {level}));
    else if (e.n == null) out.push(t('{level}, until the end', {level}));
    else {
      out.push(`${level}  ${this.span(e.n - e.p)}`);
      const [a, b] = e.nn != null ? [e.p, e.nn] : e.pp != null ? [e.pp, e.n] : [];
      if (a != null) {
        const T = b - a, hi = e.level ? e.n - e.p : T - (e.n - e.p);
        out.push(t('Period  {time}', {time: this.span(T)}) + (this.rate ? `  ·  ${fmtHz(this.rate / T)}` : ''), t('Duty  {n} %', {n: (100 * hi / T).toFixed(1)}));
      }
    }
    this.showTip(x, y, out.join('\n'));
  }
  showTip(x, y, text) {
    const el = this.tip;
    el.textContent = text; el.hidden = false;
    el.style.left = clamp(x + 14, 0, Math.max(0, this.w - el.offsetWidth - 4)) + 'px';
    el.style.top = (y + 20 + el.offsetHeight > this.h ? y - el.offsetHeight - 10 : y + 20) + 'px';
  }
  click(x, y) {
    const hit = this.annAt(x, y);
    this.mark = hit ? {dec: hit.r.d.id, row: hit.r.r.id, a: hit.a[0], b: hit.a[1]} : null;
    if (hit) this.app.panels.reveal(hit.r.d.id, hit.a[0]);
    this.redraw();
  }
  async jump(dir) {                              // to the next or previous edge of the channel under the mouse (or the first one)
    const r = this.mouse && this.rowAt(this.mouse[1]), row = r?.type === 'c' ? r : this.rows.find(r => r.type === 'c');
    if (!row || !this.cap?.count) return;
    const mid = this.v.off + this.w / 2 * this.v.spp, e = await this.fetchEdges(row.c.i, clamp(Math.round(mid) + (dir < 0 ? -1 : 0), 0, this.cap.count - 1));
    const to = e && (dir > 0 ? e.n : e.p);
    if (to != null) { this.v.off = to - this.w / 2 * this.v.spp; this.v.mode = 'free'; this.moved(); }
  }
}
