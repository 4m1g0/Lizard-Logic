// The side panel: decoders, what they found, bytes and measurements.
import {$, clamp, h, act, toast, fmtT, fmtHz, fmtN, fmtSize, dialog} from './util.js';
import {t, tr} from './i18n.js';

const RH = 23;

/** A list of any length: only what can be seen is asked for and drawn. */
class VList {
  constructor(load, draw) {
    this.load = load; this.drawItem = draw; this.total = 0; this.pages = new Map(); this.sel = -1;
    this.pad = h('div', {class: 'pad'});
    this.el = h('div', {class: 'vlist fill', tabindex: 0, onscroll: () => this.show()}, this.pad);
    this.gen = 0;
  }
  // beyond the height that a browser can scroll, the bar is proportional
  get scale() { return Math.max(1, this.total * RH / 8e6); }
  reset() { this.gen++; this.stale = true; return this.show(); }
  async page(p) {
    const g = this.gen;
    if (this.pages.get(p)?.g === g) return;
    this.pages.set(p, {...this.pages.get(p), g});
    const r = await this.load(p * 200, 200);
    if (!r || g !== this.gen) return;
    this.pages.set(p, {g, items: r.items});
    if (r.total !== this.total || this.stale) { this.stale = false; this.total = r.total; this.pad.style.height = Math.min(8e6, r.total * RH) + 'px'; this.ontotal?.(r.total); for (const [k, v] of this.pages) if (v.g !== g && k !== p) this.pages.delete(k); }
    this.show();
  }
  show() {
    const top = this.el.scrollTop, first = Math.floor(top * this.scale / RH), n = Math.ceil(this.el.clientHeight / RH) + 1, out = [];
    const want = new Set();
    for (let i = first; i < Math.min(first + n, Math.max(1, this.total)); i++) {
      const p = Math.floor(i / 200), it = this.pages.get(p)?.items?.[i - p * 200];
      want.add(p);
      if (it) { const e = this.drawItem(it, i); e.style.top = top - (top * this.scale % RH) + (i - first) * RH + 'px'; if (i === this.sel) e.classList.add('sel'); out.push(e); }
    }
    this.pad.replaceChildren(...out);
    return Promise.all([...want].map(p => this.page(p)));
  }
  go(i) { this.sel = i; this.el.scrollTop = Math.max(0, i * RH - this.el.clientHeight / 2) / this.scale; this.show(); }
}

export class Panels {
  constructor(app) {
    this.app = app;
    this.tab = localStorage.wlTab || 'dec';
    this.body = $('pbody');
    document.querySelectorAll('.ptabs button[data-t]').forEach(b => b.onclick = () => this.select(b.dataset.t));
    this.filter = {}; this.sig = '';
  }
  get s() { return this.app.s; }
  select(tab) { this.tab = localStorage.wlTab = tab; this.sig = ''; this.refresh(); this.app.view.redraw(); }

  /** Called on every change of state; it rebuilds only when something of what is shown is different. */
  refresh() {
    if (!this.s || $('panel').hidden) return;
    document.querySelectorAll('.ptabs button[data-t]').forEach(b => b.setAttribute('aria-selected', b.dataset.t === this.tab));
    this['r_' + this.tab]();
  }
  rebuild(sig, ...kids) {
    if (sig === this.sig) return false;
    this.sig = sig;
    const top = this.body.scrollTop;
    this.body.replaceChildren(...kids.flatMap(k => typeof k === 'function' ? k() : k).filter(Boolean));
    this.body.scrollTop = top;
    return true;
  }
  names(d) { return d.stack.map(x => this.app.cat[x.id].name).join(' › '); }

  // ---------------------------------------------------------------- decoders
  r_dec() {
    const s = this.s;
    if (this.body.contains(document.activeElement) && /INPUT|SELECT/.test(document.activeElement.tagName) && this.sig.startsWith('dec' + s.id) && this.busy) return;
    const sig = 'dec' + s.id + JSON.stringify([s.decoders.map(d => [d.id, d.stack, d.hidden]), s.channels.map(c => c.name), this.hot]);
    this.rebuild(sig, () => s.decoders.length ? s.decoders.map(d => this.card(d)) : [h('p', {class: 'muted'}, t('A decoder turns the signals into what they say: UART text, I²C transfers, SPI flash commands… There are {n}.', {n: Object.keys(this.app.cat).length}))],
      h('button', {class: 'btn pri', onclick: () => this.add()}, t('＋ Add a decoder')));
    for (const d of s.decoders) {
      const e = this.body.querySelector(`[data-st="${d.id}"]`), r = d.run;
      if (!e) continue;
      const pct = r && s.cap?.count ? Math.min(100, Math.floor(100 * r.pos / s.cap.count)) : 0, n = r ? Object.values(r.counts).reduce((a, b) => a + b, 0) : 0;
      e.className = r?.error ? 'warnt' : 'muted';
      e.textContent = !r ? t('It will decode the next capture.') : tr(r.error) || (r.done ? n ? t('{n} items', {n: fmtN(n)}) : t('Nothing was found. Check the channels, the options and the sample rate.') : t('Decoding… {n} %', {n: pct})) + r.meta.map(m => `  ·  ${m[1]}: ${+m[2] ? fmtN(m[2]) : m[2]}`).join('');
    }
  }
  change(d, f) {
    const n = structuredClone({id: d.id, stack: d.stack, hidden: d.hidden});
    f(n);
    act('decoder', {sid: this.s.id, decoder: n});
  }
  card(d) {
    const cat = this.app.cat, chans = this.s.channels, last = cat[d.stack.at(-1).id];
    const next = Object.values(cat).filter(x => x.inputs.some(i => last.outputs.includes(i) && i !== 'logic'));
    const layer = (x, i) => {
      const info = cat[x.id];
      const opts = info.options.map(o => {
        const v = x.options[o.id] ?? o.default, set = val => this.change(d, n => { n.stack[i].options[o.id] = val; });
        const field = o.values.length ? h('select', {onchange: e => set(o.values[+e.target.value])}, o.values.map((q, j) => h('option', {value: String(j), selected: String(q) === String(v)}, String(q))))
          : h('input', {value: String(v), type: typeof o.default === 'number' ? 'number' : 'text', step: 'any', list: o.id === 'baudrate' ? 'bauds' : null,
            onchange: e => { const t = e.target.value; if (typeof o.default === 'number' && !isFinite(parseFloat(t))) { e.target.value = v; return; } set(typeof o.default === 'number' ? Number.isInteger(o.default) && Number.isInteger(+t) ? +t : parseFloat(t) : t); }});
        return [h('label', {title: o.desc}, o.desc), field];
      });
      return h('div', {class: i ? 'lay' : ''},
        h('h3', {}, info.name, h('span', {class: 'muted', title: info.desc}, info.longname !== info.name ? info.longname : ''),
          (i === d.stack.length - 1) && h('button', {class: 'icon', title: i ? t('Remove this level') : t('Remove the decoder'), 'aria-label': t('Remove {name}', {name: info.name}),
            onclick: () => i ? this.change(d, n => { n.stack.pop(); n.hidden = n.hidden.filter(r => !r.startsWith(i + '.')); }) : act('undecode', {sid: this.s.id, id: d.id})}, '✕')),
        !i && h('div', {class: 'form'}, info.channels.map(c => [h('label', {class: c.required ? 'req' : '', title: c.desc}, c.name),
          h('select', {onchange: e => this.change(d, n => { const v = e.target.value; if (v === '') delete n.stack[0].channels[c.id]; else n.stack[0].channels[c.id] = +v; })},
            h('option', {value: ''}, c.required ? t('choose…') : '—'), chans.map(k => h('option', {value: String(k.i), selected: x.channels[c.id] === k.i}, k.name === 'D' + k.i ? k.name : `${k.name} (D${k.i})`)))])),
        opts.length > 0 && h('div', {class: 'form'}, opts),
        !i && h('details', {}, h('summary', {}, t('Level before the capture')), h('div', {class: 'form'}, info.channels.filter(c => x.channels[c.id] != null).map(c => [h('label', {}, c.name),
          h('select', {onchange: e => this.change(d, n => { const v = e.target.value; if (v === '') delete n.stack[0].initial[c.id]; else n.stack[0].initial[c.id] = +v; })},
            [['', t('as the first sample')], ['0', t('low')], ['1', t('high')]].map(([v, s]) => h('option', {value: v, selected: String(x.initial[c.id] ?? '') === v}, s)))]))));
    };
    const rows = d.stack.flatMap((x, i) => cat[x.id].rows.map((r, j) => [`${i}.${j}`, (d.stack.length > 1 ? cat[x.id].name + ': ' : '') + r.name]));
    return h('div', {class: 'card' + (this.hot === d.id ? ' hot' : ''), 'data-d': d.id}, d.stack.map(layer),
      h('details', {open: true}, h('summary', {}, t('Rows to show')), h('div', {class: 'checks'}, rows.map(([id, n]) => h('label', {}, h('input', {type: 'checkbox', checked: !d.hidden.includes(id),
        onchange: e => this.change(d, x => { x.hidden = e.target.checked ? x.hidden.filter(r => r !== id) : [...x.hidden, id]; })}), n)))),
      next.length > 0 && h('div', {class: 'row', style: {'margin-top': '10px'}}, h('select', {'aria-label': t('Decode what this one finds'), onchange: e => { const v = e.target.value; if (v) this.change(d, n => { n.stack.push({id: v}); }); }},
        h('option', {value: ''}, t('＋ Decode further… ({n})', {n: next.length})), next.map(x => h('option', {value: x.id}, `${x.name} — ${x.longname}`)))),
      h('div', {'data-st': d.id, style: {'margin-top': '8px'}}));
  }
  add() {
    const cat = Object.values(this.app.cat), first = ['uart', 'i2c', 'spi', 'can', 'onewire_link', 'swd', 'jtag', 'i2s', 'pwm', 'ws281x', 'usb_signalling', 'lin', 'modbus'];
    // a decoder that works on another one is added together with the ones it needs
    const chain = (x, seen = []) => {
      if (x.inputs.includes('logic')) return [x];
      const ways = cat.filter(y => !seen.includes(y) && y !== x && y.outputs.some(o => x.inputs.includes(o))).map(y => chain(y, [...seen, x])).filter(Boolean);
      const best = ways.sort((a, b) => a.length - b.length || x.inputs.includes(b.at(-1).id) - x.inputs.includes(a.at(-1).id))[0];
      return best ? [...best, x] : null;
    };
    const rank = x => { const i = first.indexOf(x.id); return i < 0 ? 99 : i; };
    let list = [], on = 0;
    const box = h('div', {class: 'dlist', role: 'listbox'}), q = h('input', {type: 'search', placeholder: t('Search: uart, flash, temperature, infrared…'), 'aria-label': t('Search a decoder'),
      oninput: () => { on = 0; draw(); }, onkeydown: e => {
        if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); on = clamp(on + (e.key === 'ArrowDown' ? 1 : -1), 0, list.length - 1); draw(); box.children[on]?.scrollIntoView({block: 'nearest'}); }
        else if (e.key === 'Enter') { e.preventDefault(); if (list[on]) pick(list[on]); }        // or the button that gets the focus back would open it again
      }});
    const draw = () => {
      const w = q.value.toLowerCase().split(/\s+/).filter(Boolean), typed = q.value.trim().toLowerCase();
      const score = x => (x.id === typed || x.name.toLowerCase() === typed ? 0 : x.name.toLowerCase().startsWith(typed) ? 1 : x.name.toLowerCase().includes(typed) ? 2 : 3);
      list = cat.filter(x => w.every(k => `${x.id} ${x.name} ${x.longname} ${x.desc} ${x.tags.join(' ')}`.toLowerCase().includes(k)))
        .sort((a, b) => (typed ? score(a) - score(b) : 0) || rank(a) - rank(b) || a.name.localeCompare(b.name));
      box.replaceChildren(...list.map((x, i) => h('button', {class: i === on ? 'on' : '', role: 'option', onclick: () => pick(x)}, h('b', {}, x.name), h('span', {}, x.longname), h('span', {class: 'muted'}, x.inputs.includes('logic') ? '' : t('on {list}', {list: x.inputs.join(', ')})), h('span', {class: 'muted'}, x.desc))),
        ...(list.length ? [] : [h('p', {class: 'muted'}, t('No decoder matches.'))]));
    };
    const pick = async x => {
      const c = chain(x);
      if (!c) { toast(t('{name} needs the output of another decoder ({list}).', {name: x.name, list: x.inputs.join(', ')})); return; }
      d.close();
      const norm = s => s.toLowerCase().replace(/[^a-z0-9]/g, ''), ch = {}, taken = new Set();
      for (const k of c[0].channels) {
        const f = this.s.channels.find(y => y.on && !taken.has(y.i) && [norm(k.id), norm(k.name)].includes(norm(y.name)));
        if (f) { ch[k.id] = f.i; taken.add(f.i); }
      }
      const need = c[0].channels.filter(k => k.required);
      if (need.length === 1 && c[0].channels.length === 1 && !Object.keys(ch).length) ch[need[0].id] = this.s.channels.find(y => y.on)?.i ?? 0;
      const r = await act('decoder', {sid: this.s.id, decoder: {stack: c.map((y, i) => ({id: y.id, channels: i ? {} : ch}))}});
      if (r) this.app.editDecoder(r.id);
    };
    const d = dialog(h('h2', {}, t('Add a decoder')), q, box);
    draw(); q.focus();
  }

  // ---------------------------------------------------------------- table
  pickDecoder(list) {
    const s = this.s, id = list.some(d => d.id === this.filter[s.id]) ? this.filter[s.id] : list[0]?.id;
    return [list.find(d => d.id === id), list.length > 1 && h('select', {'aria-label': t('Decoder'), onchange: e => { this.filter[s.id] = e.target.value; this.sig = ''; this.refresh(); }}, list.map(d => h('option', {value: d.id, selected: d.id === id}, this.names(d))))];
  }
  r_table() {
    const s = this.s, [d, choose] = this.pickDecoder(s.decoders);
    if (!d || !s.cap) { this.rebuild('none' + this.tab, h('p', {class: 'muted'}, t('What the decoders find is listed here, to search in it and export it. Add a decoder first.'))); this.list = null; return; }
    const F = this.f = this.f?.id === d.id + JSON.stringify(d.stack) ? this.f : {id: d.id + JSON.stringify(d.stack), q: '', off: new Set(d.hidden), span: false};
    const cat = this.app.cat, rows = d.stack.flatMap((x, i) => cat[x.id].rows.map((r, j) => ({id: `${i}.${j}`, name: r.name, dec: cat[x.id].name}))).filter(r => d.run?.counts[r.id]);
    const url = (name, extra) => `api/s/${s.id}/${name}?cap=${this.s.cap.id}&dec=${d.id}&rows=${rows.filter(r => !F.off.has(r.id)).map(r => r.id)}&q=${encodeURIComponent(F.q)}` + (F.span && this.s.ui.cursors ? (([a, b]) => `&a=${a}&b=${b}`)([...this.s.ui.cursors].sort((a, b) => a - b)) : '') + (extra || '');
    this.url = url;
    const count = h('span', {class: 'muted grow'});
    let wait;
    const made = this.rebuild('table' + s.id + F.id + s.cap.id + rows.map(r => r.id) + s.decoders.map(d => d.id), () => {
      this.list = new VList(async (o, n) => { const r = await fetch(this.url('table', `&offset=${o}&limit=${n}`)).catch(() => null); return r?.ok ? r.json() : null; },
        ([a, b, i, r, c, x], n) => h('div', {class: 'it', title: x, onclick: () => { this.list.sel = n; this.list.show(); this.app.view.mark = {dec: d.id, row: `${i}.${r}`, a, b}; this.app.view.show(a, b); }},
          h('span', {class: 't'}, this.app.view.time(a, 1e-7)), h('span', {class: 'k muted'}, cat[d.stack[i].id].annotations[c].name), h('span', {class: 'v'}, x)));
      this.list.ontotal = n => { count.textContent = t('{n} items', {n: fmtN(n)}); };
      return [choose, h('div', {class: 'row'}, h('input', {type: 'search', placeholder: t('Search in the decoded text'), value: F.q, 'aria-label': t('Search'), oninput: e => { clearTimeout(wait); wait = setTimeout(() => { F.q = e.target.value; this.list.el.scrollTop = 0; this.list.reset(); }, 200); }})),
        h('div', {class: 'checks'}, rows.map(r => h('label', {}, h('input', {type: 'checkbox', checked: !F.off.has(r.id), onchange: e => { e.target.checked ? F.off.delete(r.id) : F.off.add(r.id); this.list.reset(); }}), d.stack.length > 1 ? `${r.dec}: ${r.name}` : r.name)),
          h('label', {title: t('Place the cursors first (C)')}, h('input', {type: 'checkbox', checked: F.span, onchange: e => { F.span = e.target.checked; this.list.reset(); }}), h('b', {}, t('between the cursors')))),
        this.list.el, h('div', {class: 'row'}, count, h('button', {class: 'btn', title: t('The row at the middle of the drawing'), onclick: async () => { const v = this.app.view, r = await fetch(this.url('table', `&at=${Math.max(0, Math.round(v.at(v.w / 2)))}&limit=1`)).then(r => r.json()).catch(() => null); if (r?.at != null) this.list.go(r.at); }}, t('Go to here')), h('button', {class: 'btn', onclick: () => { location.href = this.url('table.csv'); }}, t('Export CSV')))];
    });
    const v = `${d.run?.version}${F.span ? s.ui.cursors : ''}`;
    if (made || this.ver !== v) { this.ver = v; this.list.reset(); }
  }
  /** Go in the table to what was clicked in the drawing. */
  async reveal(dec, s) {
    if (this.tab !== 'table' || $('panel').hidden) return;
    if (this.filter[this.s.id] !== dec) { this.filter[this.s.id] = dec; this.sig = ''; this.refresh(); }
    const r = await fetch(this.url('table', `&at=${s}&limit=1`)).then(r => r.json()).catch(() => null);
    if (r?.at != null) this.list.go(r.at);
  }

  // ---------------------------------------------------------------- bytes
  r_bytes() {
    const s = this.s, cat = this.app.cat, all = s.decoders.flatMap(d => Object.entries(d.run?.binary || {}).map(([k, n]) => { const [i, c] = k.split('.').map(Number); return {d, k, n, name: `${cat[d.stack[i].id].name}: ${cat[d.stack[i].id].binary[c].name}`}; }));
    if (!all.length || !s.cap) { this.rebuild('none' + this.tab, h('p', {class: 'muted'}, t('Some decoders (UART, I²C, SPI, USB, I²S…) also extract the bytes that were sent. They appear here and can be saved to a file.'))); return; }
    const cur = all.find(x => x.d.id + x.k === this.bin) || all[0], url = `api/s/${s.id}/binary?cap=${s.cap.id}&dec=${cur.d.id}&key=${cur.k}`;
    const made = this.rebuild('bytes' + s.id + s.cap.id + all.map(x => x.d.id + x.k) + cur.d.id + cur.k, () => {
      this.hex = new VList(async (o, n) => {
        const r = await fetch(`${url}&offset=${o * 16}&limit=${n * 16}`).catch(() => null);
        if (!r?.ok) return null;
        const b = new Uint8Array(await r.arrayBuffer()), items = [];
        for (let i = 0; i < b.length; i += 16) items.push(b.subarray(i, i + 16));
        return {total: Math.ceil(+r.headers.get('X-Total') / 16), items};
      }, (b, i) => h('div', {class: 'it mono', title: t('Go to this moment'), onclick: async () => { const r = await fetch(`${url}&offset=${i * 16}&limit=1`); const s0 = +r.headers.get('X-Sample'); this.app.view.v.off = s0 - this.app.view.w / 2 * this.app.view.v.spp; this.app.view.v.mode = 'free'; this.app.view.moved(); }},
        h('span', {class: 'muted'}, (i * 16).toString(16).padStart(6, '0')), h('span', {}, [...b].map(x => x.toString(16).padStart(2, '0')).join(' ').padEnd(47)), h('span', {}, [...b].map(x => x >= 32 && x < 127 ? String.fromCharCode(x) : '·').join(''))));
      return [h('select', {'aria-label': t('Which bytes'), onchange: e => { this.bin = e.target.value; this.refresh(); }}, all.map(x => h('option', {value: x.d.id + x.k, selected: x === cur}, x.name))), this.hex.el,
        h('div', {class: 'row'}, h('span', {class: 'muted grow', id: 'hexN'}), h('button', {class: 'btn', onclick: () => { location.href = url + '&save=1'; }}, t('Save .bin')))];
    });
    $('hexN').textContent = t('{n} bytes', {n: fmtN(cur.n)});
    if (made || this.hexV !== cur.n) { this.hexV = cur.n; this.hex.reset(); }
  }

  r_cmp() { this.app.cmp.render(this); }

  // ---------------------------------------------------------------- measurements
  r_meas() {
    const s = this.s, ui = s.ui, v = this.app.view, c = ui.cursors && [...ui.cursors].sort((a, b) => a - b), m = [...ui.markers || []].sort((a, b) => a.s - b.s);
    // without cursors the statistics are of what is on screen
    const seen = !c && s.cap?.count ? [Math.max(0, Math.floor(v.v.off)), Math.min(s.cap.count, Math.ceil(v.at(v.w)))] : null, range = c || seen;
    const table = () => h('table', {style: {'margin-top': '8px'}}, h('thead', {}, h('tr', {}, ['', '↑', '↓', t('Average'), t('Duty')].map(x => h('th', {}, x)))), body);
    const mark = at => this.app.view.addMarker(Math.max(0, Math.min(s.cap.count, Math.round(at))));
    const sig = 'meas' + s.id + JSON.stringify([seen, c, m, s.cap?.id, s.cap?.count && !s.running, s.channels]);
    const body = h('tbody');
    const made = this.rebuild(sig, () => [
      h('div', {class: 'card'}, c && s.cap ? [h('div', {class: 'big'}, v.span(c[1] - c[0])), h('div', {class: 'muted'}, (v.rate && c[1] > c[0] ? fmtHz(v.rate / (c[1] - c[0])) + ' · ' : '') + t('{n} samples · from {a} to {b}', {n: fmtN(c[1] - c[0]), a: v.time(c[0], 0.1 / (v.rate || 1)), b: v.time(c[1], 0.1 / (v.rate || 1))})),
        table()]
        : [h('b', {}, t('Between two points')), h('p', {class: 'muted'}, t('Shift + drag (or long press and drag) over the signals, or press Cursors. The ends stick to the edges.')), seen && [h('b', {}, t('What is on screen')), table()]]),
      h('div', {class: 'card'}, h('b', {}, t('Markers')), !m.length && h('p', {class: 'muted'}, t('Double click (or long press) on a signal to leave a marker.')),
        s.cap?.count > 0 && h('div', {class: 'row'}, h('button', {class: 'btn', onclick: () => mark(v.at(v.w / 2))}, t('＋ At the middle')), c && h('button', {class: 'btn', onclick: () => mark(ui.cursors[0])}, t('＋ At cursor A'))),
        m.length > 0 && h('table', {}, h('tbody', {}, m.map((x, i) => h('tr', {}, h('td', {}, h('input', {value: x.name, size: 8, 'aria-label': t('Name of the marker'), onchange: e => this.app.ui({markers: ui.markers.map(y => y === x ? {...y, name: e.target.value.trim().slice(0, 30) || x.name} : y)})})),
          h('td', {}, v.time(x.s, 0.1 / (v.rate || 1))), h('td', {class: 'muted'}, i ? '+' + v.span(x.s - m[i - 1].s) : ''),
          h('td', {}, h('button', {class: 'icon', title: t('Go'), onclick: () => { v.v.off = x.s - v.w / 2 * v.v.spp; v.v.mode = 'free'; v.moved(); }}, '→'), h('button', {class: 'icon', title: t('Remove'), onclick: () => this.app.ui({markers: ui.markers.filter(y => y !== x)})}, '✕')))))))]);
    if (made && range && s.cap && range[1] > range[0]) {
      clearTimeout(this.mt);
      this.mt = setTimeout(async () => {
        const r = await fetch(`api/s/${s.id}/stats?cap=${s.cap.id}&a=${range[0]}&b=${range[1]}`).then(r => r.json()).catch(() => null);
        if (!r) return;
        if (r.error) { body.replaceChildren(h('tr', {}, h('td', {colspan: '5', class: 'warnt'}, tr(r.error)))); return; }
        body.replaceChildren(...s.channels.filter(k => k.on).map(k => { const q = r.channels[k.i]; return h('tr', {}, h('td', {}, h('span', {class: 'sw', style: {'--c': k.color}}), k.name), h('td', {}, fmtN(q.rising)), h('td', {}, fmtN(q.falling)), h('td', {}, fmtHz(q.freq)), h('td', {}, q.duty == null ? '—' : (q.duty * 100).toFixed(1) + ' %')); }));
      }, 120);
    }
  }
}
