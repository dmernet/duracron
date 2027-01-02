/* DuraCron Documents — standalone reader for the repository docs/ directory.
   Markdown is rendered by the bundled marked.js (vendor/marked.min.js); this
   module post-processes the output (heading ids, TOC, copy buttons, link and
   image path resolution) so docs/ files stay plain Markdown. */
'use strict';

const docsPageUI = { index: null, current: null, token: 0 };

function docsEscape(value) {
  return String(value).replace(/[&<>"']/g, ch => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]));
}

function docsSlug(text) {
  return String(text).toLowerCase().replace(/`([^`]*)`/g, '$1')
    .replace(/[^a-z0-9\u4e00-\u9fff]+/g, '-').replace(/^-+|-+$/g, '') || 'section';
}

function mdResolveHref(raw) {
  const url = String(raw || '').trim();
  if (!url) return '#';
  if (url.startsWith('#')) return url;
  if (/^[a-z][a-z0-9+.-]*:/i.test(url) || url.startsWith('//')) return url;
  const hashAt = url.indexOf('#');
  const path = hashAt >= 0 ? url.slice(0, hashAt) : url;
  const hash = hashAt >= 0 ? url.slice(hashAt) : '';
  const file = path.split('/').pop() || path;
  if (/\.md$/i.test(file)) {
    return '/documents/?doc=' + encodeURIComponent(file.slice(0, -3)) + hash;
  }
  if (/^images\//.test(path)) return '/documents/' + path + hash;
  if (/^\.\.\//.test(path)) return '/documents/' + path.replace(/^(\.\.\/)+/, '') + hash;
  return '/documents/' + path.replace(/^\.\//, '') + hash;
}

function mdResolveImage(raw) {
  const url = String(raw || '').trim();
  if (!url) return '';
  if (/^[a-z][a-z0-9+.-]*:/i.test(url) || url.startsWith('//') || url.startsWith('/')) return url;
  if (/^\.\.\//.test(url)) return '/documents/' + url.replace(/^(\.\.\/)+/, '');
  return '/documents/' + url.replace(/^\.\//, '');
}

function docsGetMarked() {
  if (typeof marked !== 'undefined' && marked && typeof marked.parse === 'function') return marked;
  if (typeof require === 'function') {
    try {
      const mod = require('./vendor/marked.min.js');
      const lib = mod && typeof mod.parse === 'function' ? mod : mod && mod.marked;
      if (lib && typeof lib.parse === 'function') return lib;
    } catch (err) { /* fall through */ }
  }
  return null;
}

function docsDecodeEntities(value) {
  return String(value)
    .replace(/&lt;/g, '<').replace(/&gt;/g, '>')
    .replace(/&quot;/g, '"').replace(/&#39;/g, "'")
    .replace(/&amp;/g, '&');
}

function mdRender(source) {
  const lib = docsGetMarked();
  if (!lib) throw new Error('marked.js is not available');
  let html = lib.parse(String(source).replace(/\r\n?/g, '\n'), { gfm: true, breaks: false });
  const toc = [];
  const usedIds = new Set();

  html = html
    // Headings: add stable ids and collect the h2/h3 outline.
    .replace(/<h([1-6])>([\s\S]*?)<\/h\1>/g, (m, level, inner) => {
      const lv = Number(level);
      const text = docsDecodeEntities(inner.replace(/<[^>]+>/g, ''));
      const base = 'doc-' + docsSlug(text);
      let id = base;
      let n = 2;
      while (usedIds.has(id)) id = base + '-' + (n++);
      usedIds.add(id);
      if (lv >= 2 && lv <= 3) toc.push({ level: lv, text, id });
      return `<h${lv} id="${id}">${inner}</h${lv}>`;
    })
    // Fenced code blocks: attach a copy button.
    .replace(/<pre><code([^>]*)>([\s\S]*?)<\/code><\/pre>/g,
      (m, attrs, body) => `<div class="code-wrap"><button type="button" class="code-copy" aria-label="Copy code">Copy</button><pre class="doc-code"><code${attrs}>${body}</code></pre></div>`)
    // Links: send .md links back into the reader, open external ones in a new tab.
    .replace(/<a href="([^"]*)"([^>]*)>/g, (m, href, rest) => {
      const resolved = mdResolveHref(docsDecodeEntities(href));
      const external = /^https?:/i.test(resolved) || resolved.startsWith('//');
      return `<a href="${docsEscape(resolved)}"${external ? ' target="_blank" rel="noopener"' : ''}${rest}>`;
    })
    // Images: resolve relative paths against /documents/.
    .replace(/<img src="([^"]*)"([^>]*)>/g, (m, src, rest) =>
      `<img src="${docsEscape(mdResolveImage(docsDecodeEntities(src)))}"${rest}>`);

  return { html, toc };
}

/* ------------------------------- page UI ------------------------------- */
(function docsPageBoot() {
  if (typeof document === 'undefined') return;

  const side = () => document.getElementById('docSide');
  const main = () => document.getElementById('docMain');
  const tocEl = () => document.getElementById('docToc');

  function requestedId() {
    return new URLSearchParams(location.search).get('doc') || '';
  }

  function renderSide(doc) {
    const el = side();
    if (!el) return;
    const docs = docsPageUI.index || [];
    let html = '';
    let lastGroup = null;
    for (const d of docs) {
      const group = d.group || 'Documents';
      if (group !== lastGroup) {
        html += `<div class="toc-label">${docsEscape(group)}</div>`;
        lastGroup = group;
      }
      html += `<a href="/documents/?doc=${encodeURIComponent(d.id)}" data-doc="${docsEscape(d.id)}" class="${d.id === doc.id ? 'on' : ''}">${docsEscape(d.title)}</a>`;
    }
    el.innerHTML = html;
  }

  function renderToc(items) {
    const aside = tocEl();
    const headings = document.getElementById('docsHeadings');
    const label = document.getElementById('docsHeadLabel');
    if (!aside || !headings || !label) return;
    headings.innerHTML = items.map(item =>
      `<a href="#${item.id}" data-anchor="${item.id}" class="toc-h${item.level}">${docsEscape(item.text)}</a>`).join('');
    label.hidden = !items.length;
    aside.classList.toggle('hidden', !items.length);
  }

  function updateTocSpy() {
    const links = document.querySelectorAll('#docsHeadings a[data-anchor]');
    if (!links.length) return;
    let currentId = links[0].getAttribute('data-anchor');
    for (const a of links) {
      const t = document.getElementById(a.getAttribute('data-anchor'));
      if (t && t.getBoundingClientRect().top <= 96) currentId = a.getAttribute('data-anchor');
      else break;
    }
    links.forEach(a => a.classList.toggle('on', a.getAttribute('data-anchor') === currentId));
  }

  async function selectDoc(id, push) {
    const docs = docsPageUI.index || [];
    const doc = docs.find(d => d.id === id) || docs[0];
    if (!doc) return;
    if (push) {
      const url = '/documents/?doc=' + encodeURIComponent(doc.id);
      if (location.pathname + location.search !== url) history.pushState({ doc: doc.id }, '', url);
    }
    docsPageUI.current = doc.id;
    renderSide(doc);
    document.title = doc.title + ' · DuraCron Documents';
    const content = main();
    if (!content) return;
    const token = ++docsPageUI.token;
    content.innerHTML = `<div class="empty">Loading ${docsEscape(doc.title)}…</div>`;
    try {
      const resp = await fetch('/documents/' + encodeURIComponent(doc.file), { cache: 'no-cache' });
      if (!resp.ok) throw new Error('HTTP ' + resp.status);
      const text = await resp.text();
      if (token !== docsPageUI.token) return;
      const rendered = mdRender(text);
      content.innerHTML = `<article class="md-body"><div class="md-doc">${rendered.html}</div></article>`;
      renderToc(rendered.toc);
      updateTocSpy();
      if (location.hash) {
        const target = document.getElementById(location.hash.slice(1));
        if (target) target.scrollIntoView({ block: 'start' });
        else window.scrollTo(0, 0);
      } else {
        window.scrollTo(0, 0);
      }
    } catch (err) {
      if (token !== docsPageUI.token) return;
      content.innerHTML = `<div class="empty"><b>Could not load ${docsEscape(doc.title)}</b>${docsEscape(err.message)}</div>`;
    }
  }

  function onNavClick(e) {
    const anchor = e.target.closest('a[data-anchor]');
    if (anchor) {
      e.preventDefault();
      const target = document.getElementById(anchor.getAttribute('data-anchor'));
      if (target) target.scrollIntoView({ behavior: 'smooth', block: 'start' });
      return;
    }
    const link = e.target.closest('a[data-doc]');
    if (!link || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    e.preventDefault();
    selectDoc(link.getAttribute('data-doc'), true);
  }

  function bindEvents() {
    const nav = side();
    if (nav) nav.addEventListener('click', onNavClick);
    const tocAside = tocEl();
    if (tocAside) tocAside.addEventListener('click', onNavClick);
    let ticking = false;
    window.addEventListener('scroll', () => {
      if (ticking) return;
      ticking = true;
      requestAnimationFrame(() => { ticking = false; updateTocSpy(); });
    }, { passive: true });
    const content = main();
    if (content) content.addEventListener('click', (e) => {
      const copyBtn = e.target.closest('.code-copy');
      if (copyBtn) {
        const code = copyBtn.parentElement && copyBtn.parentElement.querySelector('code');
        if (code && navigator.clipboard) {
          navigator.clipboard.writeText(code.textContent).then(() => {
            copyBtn.textContent = 'Copied';
            copyBtn.classList.add('done');
            setTimeout(() => { copyBtn.textContent = 'Copy'; copyBtn.classList.remove('done'); }, 1500);
          }).catch(() => {});
        }
        return;
      }
      const link = e.target.closest('a');
      if (!link || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
      const href = link.getAttribute('href') || '';
      if (href.startsWith('#')) {
        e.preventDefault();
        const target = document.getElementById(href.slice(1));
        if (target) target.scrollIntoView({ behavior: 'smooth', block: 'start' });
        return;
      }
      if (href.startsWith('/documents/?doc=')) {
        e.preventDefault();
        const id = new URL(href, location.origin).searchParams.get('doc') || '';
        selectDoc(id, true);
      }
    });
    window.addEventListener('popstate', () => selectDoc(requestedId(), false));
  }

  async function boot() {
    bindEvents();
    const content = main();
    try {
      const resp = await fetch('/documents/index.json', { cache: 'no-cache' });
      if (!resp.ok) throw new Error('HTTP ' + resp.status);
      const data = await resp.json();
      docsPageUI.index = Array.isArray(data.documents) ? data.documents : [];
    } catch (err) {
      if (content) content.innerHTML = `<div class="empty"><b>Could not load documents</b>${docsEscape(err.message)}. Documents are served by the tools server (port 8080).</div>`;
      return;
    }
    if (!docsPageUI.index.length) {
      if (content) content.innerHTML = '<div class="empty"><b>No documents found</b>The docs/ directory is empty or unavailable.</div>';
      return;
    }
    await selectDoc(requestedId(), false);
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();
})();
