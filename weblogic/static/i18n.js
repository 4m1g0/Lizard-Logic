// English is written in the code; Spanish and Japanese are in i18n-es.js and i18n-ja.js. The language follows the browser unless one is chosen.
export const language = () => localStorage.wlLang || '';
export function lang() {
  const l = language() || navigator.language.slice(0, 2);
  return l === 'es' || l === 'ja' ? l : 'en';
}
export function setLanguage(l) {
  localStorage.wlLang = l;                  // '' follows the browser
  location.reload();
}

// `page` has the texts of this page and `server` those that arrive from Python, which stays in English for the assistants
const {page = {}, server = {}} = lang() === 'en' ? {} : await import(`./i18n-${lang()}.js`).catch(() => ({}));
const fill = (s, values) => s.replace(/\{(\w+)\}/g, (all, k) => values[k] ?? all);

/** The text in the language of the page; {name} is replaced by values.name. */
export function t(text, values) {
  const out = page[text] ?? text;
  return values ? fill(out, values) : out;
}

// a template with {x} is also a pattern; those with more fixed text are tried first, so that a short one does not take the place of a long one
const fixed = k => k.replace(/\{\w+\}/g, '').length;
const patterns = Object.keys(server).filter(k => /\{\w+\}/.test(k)).sort((a, b) => fixed(b) - fixed(a))
  .map(k => [new RegExp('^' + k.replace(/[.*+?^$()|[\]\\]/g, '\\$&').replace(/\{(\w+)\}/g, '(?<$1>.+?)') + '$', 's'), server[k]]);

/** A text made by the server; one without a translation stays as it came. What {why} stands for is a text of the server too. */
export function tr(text) {
  if (!text) return text;
  if (Object.hasOwn(server, text)) return server[text];
  for (const [re, out] of patterns) {
    const m = re.exec(text);
    if (m) return fill(out, {...m.groups, ...(m.groups?.why && {why: tr(m.groups.why)})});
  }
  return text;
}

/** The name that the server gives to a new tab, translated only to be shown. */
export const tabName = name => /^Capture \d+$/.test(name) ? tr(name) : name;

/** The fixed texts of the page: data-i18n is the text, data-i18n-title the tooltip, -label the accessible name, -option and -value those of an option. */
export function translate(root) {
  root.documentElement.lang = lang();
  for (const e of root.querySelectorAll('[data-i18n]')) e.textContent = t(e.dataset.i18n);
  for (const e of root.querySelectorAll('[data-i18n-title]')) e.title = t(e.dataset.i18nTitle);
  for (const e of root.querySelectorAll('[data-i18n-label]')) e.setAttribute('aria-label', t(e.dataset.i18nLabel));
  for (const e of root.querySelectorAll('[data-i18n-option]')) e.label = t(e.dataset.i18nOption);
  for (const e of root.querySelectorAll('[data-i18n-value]')) e.value = t(e.dataset.i18nValue);
  // the text over the page while a file is dragged is drawn by the style sheet
  root.documentElement.style.setProperty('--drop', JSON.stringify(t('Drop the file to open it')));
}
