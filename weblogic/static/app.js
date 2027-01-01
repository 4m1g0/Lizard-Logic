import {$, h, act, cmd, toast, fmtT, fmtHz, fmtN, fmtSize, fmtLength, parseLength, menu, item, closeMenu, dialog} from './util.js';
import {View} from './view.js';
import {Panels} from './panels.js';
import {Compare, triggerDialog, detectDialog, mcpDialog} from './extras.js';
import {Guide} from './guide.js';
import {t, tr, tabName, language, setLanguage, translate} from './i18n.js';

// what each kind of capture is for: samples per second and seconds
const PRESETS = [[t('Fast signals (SPI, SWD): 100 ms'), 12e6, 0.1], [t('Normal (UART, I²C): 1 s'), 4e6, 1], [t('Long recording (slow): 30 s'), 5e5, 30]];
const WORDS = [[t('Channel'), t('One of the eight wires of the analyzer, D0 to D7. Each one shows whether its signal is high (1) or low (0).')],
  [t('Sample rate'), t('How many times a second the analyzer looks at the wires (4 MS/s = 4 million). Too low and short pulses are lost; higher needs more disk.')],
  [t('Trigger'), t('“Start when…”: the capture waits for something to happen, so that what you want to see is not missed.')],
  [t('Decoder'), t('Reads the pulses of a protocol (UART, I²C, SPI…) and writes what they say: text, addresses, bytes.')],
  [t('Baud'), t('Speed of a serial (UART) line in bits per second, such as 9600 or 115200. Both ends must use the same.')]];

class App {
  constructor() {
    this.state = null; this.cat = {}; this.sid = localStorage.wlSid; this.pending = null;
  }
  get s() { return this.state?.sessions.find(s => s.id === this.sid) || null; }
  get dev() { return this.state.devices.find(d => d.id === this.s?.setup.device); }

  async start() {
    translate(document);
    const c = await fetch('api/decoders').then(r => { if (!r.ok) throw new Error(r.status); return r.json(); });
    this.cat = Object.fromEntries(c.decoders.map(d => [d.id, d]));
    this.cmp = new Compare(this);
    this.view = new View(this);
    this.panels = new Panels(this);
    this.guide = new Guide(this);
    this.controls();
    this.connect();
  }
  connect() {
    const ws = new WebSocket(new URL('api/ws', location.href).href.replace(/^http/, 'ws'));
    ws.onmessage = e => { $('offline').hidden = true; this.onState(JSON.parse(e.data)); };
    ws.onclose = () => { $('offline').hidden = false; setTimeout(() => this.connect(), 1000); };
  }

  onState(st) {
    const old = this.s;
    this.state = st;
    if (!this.s) this.sid = st.sessions.at(-1).id;
    if (this.want && st.sessions.some(s => s.id === this.want)) { this.sid = this.want; this.want = null; }
    const s = this.s;
    if (this.pending?.sid === s.id) s.ui = {...s.ui, ...this.pending.ui};          // changes of this page that the server does not have yet
    if (old?.id !== s.id || old?.cap?.id !== s.cap?.id) { localStorage.wlSid = s.id; this.view.hideTip(); this.view.mark = null; }
    if (old && old.id === s.id && old.cap?.id !== s.cap?.id && s.cap && !s.setup.loop) this.view.v.mode = 'fit';
    this.render();
  }
  render() {
    const s = this.s;
    this.tabs(); this.bar();
    this.view.follow(); this.view.layout();
    this.panels.refresh();
    const c = s.cap, n = $('note'), msg = tr(c?.message || this.dev?.problem || '');
    n.hidden = !msg; if (n.textContent !== msg) n.textContent = msg;
    const ready = !s.busy && c?.state !== 'waiting' && c?.state !== 'starting' && !c?.count && !s.running;
    const b = $('blank'), text = s.busy ? [tr(s.busy), ''] : c?.state === 'waiting' ? [t('Waiting for the trigger'), t('{what} · {time} watched', {what: this.waits(s), time: fmtT(c.seen / (c.rate || 1), 0.1)})]
      : c?.state === 'starting' ? [t('Preparing the analyzer…'), ''] : ready ? [t('Ready to capture'), t('Press Run (or Space), or drop a .sr, .vcd or .csv file here.')] : null;
    b.hidden = !text;
    this.guide.render(ready);
    const sig = JSON.stringify(text);
    if (text && b.sig !== sig) { b.sig = sig; b.replaceChildren(h('b', {}, text[0]), text[1]); }
    $('stCap').textContent = c?.count ? [t('{n} samples', {n: fmtN(c.count)}), c.rate ? t('{time} at {rate}', {time: fmtT(c.count / c.rate), rate: fmtHz(c.rate)}) : t('unknown rate'), fmtSize(c.count * c.unit), ...(s.running ? [t('capturing')] : [])].join(' · ') : '';
    this.showZoom();
  }
  showZoom() { const v = this.view.v; $('stZoom').textContent = this.view.cap?.count ? t('{span} in view', {span: this.view.span(v.spp * this.view.w)}) : ''; }
  /** What the capture waits for, as the server says it; the conditions set beside the names are put together here. */
  waits(s) {
    if (!s.waits || s.setup.trigger) return tr(s.waits);
    const kinds = {r: t('rising edge'), f: t('falling edge'), e: t('any edge'), 1: t('high'), 0: t('low')};
    return s.channels.filter(c => c.trig && c.on).map(c => `${c.name}: ${kinds[c.trig]}`).join(', ');
  }
  showPos(s) { $('stPos').textContent = s == null || !this.view.cap?.count ? '' : this.view.time(s, this.view.v.spp / (this.view.rate || 1)); }

  tabs() {
    const sig = JSON.stringify([this.sid, this.state.sessions.map(s => [s.id, s.name, s.running, s.mcp])]);
    if (sig === this.tabSig) return;
    this.tabSig = sig;
    $('tabs').replaceChildren(...this.state.sessions.map(s => h('div', {class: 'tab' + (s.id === this.sid ? ' sel' : ''), onclick: () => this.go(s.id)}, s.running && h('span', {class: 'rec', title: t('Capturing')}), s.mcp && h('span', {title: t('Made by an assistant')}, '🤖'),
      h('button', {class: 'name', title: s.id === this.sid ? t('Double click to rename') : tabName(s.name), ondblclick: e => this.rename(e.currentTarget, s)}, tabName(s.name)),
      h('button', {class: 'x', title: t('Close'), 'aria-label': t('Close {name}', {name: tabName(s.name)}), onclick: e => { e.stopPropagation(); this.close(s); }}, '✕'))));
  }
  go(id) { if (id === this.sid || !this.state.sessions.some(s => s.id === id)) return; this.sid = localStorage.wlSid = id; this.view.hideTip(); this.view.mark = null; this.render(); }
  rename(at, s) {
    const i = h('input', {value: tabName(s.name), 'aria-label': t('Name'), onkeydown: e => { if (e.key === 'Enter') closeMenu(); }, onchange: e => act('rename', {sid: s.id, name: e.target.value})});
    if (menu(at, h('div', {class: 'pop'}, i))) i.select();
  }
  close(s) {
    const go = async () => { const r = await act('close', {sid: s.id}); if (r && s.id === this.sid) this.go(r.sid); };
    if (s.saved || !s.cap?.count) { go(); return; }
    const d = dialog(h('h2', {}, t('Close “{name}”?', {name: tabName(s.name)})), h('p', {class: 'muted'}, t('This capture has not been saved and will be lost.')),
      h('div', {class: 'row'}, h('span', {class: 'grow'}), h('button', {class: 'btn', onclick: () => d.close()}, t('Keep it')), h('button', {class: 'btn bad', onclick: () => { d.close(); go(); }}, t('Close without saving'))));
  }

  bar() {
    const s = this.s, d = this.dev, set = (id, v) => { if (document.activeElement !== $(id)) $(id).value = v; }, run = $('run');
    run.textContent = s.running ? t('Stop') : t('Run'); run.classList.toggle('on', s.running);
    run.disabled = !s.running && (!d || !!d.problem || !!s.busy);
    $('loop').setAttribute('aria-pressed', String(!!(s.running ? s.setup.loop : this.loop)));
    const ds = JSON.stringify([this.state.devices.map(x => [x.id, x.name]), s.setup.device]);
    if (ds !== this.devSig) {
      this.devSig = ds;
      $('device').replaceChildren(...this.state.devices.map(x => h('option', {value: x.id}, x.id === 'demo' ? tr(x.name) : x.name)), ...(d ? [] : [h('option', {value: s.setup.device}, s.setup.device && s.setup.device !== 'demo' ? t('Not connected') : t('No analyzer found'))]));
      $('device').value = s.setup.device;
    }
    const rs = (d?.rates || [s.setup.rate]).join() + s.setup.rate + d?.id, fast = r => d?.id !== 'demo' && r >= 16e6, ready = PRESETS.filter(p => d?.rates.includes(p[1]));
    if (rs !== this.rateSig) { this.rateSig = rs; $('rate').replaceChildren(...(d?.rates.length ? d.rates : [s.setup.rate]).map(r => h('option', {value: String(r)}, `${fmtHz(r).replace('Hz', 'S/s')} · ${fast(r) ? t('⚠ USB may lose samples') : r < 1e6 ? t('long recording') : r <= 4e6 ? t('normal') : t('fast signals')}`)), ...(ready.length ? [h('optgroup', {label: t('Ready-made (rate and length)')}, ready.map(([n, r, s]) => h('option', {value: `${r}:${s}`}, n)))] : [])); $('rate').value = String(s.setup.rate); }
    set('length', fmtLength(s.setup.limit, s.setup.rate));
    $('length').title = s.setup.limit ? t('How long to capture: a time (10 ms, 2 s), a number of samples (5M) or “until stopped”. Now {n} samples, {size} on disk', {n: fmtN(s.setup.limit), size: fmtSize(s.setup.limit)})
      : t('How long to capture: a time (10 ms, 2 s), a number of samples (5M) or “until stopped”. It takes {size} of disk per minute', {size: fmtSize(s.setup.rate * 60)});
    const n = s.setup.limit, unit = Math.ceil(s.channels.length / 8);
    $('about').textContent = n ? t('about {time}, {size}', {time: fmtT(n / s.setup.rate), size: fmtSize(n * unit)}) : t('{size} per minute', {size: fmtSize(s.setup.rate * 60 * unit)});
    set('pre', Math.round(s.setup.pre * 100));
    $('pre').disabled = !s.waits;
    $('preBox').hidden = !s.waits;
    const waits = this.waits(s);
    $('trigger').textContent = waits ? t('Start when: {what}', {what: waits}) : t('Start when…');
    $('trigger').title = (waits ? t('Now: {what}', {what: waits}) : t('Now it starts right away.')) + '\n' + t('Trigger: what to wait for before recording, such as a change of a channel, a pulse width or bytes of UART, I²C or SPI (W)');
    $('trigger').classList.toggle('on', !!s.waits);
    $('detect').disabled = !s.cap?.count;
    for (const x of ['device', 'rate', 'length', 'trigger']) $(x).disabled = s.running;
    $('save').disabled = !s.cap?.count || s.running;
    $('cursors').setAttribute('aria-pressed', String(!!s.ui.cursors));
    const off = s.channels.filter(c => !c.on), hs = off.map(c => c.i + c.name).join();
    if (s.id + hs !== this.offSig) { this.offSig = s.id + hs; const all = () => off.forEach(c => act('channel', {sid: s.id, i: c.i, on: true})); $('chHidden').replaceChildren(...(off.length ? [h('button', {class: 'btn', onclick: all}, t('Show all')), ' ', h('button', {class: 'btn', 'aria-haspopup': 'menu', onclick: e => menu(e.currentTarget, item(t('Show all'), all), off.map(c => item(c.name, () => act('channel', {sid: s.id, i: c.i, on: true}), {m: 'D' + c.i})))}, t('{n} hidden ▾', {n: off.length}))] : [])); }
  }

  /** What only the page knows (order, cursors, markers) is kept by the server too, so that it survives a reload. */
  ui(o) {
    const s = this.s;
    Object.assign(s.ui, o);
    if (this.pending && this.pending.sid !== s.id) this.flush();
    this.pending = {sid: s.id, ui: {...this.pending?.ui, ...o}};
    clearTimeout(this.uiT); this.uiT = setTimeout(() => this.flush(), 250);
    this.bar(); this.panels.refresh(); this.view.redraw();
  }
  async flush() {
    const p = this.pending, s = this.state.sessions.find(s => s.id === p?.sid);
    if (!s) { this.pending = null; return; }
    await act('ui', {sid: p.sid, ui: s.ui});
    if (this.pending === p) this.pending = null;
  }
  editDecoder(id) {
    $('panel').hidden = false; $('side').setAttribute('aria-pressed', 'true');
    this.panels.hot = id; this.panels.select('dec');
    setTimeout(() => document.querySelector(`[data-d="${id}"]`)?.scrollIntoView({block: 'nearest'}), 60);
  }

  async run() {
    const s = this.s;
    if (s.running) { act('stop', {sid: s.id}); return; }
    if ($('run').disabled) return;
    if (document.activeElement === $('length')) $('length').blur();
    const go = () => act('run', {sid: s.id, loop: !!this.loop});
    // a new capture takes the place of the one before; a file that was opened, or an unsaved capture with markers, is kept
    if (s.cap?.count && (s.ui.markers || []).length && !s.saved) {
      const d = dialog(h('h2', {}, t('Replace this capture?')), h('p', {class: 'muted'}, t('It has markers and has not been saved.')),
        h('div', {class: 'row'}, h('span', {class: 'grow'}), h('button', {class: 'btn', onclick: () => d.close()}, t('Cancel')), h('button', {class: 'btn', onclick: () => { d.close(); go(); }}, t('Replace')),
          h('button', {class: 'btn pri', onclick: async () => { d.close(); const r = await act('new', {}); if (r) { this.want = r.sid; this.go(r.sid); act('run', {sid: r.sid, loop: !!this.loop}); } }}, t('Capture in a new tab'))));
      return;
    }
    go();
  }

  controls() {
    const setup = o => act('setup', {sid: this.s.id, setup: o});
    $('run').onclick = () => this.run();
    $('loop').onclick = () => { this.loop = !(this.s.running ? this.s.setup.loop : this.loop); if (this.s.running && !this.loop) act('stop', {sid: this.s.id}); this.bar(); };
    $('device').onchange = e => setup({device: e.target.value});
    $('rate').onchange = e => { const s = this.s.setup, [r, sec] = e.target.value.split(':').map(Number); if (sec) { e.target.value = String(s.rate); setup({rate: r, limit: Math.round(r * sec)}); return; } setup({rate: r, limit: s.limit ? Math.max(1, Math.round(s.limit / s.rate * r)) : 0}); };        // the length in time is what stays
    $('length').onchange = e => { const n = parseLength(e.target.value, this.s.setup.rate); if (n == null) { toast(t('Write a time (10 ms, 2 s), a number of samples (5M) or “until stopped”.')); e.target.value = fmtLength(this.s.setup.limit, this.s.setup.rate); } else setup({limit: n}); };
    $('length').onfocus = e => e.target.select();
    $('length').onkeydown = e => { if (e.key === 'Enter') e.target.blur(); };
    $('pre').onchange = e => setup({pre: (+e.target.value || 0) / 100});
    $('newTab').onclick = async () => { const r = await act('new', {}); if (r) { this.want = r.sid; this.go(r.sid); } };
    $('open').onclick = () => $('file').click();
    $('file').onchange = e => { const f = [...e.target.files]; e.target.value = ''; f.forEach(x => this.openFile(x)); };
    $('save').onclick = e => this.saveMenu(e.currentTarget);
    $('addDec').onclick = () => this.panels.add();
    $('cursors').onclick = () => this.view.toggleCursors();
    $('zoomIn').onclick = () => this.view.zoom(0.5); $('zoomOut').onclick = () => this.view.zoom(2); $('fit').onclick = () => this.view.fit();
    $('side').onclick = () => { const p = $('panel'); p.hidden = !p.hidden; localStorage.wlPanel = p.hidden ? '' : '1'; $('side').setAttribute('aria-pressed', String(!p.hidden)); this.panels.sig = ''; this.panels.refresh(); };
    $('pclose').onclick = () => $('side').click();
    if (localStorage.wlPanel === '' || innerWidth <= 900) { $('panel').hidden = true; $('side').setAttribute('aria-pressed', 'false'); }
    if (+localStorage.wlWidth) $('panel').style.width = localStorage.wlWidth + 'px';
    $('grip').onpointerdown = e => {
      e.preventDefault(); const g = e.currentTarget, x0 = e.clientX, w0 = $('panel').offsetWidth;
      g.setPointerCapture(e.pointerId);
      g.onpointermove = ev => { $('panel').style.width = w0 + x0 - ev.clientX + 'px'; };
      g.onpointerup = () => { g.onpointermove = g.onpointerup = null; localStorage.wlWidth = $('panel').offsetWidth; };
    };
    $('help').onclick = () => this.help();
    $('trigger').onclick = () => triggerDialog(this);
    $('detect').onclick = () => detectDialog(this);
    $('robot').onclick = () => mcpDialog();
    document.body.append(h('datalist', {id: 'bauds'}, [1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200, 230400, 460800, 921600, 1000000].map(x => h('option', {value: String(x)}))));
    let depth = 0;
    addEventListener('dragenter', e => { if (e.dataTransfer?.types.includes('Files')) { depth++; document.body.classList.add('drop'); } });
    addEventListener('dragleave', () => { if (--depth <= 0) { depth = 0; document.body.classList.remove('drop'); } });
    addEventListener('dragover', e => e.preventDefault());
    addEventListener('drop', e => { e.preventDefault(); depth = 0; document.body.classList.remove('drop'); [...e.dataTransfer.files].forEach(f => this.openFile(f)); });
    addEventListener('keydown', e => this.key(e));
    addEventListener('pagehide', () => { if (this.pending) { const s = this.state.sessions.find(s => s.id === this.pending.sid); if (s) navigator.sendBeacon('api/cmd', JSON.stringify({op: 'ui', sid: s.id, ui: s.ui})); } });
  }

  key(e) {
    if (!this.s || document.querySelector('dialog')) return;
    const c = e.ctrlKey || e.metaKey, k = e.key.toLowerCase(), v = this.view;
    if (c && k === 'o') { e.preventDefault(); $('file').click(); return; }
    if (c && k === 's') { e.preventDefault(); if (!$('save').disabled) this.save('sr'); return; }
    if (c || e.altKey || /INPUT|SELECT|TEXTAREA/.test(e.target.tagName) || e.target.closest?.('.menu')) return;
    const f = {' ': () => this.run(), f: () => v.fit(), '+': () => v.zoom(0.5), '=': () => v.zoom(0.5), '-': () => v.zoom(2), arrowleft: () => v.pan(-v.w / 8), arrowright: () => v.pan(v.w / 8),
      home: () => { v.v.off = 0; v.v.mode = 'free'; v.moved(); }, end: () => { v.v.mode = 'end'; v.follow(); v.moved(); }, c: () => v.toggleCursors(), d: () => this.panels.add(), a: () => detectDialog(this), w: () => { if (!$('trigger').disabled) triggerDialog(this); },
      m: async () => { if (v.mouse && v.cap?.count) v.addMarker(await v.snap(v.at(v.mouse[0]), v.mouse[1])); }, n: () => v.jump(1), p: () => v.jump(-1),
      t: () => { if (v.cap?.trigger != null) { v.v.off = v.cap.trigger - v.w / 2 * v.v.spp; v.v.mode = 'free'; v.moved(); } }, '?': () => this.help()}[k];
    if (f && !(k === ' ' && e.target.tagName === 'BUTTON' && e.target.id !== 'run')) { e.preventDefault(); f(); }
  }
  help() {
    const k = (...x) => h('span', {}, x.flatMap(key => [h('kbd', {}, key), ' ']));
    const lg = h('select', {'aria-label': 'Language', onchange: e => setLanguage(e.target.value)},
      [['', t('Automatic')], ['en', 'English'], ['es', 'Español'], ['ja', '日本語']].map(([v, n]) => h('option', {value: v, selected: language() === v}, n)));
    const d = dialog(h('h2', {}, t('Help')), h('div', {class: 'helpbody'}, h('button', {class: 'btn', onclick: () => { d.close(); this.guide.show(); }}, t('Show the getting started guide')),
      h('label', {class: 'row'}, '🌐 Language / Idioma / 言語', lg),
      h('h3', {}, t('Words')), h('dl', {class: 'words'}, WORDS.map(([w, x]) => [h('dt', {}, w), h('dd', {}, x)])), h('h3', {}, t('Keyboard and mouse')), h('div', {class: 'keys'}, [[k(t('Wheel')), t('Zoom where the mouse is')], [k(t('Drag')), t('Move')], [k('Shift', t('Wheel')), t('Move sideways')], [k('Alt', t('Wheel')), t('Move up and down (or the wheel over the names)')],
      [k('Shift', t('Drag')), t('Measure between two edges')], [k(t('Double click')), t('Leave a marker')], [k(t('Space')), t('Run / stop')], [k('F'), t('See the whole capture')], [k('+', '−', '←', '→'), t('Zoom and move')],
      [k('N', 'P'), t('Next / previous edge of the channel under the mouse')], [k('T'), t('Go to the trigger')], [k('Home', 'End'), t('Beginning / end (End follows a capture in progress)')], [k('C'), t('Cursors')], [k('M'), t('Marker under the mouse')],
      [k('D'), t('Add a decoder')], [k(t('Touch')), t('Drag to move, pinch to zoom, tap a pulse to measure it')], [k(t('Long press')), t('Drag to measure; release for a marker or cursors')], [k('A'), t('Find out which protocols there are')], [k('W'), t('Start when… (trigger)')], [k('Ctrl', 'O'), t('Open')], [k('Ctrl', 'S'), t('Save')]].flat().map(x => typeof x === 'string' ? h('span', {}, x) : x)), h('p', {class: 'muted'}, t('The mouse over a signal shows the width, period, frequency and duty cycle of that pulse.'))),
      h('div', {class: 'row'}, h('span', {class: 'grow'}), h('button', {class: 'btn', onclick: () => d.close()}, t('Close'))));
  }

  save(fmt, extra = '') { location.href = `api/s/${this.s.id}/save?cap=${this.s.cap.id}&fmt=${fmt}${extra}`; }
  saveMenu(at) {
    const c = this.s.ui.cursors, range = h('input', {type: 'checkbox'}), go = (f, x = '') => () => { const [a, b] = c ? [...c].sort((p, q) => p - q) : []; this.save(f, x + (range.checked ? `&a=${a}&b=${b}` : '')); };
    menu(at, c && h('label', {class: 'ck'}, range, t('Only what is between the cursors')),
      item(t('sigrok session'), go('sr'), {m: '.sr'}), item(t('VCD, for simulators and GTKWave'), go('vcd'), {m: '.vcd'}), item(t('CSV, one line per change'), go('csv'), {m: '.csv'}),
      item(t('CSV, every sample'), go('csv', '&all=1'), {m: '.csv'}), item(t('Raw samples'), go('bin'), {m: '.bin'}));
  }
  openFile(f, more = '') {
    if (!more && /\.(bin|raw|dat)$/i.test(f.name)) { this.askRate(f, true); return; }
    toast(t('Opening {name}…', {name: f.name}), true);
    fetch(`api/open?name=${encodeURIComponent(f.name)}&sid=${this.s.id}${more}`, {method: 'POST', body: f}).then(async r => {
      const d = await r.json();
      if (r.ok) { this.want = d.sid; if (this.state.sessions.some(s => s.id === d.sid)) { this.want = null; this.go(d.sid); } }
      else if (/sample rate/.test(d.error) && !more) this.askRate(f, false);
      else toast(`${f.name}: ${tr(d.error)}`);
    }).catch(e => toast(`${f.name}: ${e.message}`));
  }
  askRate(f, raw) {
    const rate = h('input', {value: '1M', 'aria-label': t('Sample rate')}), ch = h('select', {'aria-label': t('Channels')}, [8, 16, 32].map(n => h('option', {}, String(n))));
    const go = () => { d.close(); this.openFile(f, `&rate=${encodeURIComponent(rate.value)}` + (raw ? `&channels=${ch.value}` : '')); };
    const d = dialog(h('h2', {}, t('Open {name}', {name: f.name})), h('p', {class: 'muted'}, t('The file does not say how it was sampled.')), h('div', {class: 'form'}, h('label', {}, t('Samples per second (500k, 24M)')), rate, raw && [h('label', {}, t('Channels')), ch]),
      h('div', {class: 'row'}, h('span', {class: 'grow'}), h('button', {class: 'btn pri', onclick: go}, t('Open'))));
    rate.select(); rate.onkeydown = e => { if (e.key === 'Enter') { e.preventDefault(); go(); } };
  }
}

const app = new App();
window.app = app;                       // handy from the console, and for the tests
app.start().catch(e => { document.body.append(h('div', {class: 'offline'}, t('Lizard Logic could not start: {why}', {why: e.message}))); });
