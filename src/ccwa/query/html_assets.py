# feature_ids: APP-05, NFR-08
"""Fixed browser assets; recorded text never becomes executable source."""
import json

from ccwa.query.html_shell import WORDS

CSS = """
*{box-sizing:border-box}body{margin:0;background:var(--canvas);color:var(--ink);font:var(--font-size)/1.65 var(--font-ui)}
a{color:var(--accent);text-decoration:none}a:hover{text-decoration:underline}a:focus-visible,select:focus-visible,summary:focus-visible,[tabindex]:focus-visible{outline:var(--size-2) solid var(--focus);outline-offset:var(--size-2)}
.top{position:sticky;top:0;z-index:2;display:flex;gap:var(--size-16);align-items:center;flex-wrap:wrap;padding:var(--size-12) var(--size-24);background:var(--surface-head);border-bottom:var(--size-1) solid var(--edge-dark);box-shadow:var(--shadow-table)}
.brand{font-weight:700;color:var(--ink)}.readonly,.summary,.missing{color:var(--muted)}.preferences{display:flex;gap:var(--size-12);margin-left:auto}.preferences label{display:flex;gap:var(--size-6);align-items:center}
select,input{font:inherit;color:var(--ink);background:var(--surface);border:var(--size-1) solid var(--line);border-radius:var(--size-4);padding:var(--size-4) var(--size-8);box-shadow:var(--shadow-button)}.finder{display:flex;gap:var(--size-12);align-items:center;margin:var(--size-16) 0}.finder input{min-width:0;flex:1}
main{max-width:96rem;margin:var(--size-24) auto;padding:var(--size-24);background:var(--surface);border:var(--size-1) solid var(--edge-light);border-radius:var(--size-6);box-shadow:var(--shadow-paper);min-width:0}
h1{font-size:var(--size-24);line-height:1.35;margin:var(--size-16) 0}h2{font-size:var(--size-18);margin:var(--size-16) 0 var(--size-8)}h3{font-size:var(--size-16);margin:0}p{overflow-wrap:anywhere}nav{display:flex;flex-wrap:wrap;gap:var(--size-12)}nav a,.open{border:var(--size-1) solid var(--line);padding:var(--size-4) var(--size-12);border-radius:var(--size-4);box-shadow:var(--shadow-button)}
section{margin:var(--size-20) 0;min-width:0}.meta{background:var(--surface-soft);border:var(--size-1) solid var(--line-soft);border-radius:var(--size-4);padding:var(--size-12)}
dl{margin:0}dl>div{display:grid;grid-template-columns:minmax(8rem,14rem) minmax(0,1fr);gap:var(--size-12);padding:var(--size-6) 0;border-bottom:var(--size-1) solid var(--line-soft)}dt{font-family:var(--font-code);color:var(--muted);overflow-wrap:anywhere}dd{margin:0;min-width:0}
pre,code,.route,.text-value{font-family:var(--font-code);font-size:var(--font-size);white-space:pre-wrap;overflow-wrap:anywhere;tab-size:4}pre{margin:var(--size-8) 0;background:var(--surface-soft);border:var(--size-1) solid var(--line-soft);padding:var(--size-12);border-radius:var(--size-4)}
.table-scroll{max-width:100%;overflow:auto;border:var(--size-1) solid var(--line);border-radius:var(--size-4);box-shadow:var(--shadow-table)}table{border-collapse:collapse;min-width:100%}th,td{text-align:left;vertical-align:top;padding:var(--size-8) var(--size-12);border-bottom:var(--size-1) solid var(--line-soft);min-width:8rem;max-width:36rem}th{font-family:var(--font-code);font-weight:600;background:var(--surface-head)}td{overflow-wrap:anywhere}td dl>div{display:block}td dd{padding-left:var(--size-8)}tbody tr:nth-child(even){background:var(--surface-soft)}
details{margin:var(--size-8) 0}summary{cursor:pointer;color:var(--accent);overflow-wrap:anywhere}.raw{margin-top:var(--size-24);border-top:var(--size-1) solid var(--line);padding-top:var(--size-12)}.notice{padding:var(--size-12);background:var(--warning-bg);color:var(--warning);border-left:var(--size-3) solid var(--warning)}.error{background:var(--danger-bg);color:var(--danger);padding:var(--size-16);border-left:var(--size-3) solid var(--danger)}
.operation{padding:var(--size-16);border:var(--size-1) solid var(--line);border-top-color:var(--edge-light);border-radius:var(--size-6);box-shadow:var(--shadow-table);scroll-margin-top:var(--size-85)}.op-head{display:flex;gap:var(--size-12);align-items:baseline;flex-wrap:wrap}.method{font-family:var(--font-code);font-weight:700}.route{margin:var(--size-8) 0}.badge{padding:var(--size-2) var(--size-8);border:var(--size-1) solid var(--line);border-radius:var(--size-4);font-size:var(--size-12)}.continue{margin:var(--size-16) 0}.contents{display:flex;gap:var(--size-8);flex-wrap:wrap}
@media(max-width:760px){.top{position:static;padding:var(--size-12)}.preferences{margin-left:0;width:100%}main{margin:var(--size-12);padding:var(--size-12)}dl>div{grid-template-columns:1fr;gap:var(--size-2)}h1{font-size:var(--size-20)}.readonly{width:100%}}
"""


def javascript():
    # This source only includes packaged strings, never a response DTO.
    words = json.dumps(WORDS, ensure_ascii=False).replace("<", "\\u003c")
    return "const words = "+words+";\n"+SCRIPT


SCRIPT = """
const allowedLanguages = ['zh', 'en', 'ja'];
const allowedThemes = ['system', 'light', 'dark'];
const language = document.querySelector('#language');
const theme = document.querySelector('#theme');
const media = matchMedia('(prefers-color-scheme: dark)');
const storageKey = 'ccwa.api-browser.preferences';
let preference = {language: document.documentElement.lang, theme: 'system'};
try {
  const saved = JSON.parse(sessionStorage.getItem(storageKey) || '{}');
  if (allowedLanguages.includes(saved.language)) preference.language = saved.language;
  if (allowedThemes.includes(saved.theme)) preference.theme = saved.theme;
} catch { /* Disabled storage keeps this page's in-memory reading preferences. */ }
function apply() {
  document.documentElement.lang = preference.language;
  document.documentElement.dataset.theme = preference.theme === 'system' ? (media.matches ? 'dark' : 'light') : preference.theme;
  language.value = preference.language;
  theme.value = preference.theme;
  const index = allowedLanguages.indexOf(preference.language);
  for (const node of document.querySelectorAll('[data-i18n]')) {
    const text = words[node.dataset.i18n]?.[index];
    if (text !== undefined) node.textContent = text;
  }
  for (const node of document.querySelectorAll('[data-localized]')) node.textContent = node.dataset[preference.language] || '';
}
function changed() {
  preference = {language: language.value, theme: theme.value};
  apply();
  try { sessionStorage.setItem(storageKey, JSON.stringify(preference)); } catch { /* Optional tab-only preferences. */ }
}
language.addEventListener('change', changed);
theme.addEventListener('change', changed);
media.addEventListener('change', apply);
document.querySelector('#find-operation')?.addEventListener('input', event => {
  const needle = event.target.value.trim().toLocaleLowerCase();
  for (const operation of document.querySelectorAll('.operation')) operation.hidden = !operation.dataset.search.toLocaleLowerCase().includes(needle);
  for (const link of document.querySelectorAll('.contents a')) link.hidden = !link.textContent.toLocaleLowerCase().includes(needle);
});
apply();
"""
