/* 可乐备忘 — 列表 / 回收站 / 设置页 */
(function () {
  'use strict';

  function $(id) { return document.getElementById(id); }
  function show(el) { el.classList.remove('hidden'); }
  function hide(el) { el.classList.add('hidden'); }
  function esc(s) {
    return (s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;')
      .replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }

  var listEl = $('note-list'), emptyEl = $('note-empty'),
    errEl = $('list-error'), okEl = $('list-ok'),
    folderLine = $('folder-line'), searchEl = $('search');
  var trashListEl = $('trash-list'), trashEmptyEl = $('trash-empty'),
    trashErrEl = $('trash-error');
  var searchTimer = null;

  function api(path, opts) {
    return fetch(path, opts).then(function (r) {
      if (r.status === 401) { location.href = '/login?next=' + encodeURIComponent(location.pathname); throw new Error('unauth'); }
      return r.json().catch(function () { return { ok: false, error: '服务器返回异常' }; });
    });
  }

  function flash(el, msg) {
    el.textContent = msg;
    show(el);
    setTimeout(function () { hide(el); }, 4000);
  }

  function loadNotes() {
    var q = searchEl.value.trim();
    var url = '/api/notes' + (q ? '?q=' + encodeURIComponent(q) : '');
    api(url).then(function (data) {
      if (data.error) {
        errEl.textContent = data.error;
        show(errEl);
      } else {
        hide(errEl);
      }
      folderLine.textContent = data.folder ? ('笔记文件夹：' + data.folder) : '';
      listEl.innerHTML = '';
      if (!data.notes || !data.notes.length) {
        show(emptyEl);
        return;
      }
      hide(emptyEl);
      data.notes.forEach(function (note) {
        var row = document.createElement('div');
        row.className = 'note';
        row.innerHTML =
          '<span class="pin">' + (note.pinned ? '📌' : '') + '</span>' +
          '<div class="body"><div class="title">' + esc(note.title) + '</div>' +
          (note.snippet ? '<div class="snippet">' + esc(note.snippet) + '</div>' : '') +
          '<div class="meta">' + esc(note.format.toUpperCase()) + ' · ' +
          esc(note.size_text) + ' · ' + esc(note.mtime) + '</div></div>' +
          '<div class="ops">' +
          '<button type="button" data-op="pin">' + (note.pinned ? '取消置顶' : '置顶') + '</button>' +
          '<button type="button" data-op="rename">改名</button>' +
          '<button type="button" data-op="del">删除</button>' +
          '</div>';
        row.querySelector('.body').addEventListener('click', function () {
          location.href = '/edit?id=' + note.id;
        });
        row.querySelector('[data-op="pin"]').addEventListener('click', function (e) {
          e.stopPropagation();
          api('/api/notes/' + note.id + '/pin', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ pinned: !note.pinned })
          }).then(function (d) {
            if (d.ok) loadNotes();
            else flash(errEl, d.error || '操作失败');
          });
        });
        row.querySelector('[data-op="rename"]').addEventListener('click', function (e) {
          e.stopPropagation();
          var name = prompt('新标题', note.title);
          if (name === null) return;
          api('/api/notes/' + note.id + '/rename', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ title: name })
          }).then(function (d) {
            if (d.ok) loadNotes();
            else flash(errEl, d.error || '改名失败');
          });
        });
        row.querySelector('[data-op="del"]').addEventListener('click', function (e) {
          e.stopPropagation();
          if (!confirm('把《' + note.title + '》移到回收站？可以恢复。')) return;
          api('/api/notes/' + note.id + '/delete', { method: 'POST' })
            .then(function (d) {
              if (d.ok) { loadNotes(); flash(okEl, '已移到回收站'); }
              else flash(errEl, d.error || '删除失败');
            });
        });
        listEl.appendChild(row);
      });
    }).catch(function (e) {
      if (e.message !== 'unauth') { errEl.textContent = '加载失败，请检查网络'; show(errEl); }
    });
  }

  function loadTrash() {
    api('/api/trash').then(function (data) {
      if (data.error) { trashErrEl.textContent = data.error; show(trashErrEl); }
      else hide(trashErrEl);
      trashListEl.innerHTML = '';
      if (!data.trash || !data.trash.length) { show(trashEmptyEl); return; }
      hide(trashEmptyEl);
      data.trash.forEach(function (item) {
        var row = document.createElement('div');
        row.className = 'note';
        row.innerHTML =
          '<div class="body"><div class="title">' + esc(item.title) + '</div>' +
          '<div class="meta">' + esc(item.format.toUpperCase()) + ' · ' +
          esc(item.size_text) + ' · 删于 ' + esc(item.deleted) + '</div></div>' +
          '<div class="ops"><button type="button" data-op="restore">恢复</button></div>';
        row.querySelector('[data-op="restore"]').addEventListener('click', function () {
          api('/api/trash/' + item.id + '/restore', { method: 'POST' })
            .then(function (d) {
              if (d.ok) { loadTrash(); loadNotes(); }
              else flash(trashErrEl, d.error || '恢复失败');
            });
        });
        trashListEl.appendChild(row);
      });
    });
  }

  function showView(name) {
    ['list', 'trash', 'settings'].forEach(function (v) {
      var el = $('view-' + v);
      if (v === name) show(el); else hide(el);
    });
    if (name === 'trash') loadTrash();
    if (name === 'settings') loadSettings();
    if (name === 'list') loadNotes();
  }

  // ---- 新建 / 导入 ----
  function createNote(fmt) {
    var title = prompt(fmt === 'md' ? '新 Markdown 笔记标题' : '新纯文本笔记标题', '');
    if (title === null) return;
    api('/api/notes', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ title: title, format: fmt })
    }).then(function (d) {
      if (d.ok) location.href = '/edit?id=' + d.id;
      else flash(errEl, d.error || '新建失败');
    });
  }
  $('btn-new-md').addEventListener('click', function () { createNote('md'); });
  $('btn-new-txt').addEventListener('click', function () { createNote('txt'); });
  $('btn-import').addEventListener('click', function () { $('import-file').click(); });
  $('import-file').addEventListener('change', function () {
    var file = this.files[0];
    if (!file) return;
    var fd = new FormData();
    fd.append('file', file);
    fetch('/api/import', { method: 'POST', body: fd })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (d.ok) { loadNotes(); flash(okEl, '已导入《' + d.title + '》'); }
        else flash(errEl, d.error || '导入失败');
      })
      .catch(function () { flash(errEl, '导入失败，请检查网络'); });
    this.value = '';
  });

  searchEl.addEventListener('input', function () {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(loadNotes, 300);
  });

  // ---- 回收站 ----
  $('btn-trash').addEventListener('click', function () { showView('trash'); });
  $('btn-trash-back').addEventListener('click', function () { showView('list'); });
  $('btn-trash-empty').addEventListener('click', function () {
    if (!confirm('清空回收站会彻底删除里面的全部笔记，找不回来。确定？')) return;
    api('/api/trash/empty', { method: 'POST' }).then(function (d) {
      if (d.ok) loadTrash(); else flash(trashErrEl, d.error || '清空失败');
    });
  });

  // ---- 设置 ----
  var browsePath = '';
  function loadSettings() {
    api('/api/settings').then(function (d) {
      $('notes-folder').value = d.notes_folder || '';
      $('save-as-folder').value = d.save_as_folder || '';
      var st = $('folder-status');
      if (d.error) st.textContent = '状态：' + d.error;
      else st.textContent = '状态：笔记文件夹可用（' + (d.notes_folder || d.default_folder) + '）';
    });
    api('/api/version').then(function (d) {
      $('version-line').textContent = '可乐备忘 ' + d.app + ' v' + d.version;
    });
  }
  $('btn-settings').addEventListener('click', function () { showView('settings'); });
  $('btn-settings-back').addEventListener('click', function () { showView('list'); });
  $('btn-save-folder').addEventListener('click', function () {
    api('/api/settings', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ notes_folder: $('notes-folder').value,
                             save_as_folder: $('save-as-folder').value })
    }).then(function (d) {
      if (d.ok) {
        flash($('settings-ok'), '已保存');
        loadSettings();
        loadNotes();
      } else flash($('settings-error'), d.error || '保存失败');
    });
  });
  $('btn-browse').addEventListener('click', function () {
    show($('browse-box'));
    hide($('browse-error'));
    // 从输入框里现有的笔记文件夹开始，空则从存储卷根目录开始。
    loadBrowse($('notes-folder').value.trim());
  });
  $('btn-browse-go').addEventListener('click', function () {
    var p = $('browse-goto').value.trim();
    if (!p) {
      var errBox = $('browse-error');
      errBox.textContent = '请输入完整路径，如 /vol1/1000/备忘';
      show(errBox);
      return;
    }
    loadBrowse(p);
  });
  $('browse-goto').addEventListener('keydown', function (e) {
    if (e.key === 'Enter') { e.preventDefault(); $('btn-browse-go').click(); }
  });
  $('btn-browse-up').addEventListener('click', function () {
    var parts = browsePath.split('/').filter(Boolean);
    parts.pop();
    loadBrowse(parts.length ? '/' + parts.join('/') : '');
  });
  $('btn-browse-use').addEventListener('click', function () {
    if (!browsePath) { flash($('settings-error'), '请先选一个文件夹'); return; }
    $('notes-folder').value = browsePath;
    hide($('browse-box'));
  });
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
  function updateBrowseButtons() {
    // 没进到任何文件夹时（存储卷列表），上级和“就用这个文件夹”都点不了。
    $('btn-browse-up').disabled = !browsePath;
    $('btn-browse-use').disabled = !browsePath;
  }
  function loadBrowse(path) {
    api('/api/browse?path=' + encodeURIComponent(path)).then(function (d) {
      if (!d.ok) {
        // 只当一行提示出现：列表保留上一次的内容，当前路径也不变。
        var errBox = $('browse-error');
        errBox.textContent = d.message || d.error || '打不开';
        show(errBox);
        updateBrowseButtons();
        return;
      }
      hide($('browse-error'));
      browsePath = d.path;
      $('browse-crumb').textContent = d.path ? ('当前：' + d.path) : '存储卷：';
      renderBrowseList($('browse-list'), d.entries, loadBrowse);
      updateBrowseButtons();
    });
  }
  $('btn-change-pw').addEventListener('click', function () {
    var current = $('pw-current').value;
    var newUser = $('pw-new-user').value.trim();
    var newPass = $('pw-new').value;
    if (!current || !newPass) {
      flash($('settings-error'), '请填写当前密码和新密码');
      return;
    }
    api('/api/change-password', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ current_password: current, new_username: newUser, new_password: newPass })
    }).then(function (d) {
      if (d.ok) {
        flash($('settings-ok'), '账号密码已修改');
        $('pw-current').value = '';
        $('pw-new-user').value = '';
        $('pw-new').value = '';
      } else flash($('settings-error'), d.error || '修改失败');
    });
  });
  $('btn-logout').addEventListener('click', function () {
    api('/api/logout', { method: 'POST' }).then(function () {
      location.href = '/login';
    });
  });

  loadNotes();
})();
