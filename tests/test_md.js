#!/usr/bin/env node
/* Tests for app/static/md.js (the offline Markdown renderer).
 * Run: node tests/test_md.js  (exit code 0 = all pass)
 */
'use strict';
const { renderMarkdown } = require('../app/static/md.js');

let passed = 0;
let failed = 0;

function check(name, actual, expected) {
  if (actual === expected) {
    passed++;
    console.log('ok   ' + name);
  } else {
    failed++;
    console.log('FAIL ' + name);
    console.log('  expected: ' + JSON.stringify(expected));
    console.log('  actual:   ' + JSON.stringify(actual));
  }
}

function has(name, html, fragment) {
  if (html.indexOf(fragment) !== -1) {
    passed++;
    console.log('ok   ' + name);
  } else {
    failed++;
    console.log('FAIL ' + name + ' (missing ' + JSON.stringify(fragment) + ')');
    console.log('  html: ' + JSON.stringify(html));
  }
}

// Headings
check('h1', renderMarkdown('# 标题'), '<h1>标题</h1>');
check('h3', renderMarkdown('### 小标题'), '<h3>小标题</h3>');

// Bold / italic / strikethrough
check('bold', renderMarkdown('这是 **粗体** 字'),
  '<p>这是 <strong>粗体</strong> 字</p>');
check('italic', renderMarkdown('这是 *斜体* 字'),
  '<p>这是 <em>斜体</em> 字</p>');
check('bold+italic', renderMarkdown('***粗斜体***'),
  '<p><strong><em>粗斜体</em></strong></p>');
check('strike', renderMarkdown('这是 ~~删除~~ 线'),
  '<p>这是 <del>删除</del> 线</p>');

// Links and inline code
check('link', renderMarkdown('[可乐](https://cola.dot2.nyc.mn/)'),
  '<p><a href="https://cola.dot2.nyc.mn/" target="_blank" ' +
  'rel="noopener">可乐</a></p>');
check('inline code', renderMarkdown('用 `ls -la` 列出文件'),
  '<p>用 <code>ls -la</code> 列出文件</p>');

// Lists
has('ul', renderMarkdown('- 苹果\n- 香蕉\n- 橙子'),
  '<ul><li>苹果</li><li>香蕉</li><li>橙子</li></ul>');
has('ol', renderMarkdown('1. 第一步\n2. 第二步'),
  '<ol><li>第一步</li><li>第二步</li></ol>');
has('nested ul', renderMarkdown('- 外层\n  - 内层\n- 外层二'),
  '<li>外层<ul><li>内层</li></ul></li>');

// Code block
check('code block',
  renderMarkdown('```js\nconst a = 1;\n```'),
  '<pre><code class="language-js">const a = 1;</code></pre>');

// Blockquote
has('blockquote', renderMarkdown('> 引用一行\n> 引用二行'),
  '<blockquote><p>引用一行\n引用二行</p></blockquote>');

// Table
has('table', renderMarkdown('| 名称 | 数量 |\n| --- | --- |\n| 苹果 | 3 |'),
  '<table><thead><tr><th>名称</th><th>数量</th></tr></thead>' +
  '<tbody><tr><td>苹果</td><td>3</td></tr></tbody></table>');

// Horizontal rule
check('hr', renderMarkdown('上面\n\n---\n\n下面'),
  '<p>上面</p>\n<hr>\n<p>下面</p>');

// HTML is escaped, never executed
has('html escaped', renderMarkdown('<script>alert(1)</script>'),
  '&lt;script&gt;alert(1)&lt;/script&gt;');
check('no raw script tag',
  renderMarkdown('<script>alert(1)</script>').indexOf('<script>'), -1);

// Paragraphs stay separate
check('two paragraphs', renderMarkdown('第一段\n\n第二段'),
  '<p>第一段</p>\n<p>第二段</p>');

console.log('\nmd.js: ' + passed + ' passed, ' + failed + ' failed');
process.exit(failed ? 1 : 0);
