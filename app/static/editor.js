/* 可乐备忘 — 编辑页 */
(function () {
  'use strict';

  function $(id) { return document.getElementById(id); }
  function show(el) { el.classList.remove('hidden'); }
  function hide(el) { el.classList.add('hidden'); }

  var editor = $('editor'), preview = $('preview'),
    errEl = $('edit-error'), okEl = $('edit-ok'),
    metaEl = $('edit-meta'), titleEl = $('edit-title');
  var noteId = null, noteTitle = '', noteFormat = 'md', dirty = false;

  function qs(name) {
    var m = new RegExp('[?&]' + name + '=([^&]*)').exec(location.search);
    return m ? decodeURIComponent(m[1]) : '';
  }

  function flash(el, msg) {
    el.textContent = msg;
    show(el);
    setTimeout(function () { hide(el); }, 4000);
  }

  function api(path, opts) {
    return fetch(path, opts).then(function (r) {
      if (r.status === 401) { location.href = '/login?next=' + encodeURIComponent(location.pathname + location.search); throw new Error('unauth'); }
      return r.json().catch(function () { return { ok: false, error: '服务器返回异常' }; });
    });
  }

  function setMode(mode) {
    if (mode === 'preview') {
      preview.innerHTML = noteFormat === 'md'
        ? renderMarkdown(editor.value)
        : '<pre style="white-space:pre-wrap;word-break:break-word;font:inherit;">' +
          editor.value.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;') + '</pre>';
      hide(editor);
      show(preview);
      $('mode-preview').classList.add('on');
      $('mode-edit').classList.remove('on');
    } else {
      show(editor);
      hide(preview);
      $('mode-edit').classList.add('on');
      $('mode-preview').classList.remove('on');
      editor.focus();
    }
  }

  function save() {
    return api('/api/notes/' + noteId + '/save', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ content: editor.value })
    }).then(function (d) {
      if (d.ok) { dirty = false; flash(okEl, '已保存'); }
      else flash(errEl, d.error || '保存失败');
      return d.ok;
    });
  }

  noteId = qs('id');
  if (!noteId) { location.href = '/'; return; }

  api('/api/notes/' + noteId).then(function (d) {
    if (d.error || !d.content && d.title === undefined) {
      errEl.textContent = d.error || '打不开这条笔记';
      show(errEl);
      return;
    }
    noteTitle = d.title;
    noteFormat = d.format;
    titleEl.textContent = '📝 ' + noteTitle;
    metaEl.textContent = d.format.toUpperCase() + ' · 上次修改 ' + d.mtime +
      (d.pinned ? ' · 已置顶' : '');
    editor.value = d.content || '';
    if (noteFormat === 'txt') {
      $('mode-preview').textContent = '预览（纯文本）';
    }
  }).catch(function (e) {
    if (e.message !== 'unauth') { errEl.textContent = '加载失败，请检查网络'; show(errEl); }
  });

  editor.addEventListener('input', function () { dirty = true; });
  $('mode-edit').addEventListener('click', function () { setMode('edit'); });
  $('mode-preview').addEventListener('click', function () { setMode('preview'); });
  $('btn-save').addEventListener('click', save);
  $('btn-back').addEventListener('click', function () {
    if (dirty && !confirm('有未保存的修改，确定离开吗？')) return;
    location.href = '/';
  });
  $('btn-rename').addEventListener('click', function () {
    var name = prompt('新标题', noteTitle);
    if (name === null) return;
    api('/api/notes/' + noteId + '/rename', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ title: name })
    }).then(function (d) {
      if (d.ok) {
        noteId = d.id;
        history.replaceState(null, '', '/edit?id=' + d.id);
        noteTitle = name;
        titleEl.textContent = '📝 ' + name;
        flash(okEl, '已改名');
      } else flash(errEl, d.error || '改名失败');
    });
  });
  ['md', 'txt', 'docx', 'xlsx'].forEach(function (fmt) {
    $('btn-export-' + fmt).addEventListener('click', function () {
      if (dirty) {
        if (!confirm('有未保存的修改，先保存再导出？点“确定”保存后导出，点“取消”直接导出旧内容。')) {
          location.href = '/api/export/' + noteId + '?format=' + fmt;
          return;
        }
        save().then(function (ok) {
          if (ok) location.href = '/api/export/' + noteId + '?format=' + fmt;
        });
        return;
      }
      location.href = '/api/export/' + noteId + '?format=' + fmt;
    });
  });
  $('btn-delete').addEventListener('click', function () {
    if (!confirm('把《' + noteTitle + '》移到回收站？可以恢复。')) return;
    api('/api/notes/' + noteId + '/delete', { method: 'POST' })
      .then(function (d) {
        if (d.ok) location.href = '/';
        else flash(errEl, d.error || '删除失败');
      });
  });
  window.addEventListener('beforeunload', function (e) {
    if (dirty) { e.preventDefault(); e.returnValue = ''; }
  });
})();
