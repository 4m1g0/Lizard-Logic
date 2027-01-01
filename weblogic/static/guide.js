// Help for who is not used to a logic analyzer: the first steps, "shall I find out what this is?", idle channels and the way back to the signal.
import {$, h, act, toast, fmtT, fmtHz, dialog} from './util.js';
import {addFound, hasFound, preview} from './extras.js';
import {t, tr} from './i18n.js';

const get = async u => { const r = await fetch(u).catch(() => null); return r?.ok ? r.json() : null; };
const EXAMPLE = {rate: 4_000_000, limit: 800_000};                  // one whole round of the demo signals
const EXTRA_ROWS = /\b(bits?|transfers|packets)\b/i;                // rows that say less than the others

export class Guide {
  constructor(app) {
    this.app = app;
    this.asks = new Map(); this.quiet = new Map();                  // by capture
    this.again = null;                                              // tab whose next capture is looked at without asking
    $('hideIdle').onclick = () => this.hideIdle();
    $('lost').onclick = () => this.goSignal();
    $('ask').onkeydown = e => { if (e.key === 'Escape') { e.stopPropagation(); this.closeAsk(); } };
    $('guide').onkeydown = e => { if (e.key === 'Escape') { e.stopPropagation(); this.dismiss(); } };
  }
  get s() { return this.app.s; }
  get key() { const s = this.s; return s.cap?.count && !s.running && !s.busy ? `${s.id}:${s.cap.id}` : null; }

  render(empty) {
    this.renderGuide(empty);
    this.activity();
    this.renderAsk();
  }

  // ---------------------------------------------------------------- first steps
  get demo() { return this.app.state.devices.find(d => d.id === 'demo'); }
  steps(close) {
    const step = (a, x) => h('li', {}, h('b', {}, a), h('span', {}, x));
    return h('div', {class: 'steps'}, h('h2', {}, t('Three steps to read a signal')), h('ol', {},
      step(t('Connect'), t('First GND of the analyzer to GND of your board, then the signals to D0…D7. Only 3.3 V or 5 V signals: anything higher can break it.')),
      step(t('Capture'), t('Press Run (or Space) while the board is sending. The settings that are there are good to begin with.')),
      step(t('Understand'), t('Press “What is this?”: it guesses the protocol and, with one click, shows what is being said.'))),
      h('div', {class: 'row'}, this.demo && h('button', {class: 'btn pri', onclick: () => { close?.(); this.example(); }}, t('Try with an example')),
        h('button', {class: 'btn', onclick: () => close ? close() : this.dismiss()}, close ? t('Close') : t('Dismiss')), h('span', {class: 'muted'}, t('or drop a .sr, .vcd or .csv file here'))));
  }
  renderGuide(empty) {
    const g = $('guide'), on = empty && localStorage.wlGuide !== 'off', sig = String(!!this.demo);
    g.hidden = !on;
    if (on) $('blank').hidden = true;
    if (on && g.sig !== sig) { g.sig = sig; g.replaceChildren(h('div', {class: 'box'}, this.steps())); }
  }
  dismiss() { localStorage.wlGuide = 'off'; this.app.render(); $('run').focus(); toast(t('The guide is in ? (top right).'), true); }
  /** From the help: in the empty area if this tab has nothing, or else in a window. */
  show() {
    delete localStorage.wlGuide;
    if (!this.s.cap?.count && !this.s.running) { this.app.render(); $('guide').querySelector('button')?.focus(); return; }
    const d = dialog();
    d.append(this.steps(() => d.close()));
  }
  async example() {
    let sid = this.s.id;
    // a tab that is set for a real analyzer keeps its settings and names: the example goes to another one
    if (this.s.setup.device !== 'demo' || this.s.cap?.count || this.s.running) {
      const r = await act('new', {});
      if (!r) return;
      sid = r.sid; this.app.want = sid; this.app.go(sid);
    }
    for (const c of this.app.state.sessions.find(x => x.id === sid)?.channels || []) if (c.trig) await act('channel', {sid, i: c.i, trig: ''});
    if (await act('setup', {sid, setup: {device: 'demo', trigger: null, ...EXAMPLE}})) await act('run', {sid, loop: false});
  }

  // ---------------------------------------------------------------- what is this?
  closeAsk() { const a = this.asks.get(this.key); if (a) a.closed = true; this.renderAsk(); $('cv').focus(); }
  renderAsk() {
    const s = this.s, k = this.key, el = $('ask');
    let a = k && this.asks.get(k);
    if (k && !a && s.cap.state === 'done') {
      this.asks.set(k, a = {state: 'idle'});
      if (this.again === s.id) { this.again = null; this.find(k, a); }
    }
    const on = a && !a.closed && !s.setup.loop && (a.state !== 'idle' || !s.decoders.length);
    el.hidden = !on;
    if (!on) return;
    const sig = JSON.stringify([k, a.state, s.decoders.map(d => d.stack), s.channels.map(c => [c.name, c.on]), a.adding, this.dev?.rates]);
    if (sig === el.sig) return;
    el.sig = sig;
    const focused = el.contains(document.activeElement) && document.activeElement.dataset.f;
    const close = h('button', {class: 'icon', 'data-f': 'x', title: t('Close (Esc)'), 'aria-label': t('Close'), onclick: () => this.closeAsk()}, '✕');
    if (a.state === 'idle') el.replaceChildren(h('div', {class: 'row'}, h('b', {}, t('Shall I find out what this is?')), h('button', {class: 'btn pri', 'data-f': 'find', onclick: () => this.find(k, a)}, t('Yes, find out')), h('span', {class: 'grow'}), close));
    else if (a.state === 'busy') el.replaceChildren(h('div', {class: 'row', role: 'status'}, h('b', {}, t('Looking at the signals…')), h('span', {class: 'grow'}), close));
    else el.replaceChildren(...this.findings(s, a, close));
    if (focused) el.querySelector(`[data-f="${focused}"]`)?.focus();
  }
  get dev() { return this.app.dev; }
  async find(k, a) {
    a.state = 'busy'; this.renderAsk();
    const s = this.app.state.sessions.find(x => k === `${x.id}:${x.cap?.id}`), r = s && await get(`api/s/${s.id}/detect?cap=${s.cap.id}`);
    if (!r) { a.state = 'idle'; toast(t('The signals could not be looked at. Try again.')); }
    else { a.r = r; a.state = 'done'; }
    this.renderAsk();
    if (r) $('ask').querySelector('button.pri')?.focus();
  }
  findings(s, a, close) {
    const r = a.r, name = i => s.channels[i].name === 'D' + i ? 'D' + i : `${s.channels[i].name} (D${i})`;
    const words = f => {
      const likely = f.conf >= 0.7, ch = Object.entries(f.channels), proto = tr(f.name);
      if (ch.length === 1) {
        const i = ch[0][1], v = {name: proto, ch: name(i)};
        if (f.stack[0].id === 'uart') {
          v.baud = f.stack[0].options?.baudrate ?? 115200;
          return likely ? t('Looks like {name} at {baud} baud on {ch}', v) : t('It might be {name} at {baud} baud on {ch}', v);
        }
        if (f.stack[0].id === 'pwm') {
          v.why = tr(f.why);
          if (f.name === 'Clock') return likely ? t('Looks like a clock on {ch}: {why}', v) : t('It might be a clock on {ch}: {why}', v);
          return likely ? t('Looks like a PWM signal on {ch}: {why}', v) : t('It might be a PWM signal on {ch}: {why}', v);
        }
        return likely ? t('Looks like {name} on {ch}', v) : t('It might be {name} on {ch}', v);
      }
      const v = {name: proto, list: ch.map(([role, i]) => t('{role} on {ch}', {role: role.toUpperCase(), ch: s.channels[i].name.toUpperCase() === role.toUpperCase() ? 'D' + i : name(i)})).join(', ')};
      return likely ? t('Looks like {name}: {list}', v) : t('It might be {name}: {list}', v);
    };
    const rows = r.found.map((f, n) => {
      const has = hasFound(s, f);
      return h('div', {class: 'found1'}, h('b', {title: tr(f.why)}, words(f)), h('button', {class: 'btn pri', 'data-f': 'add' + n, disabled: has || a.adding === n, 'aria-label': t('Add the decoder: {what}', {what: words(f)}), onclick: () => this.add(s, a, f, n)}, has ? t('Added') : t('Add')),
        f.preview && h('span', {class: 'mono2', title: preview(f)}, preview(f)), f.note && h('span', {class: 'warnt'}, tr(f.note)));
    });
    const out = [...rows];
    const moved = r.found.length || r.unknown.length, took = s.cap.rate ? fmtT(s.cap.count / s.cap.rate) : null, hidden = s.channels.filter(c => !c.on);
    if (!moved) out.push(h('div', {}, h('b', {}, t('No channel changed during the capture. Probably:')), h('ul', {},
      h('li', {}, t('GND of the analyzer is not connected to GND of your board;')),
      h('li', {}, t('the signal is not on the channel you think, or the board is not sending (is it powered?);')),
      h('li', {}, took ? t('the capture was too short ({time}): make Length longer, or use “Start when…” to wait for the signal.', {time: took}) : t('the capture was too short: make Length longer, or use “Start when…” to wait for the signal.')),
      hidden.length > 0 && h('li', {}, t('the signal is on a hidden channel, which is not looked at: {list}.', {list: hidden.map(c => c.name).join(', ')})))));
    else if (r.unknown.length) {
      const list = r.unknown.map(u => name(u.ch)).join(', ');
      out.push(h('div', {class: 'muted'}, r.found.length ? t('Also changing, but not recognized: {list}.', {list}) : t('There are signals, but I do not recognize the protocol: {list}. You can choose one yourself with “＋ Decoder”.', {list})));
    }
    // pulses of one or two samples: the rate is too low to trust, or even to see, what is there
    const short = Math.min(...r.unknown.map(u => u.shortest ?? Infinity));
    if (s.cap.rate && (r.notes.length || short < 4)) {
      // unrecognized and very short: probably lost; recognized: a remark, not an alarm
      const lost = short < 4, rates = this.dev?.rates || [], want = s.cap.rate * (lost ? 10 / Math.max(1, short) : 4), to = rates.find(x => x >= want) || rates.at(-1);
      const can = to > s.cap.rate, sps = x => fmtHz(x).replace('Hz', 'S/s');
      out.push(h('div', {class: 'found1'}, h('span', {class: lost ? 'warnt' : 'muted'}, (lost ? t('The sample rate ({rate}) is too low for this signal: some pulses last only a sample or two.', {rate: sps(s.cap.rate)})
        : t('Some pulses last only a couple of samples at {rate}: a higher rate gives surer results.', {rate: sps(s.cap.rate)})) + (can ? ' ' + t('Use {rate}.', {rate: sps(to)}) : '')),
        can && h('button', {class: lost ? 'btn pri' : 'btn', 'data-f': 'rate', onclick: () => this.faster(s, to)}, t('Capture again at {rate}', {rate: sps(to)}))));
    }
    out.push(h('div', {class: 'row'}, h('span', {class: 'muted grow'}, r.found.length ? t('It is a guess from the signals: check that what it reads makes sense.') : ''), h('button', {class: 'btn', 'data-f': 'x', onclick: close.onclick}, t('Close'))));
    return out;
  }
  async faster(s, rate) {
    const limit = s.setup.limit ? Math.max(1, Math.round(s.cap.count / s.cap.rate * rate)) : 0;
    if (await act('setup', {sid: s.id, setup: {rate, limit}})) { this.again = s.id; this.app.run(); }
  }
  async add(s, a, f, n) {
    a.adding = n; this.renderAsk();
    const q = await addFound(s, f);
    a.adding = null; this.renderAsk();
    if (q) await this.reveal(s.id, q.id);
  }
  /** Shows what a decoder that was just added says, and goes to the first thing it found. */
  async reveal(sid, id) {
    const app = this.app, dec = () => app.s?.id === sid ? app.s.decoders.find(d => d.id === id) : null;
    for (let i = 0; i < 150 && !(dec()?.run && (dec().run.done || dec().run.error)); i++) await new Promise(r => setTimeout(r, 100));
    const d = dec();
    if (!d?.run) return;
    if (innerWidth > 900) {
      app.panels.filter[sid] = id; app.panels.hot = id;
      if ($('panel').hidden) $('side').click();
      app.panels.select('table');
    }
    const rows = d.stack.flatMap((x, i) => app.cat[x.id].rows.map((r, j) => ({id: `${i}.${j}`, name: r.name}))).filter(r => d.run.counts[r.id] && !d.hidden.includes(r.id));
    const plain = rows.filter(r => !EXTRA_ROWS.test(r.name)), use = (plain.length ? plain : rows).map(r => r.id);
    const found = use.length && await get(`api/s/${sid}/table?cap=${app.s.cap.id}&dec=${id}&rows=${use}&limit=12`);
    if (!found?.items.length || !dec()) return;
    const v = app.view, a = found.items[0][0], b = Math.max(...found.items.map(x => x[1]));
    await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));      // the panel changes the width
    v.v.spp = Math.max((b - a) / (v.w * 0.9), 1 / 64); v.v.off = a - v.w * 0.04 * v.v.spp; v.v.mode = 'free';
    const last = v.rows.filter(r => r.key === 'd' + id).at(-1);
    if (last) v.v.top = Math.max(0, last.y + last.h - (v.h - 40));
    v.drawLabels(); v.moved();
  }

  // ---------------------------------------------------------------- idle channels
  /** Which channels never change in this capture (asked once per capture). */
  async activity() {
    const k = this.key, b = $('hideIdle');
    if (k && !this.quiet.has(k)) {
      this.quiet.set(k, null);
      const s = this.s, r = await Promise.all(s.channels.map(c => get(`api/s/${s.id}/edges?cap=${s.cap.id}&ch=${c.i}&s=0`)));
      this.quiet.set(k, r.every(x => x) ? new Set(s.channels.filter((c, i) => r[i].edges[2] == null).map(c => c.i)) : null);
      this.app.view.redraw();
    }
    const idle = this.idle();
    b.hidden = !idle.length;
    b.textContent = t('Hide {n} without signal', {n: idle.length});
    b.title = t('These never change in this capture: {list}', {list: idle.map(c => c.name).join(', ')});
  }
  idle() {
    const q = this.quiet.get(this.key), on = q ? this.s.channels.filter(c => c.on) : [], idle = on.filter(c => q.has(c.i));
    return idle.length < on.length ? idle : [];                     // never hide everything
  }
  async hideIdle() { const sid = this.s.id; for (const c of this.idle()) await act('channel', {sid, i: c.i, on: false}); }

  // ---------------------------------------------------------------- nothing in view
  /** Called after drawing: offers the way back when no shown channel changes in what is seen. */
  lost() {
    const k = this.key, q = k && this.quiet.get(k), v = k && this.app.view;
    // only the channels that can be seen: the others may be scrolled out, below the decoders
    const seen = c => v.rows.some(r => r.key === 'c' + c.i && r.y + r.h > v.v.top && r.y < v.v.top + v.h - 40);
    const chans = q ? this.s.channels.filter(c => c.on && !q.has(c.i) && seen(c)) : [];
    const sig = chans.length ? [k, v.v.off, v.v.spp, v.w, chans.map(c => c.i)].join() : '';
    if (sig === this.lostSig) return;
    this.lostSig = sig; this.target = null; $('lost').hidden = true;
    clearTimeout(this.lostT);
    if (!sig) return;
    this.lostT = setTimeout(async () => {
      const s = this.s, a = v.v.off, b = a + v.w * v.v.spp, at = Math.max(0, Math.min(s.cap.count - 1, Math.floor(a)));
      const r = await Promise.all(chans.map(c => get(`api/s/${s.id}/edges?cap=${s.cap.id}&ch=${c.i}&s=${at}`)));
      if (sig !== this.lostSig || !r.every(x => x)) return;
      const edges = r.flatMap(x => x.edges).filter(x => x != null);
      if (edges.some(x => x >= a && x <= b)) return;
      const next = Math.min(...edges.filter(x => x > b)), prev = Math.max(...edges.filter(x => x < a));
      const to = !isFinite(prev) || next - b < a - prev ? next : prev;
      if (!isFinite(to)) return;
      this.target = {to, after: to === next};
      $('lost').textContent = to === next ? t('Take me to the signal →') : t('← Take me to the signal');
      $('lost').hidden = false;
    }, 150);
  }
  goSignal() {
    const v = this.app.view, x = this.target;
    if (!x) return;
    v.v.off = x.to - v.w * (x.after ? 0.15 : 0.85) * v.v.spp; v.v.mode = 'free'; v.moved();
    $('cv').focus();
  }
}
