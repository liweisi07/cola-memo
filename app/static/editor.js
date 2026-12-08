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

  // ---- 另存为：自己选文件夹、改文件名，把正在编辑的内容另存一份 ----
  // saveAsTarget 是对话框里显示的目标文件夹（默认值三级：
  // 另存为默认文件夹 → 笔记文件夹 → 应用数据目录）。
  // saveAsFolder 是发给服务端的 folder：选中笔记文件夹本身就发 ''，
  // 选了别的就发真实路径。
  var saveAsFolder = '', saveAsBrowsePath = '', saveAsTarget = '';
  function openSaveAs() {
    hide($('saveas-browse-box'));
    api('/api/settings').then(function (d) {
      var notesDir = d.notes_folder || d.default_folder || '';
      saveAsTarget = d.save_as_folder || notesDir;
      saveAsFolder = (saveAsTarget === notesDir) ? '' : saveAsTarget;
      $('saveas-folder').textContent = saveAsTarget;
      $('saveas-name').value = noteTitle + ' (副本).' + noteFormat;
      show($('saveas-box'));
      $('saveas-name').focus();
      $('saveas-name').select();
    }).catch(function (e) {
      if (e.message !== 'unauth') flash(errEl, '打不开另存为，请检查网络');
    });
  }
  function doSaveAs(overwrite) {
    var name = $('saveas-name').value;
    return api('/api/notes/' + noteId + '/save-as', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ folder: saveAsFolder, name: name,
                             content: editor.value, overwrite: overwrite })
    }).then(function (d) {
      if (d.ok) {
        hide($('saveas-box'));
        if (d.in_library && d.id) {
          // 副本在笔记文件夹里：切过去继续编辑副本。
          var base = (d.path || '').split('/').pop();
          var stem = base.replace(/\.(md|txt)$/i, '');
          var fmt = (/\.txt$/i.test(base)) ? 'txt' : 'md';
          noteId = d.id;
          history.replaceState(null, '', '/edit?id=' + d.id);
          noteTitle = stem;
          noteFormat = fmt;
          titleEl.textContent = '📝 ' + stem;
          metaEl.textContent = fmt.toUpperCase() + ' · 上次修改 刚刚';
          $('mode-preview').textContent =
            fmt === 'txt' ? '预览（纯文本）' : '预览';
          dirty = false;
          flash(okEl, '已另存为《' + stem + '》，正在编辑副本');
        } else {
          // 存到别处：留在原笔记继续编，原文件没动过。
          flash(okEl, '已另存为 ' + d.path);
        }
        return true;
      }
      if (d.exists) {
        if (confirm('文件已存在，覆盖？')) return doSaveAs(true);
        return false;
      }
      flash(errEl, d.error || '另存为失败');
      return false;
    });
  }
  function renderBrowseList(ul, entries, onOpen) {
    ul.innerHTML = '';
    entries.forEach(function (e) {
      var li = document.createElement('li');
      li.className = 'browse-row';
      var name = document.createElement('span');
      name.textContent = '📁 ' + e.name;
      var arrow = document.createElement('span');
      arrow.className = 'arrow';
      arrow.textContent = '›';
      li.appendChild(name);
      li.appendChild(arrow);
      li.addEventListener('click', function () { onOpen(e.path); });
      ul.appendChild(li);
    });
    if (!entries.length) {
      var li = document.createElement('li');
      li.className = 'empty-row';
      li.textContent = '这个文件夹是空的';
      ul.appendChild(li);
    }
  }
  function updateSaveAsBrowseButtons() {
    // 没进到任何文件夹时（存储卷列表），上级和“就用这个文件夹”都点不了。
    $('btn-saveas-browse-up').disabled = !saveAsBrowsePath;
    $('btn-saveas-browse-use').disabled = !saveAsBrowsePath;
  }
  function loadSaveAsBrowse(path) {
    api('/api/browse?path=' + encodeURIComponent(path)).then(function (d) {
      if (!d.ok) {
        // 只当一行提示出现：列表保留上一次的内容，当前路径也不变。
        var errBox = $('saveas-browse-error');
        errBox.textContent = d.message || d.error || '打不开';
        show(errBox);
        updateSaveAsBrowseButtons();
        return;
      }
      hide($('saveas-browse-error'));
      saveAsBrowsePath = d.path;
      $('saveas-browse-crumb').textContent =
        d.path ? ('当前：' + d.path) : '存储卷：';
      renderBrowseList($('saveas-browse-list'), d.entries, loadSaveAsBrowse);
      updateSaveAsBrowseButtons();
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
  $('btn-save-as').addEventListener('click', openSaveAs);
  $('btn-saveas-cancel').addEventListener('click', function () {
    hide($('saveas-box'));
  });
  $('btn-saveas-confirm').addEventListener('click', function () {
    doSaveAs(false);
  });
  $('btn-saveas-browse').addEventListener('click', function () {
    show($('saveas-browse-box'));
    hide($('saveas-browse-error'));
    // 从当前目标文件夹开始（那一层应用自己能列出），不用从卷根目录重走。
    loadSaveAsBrowse(saveAsFolder || saveAsTarget);
  });
  $('btn-saveas-browse-go').addEventListener('click', function () {
    var p = $('saveas-browse-goto').value.trim();
    if (!p) {
      var errBox = $('saveas-browse-error');
      errBox.textContent = '请输入完整路径，如 /vol1/1000/备忘';
      show(errBox);
      return;
    }
    loadSaveAsBrowse(p);
  });
  $('saveas-browse-goto').addEventListener('keydown', function (e) {
    if (e.key === 'Enter') { e.preventDefault(); $('btn-saveas-browse-go').click(); }
  });
  $('btn-saveas-browse-up').addEventListener('click', function () {
    var parts = saveAsBrowsePath.split('/').filter(Boolean);
    parts.pop();
    loadSaveAsBrowse(parts.length ? '/' + parts.join('/') : '');
  });
  $('btn-saveas-browse-use').addEventListener('click', function () {
    if (!saveAsBrowsePath) { flash(errEl, '请先选一个文件夹'); return; }
    saveAsFolder = saveAsBrowsePath;
    $('saveas-folder').textContent = saveAsBrowsePath;
    hide($('saveas-browse-box'));
  });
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
