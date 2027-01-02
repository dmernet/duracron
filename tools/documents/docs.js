/* DuraCron Documents — standalone reader for the repository docs/ directory. */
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

function mdInline(raw) {
  const escaped = docsEscape(raw);
  const code = [];
  let s = escaped.replace(/`([^`]+)`/g, (m, c) => {
    code.push(c);
    return '\u0000' + (code.length - 1) + '\u0000';
  });
  s = s.replace(/!\[([^\]]*)\]\(([^)\s]+)(?:\s+&quot;[^&]*&quot;)?\)/g, (m, alt, src) =>
    `<img class="md-img" src="${docsEscape(mdResolveImage(src))}" alt="${alt}" loading="lazy">`);
  s = s.replace(/\[([^\]]+)\]\(([^)\s]+)(?:\s+&quot;[^&]*&quot;)?\)/g, (m, label, href) => {
    const resolved = mdResolveHref(href);
    const external = /^https?:\/\//i.test(resolved) || resolved.startsWith('//');
    return `<a href="${resolved}"${external ? ' target="_blank" rel="noopener"' : ''}>${label}</a>`;
  });
  s = s.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
  s = s.replace(/__([^_]+)__/g, '<strong>$1</strong>');
  s = s.replace(/(^|[^*])\*([^*\s][^*]*?)\*(?!\*)/g, '$1<em>$2</em>');
  s = s.replace(/\u0000(\d+)\u0000/g, (m, n) => `<code>${code[Number(n)]}</code>`);
  return s;
}

function mdSplitRow(line) {
  let s = line.trim();
  if (s.startsWith('|')) s = s.slice(1);
  if (s.endsWith('|')) s = s.slice(0, -1);
  return s.split('|').map(cell => cell.trim());
}

function mdIsTableSep(line) {
  if (!line || line.indexOf('-') < 0) return false;
  const cells = mdSplitRow(line);
  return cells.length > 0 && cells.every(cell => /^:?-{3,}:?$/.test(cell));
}

function mdTable(headerLine, bodyLines) {
  const header = mdSplitRow(headerLine);
  const body = bodyLines.map(mdSplitRow);
  return `<div class="md-table-wrap"><table><thead><tr>${
    header.map(cell => `<th>${mdInline(cell)}</th>`).join('')
  }</tr></thead><tbody>${
    body.map(row => `<tr>${header.map((_, i) => `<td>${mdInline(row[i] || '')}</td>`).join('')}</tr>`).join('')
  }</tbody></table></div>`;
}

function mdList(lines, start) {
  const first = /^(\s*)([-*+]|\d+\.)\s+(.*)$/.exec(lines[start]);
  const baseIndent = first[1].length;
  const ordered = /^\d+\.$/.test(first[2]);
  const items = [];
  let i = start;
  while (i < lines.length) {
    if (!lines[i].trim()) {
      let j = i + 1;
      while (j < lines.length && !lines[j].trim()) j++;
      const next = j < lines.length ? /^(\s*)([-*+]|\d+\.)\s+/.exec(lines[j]) : null;
      if (next && next[1].length >= baseIndent) { i = j; continue; }
      break;
    }
    const m = /^(\s*)([-*+]|\d+\.)\s+(.*)$/.exec(lines[i]);
    if (!m) break;
    const indent = m[1].length;
    if (indent < baseIndent) break;
    if (indent > baseIndent) {
      if (!items.length) break;
      const sub = mdList(lines, i);
      items[items.length - 1].children.push(sub.html);
      i = sub.next;
      continue;
    }
    if (items.length && ordered !== /^\d+\.$/.test(m[2])) break;
    let content = m[3];
    let j = i + 1;
    while (j < lines.length) {
      const line = lines[j];
      if (!line.trim()) break;
      if (/^(\s*)([-*+]|\d+\.)\s+/.test(line)) break;
      const indentLen = line.match(/^\s*/)[0].length;
      if (indentLen > baseIndent) { content += ' ' + line.trim(); j++; } else break;
    }
    items.push({ content, children: [] });
    i = j;
    while (i < lines.length) {
      const nested = /^(\s*)([-*+]|\d+\.)\s+/.exec(lines[i]);
      if (!nested || nested[1].length <= baseIndent) break;
      const sub = mdList(lines, i);
      items[items.length - 1].children.push(sub.html);
      i = sub.next;
    }
  }
  const tag = ordered ? 'ol' : 'ul';
  return {
    html: `<${tag}>${items.map(item => `<li>${mdInline(item.content)}${item.children.join('')}</li>`).join('')}</${tag}>`,
    next: i,
  };
}

function mdRender(source) {
  const toc = [];
  const usedIds = new Set();

  function uniqueId(text) {
    const base = 'doc-' + docsSlug(text);
    let id = base;
    let n = 2;
    while (usedIds.has(id)) id = base + '-' + (n++);
    usedIds.add(id);
    return id;
  }

  function blocks(lines) {
    const out = [];
    let i = 0;
    while (i < lines.length) {
      const line = lines[i];
      if (!line.trim()) { i++; continue; }
      const fence = /^\s*```(.*)$/.exec(line);
      if (fence) {
        const code = [];
        let j = i + 1;
        while (j < lines.length && !/^\s*```\s*$/.test(lines[j])) { code.push(lines[j]); j++; }
        i = j < lines.length ? j + 1 : j;
        out.push(`<div class="code-wrap"><button type="button" class="code-copy" aria-label="Copy code">Copy</button><pre class="doc-code"><code>${docsEscape(code.join('\n'))}</code></pre></div>`);
        continue;
      }
      const heading = /^(#{1,6})\s+(.*?)\s*$/.exec(line);
      if (heading) {
        const level = heading[1].length;
        const text = heading[2];
        const id = uniqueId(text);
        if (level >= 2 && level <= 3) {
          const label = text.replace(/`([^`]*)`/g, '$1').replace(/\*\*([^*]+)\*\*/g, '$1')
            .replace(/\[([^\]]+)\]\([^)]+\)/g, '$1');
          toc.push({ level, text: label, id });
        }
        out.push(`<h${level} id="${id}">${mdInline(text)}</h${level}>`);
        i++;
        continue;
      }
      if (/^\s*(?:-{3,}|\*{3,}|_{3,})\s*$/.test(line)) { out.push('<hr>'); i++; continue; }
      if (/^\s*>/.test(line)) {
        const inner = [];
        while (i < lines.length && /^\s*>/.test(lines[i])) {
          inner.push(lines[i].replace(/^\s*>\s?/, ''));
          i++;
        }
        out.push(`<blockquote>${blocks(inner)}</blockquote>`);
        continue;
      }
      if (/^\s*\|/.test(line) && i + 1 < lines.length && mdIsTableSep(lines[i + 1])) {
        const body = [];
        let j = i + 2;
        while (j < lines.length && /^\s*\|/.test(lines[j]) && lines[j].trim()) { body.push(lines[j]); j++; }
        out.push(mdTable(line, body));
        i = j;
        continue;
      }
      if (/^\s*([-*+]|\d+\.)\s+/.test(line)) {
        const list = mdList(lines, i);
        out.push(list.html);
        i = list.next;
        continue;
      }
      const para = [line.trim()];
      let j = i + 1;
      while (j < lines.length && lines[j].trim() && !/^\s*(```|#{1,6}\s|>|([-*+]|\d+\.)\s+|\||(?:-{3,}|\*{3,}|_{3,})\s*$)/.test(lines[j])) {
        para.push(lines[j].trim());
        j++;
      }
      out.push(`<p>${mdInline(para.join(' '))}</p>`);
      i = j;
    }
    return out.join('\n');
  }

  return { html: blocks(String(source).replace(/\r\n?/g, '\n').split('\n')), toc };
}

/* ------------------------------- page UI ------------------------------- */
(function docsPageBoot() {
  if (typeof document === 'undefined') return;

  const side = () => document.getElementById('docSide');
  const main = () => document.getElementById('docMain');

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
    el.innerHTML = html + `<div class="toc-label" id="docsHeadLabel" hidden>On this page</div><div id="docsHeadings"></div>`;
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
      const headings = document.getElementById('docsHeadings');
      const label = document.getElementById('docsHeadLabel');
      if (headings && label) {
        headings.innerHTML = rendered.toc.map(item =>
          `<a href="#${item.id}" data-anchor="${item.id}" class="toc-h${item.level}">${docsEscape(item.text)}</a>`).join('');
        label.hidden = !rendered.toc.length;
      }
      if (location.hash) {
        const target = document.getElementById(location.hash.slice(1));
        if (target) target.scrollIntoView({ block: 'start' });
      } else {
        window.scrollTo(0, 0);
      }
    } catch (err) {
      if (token !== docsPageUI.token) return;
      content.innerHTML = `<div class="empty"><b>Could not load ${docsEscape(doc.title)}</b>${docsEscape(err.message)}</div>`;
    }
  }

  function bindEvents() {
    const nav = side();
    if (nav) nav.addEventListener('click', (e) => {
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
    });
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
