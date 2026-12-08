/* 可乐备忘 — 小型 Markdown 渲染器（自研，零依赖、零 CDN）。
 * 覆盖：标题、粗体、斜体、删除线、无序/有序列表（含嵌套）、链接、
 * 行内代码、代码块、引用、表格、分割线、段落。HTML 先转义再渲染，
 * 不执行原文里的任何标签与脚本。
 * 用法：renderMarkdown(text) -> HTML 字符串。
 * Node 下可 require（测试用），浏览器里挂在 window 上。
 */
(function (root) {
  'use strict';

  function escapeHtml(s) {
    return s.replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function inline(text) {
    // 行内代码先占位，避免里面的 * ` [ 被当成格式符号。
    var codes = [];
    text = text.replace(/`([^`\n]+)`/g, function (m, code) {
      codes.push(code);
      return '\u0000' + (codes.length - 1) + '\u0000';
    });
    text = escapeHtml(text);
    // 图片 ![alt](src)
    text = text.replace(/!\[([^\]]*)\]\(([^)\s]+)(?:\s+"[^"]*")?\)/g,
      function (m, alt, src) {
        return '<img alt="' + alt + '" src="' + src + '">';
      });
    // 链接 [text](href)
    text = text.replace(/\[([^\]]+)\]\(([^)\s]+)(?:\s+"[^"]*")?\)/g,
      function (m, label, href) {
        return '<a href="' + href + '" target="_blank" rel="noopener">' +
          label + '</a>';
      });
    // 粗斜体 ***text*** / ___text___
    text = text.replace(/(\*\*\*|___)([^*_\n]+?)\1/g,
      '<strong><em>$2</em></strong>');
    // 粗体 **text** / __text__
    text = text.replace(/(\*\*|__)([^*\n]+?)\1/g, '<strong>$2</strong>');
    // 斜体 *text* / _text_（单词中间的下划线不算）
    text = text.replace(/(^|[^*\w])\*([^*\n]+?)\*/g, '$1<em>$2</em>');
    text = text.replace(/(^|[^\w])_([^_\n]+?)_/g, '$1<em>$2</em>');
    // 删除线 ~~text~~
    text = text.replace(/~~([^~\n]+?)~~/g, '<del>$1</del>');
    // 行内代码还原
    text = text.replace(/\u0000(\d+)\u0000/g, function (m, i) {
      return '<code>' + escapeHtml(codes[+i]) + '</code>';
    });
    return text;
  }

  function splitRow(line) {
    var t = line.trim();
    if (t.charAt(0) === '|') t = t.slice(1);
    if (t.charAt(t.length - 1) === '|') t = t.slice(0, -1);
    return t.split('|').map(function (c) { return c.trim(); });
  }

  function isSep(line) {
    var t = line.trim();
    if (t.charAt(0) === '|') t = t.slice(1);
    if (t.charAt(t.length - 1) === '|') t = t.slice(0, -1);
    var cells = t.split('|').map(function (c) { return c.trim(); });
    if (!cells.length) return false;
    return cells.every(function (c) { return /^:?-+:?$/.test(c); });
  }

  function renderList(lines, start) {
    // lines[start] 是列表项；返回 {html, next}。
    // items 存 {text, sub}：sub 是已渲染好的嵌套列表 HTML，
    // 不能再过 inline()（否则 <ul> 会被转义成 &lt;ul&gt;）。
    var items = [];
    var i = start;
    var ordered = /^\s*\d+[.)]\s+/.test(lines[start]);
    var baseIndent = (lines[start].match(/^(\s*)/) || [''])[0].length;
    while (i < lines.length) {
      var line = lines[i];
      if (!line.trim()) break;
      var indent = (line.match(/^(\s*)/) || [''])[0].length;
      var m = ordered
        ? line.match(/^\s*\d+[.)]\s+(.*)$/)
        : line.match(/^\s*[-*+]\s+(.*)$/);
      if (!m) {
        // 续行：并进上一项（缩进比列表深才算续行）。
        if (items.length && indent > baseIndent) {
          items[items.length - 1].text += ' ' + line.trim();
          i++;
          continue;
        }
        break;
      }
      if (indent < baseIndent) break;
      if (indent > baseIndent) {
        // 嵌套列表：递归渲染后并进上一项。
        var sub = renderList(lines, i);
        if (items.length) items[items.length - 1].sub += sub.html;
        i = sub.next;
        continue;
      }
      items.push({ text: m[1], sub: '' });
      i++;
    }
    var tag = ordered ? 'ol' : 'ul';
    var html = '<' + tag + '>' + items.map(function (it) {
      return '<li>' + inline(it.text) + it.sub + '</li>';
    }).join('') + '</' + tag + '>';
    return { html: html, next: i };
  }

  function renderMarkdown(src) {
    var lines = (src || '').replace(/\r\n?/g, '\n').split('\n');
    var out = [];
    var i = 0;
    var inCode = false;
    var codeLang = '';
    var codeBuf = [];
    var para = [];

    function flushPara() {
      if (para.length) {
        out.push('<p>' + inline(para.join('\n')) + '</p>');
        para = [];
      }
    }

    while (i < lines.length) {
      var line = lines[i];
      var trimmed = line.trim();

      if (inCode) {
        if (/^```/.test(trimmed)) {
          out.push('<pre><code' +
            (codeLang ? ' class="language-' + escapeHtml(codeLang) + '"' : '') +
            '>' + escapeHtml(codeBuf.join('\n')) + '</code></pre>');
          inCode = false;
          codeBuf = [];
          codeLang = '';
        } else {
          codeBuf.push(line);
        }
        i++;
        continue;
      }

      var fence = trimmed.match(/^```(\S*)/);
      if (fence) {
        flushPara();
        inCode = true;
        codeLang = fence[1] || '';
        i++;
        continue;
      }

      if (!trimmed) {
        flushPara();
        i++;
        continue;
      }

      // 标题 # ~ ######
      var h = line.match(/^(#{1,6})\s+(.*)$/);
      if (h) {
        flushPara();
        out.push('<h' + h[1].length + '>' + inline(h[2].trim()) +
          '</h' + h[1].length + '>');
        i++;
        continue;
      }

      // 分割线
      if (/^([-*_])(\s*\1){2,}\s*$/.test(trimmed)) {
        flushPara();
        out.push('<hr>');
        i++;
        continue;
      }

      // 引用（连续的 > 行合成一个 blockquote）
      if (/^>\s?/.test(line)) {
        flushPara();
        var quote = [];
        while (i < lines.length && /^>\s?/.test(lines[i])) {
          quote.push(lines[i].replace(/^>\s?/, ''));
          i++;
        }
        out.push('<blockquote>' + renderMarkdown(quote.join('\n')) +
          '</blockquote>');
        continue;
      }

      // 表格：表头行 + 分隔行
      if (trimmed.charAt(0) === '|' &&
          i + 1 < lines.length && isSep(lines[i + 1])) {
        flushPara();
        var header = splitRow(line);
        var rows = [];
        i += 2;
        while (i < lines.length && lines[i].trim().charAt(0) === '|') {
          rows.push(splitRow(lines[i]));
          i++;
        }
        var html = '<table><thead><tr>' +
          header.map(function (c) { return '<th>' + inline(c) + '</th>'; }).join('') +
          '</tr></thead><tbody>' +
          rows.map(function (r) {
            return '<tr>' + r.map(function (c) {
              return '<td>' + inline(c) + '</td>';
            }).join('') + '</tr>';
          }).join('') + '</tbody></table>';
        out.push(html);
        continue;
      }

      // 列表
      if (/^\s*([-*+]|\d+[.)])\s+/.test(line)) {
        flushPara();
        var list = renderList(lines, i);
        out.push(list.html);
        i = list.next;
        continue;
      }

      // 普通段落行（连续行合成一段）
      para.push(line);
      i++;
    }

    if (inCode) {
      out.push('<pre><code>' + escapeHtml(codeBuf.join('\n')) +
        '</code></pre>');
    }
    flushPara();
    return out.join('\n');
  }

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = { renderMarkdown: renderMarkdown };
  }
  root.renderMarkdown = renderMarkdown;
})(typeof window !== 'undefined' ? window : globalThis);
