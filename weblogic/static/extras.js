// Triggers by width and by protocol, search of protocols, comparison of two captures and the assistants (MCP).
import {$, h, act, toast, fmtT, fmtHz, fmtN, dialog} from './util.js';

const post = (u, o) => fetch(u, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(o)}).then(r => r.json());
const get = async u => { const r = await fetch(u), d = await r.json().catch(() => ({error: `Error ${r.status}`})); if (!r.ok) throw new Error(d.error || `Error ${r.status}`); return d; };

/** "20 us" → seconds, or null. */
export function parseTime(s) {
  const m = /^([\d.]+)\s*(ns|us|µs|ms|s)$/.exec(s.trim().toLowerCase().replace(',', '.'));
  return m && +m[1] > 0 ? +m[1] * {ns: 1e-9, us: 1e-6, 'µs': 1e-6, ms: 1e-3, s: 1}[m[2]] : null;
}

// ---------------------------------------------------------------- trigger
export function triggerDialog(app) {
  const s = app.s, now = s.setup.trigger, chans = s.channels;
  const byName = (...n) => chans.find(c => n.includes(c.name.toLowerCase().replace(/[^a-z0-9]/g, '')))?.i ?? null;
  const dec = id => s.decoders.find(d => d.stack[0].id === id)?.stack[0], o = dec('uart')?.options || {}, u = dec('uart')?.channels || {}, i2 = dec('i2c')?.channels || {}, sp = dec('spi'), sc = sp?.channels || {}, so = sp?.options || {};
  // what is already known from the decoders and the names is filled in
  const v = {
    pulse: {ch: 0, level: '1', op: 'shorter', min: 1e-6, max: 1e-6},
    uart: {ch: u.rx ?? u.tx ?? byName('rx', 'tx', 'uart') ?? 0, baud: o.baudrate ?? 115200, bits: Math.max(5, Math.min(8, o.data_bits ?? 8)), parity: ['even', 'odd'].includes(o.parity) ? o.parity : 'none', invert: o.invert_rx === 'yes', match: 'data', data: ''},
    i2c: {scl: i2.scl ?? byName('scl'), sda: i2.sda ?? byName('sda'), match: 'nack', addr: null, rw: 'any', where: 'start', data: ''},
    spi: {clk: sc.clk ?? byName('clk', 'sck', 'sclk'), data_ch: sc.mosi ?? sc.miso ?? byName('mosi', 'miso'), cs: sc.cs ?? byName('cs', 'ss', 'ncs', 'cs0'), cs_high: so.cs_polarity === 'active-high', mode: 2 * (so.cpol || 0) + (so.cpha || 0), lsb: so.bitorder === 'lsb-first', where: 'start', data: ''},
  };
  const set = chans.filter(c => c.trig && c.on);
  // "pins" is the simple case: right away, or one change of one channel; several conditions set beside the names are kept as they are
  v.pins = {mode: set.length > 1 ? 'keep' : set.length ? 'ch' : 'now', ch: set[0]?.i ?? 0, k: set[0]?.trig || 'r'};
  if (now) { Object.assign(v[now.type], now); v.pins.mode = null; }
  let type = now?.type || 'pins';
  const body = h('div'), bad = h('div', {class: 'warnt', role: 'alert'});
  const sel = (k, list, more = {}) => h('select', {'aria-label': more.label || k, onchange: e => { v[type][k] = list[+e.target.value][0]; if (more.redraw) { draw(); body.querySelector(`[aria-label="${more.label || k}"]`)?.focus(); } }}, list.map(([x, t], i) => h('option', {value: String(i), selected: x === v[type][k]}, t)));
  const ch = (k, none) => sel(k, [...(none || v[type][k] == null ? [[null, none || 'choose…']] : []), ...chans.map(c => [c.i, c.name === 'D' + c.i ? c.name : `${c.name} (D${c.i})`])]);
  const text = (k, p = {}) => h('input', {value: v[type][k] ?? '', spellcheck: false, autocomplete: 'off', oninput: e => { v[type][k] = e.target.value; }, ...p});
  const time = k => h('input', {value: fmtT(v.pulse[k]), size: 10, 'aria-label': k, oninput: e => { v.pulse[k] = parseTime(e.target.value) ?? e.target.value; }});
  const check = (k, t) => h('label', {class: 'ck'}, h('input', {type: 'checkbox', checked: !!v[type][k], onchange: e => { v[type][k] = e.target.checked; }}), t);
  const row = (t, ...f) => [h('label', {}, t), h('div', {class: 'row'}, f)];
  const bytes = () => row('Bytes', text('data', {placeholder: '9F ?? 20   or   "OK"', title: 'Hexadecimal (?? is any byte), or a text between quotes, with \\r \\n \\x00', 'data-focus': '1'}));
  const kinds = {
    pulse: () => [row('Channel', ch('ch')), row('Pulse', sel('level', [['1', 'High'], ['0', 'Low'], ['e', 'High or low']])),
      row('Width', sel('op', [['shorter', 'shorter than'], ['longer', 'longer than'], ['between', 'between'], ['outside', 'shorter or longer than']], {redraw: true}), v.pulse.op !== 'shorter' && time('min'), v.pulse.op !== 'longer' && time('max')),
      h('p', {class: 'muted wide'}, v.pulse.op === 'longer' ? 'It triggers when that time has passed, although the pulse goes on: it also finds a line that got stuck.' : 'It triggers at the end of the pulse.')],
    uart: () => [row('Channel', ch('ch')), row('Baud rate', text('baud', {type: 'number', list: 'bauds'})), row('Format', sel('bits', [5, 6, 7, 8].map(n => [n, n + ' bits'])), sel('parity', [['none', 'no parity'], ['even', 'even'], ['odd', 'odd']]), check('invert', 'inverted')),
      row('Wait for', sel('match', [['data', 'these bytes'], ['any', 'any byte'], ['error', 'a framing or parity error']], {redraw: true})), v.uart.match === 'data' && bytes()],
    i2c: () => [row('SCL', ch('scl')), row('SDA', ch('sda')), row('Wait for', sel('match', [['nack', 'NACK: nobody answers'], ['address', 'an address'], ['data', 'these bytes'], ['start', 'a start'], ['stop', 'a stop']], {redraw: true})),
      !['start', 'stop'].includes(v.i2c.match) && row('Address', h('input', {value: typeof v.i2c.addr === 'number' ? v.i2c.addr.toString(16).toUpperCase().padStart(2, '0') : v.i2c.addr || '', size: 5, placeholder: 'any', title: '7 bits, in hexadecimal', oninput: e => { v.i2c.addr = e.target.value.replace(/^0x/i, ''); }}), sel('rw', [['any', 'read or write'], ['r', 'read'], ['w', 'write']])),
      v.i2c.match === 'data' && [bytes(), row('Where', sel('where', [['start', 'after the address'], ['any', 'anywhere in the transfer']]))],
      v.i2c.match === 'nack' && h('p', {class: 'muted wide'}, 'The NACK that ends every read is normal and does not count.')],
    spi: () => [row('Clock', ch('clk')), row('Data', ch('data_ch')), row('Chip select', ch('cs', 'not connected'), check('cs_high', 'active high')), row('Mode', sel('mode', [[0, '0 (CPOL 0, CPHA 0)'], [1, '1 (CPOL 0, CPHA 1)'], [2, '2 (CPOL 1, CPHA 0)'], [3, '3 (CPOL 1, CPHA 1)']]), check('lsb', 'LSB first')),
      bytes(), row('Where', sel('where', [['start', 'at the start of the transfer'], ['any', 'anywhere in the transfer']])), h('p', {class: 'muted wide'}, 'Without chip select, the bytes are looked for at any bit.')],
  };
  const simple = h('fieldset', {class: 'simple'}), tabs = h('div', {class: 'seg', role: 'tablist'});
  const pick = m => { v.pins.mode = m; type = 'pins'; bad.textContent = ''; draw(); };
  const drawSimple = () => {
    const radio = (m, ...t) => h('label', {class: 'ck'}, h('input', {type: 'radio', name: 'start', value: m, checked: type === 'pins' && v.pins.mode === m, onchange: () => { pick(m); simple.querySelector(`[value="${m}"]`)?.focus(); }}), t);
    const one = (k, label, list) => h('select', {'aria-label': label, onchange: e => { v.pins[k] = list[+e.target.value][0]; pick('ch'); simple.querySelector(`[aria-label="${label}"]`)?.focus(); }}, list.map(([x, t], i) => h('option', {value: String(i), selected: x === v.pins[k]}, t)));
    simple.replaceChildren(h('legend', {class: 'muted'}, 'The capture starts'), radio('now', 'Right away'),
      h('div', {class: 'row'}, radio('ch', 'When channel'), one('ch', 'Channel to wait for', chans.map(c => [c.i, c.name === 'D' + c.i ? c.name : `${c.name} (D${c.i})`])),
        one('k', 'What it does', [['r', 'goes up (rising edge)'], ['f', 'goes down (falling edge)'], ['e', 'changes'], ['1', 'is high'], ['0', 'is low']])),
      ...(set.length > 1 ? [radio('keep', `As set beside the names: ${s.waits}`)] : []));
  };
  const draw = () => {
    drawSimple();
    tabs.replaceChildren(...[['pulse', 'Pulse width'], ['uart', 'UART'], ['i2c', 'I²C'], ['spi', 'SPI']].map(([k, t]) => h('button', {type: 'button', role: 'tab', 'aria-selected': String(k === type), onclick: () => { type = k; bad.textContent = ''; draw(); tabs.querySelector('[aria-selected=true]')?.focus(); }}, t)));
    body.replaceChildren(...(type === 'pins' ? [] : [h('div', {class: 'form big2'}, kinds[type]())]));
  };
  const save = async e => {
    e?.preventDefault();
    try {
      const t = type === 'pins' ? null : {...v[type], type};
      if (type === 'pins' && v.pins.mode !== 'keep') {                // the conditions beside the names take the place of everything else
        for (const c of chans) { const k = v.pins.mode === 'ch' && c.i === v.pins.ch ? v.pins.k : ''; if (c.trig !== k) await post('api/cmd', {op: 'channel', sid: s.id, i: c.i, trig: k}); }
        if (v.pins.mode === 'ch') await post('api/cmd', {op: 'channel', sid: s.id, i: v.pins.ch, on: true});
      }
      if (type === 'pulse') for (const k of {shorter: ['max'], longer: ['min']}[t.op] || ['min', 'max']) if (typeof t[k] !== 'number') throw new Error('Write the width with its unit: 500 ns, 20 us, 3 ms.');
      if (type === 'uart') t.baud = +t.baud || 0;
      const r = await post('api/cmd', {op: 'setup', sid: s.id, setup: {trigger: t}});
      if (r.error) throw new Error(r.error);
      d.close();
    } catch (x) { bad.textContent = x.message; }
  };
  const d = dialog(h('h2', {}, 'Start when…'), h('p', {class: 'muted'}, 'This is the trigger: the analyzer watches and only records around the moment you choose.'),
    h('form', {onsubmit: save}, simple, h('details', {open: type !== 'pins'}, h('summary', {}, 'Advanced: a pulse width, or something said over UART, I²C or SPI'), tabs, body), h('button', {hidden: true})), bad,
    h('div', {class: 'row'}, h('span', {class: 'muted grow'}, `Before the trigger: ${Math.round(s.setup.pre * 100)} % of the capture`), h('button', {class: 'btn', onclick: () => d.close()}, 'Cancel'), h('button', {class: 'btn pri', onclick: save}, 'Use it')));
  draw();
  (body.querySelector('[data-focus]') || simple.querySelector('input:checked'))?.focus();
}

// ---------------------------------------------------------------- what is there?
/** Whether the tab already has the decoder of something that was found. */
export const hasFound = (s, f) => s.decoders.some(x => JSON.stringify([x.stack[0].id, Object.entries(x.stack[0].channels).sort()]) === JSON.stringify([f.stack[0].id, Object.entries(f.stack[0].channels).sort()]));
/** Adds it, and names the channels that have no name yet after what they carry. */
export async function addFound(s, f) {
  const q = await act('decoder', {sid: s.id, decoder: {stack: f.stack}});
  for (const [k, i] of Object.entries(f.channels)) if (q && s.channels[i].name === 'D' + i && k !== 'data') await act('channel', {sid: s.id, i, name: k === 'can_rx' ? 'CAN' : k === 'owr' ? '1-Wire' : k.toUpperCase()});
  return q;
}
export async function detectDialog(app, seen = false) {
  const s = app.s;
  if (!s.cap?.count) { toast('Capture something first.'); return; }
  const box = h('div', {class: 'found'}, h('p', {class: 'muted'}, 'Looking at the signals…')), foot = h('div', {class: 'row'});
  const v = app.view, part = seen ? `&a=${Math.max(0, Math.floor(v.v.off))}&b=${Math.min(s.cap.count, Math.ceil(v.at(v.w)))}` : '';
  const only = h('label', {class: 'ck'}, h('input', {type: 'checkbox', checked: seen, onchange: e => { d.close(); detectDialog(app, e.target.checked); }}), 'Only the part in view');
  const d = dialog(h('h2', {}, 'What is on each channel?'), only, box, foot), name = i => s.channels[i].name;
  let r;
  try { r = await get(`api/s/${s.id}/detect?cap=${s.cap.id}${part}`); } catch (e) { box.replaceChildren(h('p', {class: 'warnt'}, e.message)); return; }
  const there = f => hasFound(app.s, f), add = f => addFound(s, f);
  const sure = c => c >= 0.9 ? ['almost sure', 'ok'] : c >= 0.7 ? ['likely', 'ok'] : ['perhaps', 'mid'];
  const card = f => {
    const [t, k] = sure(f.conf), b = h('button', {class: 'btn pri', disabled: there(f), onclick: async () => { b.disabled = true; if (await add(f)) b.textContent = 'Added'; else b.disabled = false; }}, there(f) ? 'Added' : '＋ Add');
    f.button = b;
    return h('div', {class: 'card'}, h('div', {class: 'row'}, h('b', {}, f.name), h('span', {class: 'tag ' + k, title: `Confidence ${Math.round(f.conf * 100)} %`}, t), h('span', {class: 'grow'}), b),
      h('div', {}, Object.entries(f.channels).map(([k, i]) => ['data', 'can_rx', 'rx', 'din', 'ir', 'owr'].includes(k) || k.toUpperCase() === name(i).toUpperCase() ? name(i) : `${k.toUpperCase()} = ${name(i)}`).join('  ·  ')), h('div', {class: 'muted'}, f.why), f.preview && h('div', {class: 'mono2'}, f.preview), f.note && h('div', {class: 'warnt'}, f.note));
  };
  box.replaceChildren(...r.found.map(card), ...(r.unknown.length ? [h('p', {class: 'muted'}, 'Not recognized: ' + r.unknown.map(u => `${name(u.ch)} (${fmtN(u.edges)} changes, the shortest ${s.cap.rate ? fmtT(u.shortest / s.cap.rate) : u.shortest + ' samples'})`).join(', '))] : []),
    ...(r.quiet.length ? [h('p', {class: 'muted'}, 'Without activity: ' + r.quiet.map(name).join(', '))] : []), ...r.notes.map(n => h('p', {class: 'warnt'}, n)), ...(r.found.length || r.unknown.length ? [] : [h('p', {}, 'No channel changes. Check the wires and the ground.')]));
  const good = r.found.filter(f => f.conf >= 0.7 && !there(f));
  foot.replaceChildren(h('span', {class: 'muted grow'}, r.found.length ? 'It is a guess from the signals: check that the data makes sense.' : ''), h('button', {class: 'btn', onclick: () => d.close()}, 'Close'),
    good.length > 1 && h('button', {class: 'btn pri', onclick: async () => { for (const f of good) if (!f.button.disabled) f.button.disabled = !!await add(f); d.close(); }}, `Add the ${good.length}`));
}

// ---------------------------------------------------------------- assistants
export async function mcpDialog() {
  const box = h('div'), d = dialog(h('h2', {}, 'AI assistants'), box);
  const draw = r => {
    const q = x => /[^\w./:-]/.test(x) ? `'${x.replaceAll("'", "'\\''")}'` : x, line = 'claude mcp add --scope user weblogic ' + (r.needs_token ? '--env WEBLOGIC_TOKEN=… ' : '') + '-- ' + r.command.map(q).join(' ');
    box.replaceChildren(h('p', {}, 'An assistant such as Claude Code can capture, decode and compare by itself, for example to check what a board does after it changes the firmware. It works in its own tabs and you see everything here.'),
      h('p', {class: 'muted'}, 'Run this once in a terminal:'), h('div', {class: 'row'}, h('code', {class: 'grow'}, line), h('button', {class: 'btn', onclick: e => navigator.clipboard.writeText(line).then(() => { e.target.textContent = 'Copied'; })}, 'Copy')),
      h('p', {class: 'muted'}, `By HTTP: ${r.url}`), h('label', {class: 'ck'}, h('input', {type: 'checkbox', checked: r.enabled, onchange: async e => draw(await post('api/mcp', {enabled: e.target.checked}))}), 'Assistants may use Lizard Logic'),
      h('h3', {}, 'Last calls'), r.calls.length ? h('div', {class: 'calls'}, r.calls.reverse().map(c => h('div', {}, h('span', {class: 'muted'}, new Date(c.t * 1000).toLocaleTimeString()), ' ', c.tool, c.ok === false ? h('span', {class: 'warnt'}, '  refused') : c.ok == null ? '  …' : ''))) : h('p', {class: 'muted'}, 'None yet.'));
  };
  draw(await get('api/mcp'));
  const t = setInterval(async () => { if (!d.isConnected) clearInterval(t); else if (!box.contains(document.activeElement)) draw(await get('api/mcp').catch(() => ({calls: [], command: []}))); }, 2000);
}

// ---------------------------------------------------------------- comparison
export class Compare {
  constructor(app) { this.app = app; this.of = {}; }
  /** What was chosen in the present tab. */
  get c() { return this.of[this.app.sid] ||= {other: null, align: 'trigger', overlay: true, dec: null, r: null, key: ''}; }
  others() { const s = this.app.s; return this.app.state.sessions.filter(x => x !== s && x.cap?.count && !x.running); }
  other() { const l = this.others(); return l.find(x => x.id === this.c.other) || null; }
  /** The other capture, to draw it behind this one: null if there is nothing to draw. */
  ghost() {
    const c = this.of[this.app.sid], o = c?.r && c.overlay && this.app.panels.tab === 'cmp' && !$('panel').hidden ? this.other() : null, s = this.app.s;
    return o && o.cap.id === c.r.cap && s.cap?.id === c.cap ? {s: o, cap: o.cap, za: c.r.zero[0], zb: c.r.zero[1], k: (o.cap.rate || 1) / (s.cap.rate || 1)} : null;
  }
  key() {
    const s = this.app.s, o = this.other(), run = x => x?.decoders.map(d => [d.id, d.run?.done, d.run?.version]);
    return JSON.stringify([s.cap?.id, s.running, o?.id, o?.cap?.id, this.c.align, this.c.dec, s.decoders.map(d => [d.id, d.hidden]), run(s), run(o), s.channels.map(c => c.on)]);
  }
  render(panel) {
    const s = this.app.s, c = this.c, list = this.others();
    if (!s.cap?.count || s.running) { panel.rebuild('cmp0', h('p', {class: 'muted'}, 'Capture something, or open a file, to compare it with another tab.')); return; }
    if (!list.length) { panel.rebuild('cmp1', h('p', {class: 'muted'}, 'To see what changed between two captures, make another one in a new tab (＋), or open a file: both can then be compared here.')); return; }
    if (!this.other()) c.other = (list.find((x, i) => this.app.state.sessions.indexOf(x) < this.app.state.sessions.indexOf(s) && x.channels.length === s.channels.length) || list[0]).id;
    if (!s.decoders.some(d => d.id === c.dec)) c.dec = s.decoders.at(-1)?.id || null;
    const k = this.key();
    if (k !== c.key && !this.busy) { c.key = k; this.load(c, s); }
    panel.rebuild('cmp' + s.id + k + (c.r?.n || '') + (c.error || '') + list.map(x => x.name) + c.overlay, () => this.body(panel, s, c, list));
  }
  async load(c, s) {
    this.busy = true;
    const d = s.decoders.find(d => d.id === c.dec), cat = this.app.cat;
    // the rows that are shown of the last level, without those of the bits
    const rows = d ? d.stack.flatMap((x, i) => cat[x.id].rows.map((r, j) => ({id: `${i}.${j}`, i, name: r.name}))).filter(r => d.run?.counts[r.id] && !d.hidden.includes(r.id)) : [], plain = rows.filter(r => !/\b(bits?|transfers|packets)\b/i.test(r.name)), pick = plain.length ? plain : rows, top = Math.max(...pick.map(r => r.i));
    try {
      const r = await get(`api/s/${s.id}/compare?cap=${s.cap.id}&with=${c.other}&align=${c.align}` + (d && pick.length ? `&dec=${d.id}&rows=${pick.filter(r => r.i === top).map(r => r.id)}` : ''));
      c.r = {...r, n: (this.n = (this.n || 0) + 1)}; c.cap = s.cap.id; c.error = '';
    } catch (e) { c.r = null; c.error = e.message; }
    this.busy = false;
    this.app.panels.refresh(); this.app.view.redraw();
  }
  body(panel, s, c, list) {
    const r = c.r, o = this.other(), v = this.app.view, T = x => fmtT(x, 1e-7), rate = s.cap.rate || 1, at = t => r.zero[0] + t * rate, seen = (t, w = 0) => () => v.show(at(t) - w * rate * 0.2, at(t) + Math.max(w, 1e-9) * rate);
    const again = () => { c.key = ''; this.app.panels.refresh(); this.app.view.redraw(); };
    const out = [h('div', {class: 'form'}, h('label', {}, 'Compare with'), h('select', {'aria-label': 'Compare with', onchange: e => { c.other = e.target.value; again(); }}, list.map(x => h('option', {value: x.id, selected: x.id === c.other}, x.name))),
      h('label', {}, 'Same moment'), h('select', {'aria-label': 'Same moment', onchange: e => { c.align = e.target.value; again(); }}, [['trigger', 'the trigger, or the start'], ['activity', 'the first change']].map(([k, t]) => h('option', {value: k, selected: k === c.align}, t)))),
      h('label', {class: 'ck'}, h('input', {type: 'checkbox', checked: c.overlay, onchange: e => { c.overlay = e.target.checked; this.app.view.redraw(); }}), 'Draw the other one over the signals (dotted)')];
    if (c.error) return [...out, h('p', {class: 'warnt'}, c.error)];
    if (!r) return [...out, h('p', {class: 'muted'}, 'Comparing…')];
    const same = r.channels.filter(x => !x.diff), name = i => s.channels[i].name;
    const why = x => { const d = x.diff; return d.a == null ? d.what : d.what === 'first change' ? `the first change is at ${T(d.a)}, and at ${T(d.b)} in the other` : `${d.what} for ${T(d.a)}, and ${T(d.b)} in the other`; };
    const signals = h('div', {class: 'card'}, h('b', {}, 'Signals'), h('div', {class: 'muted'}, `From ${T(r.from)} to ${T(r.to)}. ${same.length ? 'Equal: ' + same.map(x => name(x.ch)).join(', ') + '.' : ''}`),
      r.channels.filter(x => x.diff).map(x => h('div', {class: 'dif'}, h('div', {class: 'row'}, h('span', {class: 'sw', style: {'--c': s.channels[x.ch].color}}), h('b', {}, name(x.ch)), h('span', {class: 'grow'}), h('button', {class: 'btn', onclick: seen(x.diff.t, x.diff.a && x.diff.what !== 'first change' ? x.diff.a : 0)}, 'First difference →')),
        h('div', {}, why(x)), h('div', {class: 'muted'}, [`${fmtN(x.edges[0])} | ${fmtN(x.edges[1])} changes`, `${fmtHz(x.freq[0])} | ${fmtHz(x.freq[1])}`, `duty ${x.duty.map(q => (100 * q).toFixed(1) + ' %').join(' | ')}`].map(t => t.replaceAll(' ', '\u00a0')).join('  · ')))), same.length === r.channels.length && h('div', {class: 'okt'}, 'No difference.'));
    if (!s.decoders.length) { out.push(signals, h('p', {class: 'muted'}, 'With a decoder, what was sent is compared too.')); return out; }
    const q = r.decoded, d = s.decoders.find(x => x.id === c.dec), line = (x, k) => h('div', {class: 'ln ' + k, title: x[3], onclick: seen(x[0], x[1] - x[0])}, h('span', {class: 't'}, T(x[0])), h('span', {class: 'v'}, x[3]));
    out.push(h('div', {class: 'card'}, h('div', {class: 'row'}, h('b', {}, 'Decoded'), h('select', {class: 'grow', 'aria-label': 'Decoder', onchange: e => { c.dec = e.target.value; again(); }}, s.decoders.map(x => h('option', {value: x.id, selected: x === d}, panel.names(x))))),
      !q ? h('p', {class: 'muted'}, 'It found nothing in this capture.') : q.busy ? h('p', {class: 'muted'}, 'Decoding…') : q.missing ? h('div', {class: 'row'}, h('span', {class: 'grow'}, `“${o?.name}” does not have this decoder.`), h('button', {class: 'btn pri', onclick: () => act('decoder', {sid: c.other, decoder: {stack: d.stack}})}, 'Add it there'))
        : [h('div', {class: q.hunks.length ? '' : 'okt'}, q.hunks.length ? `${fmtN(q.equal)} equal · ${fmtN(q.only_a)} only here · ${fmtN(q.only_b)} only in the other` : `The same: ${fmtN(q.equal)} items.`),
          q.shift && Math.abs(q.shift.worst) > 2 / rate && h('div', {class: 'muted'}, `Times: up to ${T(Math.abs(q.shift.worst))} ${q.shift.worst > 0 ? 'later' : 'earlier'} in the other, `, h('button', {class: 'lnk', onclick: seen(q.shift.at)}, `at ${T(q.shift.at)}`)),
          q.partial && h('div', {class: 'warnt'}, 'They are very long: only the first part was compared.'),
          q.hunks.length > 0 && h('div', {class: 'hunks'}, q.hunks.map(k => h('div', {class: 'hunk'}, k.a.slice(0, 12).map(x => line(x, 'a')), k.na > 12 && h('div', {class: 'muted'}, `… ${fmtN(k.na - 12)} more here`), k.b.slice(0, 12).map(x => line(x, 'b')), k.nb > 12 && h('div', {class: 'muted'}, `… ${fmtN(k.nb - 12)} more in the other`)))),
          q.blocks > q.hunks.length && h('div', {class: 'muted'}, `The first ${q.hunks.length} of ${fmtN(q.blocks)} differences.`)]), signals);                                    // what was sent says more than the edges: it goes first
    return out;
  }
}
