// Run with node --test tools/documents/test_docs_page.mjs. No live writes.
import {test} from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFileSync, readdirSync} from 'node:fs';

function sandbox() {
  const ctx = vm.createContext({console, URL, URLSearchParams});
  const run = code => vm.runInContext(code, ctx);
  run(readFileSync(new URL('./vendor/marked.min.js', import.meta.url), 'utf8'));
  run(readFileSync(new URL('./docs.js', import.meta.url), 'utf8'));
  return run;
}

test('landing page links Documents as a card and Console has no Documents entry', () => {
  const landing = readFileSync(new URL('../landing/index.html', import.meta.url), 'utf8');
  assert.match(landing, /<a class="card" href="\/documents\/">/);
  assert.match(landing, /<div class="card-title">Documents /);
  const more = readFileSync(new URL('../console/js/console-more.js', import.meta.url), 'utf8');
  assert.equal(/\bdocuments\s*:/.test(more), false);
  const consoleHtml = readFileSync(new URL('../console/index.html', import.meta.url), 'utf8');
  assert.equal(consoleHtml.includes('console-documents.js'), false);
});

test('markdown renderer covers docs syntax and resolves links', () => {
  const run = sandbox();
  const render = run('mdRender');
  const {html, toc} = render([
    '# Title',
    '',
    'Intro with `code` and [Architecture](architecture.md) and [site](https://example.com).',
    '',
    '## Section',
    '',
    '```json',
    '{"a": "<b>"}',
    '```',
    '',
    '| Name | Value |',
    '| --- | --- |',
    '| one | **bold** |',
    '',
    '- first',
    '  - nested',
    '- second',
    '',
    '> quoted',
    '',
    '![diagram](images/diagram.png)',
  ].join('\n'));
  assert.match(html, /<h1 id="doc-title">Title<\/h1>/);
  assert.match(html, /<code>code<\/code>/);
  assert.match(html, /href="\/documents\/\?doc=architecture"/);
  assert.match(html, /href="https:\/\/example.com" target="_blank"/);
  assert.match(html, /<div class="code-wrap"><button type="button" class="code-copy"/);
  assert.match(html, /<pre class="doc-code"><code class="language-json">\{&quot;a&quot;: &quot;&lt;b&gt;&quot;\}\s*<\/code><\/pre>/);
  assert.match(html, /<table>/);
  assert.match(html, /<strong>bold<\/strong>/);
  assert.match(html, /<li>first\s*<ul>\s*<li>nested<\/li>\s*<\/ul>\s*<\/li>\s*<li>second<\/li>/);
  assert.match(html, /<blockquote>\s*<p>quoted<\/p>\s*<\/blockquote>/);
  assert.match(html, /src="\/documents\/images\/diagram.png"/);
  assert.equal(toc.map(item => item.text).join(','), 'Section');
});

test('every bundled document renders to HTML', () => {
  const run = sandbox();
  const render = run('mdRender');
  const dir = new URL('../../docs/', import.meta.url);
  const files = readdirSync(dir).filter(name => name.endsWith('.md'));
  assert.ok(files.length >= 8);
  for (const file of files) {
    const {html, toc} = render(readFileSync(new URL(file, dir), 'utf8'));
    assert.ok(html.length > 200, file);
    assert.ok(toc.length > 0, file);
  }
});
