// Small helpers shared by the whole page.
import {t, tr} from './i18n.js';
export const $ = id => document.getElementById(id);
export const clamp = (v, a, b) => Math.min(b, Math.max(a, v));

// h('div', {class: 'x', onclick: f}, 'text', node...)  Text is always text: nothing that comes from a capture is read as HTML.
export function h(tag, props, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
    else if (k === 'style') for (const [a, b] of Object.entries(v)) e.style.setProperty(a, b);
    else if (k in e && k !== 'list' && typeof v !== 'string') e[k] = v;
    else if (k === 'value') e.value = v;
    else e.setAttribute(k, v === true ? '' : v);
  }
  e.append(...kids.flat(Infinity).filter(x => x != null && x !== false));
  return e;
}

export async function cmd(op, args) {
  const r = await fetch('api/cmd', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({op, ...args})});
  const d = await r.json().catch(() => ({error: `Error ${r.status}`}));
  if (!r.ok) throw new Error(tr(d.error) || `Error ${r.status}`);
  return d;
}
export const act = (op, args) => cmd(op, args).catch(e => { toast(e.message); return null; });

export function toast(text, ok) {
  const e = h('div', {class: 'toast' + (ok ? ' ok' : '')}, h('span', {class: 'grow'}, text), h('button', {onclick: () => e.remove(), 'aria-label': t('Close')}, '✕'));
  $('toasts').append(e);
  setTimeout(() => e.remove(), ok ? 3500 : 9000);
}

const UNITS = [[1, 's'], [1e-3, 'ms'], [1e-6, 'µs'], [1e-9, 'ns']];
const trim = s => s.includes('.') ? s.replace(/\.?0+$/, '') : s;
/** A duration in seconds; res is the smallest difference worth showing. */
export function fmtT(s, res) {
  if (!isFinite(s)) return '—';
  const a = Math.abs(s);
  if (a === 0) return '0 s';
  const [u, n] = UNITS.find(x => a >= x[0] * 0.9999999) || UNITS[3];
  const d = res ? clamp(Math.ceil(-Math.log10(res / u) - 1e-9), 0, 9) : clamp(3 - Math.floor(Math.log10(a / u)), 0, 6);
  return trim((s / u).toFixed(d)) + ' ' + n;
}
export function fmtHz(f) {
  if (f == null || !isFinite(f)) return '—';
  const [u, n] = [[1e9, 'GHz'], [1e6, 'MHz'], [1e3, 'kHz'], [1, 'Hz']].find(x => f >= x[0] * 0.99999) || [1, 'Hz'];
  return trim((f / u).toPrecision(5)) + ' ' + n;
}
export const fmtN = n => Math.round(n).toLocaleString('en').replaceAll(',', '\u202f');
export function fmtSize(b) { return b >= 1e9 ? (b / 1e9).toFixed(1) + ' GB' : b >= 1e6 ? (b / 1e6).toFixed(0) + ' MB' : Math.ceil(b / 1e3) + ' kB'; }

/** "10 ms", "2 s", "5M" (samples), "until stopped" → samples (0 = until stopped), or null if it is not understood. */
export function parseLength(s, rate) {
  s = s.trim().toLowerCase().replace(',', '.');
  if (!s || /^(until|hasta|停止|∞|0$|unlim|cont)/.test(s)) return 0;                // “until stopped” in the three languages
  const m = /^([\d.]+)\s*(ns|us|µs|ms|s|sec|min|m|h|k|g)?\s*(samples|sa|s)?$/.exec(s);
  if (!m || !(+m[1] > 0)) return null;
  const time = {ns: 1e-9, us: 1e-6, 'µs': 1e-6, ms: 1e-3, s: 1, sec: 1, min: 60, h: 3600}[m[2]];
  return Math.max(1, Math.round(+m[1] * (time ? time * rate : {k: 1e3, m: 1e6, g: 1e9}[m[2]] || 1)));
}
export const fmtLength = (n, rate) => !n ? t('until stopped') : n / rate >= 60 && n % (60 * rate) === 0 ? n / rate / 60 + ' min' : fmtT(n / rate);

// ---- menus
let open = null;
export function closeMenu() { open?.remove(); open = null; }
export function menu(at, ...items) {
  const again = open?.at === at;
  closeMenu();
  if (again) return null;
  const m = h('div', {class: 'menu', role: 'menu'}, items);
  m.at = at;
  document.body.append(m);
  const r = at.getBoundingClientRect ? at.getBoundingClientRect() : {left: at.x, bottom: at.y, top: at.y};
  m.style.left = clamp(r.left, 6, innerWidth - m.offsetWidth - 6) + 'px';
  m.style.top = (r.bottom + 4 + m.offsetHeight > innerHeight ? Math.max(6, r.top - m.offsetHeight - 4) : r.bottom + 4) + 'px';
  open = m;
  m.querySelector('input,button')?.focus();
  return m;
}
export const item = (text, f, o = {}) => h('button', {class: 'it' + (o.sel ? ' sel' : ''), role: 'menuitem', disabled: !!o.off, onclick: () => { closeMenu(); f(); }}, o.icon, text, o.m && h('span', {class: 'm'}, o.m));
addEventListener('pointerdown', e => { if (open && !open.contains(e.target) && !(open.at.contains && open.at.contains(e.target))) closeMenu(); }, true);
addEventListener('keydown', e => { if (e.key === 'Escape') closeMenu(); });

export function dialog(...kids) {
  const d = h('dialog', {onclose: () => d.remove(), onpointerdown: e => { if (e.target === d) { const r = d.getBoundingClientRect(); if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) d.close(); } }}, kids);
  document.body.append(d);
  d.showModal();
  return d;
}

// ---- trigger drawings
const PATHS = {'': 'M5 8h8', r: 'M3 13h6V3h6', f: 'M3 3h6v10h6', e: 'M3 13h3V3h6v10h3', 1: 'M4 3h10M9 6v7', 0: 'M4 13h10M9 3v7'};
export const TRIG = [['', t('No condition')], ['r', t('Rising edge')], ['f', t('Falling edge')], ['e', t('Any edge')], ['1', t('High level')], ['0', t('Low level')]];
export function trigIcon(k) {
  const s = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  s.setAttribute('viewBox', '0 0 18 16'); s.setAttribute('width', 18); s.setAttribute('height', 16);
  const p = document.createElementNS('http://www.w3.org/2000/svg', 'path');
  p.setAttribute('d', PATHS[k]); p.setAttribute('fill', 'none'); p.setAttribute('stroke', 'currentColor'); p.setAttribute('stroke-width', '1.8');
  s.append(p);
  return s;
}
