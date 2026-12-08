#!/usr/bin/env python3
"""Tests for cola-memo (stdlib unittest only).

Covers: docx export -> import round-trip (text identical), xlsx
export -> import round-trip (table identical), Markdown table
parse/render, /vol* path validation (traversal / off-volume /
symlink escape rejected), browse permission messages (volume root /
@appdata / ordinary folder, error code stays "permission"), login
auth, notes CRUD + trash, save-as
(in/out of library, folder & filename validation, exists/overwrite,
content param wins over disk), multipart upload parsing, and a live
HTTP smoke test (login -> create -> save -> export docx -> import ->
delete -> restore -> logout).

Run: python3 tests/run_tests.py  (or: python3 -m unittest discover -s tests)
"""

import importlib
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
import zipfile
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app"))

VOL = "/vol99"


def _load_app(data_dir):
    """(Re)import app with COLA_DATA_DIR pointed at data_dir."""
    os.environ["COLA_DATA_DIR"] = data_dir
    import app as app_module
    importlib.reload(app_module)
    return app_module


class DocxRoundTripTest(unittest.TestCase):
    def setUp(self):
        self.app = _load_app(tempfile.mkdtemp(prefix="cola-test-"))

    def tearDown(self):
        shutil.rmtree(os.environ["COLA_DATA_DIR"], ignore_errors=True)

    def _roundtrip(self, text):
        blob = self.app.text_to_docx(text)
        # Minimal valid .docx: the required parts must exist.
        with zipfile.ZipFile(io.BytesIO(blob)) as zf:
            names = zf.namelist()
            for required in ("[Content_Types].xml", "_rels/.rels",
                             "word/document.xml", "docProps/core.xml",
                             "docProps/app.xml"):
                self.assertIn(required, names)
        return self.app.docx_to_text(blob)

    def test_plain_text_identical(self):
        text = "第一行\n第二行\n\n第四行\n"
        self.assertEqual(self._roundtrip(text), text)

    def test_empty_text(self):
        self.assertEqual(self._roundtrip(""), "")

    def test_no_trailing_newline(self):
        self.assertEqual(self._roundtrip("abc"), "abc")

    def test_chinese_and_xml_chars(self):
        text = "a & b <c> \"引号\"\n中文标点，。！？\n# 标题样文字"
        self.assertEqual(self._roundtrip(text), text)

    def test_markdown_table_lines_survive(self):
        text = ("| 名称 | 数量 |\n| --- | --- |\n"
                "| 苹果 | 3 |\n| 香蕉 | 5 |\n")
        self.assertEqual(self._roundtrip(text), text)

    def test_docx_import_rejects_bad_files(self):
        with self.assertRaises(ValueError):
            self.app.docx_to_text(b"not a zip file")
        with self.assertRaises(ValueError):
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as zf:
                zf.writestr("word/other.xml", "<x/>")
            self.app.docx_to_text(buf.getvalue())

    def test_docx_import_table_to_md_table(self):
        # Hand-built .docx with a real <w:tbl>: import turns it into
        # a Markdown table.
        w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
        document = (
            '<?xml version="1.0"?><w:document xmlns:w="%s"><w:body>'
            '<w:p><w:r><w:t>购物清单</w:t></w:r></w:p>'
            '<w:tbl><w:tr><w:tc><w:p><w:r><w:t>名称</w:t></w:r></w:p></w:tc>'
            '<w:tc><w:p><w:r><w:t>数量</w:t></w:r></w:p></w:tc></w:tr>'
            '<w:tr><w:tc><w:p><w:r><w:t>苹果</w:t></w:r></w:p></w:tc>'
            '<w:tc><w:p><w:r><w:t>3</w:t></w:r></w:p></w:tc></w:tr>'
            '</w:tbl></w:body></w:document>' % w)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("word/document.xml", document)
        text = self.app.docx_to_text(buf.getvalue())
        self.assertIn("购物清单", text)
        self.assertEqual(self.app.parse_md_table(text),
                         [["名称", "数量"], ["苹果", "3"]])


class XlsxRoundTripTest(unittest.TestCase):
    def setUp(self):
        self.app = _load_app(tempfile.mkdtemp(prefix="cola-test-"))

    def tearDown(self):
        shutil.rmtree(os.environ["COLA_DATA_DIR"], ignore_errors=True)

    def _roundtrip(self, text):
        blob = self.app.text_to_xlsx(text)
        with zipfile.ZipFile(io.BytesIO(blob)) as zf:
            names = zf.namelist()
            for required in ("[Content_Types].xml", "_rels/.rels",
                             "xl/workbook.xml",
                             "xl/_rels/workbook.xml.rels",
                             "xl/worksheets/sheet1.xml",
                             "xl/sharedStrings.xml", "xl/styles.xml"):
                self.assertIn(required, names)
        return self.app.xlsx_to_md(blob)

    def test_table_roundtrip_identical(self):
        text = ("| 名称 | 数量 | 单价 |\n| --- | --- | --- |\n"
                "| 苹果 | 3 | 5.5 |\n| 香蕉 | 5 | 2 |\n")
        back = self._roundtrip(text)
        self.assertEqual(self.app.parse_md_table(back),
                         self.app.parse_md_table(text))
        self.assertEqual(back, self.app.rows_to_md_table(
            self.app.parse_md_table(text)))

    def test_table_with_chinese_and_empty_cells(self):
        text = "| A | B |\n| --- | --- |\n| 中文 | |\n|  | x |\n"
        back = self._roundtrip(text)
        self.assertEqual(self.app.parse_md_table(back),
                         [["A", "B"], ["中文", ""], ["", "x"]])

    def test_plain_text_becomes_single_column_table(self):
        # Documented behaviour: non-table text exports as one row per
        # line in column A, and imports back as a one-column table.
        text = "第一行\n第二行\n第三行"
        back = self._roundtrip(text)
        self.assertEqual(self.app.parse_md_table(back),
                         [["第一行"], ["第二行"], ["第三行"]])

    def test_xlsx_import_variants(self):
        # Hand-built .xlsx: shared string + number + bool + inline
        # string cells, sparse columns.
        xl = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
        shared = ('<?xml version="1.0"?><sst xmlns="%s" count="2" '
                  'uniqueCount="2"><si><t>名称</t></si>'
                  '<si><t>苹果</t></si></sst>' % xl)
        sheet = ('<?xml version="1.0"?><worksheet xmlns="%s"><sheetData>'
                 '<row r="1"><c r="A1" t="s"><v>0</v></c>'
                 '<c r="B1" t="s"><v>1</v></c>'
                 '<c r="C1"><v>42</v></c></row>'
                 '<row r="2"><c r="A2" t="inlineStr"><is><t>行二</t></is></c>'
                 '<c r="C2" t="b"><v>1</v></c></row>'
                 '</sheetData></worksheet>' % xl)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("xl/sharedStrings.xml", shared)
            zf.writestr("xl/worksheets/sheet1.xml", sheet)
        text = self.app.xlsx_to_md(buf.getvalue())
        self.assertEqual(self.app.parse_md_table(text),
                         [["名称", "苹果", "42"], ["行二", "", "TRUE"]])

    def test_xlsx_import_rejects_bad_files(self):
        with self.assertRaises(ValueError):
            self.app.xlsx_to_md(b"not a zip file")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("xl/worksheets/sheet1.xml",
                        "<worksheet xmlns=\"http://schemas.openxmlformats."
                        "org/spreadsheetml/2006/main\"><sheetData/>"
                        "</worksheet>")
        with self.assertRaises(ValueError):
            self.app.xlsx_to_md(buf.getvalue())


class MdTableTest(unittest.TestCase):
    def setUp(self):
        self.app = _load_app(tempfile.mkdtemp(prefix="cola-test-"))

    def tearDown(self):
        shutil.rmtree(os.environ["COLA_DATA_DIR"], ignore_errors=True)

    def test_parse_and_render(self):
        rows = [["名称", "数量"], ["苹果", "3"]]
        text = self.app.rows_to_md_table(rows)
        self.assertEqual(self.app.parse_md_table(text), rows)

    def test_parse_rejects_non_table(self):
        self.assertIsNone(self.app.parse_md_table("just text\nmore"))
        self.assertIsNone(self.app.parse_md_table("| a | b |\nno sep"))


class PathValidationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.makedirs(VOL + "/1000/备忘", exist_ok=True)
        os.makedirs(VOL + "/1000/子目录", exist_ok=True)
        os.makedirs(VOL + "/@appdata/cola-memo/notes", exist_ok=True)
        try:
            os.symlink("/tmp", VOL + "/1000/link-out")
        except FileExistsError:
            pass
        try:
            os.symlink(VOL + "/1000/备忘", VOL + "/1000/link-in")
        except FileExistsError:
            pass
        cls.app = _load_app(tempfile.mkdtemp(prefix="cola-test-"))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(VOL, ignore_errors=True)
        shutil.rmtree(os.environ["COLA_DATA_DIR"], ignore_errors=True)

    def test_empty_means_default(self):
        self.assertEqual(self.app.validate_notes_folder(""), ("", ""))

    def test_valid_volume_dir(self):
        canonical, err = self.app.validate_notes_folder(VOL + "/1000/备忘")
        self.assertEqual(err, "")
        self.assertEqual(canonical, VOL + "/1000/备忘")

    def test_volume_root_itself(self):
        canonical, err = self.app.validate_notes_folder(VOL)
        self.assertEqual(err, "")
        self.assertEqual(canonical, VOL)

    def test_dotdot_inside_volume_ok(self):
        canonical, err = self.app.validate_notes_folder(
            VOL + "/1000/子目录/../备忘")
        self.assertEqual(err, "")
        self.assertEqual(canonical, VOL + "/1000/备忘")

    def test_dotdot_escape_rejected(self):
        _c, err = self.app.validate_notes_folder(VOL + "/1000/../../etc")
        self.assertNotEqual(err, "")

    def test_off_volume_rejected(self):
        for bad in ("/tmp", "/etc", "/volume-fake/x", "/vol1x/1000",
                    "/home/hatch"):
            _c, err = self.app.validate_notes_folder(bad)
            self.assertNotEqual(err, "", bad)

    def test_relative_rejected(self):
        _c, err = self.app.validate_notes_folder("vol1/1000/备忘")
        self.assertNotEqual(err, "")

    def test_nonexistent_rejected(self):
        _c, err = self.app.validate_notes_folder(VOL + "/1000/不存在")
        self.assertNotEqual(err, "")

    def test_symlink_out_rejected(self):
        _c, err = self.app.validate_notes_folder(VOL + "/1000/link-out")
        self.assertNotEqual(err, "")

    def test_symlink_in_ok(self):
        canonical, err = self.app.validate_notes_folder(VOL + "/1000/link-in")
        self.assertEqual(err, "")
        self.assertEqual(canonical, VOL + "/1000/备忘")

    def test_browse_lists_volumes(self):
        result = self.app.browse_dirs("")
        self.assertTrue(result["ok"])
        self.assertIn(VOL, [e["path"] for e in result["entries"]])

    def test_browse_skips_off_volume_symlink(self):
        result = self.app.browse_dirs(VOL + "/1000")
        self.assertTrue(result["ok"])
        names = [e["name"] for e in result["entries"]]
        self.assertIn("备忘", names)
        self.assertIn("link-in", names)
        self.assertNotIn("link-out", names)

    def test_browse_can_select(self):
        result = self.app.browse_dirs(VOL + "/1000/备忘")
        self.assertTrue(result["ok"])
        self.assertTrue(result["can_select"])

    def _browse_with_scandir_denied(self, path):
        """browse_dirs with os.scandir mocked to raise PermissionError
        for exactly path (real scandir elsewhere). 沙箱是 root 跑，
        chmod 000 拦不住 root，所以用 mock，不用真改权限。"""
        real_scandir = os.scandir

        def fake_scandir(p):
            if os.path.realpath(p) == os.path.realpath(path):
                raise PermissionError("mocked deny: %s" % p)
            return real_scandir(p)

        with mock.patch.object(self.app.os, "scandir",
                               side_effect=fake_scandir):
            return self.app.browse_dirs(path)

    def test_browse_permission_volume_root_message(self):
        # 卷根目录本身：应用没有列出卷内容的权限，只能输完整路径进出。
        result = self._browse_with_scandir_denied(VOL)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "permission")
        self.assertIn("存储卷打不开列表", result["message"])
        self.assertIn(VOL, result["message"])
        self.assertIn("完整路径", result["message"])

    def test_browse_permission_appdata_message(self):
        result = self._browse_with_scandir_denied(VOL + "/@appdata")
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "permission")
        self.assertIn("@appdata", result["message"])
        self.assertIn("完整路径", result["message"])
        self.assertNotIn("存储卷打不开列表", result["message"])

    def test_browse_permission_appdata_deep_message(self):
        result = self._browse_with_scandir_denied(
            VOL + "/@appdata/cola-memo")
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "permission")
        self.assertIn("@appdata", result["message"])

    def test_browse_permission_other_folder_message(self):
        result = self._browse_with_scandir_denied(VOL + "/1000/备忘")
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "permission")
        self.assertIn("读取权限", result["message"])
        self.assertNotIn("@appdata", result["message"])
        self.assertNotIn("存储卷打不开列表", result["message"])


class AuthTest(unittest.TestCase):
    def setUp(self):
        self.app = _load_app(tempfile.mkdtemp(prefix="cola-test-"))

    def tearDown(self):
        shutil.rmtree(os.environ["COLA_DATA_DIR"], ignore_errors=True)

    def test_default_admin(self):
        self.assertTrue(self.app.verify_login("admin", "admin"))
        self.assertFalse(self.app.verify_login("admin", "wrong"))
        self.assertFalse(self.app.verify_login("root", "admin"))
        self.assertFalse(self.app.verify_login("", ""))

    def test_change_password(self):
        self.app.set_auth("cola", "newpass123")
        self.assertTrue(self.app.verify_login("cola", "newpass123"))
        self.assertFalse(self.app.verify_login("admin", "admin"))
        # Passwords are salted hashes, never plaintext in config.
        with open(os.path.join(os.environ["COLA_DATA_DIR"],
                               "config.json"), encoding="utf-8") as fh:
            raw = fh.read()
        self.assertNotIn("newpass123", raw)
        self.assertIn("password_hash", raw)

    def test_session_lifecycle(self):
        token = self.app.create_session("admin")
        self.assertEqual(self.app.validate_session(token), "admin")
        self.assertIsNone(self.app.validate_session("nope"))
        self.app.destroy_session(token)
        self.assertIsNone(self.app.validate_session(token))

    def test_expired_session(self):
        token = self.app.create_session("admin")
        with self.app._sessions_lock:
            self.app._sessions[token]["expires"] = 1
        self.assertIsNone(self.app.validate_session(token))

    def test_password_change_kills_other_sessions(self):
        keep = self.app.create_session("admin")
        other = self.app.create_session("admin")
        self.app.destroy_other_sessions(keep)
        self.assertEqual(self.app.validate_session(keep), "admin")
        self.assertIsNone(self.app.validate_session(other))


class NotesCrudTest(unittest.TestCase):
    def setUp(self):
        self.data_dir = tempfile.mkdtemp(prefix="cola-test-")
        self.app = _load_app(self.data_dir)

    def tearDown(self):
        shutil.rmtree(self.data_dir, ignore_errors=True)

    def test_create_list_save(self):
        note_id, err = self.app.create_note("购物清单", "md")
        self.assertEqual(err, "")
        self.assertRegex(note_id, r"^[0-9a-f]{16}$")
        notes, err = self.app.list_notes()
        self.assertEqual(err, "")
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0]["title"], "购物清单")
        self.assertEqual(notes[0]["format"], "md")
        self.assertEqual(self.app.save_note_content(
            note_id, "# 购物清单\n\n- 苹果\n"), "")
        full, title, fmt = self.app.find_note(note_id)
        self.assertEqual(title, "购物清单")
        with open(full, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "# 购物清单\n\n- 苹果\n")

    def test_duplicate_titles_get_numbered(self):
        id1, _ = self.app.create_note("同名", "md")
        id2, _ = self.app.create_note("同名", "md")
        self.assertNotEqual(id1, id2)
        notes, _ = self.app.list_notes()
        self.assertEqual({n["title"] for n in notes},
                         {"同名", "同名 (2)"})

    def test_rename(self):
        note_id, _ = self.app.create_note("旧名字", "txt")
        new_id, err = self.app.rename_note(note_id, "新名字")
        self.assertEqual(err, "")
        self.assertNotEqual(new_id, note_id)
        notes, _ = self.app.list_notes()
        self.assertEqual([n["title"] for n in notes], ["新名字"])
        self.assertIsNone(self.app.find_note(note_id)[0])

    def test_pin_sorts_first(self):
        id1, _ = self.app.create_note("后建的", "md")
        id2, _ = self.app.create_note("先建的", "md")
        self.app.set_pinned(id2, True)
        notes, _ = self.app.list_notes()
        self.assertEqual(notes[0]["id"], id2)
        self.assertTrue(notes[0]["pinned"])
        self.app.set_pinned(id2, False)
        notes, _ = self.app.list_notes()
        self.assertFalse(notes[0]["pinned"])

    def test_search_title_and_content(self):
        id1, _ = self.app.create_note("买菜", "md")
        self.app.save_note_content(id1, "买苹果和香蕉")
        self.app.create_note("开会记录", "md")
        notes, _ = self.app.list_notes("苹果")
        self.assertEqual([n["title"] for n in notes], ["买菜"])
        notes, _ = self.app.list_notes("开会")
        self.assertEqual([n["title"] for n in notes], ["开会记录"])
        notes, _ = self.app.list_notes("不存在")
        self.assertEqual(notes, [])

    def test_delete_restore_empty_trash(self):
        note_id, _ = self.app.create_note("删我", "md")
        trash_id, err = self.app.delete_note(note_id)
        self.assertEqual(err, "")
        notes, _ = self.app.list_notes()
        self.assertEqual(notes, [])
        trash, _ = self.app.list_trash()
        self.assertEqual(len(trash), 1)
        self.assertEqual(trash[0]["title"], "删我")
        # The file really moved into .trash/, not deleted.
        trash_dir = os.path.join(self.data_dir, "notes", ".trash")
        self.assertEqual(len(os.listdir(trash_dir)), 1)
        new_id, err = self.app.restore_note(trash_id)
        self.assertEqual(err, "")
        notes, _ = self.app.list_notes()
        self.assertEqual([n["title"] for n in notes], ["删我"])
        trash, _ = self.app.list_trash()
        self.assertEqual(trash, [])
        # Delete again, then empty the trash for real.
        trash_id, _ = self.app.delete_note(new_id)
        self.assertEqual(self.app.empty_trash(), "")
        trash, _ = self.app.list_trash()
        self.assertEqual(trash, [])
        self.assertFalse(os.path.exists(trash_dir))

    def test_bad_title_sanitized(self):
        note_id, err = self.app.create_note("a/b:c*d?  ", "md")
        self.assertEqual(err, "")
        notes, _ = self.app.list_notes()
        self.assertEqual(notes[0]["title"], "abcd")

    def test_import_errors(self):
        with self.assertRaises(ValueError):
            self.app.import_file_bytes("x.pdf", b"%PDF")
        with self.assertRaises(ValueError):
            self.app.import_file_bytes("x.docx", b"not a zip")
        with self.assertRaises(ValueError):
            self.app.import_file_bytes("x.xlsx", b"not a zip")

    def test_import_md_txt(self):
        title, content, fmt = self.app.import_file_bytes(
            "hello.md", "# 你好\n世界\n".encode("utf-8"))
        self.assertEqual((title, content, fmt),
                         ("hello", "# 你好\n世界\n", "md"))
        title, content, fmt = self.app.import_file_bytes(
            "note.txt", "纯文本".encode("utf-8"))
        self.assertEqual(fmt, "txt")

    def test_multipart_parse(self):
        boundary = b"----test1234"
        body = (b"--" + boundary + b"\r\n"
                b'Content-Disposition: form-data; name="file"; '
                b'filename="a.md"\r\n'
                b"Content-Type: text/markdown\r\n\r\n"
                b"# hi\r\n"
                b"--" + boundary + b"--\r\n")
        parts = self.app.parse_multipart(body, boundary)
        self.assertEqual(len(parts), 1)
        self.assertEqual(parts[0][0], "file")
        self.assertEqual(parts[0][1], "a.md")
        self.assertEqual(parts[0][2], b"# hi")
        with self.assertRaises(ValueError):
            self.app.parse_multipart(b"garbage", boundary)


class SaveAsTest(unittest.TestCase):
    """save_note_as: copy a note to a chosen /vol* folder.

    Each test gets fresh library/other/sub folders under the fake
    /vol99 volume, so files from one test can never collide with
    another test's "already exists" checks.
    """

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(VOL, ignore_errors=True)

    def setUp(self):
        import uuid
        tag = uuid.uuid4().hex[:8]
        self.lib = VOL + "/1000/备忘-" + tag
        self.other = VOL + "/1000/其他-" + tag
        self.sub = VOL + "/1000/子文件夹-" + tag
        for d in (self.lib, self.other, self.sub):
            os.makedirs(d, exist_ok=True)
        self.data_dir = tempfile.mkdtemp(prefix="cola-test-")
        self.app = _load_app(self.data_dir)
        with self.app._config_lock:
            self.app._config["notes_folder"] = self.lib
        note_id, err = self.app.create_note("原笔记", "md")
        self.assertEqual(err, "")
        self.note_id = note_id
        self.assertEqual(self.app.save_note_content(
            note_id, "# 原笔记\n磁盘上的内容\n"), "")

    def tearDown(self):
        shutil.rmtree(self.data_dir, ignore_errors=True)
        for d in (self.lib, self.other, self.sub):
            shutil.rmtree(d, ignore_errors=True)

    def test_save_as_in_library(self):
        result, err, exists = self.app.save_note_as(
            self.note_id, self.lib, "原笔记 (副本).md", None, False)
        self.assertEqual(err, "")
        self.assertFalse(exists)
        self.assertTrue(result["in_library"])
        self.assertEqual(result["id"],
                         self.app.note_id_for("原笔记 (副本).md"))
        self.assertEqual(result["path"],
                         self.lib + "/原笔记 (副本).md")
        with open(result["path"], encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "# 原笔记\n磁盘上的内容\n")
        notes, _ = self.app.list_notes()
        self.assertEqual({n["title"] for n in notes},
                         {"原笔记", "原笔记 (副本)"})

    def test_save_as_outside_library(self):
        result, err, exists = self.app.save_note_as(
            self.note_id, self.other, "副本.md", "编辑器里的新内容\n",
            False)
        self.assertEqual(err, "")
        self.assertFalse(exists)
        self.assertFalse(result["in_library"])
        self.assertIsNone(result["id"])
        self.assertEqual(result["path"], self.other + "/副本.md")
        with open(result["path"], encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "编辑器里的新内容\n")
        # The copy outside the library does not show in the list,
        # and the original note is untouched.
        notes, _ = self.app.list_notes()
        self.assertEqual([n["title"] for n in notes], ["原笔记"])
        full, _t, _f = self.app.find_note(self.note_id)
        with open(full, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "# 原笔记\n磁盘上的内容\n")

    def test_save_as_to_subfolder_not_listed(self):
        result, err, _exists = self.app.save_note_as(
            self.note_id, self.sub, "副本.md", None, False)
        self.assertEqual(err, "")
        self.assertTrue(result["in_library"] is False)
        notes, _ = self.app.list_notes()
        self.assertEqual([n["title"] for n in notes], ["原笔记"])

    def test_empty_folder_means_library(self):
        result, err, _exists = self.app.save_note_as(
            self.note_id, "", "副本.md", None, False)
        self.assertEqual(err, "")
        self.assertTrue(result["in_library"])
        self.assertEqual(result["path"], self.lib + "/副本.md")

    def test_folder_traversal_and_off_volume_rejected(self):
        for bad in (VOL + "/1000/../../etc", "/tmp", "/etc",
                    VOL + "/1000/不存在"):
            _r, err, exists = self.app.save_note_as(
                self.note_id, bad, "副本.md", None, False)
            self.assertNotEqual(err, "", bad)
            self.assertFalse(exists)

    def test_bad_filename_rejected(self):
        for bad in ("a/b.md", "a\\b.md", "   ", "***", "x.docx",
                    "x.pdf"):
            _r, err, exists = self.app.save_note_as(
                self.note_id, self.other, bad, None, False)
            self.assertNotEqual(err, "", repr(bad))
            self.assertFalse(exists)

    def test_bad_chars_stripped(self):
        result, err, _exists = self.app.save_note_as(
            self.note_id, self.other, "a:b*c?.md", None, False)
        self.assertEqual(err, "")
        self.assertEqual(result["path"], self.other + "/abc.md")

    def test_no_suffix_gets_source_suffix(self):
        result, err, _exists = self.app.save_note_as(
            self.note_id, self.other, "无后缀副本", None, False)
        self.assertEqual(err, "")
        self.assertEqual(result["path"], self.other + "/无后缀副本.md")
        txt_id, _ = self.app.create_note("纯文本", "txt")
        result, err, _exists = self.app.save_note_as(
            txt_id, self.other, "文本副本", None, False)
        self.assertEqual(err, "")
        self.assertEqual(result["path"], self.other + "/文本副本.txt")

    def test_exists_without_overwrite_then_overwrite(self):
        _r, err, exists = self.app.save_note_as(
            self.note_id, self.other, "副本.md", "第一版\n", False)
        self.assertEqual(err, "")
        self.assertFalse(exists)
        result, err, exists = self.app.save_note_as(
            self.note_id, self.other, "副本.md", "第二版\n", False)
        self.assertEqual(err, "文件已存在")
        self.assertTrue(exists)
        self.assertIsNone(result)
        with open(self.other + "/副本.md", encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "第一版\n")
        result, err, exists = self.app.save_note_as(
            self.note_id, self.other, "副本.md", "第二版\n", True)
        self.assertEqual(err, "")
        self.assertFalse(exists)
        with open(self.other + "/副本.md", encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "第二版\n")

    def test_content_param_wins_over_disk(self):
        result, err, _exists = self.app.save_note_as(
            self.note_id, self.other, "副本.md", "编辑器新内容\n", False)
        self.assertEqual(err, "")
        with open(result["path"], encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "编辑器新内容\n")

    def test_unknown_note(self):
        _r, err, exists = self.app.save_note_as(
            "0" * 16, self.other, "副本.md", None, False)
        self.assertNotEqual(err, "")
        self.assertFalse(exists)


class ServerSmokeTest(unittest.TestCase):
    """Live HTTP test: login -> create -> save -> export docx ->
    import it back -> delete -> restore -> logout."""

    def setUp(self):
        self.data_dir = tempfile.mkdtemp(prefix="cola-test-")
        self.app = _load_app(self.data_dir)
        from http.server import ThreadingHTTPServer
        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), self.app.Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(
            target=self.server.serve_forever, daemon=True)
        self.thread.start()
        import http.cookiejar
        import urllib.request
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar))

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        shutil.rmtree(self.data_dir, ignore_errors=True)

    def _req(self, method, path, data=None, headers=None):
        import urllib.request
        import urllib.error
        req = urllib.request.Request(
            "http://127.0.0.1:%d%s" % (self.port, path),
            data=data, method=method,
            headers=headers or {})
        try:
            with self.opener.open(req) as resp:
                return resp.status, resp.read(), resp.headers
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read(), exc.headers

    def _json(self, method, path, obj=None):
        data = None
        headers = {}
        if obj is not None:
            data = json.dumps(obj).encode("utf-8")
            headers["Content-Type"] = "application/json"
        status, body, _h = self._req(method, path, data, headers)
        return status, json.loads(body.decode("utf-8"))

    def _raw_get(self, path):
        """GET without following redirects (urllib would follow them)."""
        import http.client
        conn = http.client.HTTPConnection("127.0.0.1", self.port,
                                          timeout=10)
        conn.request("GET", path)
        resp = conn.getresponse()
        body = resp.read()
        headers = dict(resp.getheaders())
        conn.close()
        return resp.status, body, headers

    def test_full_flow(self):
        # No session yet: / redirects to login, API returns 401.
        status, _b, headers = self._raw_get("/")
        self.assertEqual(status, 302)
        self.assertIn("/login", headers["Location"])
        status, body = self._json("GET", "/api/notes")
        self.assertEqual(status, 401)

        # Wrong password fails; right password logs in.
        status, body = self._json("POST", "/api/login",
                                  {"username": "admin",
                                   "password": "wrong"})
        self.assertEqual(status, 401)
        status, body = self._json("POST", "/api/login",
                                  {"username": "admin",
                                   "password": "admin"})
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])

        # Create + save a note.
        status, body = self._json("POST", "/api/notes",
                                  {"title": "冒烟测试", "format": "md"})
        self.assertTrue(body["ok"], body)
        note_id = body["id"]
        content = "# 冒烟测试\n\n第一行\n第二行\n"
        status, body = self._json(
            "POST", "/api/notes/%s/save" % note_id, {"content": content})
        self.assertTrue(body["ok"], body)
        status, body = self._json("GET", "/api/notes/%s" % note_id)
        self.assertEqual(body["content"], content)
        self.assertEqual(body["title"], "冒烟测试")

        # Export as .docx, then import it back as a new note.
        status, blob, headers = self._req(
            "GET", "/api/export/%s?format=docx" % note_id)
        self.assertEqual(status, 200)
        self.assertIn("wordprocessingml", headers["Content-Type"])
        boundary = "----smoke9999"
        multipart = (
            b"--" + boundary.encode() + b"\r\n"
            b'Content-Disposition: form-data; name="file"; '
            b'filename="exported.docx"\r\n'
            b"Content-Type: application/octet-stream\r\n\r\n" + blob +
            b"\r\n--" + boundary.encode() + b"--\r\n")
        status, raw, _h = self._req(
            "POST", "/api/import", multipart,
            {"Content-Type":
             "multipart/form-data; boundary=" + boundary})
        self.assertEqual(status, 200, raw)
        imported = json.loads(raw.decode("utf-8"))
        self.assertTrue(imported["ok"], imported)
        status, body = self._json("GET", "/api/notes/%s" % imported["id"])
        self.assertEqual(body["content"], content)

        # Export as .xlsx and import it back (single-column table).
        status, blob, _h = self._req(
            "GET", "/api/export/%s?format=xlsx" % note_id)
        self.assertEqual(status, 200)
        multipart = (
            b"--" + boundary.encode() + b"\r\n"
            b'Content-Disposition: form-data; name="file"; '
            b'filename="exported.xlsx"\r\n'
            b"Content-Type: application/octet-stream\r\n\r\n" + blob +
            b"\r\n--" + boundary.encode() + b"--\r\n")
        status, raw, _h = self._req(
            "POST", "/api/import", multipart,
            {"Content-Type":
             "multipart/form-data; boundary=" + boundary})
        self.assertEqual(status, 200, raw)
        self.assertTrue(json.loads(raw.decode("utf-8"))["ok"])

        # Delete -> trash -> restore.
        status, body = self._json(
            "POST", "/api/notes/%s/delete" % note_id, {})
        self.assertTrue(body["ok"], body)
        status, body = self._json("GET", "/api/notes")
        self.assertEqual(
            [n["id"] for n in body["notes"] if n["id"] == note_id], [])
        status, body = self._json("GET", "/api/trash")
        self.assertEqual(len(body["trash"]), 1)
        status, body = self._json(
            "POST", "/api/trash/%s/restore" % body["trash"][0]["id"], {})
        self.assertTrue(body["ok"], body)
        status, body = self._json("GET", "/api/notes")
        self.assertIn(note_id, [n["id"] for n in body["notes"]])

        # Logout -> API is 401 again.
        status, body = self._json("POST", "/api/logout", {})
        self.assertTrue(body["ok"])
        status, body = self._json("GET", "/api/notes")
        self.assertEqual(status, 401)

    def test_settings_save_as_folder(self):
        """POST /api/settings accepts save_as_folder: invalid paths are
        rejected (and nothing is saved), empty passes, a valid /vol*
        folder persists and comes back from GET /api/settings."""
        import os
        os.makedirs("/vol99/1000/备忘", exist_ok=True)
        os.makedirs("/vol99/1000/其它", exist_ok=True)
        try:
            status, body = self._json("POST", "/api/login",
                                      {"username": "admin",
                                       "password": "admin"})
            self.assertTrue(body["ok"], body)

            # 卷外路径被拒，且不保存。
            status, body = self._json(
                "POST", "/api/settings",
                {"notes_folder": "", "save_as_folder": "/tmp"})
            self.assertEqual(status, 400)
            self.assertFalse(body["ok"])
            status, body = self._json("GET", "/api/settings")
            self.assertEqual(body["save_as_folder"], "")

            # 不存在的文件夹被拒。
            status, body = self._json(
                "POST", "/api/settings",
                {"notes_folder": "",
                 "save_as_folder": "/vol99/1000/不存在"})
            self.assertEqual(status, 400)
            self.assertFalse(body["ok"])

            # 空值通过（不设置）。
            status, body = self._json(
                "POST", "/api/settings",
                {"notes_folder": "", "save_as_folder": ""})
            self.assertTrue(body["ok"], body)
            status, body = self._json("GET", "/api/settings")
            self.assertEqual(body["save_as_folder"], "")

            # 合法 /vol* 文件夹保存成功，GET 回显。
            status, body = self._json(
                "POST", "/api/settings",
                {"notes_folder": "",
                 "save_as_folder": "/vol99/1000/其它"})
            self.assertTrue(body["ok"], body)
            status, body = self._json("GET", "/api/settings")
            self.assertEqual(body["save_as_folder"], "/vol99/1000/其它")
        finally:
            shutil.rmtree("/vol99", ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
