"""文风检测与朱雀 CLI 的离线集成测试。"""
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import call, patch

from novelkit.cli import main
from novelkit.db import DB
from novelkit.detect import Chapter, analyze, render
from novelkit.zhuque import ZhuqueError


class LocalTests(unittest.TestCase):
    def test_heading_is_excluded_and_paragraphs_ignore_blank_lines(self):
        report = analyze([Chapter(None, "文本", "# 第1章 春日\n\n一声哈欠落地。\n\n随着一声哈欠落地，他醒了。")])
        row = report["chapters"][0]
        self.assertEqual(row["paragraphs"], 2)
        self.assertEqual(row["nearby"][0]["phrase"], "一声哈欠落地")
        self.assertIn("第1段、第2段", render(report))
        self.assertNotIn("labels_ratio", render(report))
        with self.assertRaises(ValueError):
            Chapter(1, "空稿", "# 第1章 空标题\n\n")

    def test_overlap_and_streak_use_chapter_numbers(self):
        chapters = [Chapter(i, "标题", f"他说“别把门关上{end}”\n{lead}往空空如也的腰间一摸，{tail}")
                    for i, lead, tail, end in [(2, "她", "笑了。", "！"), (3, "便", "坐下。", "。"),
                                                (5, "她", "停住。", "？")]]
        report = analyze(chapters)
        self.assertEqual(len(report["repeats"]), 1)
        hit = report["repeats"][0]
        self.assertEqual((hit["phrase"], hit["count"], hit["streak"]), ("往空空如也的腰间一摸", 3, 2))
        self.assertEqual(report["dialogue"][0]["phrase"], "别把门关上")
        self.assertEqual(report["dialogue"][0]["count"], 3)

    def test_count_differences_only_for_adjacent_quotes(self):
        body = ("他吐出四个字，“他亲自出关了！”\n“无为观”三个字。\n“甲乙，丙丁。”\n\n在这十六个古篆后。\n"
                "小贩喊了“来啦！”\n有个人开门。\n这三个字不指上文。")
        row = analyze([Chapter(3, "碑记", body)])["chapters"][0]
        self.assertEqual([(f["paragraph"], f["declared"], f["actual"]) for f in row["counts"]],
                         [(1, 4, 6), (3, 16, 4)])


RESULT = {"human": 0.0, "ai": .6, "suspected": .4, "tokens": 456,
          "segments": [{"text": "山风停了。", "label": 2, "conf": .52}]}


class DetectCliTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = self.root / "test.db"
        db = DB(self.db)
        try:
            pid = db.create_project("demo", "测试书")
            for no, text in [(1, "山风停了。"), (2, "天亮了。"), (3, "晚安。"), (4, "")]:
                db.ex("INSERT INTO chapter(project_id,no,title,text) VALUES(?,?,?,?)", (pid, no, "标题", text))
            db.commit()
        finally:
            db.close()
        mock = patch("novelkit.zhuque.classify", return_value=RESULT)
        self.request = mock.start()
        self.addCleanup(mock.stop)
        env = patch.dict(os.environ, {"MAKERS_MODELS_KEY": "fake-key"})
        env.start()
        self.addCleanup(env.stop)

    def cli(self, *args):
        stream = io.StringIO()
        with redirect_stdout(stream):
            status = main(["detect", "-p", "demo", "--db", str(self.db), *args])
        return status, stream.getvalue()

    def test_offline_with_key_and_no_overwrite(self):
        output = self.root / "report.md"
        self.assertEqual(self.cli("--all", "--out", str(output))[0], 0)
        original = output.read_text(encoding="utf-8")
        self.assertIn("共 3 章", original)
        self.assertEqual(self.cli("--all", "--zhuque", "--out", str(output))[0], 2)
        self.assertEqual(output.read_text(encoding="utf-8"), original)
        self.request.assert_not_called()

    def test_missing_key_gap_and_invalid_range_fail_before_upload(self):
        with patch("sys.stdin.isatty", return_value=False):
            del os.environ["MAKERS_MODELS_KEY"]
            status, text = self.cli("--chapter", "1", "--zhuque")
            self.assertEqual(status, 3)
            self.assertIn("MAKERS_MODELS_KEY", text)
        for args in [("--start", "1"), ("--start", "1", "--end", "4"), ("--chapter", "0"),
                     ("--start", "2", "--end", "1"), ("--all", "--end", "2")]:
            self.assertEqual(self.cli(*args, "--zhuque")[0], 2)
        self.request.assert_not_called()

    def test_file_upload_omits_heading_and_shows_three_independent_ratios(self):
        path = self.root / "草稿.md"
        path.write_text("# 第1章 隐藏标题\n\n山风停了。\n", encoding="utf-8-sig")
        with patch("novelkit.cli._ctx", side_effect=AssertionError("独立文件不应访问数据库")):
            status, text = self.cli("--file", str(path), "--zhuque")
        self.assertEqual(status, 0)
        self.assertIn("| 0.00% | 60.00% | 40.00% | 456 |", text)
        self.assertIn("疑似 AI · 置信度 0.5200", text)
        self.assertNotIn("fake-key", text)
        self.request.assert_called_once_with("山风停了。", "fake-key")

    def test_interactive_single_chapter_prompts_without_saving_key(self):
        del os.environ["MAKERS_MODELS_KEY"]
        with patch("sys.stdin.isatty", return_value=True), patch("getpass.getpass", return_value="temp-key"):
            status, text = self.cli("--chapter", "2", "--zhuque")
        self.assertEqual(status, 0)
        self.request.assert_called_once_with("天亮了。", "temp-key")
        self.assertNotIn("temp-key", text)
        self.assertNotIn("MAKERS_MODELS_KEY", os.environ)

    def test_failure_preserves_prior_results_without_retry(self):
        self.request.side_effect = [RESULT, ZhuqueError("测试失败")]
        dest = self.root / "子目录" / "result.json"
        status, text = self.cli("--start", "1", "--end", "3", "--out", str(dest), "--zhuque")
        self.assertEqual(status, 3)
        self.assertIn("测试失败", text)
        self.assertEqual(self.request.call_args_list, [call("山风停了。", "fake-key"), call("天亮了。", "fake-key")])
        report = json.loads(dest.read_text(encoding="utf-8"))
        self.assertEqual(report["chapters"][0]["zhuque"], RESULT)
        self.assertEqual(report["chapters"][1]["error"], "测试失败")
        self.assertNotIn("zhuque", report["chapters"][2])
        self.assertIn("未请求", render(report))
        self.assertNotIn("fake-key", str(report))
