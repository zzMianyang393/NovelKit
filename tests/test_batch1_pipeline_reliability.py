"""第一批回归测试：抽取失败恢复、事务原子修订、中间章回滚与重建、统一校验及副本写失败重试。"""
from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from novelkit import agents, cli, context, pipeline, report
from novelkit.config import load_config
from novelkit.db import DB, text_digest
from novelkit.knowledge import (
    ConcurrencyError,
    ExtractionError,
    apply_extraction_checked,
    chapter_text_hash,
    pending_extract_chapters,
    rebuild_from_chapter,
    revert_chapter,
    revise_chapter_atomic,
    save_chapter_text,
)
from novelkit.llm import BaseLLM, LLMError


GOOD_TEXT_V1 = (
    "落霞山秋风微凉，陆沉挽起袖子在院中算清今日菜钱，顺手敲了敲旧蒲扇。"
    "姜璃提着竹扫把从灶房走出，拍着胸脯说待会儿把后院柴火归置好。"
    "山道外隐约传来脚步声，他并未多问，只提前将门闩查验一遍，低声道：“天色不早了，先把饭菜温在锅里。”\n\n"
    + ("山风拂过老桃树，枯叶顺着青石板阶一路滚向山脚，远处云雾层层散开。" * 12)
)

GOOD_TEXT_V2 = (
    "落霞山晨雾渐散，陆沉端着粗瓷茶碗站在廊下查验新修的门闩，顺手把账本折好塞进袖袋。"
    "姜璃扛着竹扫把在院角练完一圈步法，擦了把汗笑道：“师父，山脚今日来了生面孔。”"
    "陆沉抬头瞥了一眼山道方向，淡淡道：“先算清咱们自己的柴米账，外头的事少瞎打听。”\n\n"
    + ("青石板阶被晨露润得发亮，老桃树枝头的秋露滴落在石桌上，漾开一圈细微水痕。" * 12)
)


def _sample_extract(no: int, title: str = "山门旧事", char_loc: str = "无为观", fs_action: str = "plant") -> dict:
    data = {
        "title": title,
        "summary": f"第{no}章摘要：陆沉在{char_loc}算账查验门闩，姜璃察觉山脚来客。",
        "beats": [f"第{no}章陆沉查验门闩", f"第{no}章姜璃报信"],
        "hook": f"第{no}章末山脚生面孔逼近。",
        "characters": [
            {"name": "陆沉", "role": "观主", "status": "active", "location": char_loc, "condition": "安稳"},
            {"name": "姜璃", "role": "大弟子", "status": "active", "location": char_loc, "condition": "精神"},
        ],
        "events": [
            {"story_time": f"第{no}日", "title": f"第{no}章山门起风", "detail": f"第{no}章事件详情",
             "participants": ["陆沉", "姜璃"], "location": char_loc, "importance": 3},
        ],
        "foreshadow_planted": [],
        "foreshadow_touched": [],
        "foreshadow_resolved": [],
        "metrics": [{"subject": "无为观", "name": "碎银", "value": str(10 * no), "unit": "两"}],
        "continuity_issues": [],
    }
    if fs_action == "plant":
        data["foreshadow_planted"].append({"code": "FS-001", "title": "旧木印来历", "detail": "压在泡菜坛上的缺角印"})
    elif fs_action == "touch":
        data["foreshadow_touched"].append({"code": "FS-001", "title": "旧木印来历", "note": f"第{no}章再次出现"})
    elif fs_action == "resolve":
        data["foreshadow_resolved"].append({"code": "FS-001", "title": "旧木印来历", "note": f"第{no}章揭晓真相"})
    return data


class ScriptedLLM(BaseLLM):
    """可精确模拟写作、抽取超时、无效 JSON 与恢复抽取的测试模型。"""
    name = "scripted-mock"

    def __init__(self, *, extract_behavior="ok", body_text=GOOD_TEXT_V1):
        self.extract_behavior = extract_behavior
        self.body_text = body_text
        self.write_calls = 0
        self.extract_calls = 0

    def text(self, system: str, user: str, *, task: str = "", stream: bool = False) -> str:
        if task in ("write", "revise"):
            self.write_calls += 1
            return self.body_text
        return "阶段摘要：前文平稳推进。"

    def json(self, system: str, user: str, *, task: str = ""):
        if task == "critique":
            return {"issues": []}
        if task == "extract":
            self.extract_calls += 1
            if self.extract_behavior == "timeout":
                raise TimeoutError("模拟抽取接口超时")
            if self.extract_behavior == "llm_error":
                raise LLMError("模拟抽取返回无效 JSON")
            if self.extract_behavior == "invalid_schema":
                return {"events": "本该是列表却给了字符串"}
            if self.extract_behavior == "empty":
                return {}
            return _sample_extract(1)
        return {}


class Batch1ReliabilityTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        self._cwd = os.getcwd()
        os.chdir(self.root)
        self.db_path = self.root / "data" / "novel.db"
        self.db = DB(self.db_path)
        self.pid = self.db.create_project("demo", "测试仙侠", genre="修仙", premise="测试前提")
        self.project = dict(self.db.project("demo"))
        self.cfg = load_config()
        self.cfg["paths"]["db"] = str(self.db_path)
        self.cfg["paths"]["chapters"] = str(self.root / "chapters")
        self.cfg["writing"]["critique"] = False
        self.cfg["writing"]["min_score"] = 60
        for n in range(1, 7):
            self.db.ex(
                "INSERT INTO chapter(project_id,no,title,status,outline) VALUES(?,?,?,'planned',?)",
                (self.pid, n, f"第{n}章题", json.dumps({"goal": f"第{n}章目标"}, ensure_ascii=False)),
            )
        self.db.commit()

    def tearDown(self):
        self.db.close()
        os.chdir(self._cwd)
        self._tmp.cleanup()

    def test_extract_timeout_halts_batch_and_resumes_without_rewriting(self):
        # 1) 抽取超时：正文入库但状态为 failed，停止本批不写第 2 章
        llm_fail = ScriptedLLM(extract_behavior="timeout")
        res = pipeline.run_batch(self.db, self.pid, self.project, self.cfg, llm_fail, count=3, start=1, stream=False)
        self.assertEqual(res["stopped_on_extract_error"], 1)
        self.assertEqual(len(res["chapters"]), 0)
        self.assertEqual(res["pending_extract"], [1])
        self.assertEqual(llm_fail.write_calls, 1)
        ch1 = self.db.one("SELECT * FROM chapter WHERE project_id=? AND no=1", (self.pid,))
        ch2 = self.db.one("SELECT * FROM chapter WHERE project_id=? AND no=2", (self.pid,))
        self.assertTrue((ch1["text"] or "").strip())
        self.assertEqual(ch1["extract_status"], "failed")
        self.assertEqual(ch2["text"] or "", "")
        self.assertEqual(pipeline.next_chapter_no(self.db, self.pid), 1)
        self.assertIn("待抽取章节", report.status(self.db, self.pid))

        # 2) 恢复执行：对同一版正文直接恢复抽取，不再调用 write 生成正文
        llm_ok = ScriptedLLM(extract_behavior="ok")
        res2 = pipeline.run_chapter(self.db, self.pid, self.project, self.cfg, llm_ok, 1, stream=False)
        self.assertTrue(res2.get("resumed"))
        self.assertFalse(res2.get("extract_failed"))
        self.assertEqual(llm_ok.write_calls, 0)
        self.assertEqual(llm_ok.extract_calls, 1)
        ch1_after = self.db.one("SELECT * FROM chapter WHERE project_id=? AND no=1", (self.pid,))
        self.assertEqual(ch1_after["extract_status"], "done")
        self.assertEqual(ch1_after["extracted_hash"], ch1_after["text_hash"])
        self.assertEqual(pending_extract_chapters(self.db, self.pid), [])
        self.assertEqual(pipeline.next_chapter_no(self.db, self.pid), 2)
        open_fail_flags = self.db.val(
            "SELECT COUNT(*) FROM flag WHERE project_id=? AND chapter_no=1 AND kind='抽取失败' AND resolved=0",
            (self.pid,), 0,
        )
        self.assertEqual(open_fail_flags, 0)

    def test_invalid_extract_json_and_wrong_chapter_fail_before_mutating_db(self):
        save_chapter_text(self.db, self.pid, 1, GOOD_TEXT_V1, "一")
        # 1) 字段结构非法（events 不是 list）
        with self.assertRaises(ExtractionError):
            apply_extraction_checked(self.db, self.pid, 1, {"events": "bad"}, slug="demo")
        # 2) 空抽取对象
        with self.assertRaises(ExtractionError):
            apply_extraction_checked(self.db, self.pid, 1, {}, slug="demo")
        # 3) 抽取标注章号与目标章号不匹配
        bad_ch = _sample_extract(1)
        bad_ch["chapter_no"] = 9
        with self.assertRaises(ExtractionError):
            apply_extraction_checked(self.db, self.pid, 1, bad_ch, slug="demo")
        # 4) 目标章无正文
        with self.assertRaises(ExtractionError):
            apply_extraction_checked(self.db, self.pid, 2, _sample_extract(2), slug="demo")
        # 5) 抽取标注 text_hash 与当前正文不匹配
        bad_hash = _sample_extract(1)
        bad_hash["text_hash"] = "deadbeef00000000"
        with self.assertRaises(ExtractionError):
            apply_extraction_checked(self.db, self.pid, 1, bad_hash, slug="demo")
        # 确认以上全部在动库前拦截，数据库未写入任何事件或人物
        self.assertEqual(self.db.val("SELECT COUNT(*) FROM timeline_event WHERE project_id=?", (self.pid,), 0), 0)
        self.assertEqual(self.db.val("SELECT COUNT(*) FROM character WHERE project_id=?", (self.pid,), 0), 0)

        # 6) 自动流水线遇到无效结构也停止且不污染记忆库
        llm_bad = ScriptedLLM(extract_behavior="invalid_schema")
        r = pipeline.run_chapter(self.db, self.pid, self.project, self.cfg, llm_bad, 1, stream=False)
        self.assertTrue(r.get("extract_failed"))
        self.assertEqual(self.db.val("SELECT COUNT(*) FROM timeline_event WHERE project_id=?", (self.pid,), 0), 0)

    def test_duplicate_apply_is_idempotent(self):
        save_chapter_text(self.db, self.pid, 1, GOOD_TEXT_V1, "一")
        ext = _sample_extract(1, fs_action="plant")
        ext["foreshadow_resolved"] = [{"code": "FS-001", "title": "旧木印来历", "note": "同章测试回收去重"}]
        ext["continuity_issues"] = [{"message": "待核对细节", "kind": "continuity", "severity": "low"}]
        # 老抽取文件无 chapter_no / text_hash，也能正常入库
        apply_extraction_checked(self.db, self.pid, 1, ext, slug="demo")
        apply_extraction_checked(self.db, self.pid, 1, ext, slug="demo")
        self.assertEqual(self.db.val("SELECT COUNT(*) FROM timeline_event WHERE project_id=? AND chapter_no=1", (self.pid,), 0), 1)
        self.assertEqual(self.db.val("SELECT COUNT(*) FROM foreshadow WHERE project_id=?", (self.pid,), 0), 1)
        fs_row = self.db.one("SELECT clues FROM foreshadow WHERE project_id=? AND code='FS-001'", (self.pid,))
        clues = DB.jloads(fs_row["clues"], [])
        self.assertEqual(len([c for c in clues if "回收：" in c.get("text", "")]), 1)
        self.assertEqual(self.db.val("SELECT COUNT(*) FROM flag WHERE project_id=? AND chapter_no=1", (self.pid,), 0), 1)
        ev_id = self.db.val("SELECT id FROM timeline_event WHERE project_id=? AND chapter_no=1", (self.pid,))
        self.assertEqual(
            self.db.val("SELECT COUNT(*) FROM chunk WHERE project_id=? AND kind='event' AND ref_id=?", (self.pid, ev_id), 0),
            1,
        )

    def test_concurrent_text_change_blocks_revise_and_apply(self):
        h1 = save_chapter_text(self.db, self.pid, 1, GOOD_TEXT_V1, "原版")
        apply_extraction_checked(self.db, self.pid, 1, _sample_extract(1, "原版"), slug="demo")
        # 并发把第 1 章改成另一版正文
        h2 = save_chapter_text(self.db, self.pid, 1, GOOD_TEXT_V2, "并发新版")
        self.assertNotEqual(h1, h2)
        # 拿着旧 hash 提交 apply 或 revise 均应被拒绝且数据库保持并发新版
        with self.assertRaises(ConcurrencyError):
            apply_extraction_checked(self.db, self.pid, 1, _sample_extract(1), expected_hash=h1, slug="demo")
        with self.assertRaises(ConcurrencyError):
            revise_chapter_atomic(
                self.db, self.pid, 1, GOOD_TEXT_V1, _sample_extract(1, "试图覆盖"),
                expected_hash=h1, slug="demo", check_gate=False,
            )
        cur = self.db.one("SELECT title, text_hash FROM chapter WHERE project_id=? AND no=1", (self.pid,))
        self.assertEqual(cur["title"], "并发新版")
        self.assertEqual(cur["text_hash"], h2)

    def test_revert_middle_chapter_preserves_later_character_state_and_marks_summaries_stale(self):
        # 角色陆沉、姜璃在第 2、3、5 章都有状态；伏笔在第 2 章埋，第 3、5 章推进
        for no, act in ((2, "plant"), (3, "touch"), (5, "touch")):
            save_chapter_text(self.db, self.pid, no, GOOD_TEXT_V1 + f"\n第{no}章标记。", f"第{no}章")
            apply_extraction_checked(self.db, self.pid, no, _sample_extract(no, f"第{no}章", f"地点{no}", act), slug="demo")
        agents.rollup_summaries(self.db, self.pid, 5, None, self.cfg)
        self.assertEqual(self.db.val("SELECT last_chapter FROM character WHERE project_id=? AND name='陆沉'", (self.pid,)), 5)

        # 撤回第 3 章：第 5 章仍是陆沉的 last_chapter，不能误退到第 2 章
        stats = revert_chapter(self.db, self.pid, 3)
        self.assertEqual(self.db.val("SELECT last_chapter FROM character WHERE project_id=? AND name='陆沉'", (self.pid,)), 5)
        self.assertIn(5, stats["affected"]["downstream_chapters"])
        self.assertIn("陆沉", stats["affected"]["affected_characters"])
        self.assertIn("FS-001", stats["affected"]["affected_foreshadows"])
        self.assertTrue(stats["affected"]["stale_summaries"])

        # 覆盖第 3 章的 global 摘要已被标记过期，不会再进入第 6 章写作包
        stale_val = self.db.val(
            "SELECT stale FROM summary WHERE project_id=? AND level='global' AND key='main'", (self.pid,)
        )
        self.assertEqual(stale_val, 1)
        ctx6 = context.build_context(self.db, self.pid, 6, self.cfg, self.project)
        self.assertNotIn("【全书前情】", ctx6["sections"].get("recap", ""))

        # 按章重建第 5 章：保留第 5 章原文，并刷新摘要使其不再过期
        ch5_before = self.db.val("SELECT text FROM chapter WHERE project_id=? AND no=5", (self.pid,))
        rb = rebuild_from_chapter(self.db, self.pid, 5, cfg=self.cfg)
        self.assertEqual(rb["rebuilt"], [5])
        ch5_after = self.db.val("SELECT text FROM chapter WHERE project_id=? AND no=5", (self.pid,))
        self.assertEqual(ch5_before, ch5_after)
        self.assertEqual(
            self.db.val("SELECT stale FROM summary WHERE project_id=? AND level='global' AND key='main'", (self.pid,)),
            0,
        )

    def test_atomic_revise_and_file_copy_failure_retry(self):
        h1 = save_chapter_text(self.db, self.pid, 1, GOOD_TEXT_V1, "旧标题")
        apply_extraction_checked(self.db, self.pid, 1, _sample_extract(1, "旧标题", "旧地点"), slug="demo")

        draft_p = self.root / "cand_ch1.md"
        ext_p = self.root / "cand_ch1.json"
        draft_p.write_text("# 第1章 新修订版\n\n" + GOOD_TEXT_V2, encoding="utf-8")
        ext_p.write_text(json.dumps(_sample_extract(1, "新修订版", "新地点"), ensure_ascii=False), encoding="utf-8")

        # 模拟文件副本写入失败：数据库仍原子提交，CLI 返回状态码 5 并给出 sync-files 重试命令
        cfg_copy = json.loads(json.dumps(self.cfg))
        with mock.patch("novelkit.cli.load_config", return_value=cfg_copy):
            with mock.patch("novelkit.cli.save_chapter_file", side_effect=PermissionError("模拟目录只读")):
                rc = cli.main([
                    "--db", str(self.db_path), "-p", "demo",
                    "revise", "--chapter", "1", "--file", str(draft_p), "--extract", str(ext_p),
                    "--expected-hash", h1, "--no-gate",
                ])
            self.assertEqual(rc, 5)
            ch1 = self.db.one("SELECT * FROM chapter WHERE project_id=? AND no=1", (self.pid,))
            self.assertEqual(ch1["title"], "新修订版")
            self.assertEqual(ch1["extract_status"], "done")
            self.assertEqual(ch1["extracted_hash"], text_digest(GOOD_TEXT_V2))
            self.assertEqual(
                self.db.val("SELECT location FROM character_state WHERE project_id=? AND chapter_no=1 LIMIT 1", (self.pid,)),
                "新地点",
            )

            # 使用重试命令 sync-files 补写副本文件
            rc_sync = cli.main(["--db", str(self.db_path), "-p", "demo", "sync-files", "--chapter", "1"])
            self.assertEqual(rc_sync, 0)
            expected_copy = self.root / "chapters" / "demo" / "ch0001_新修订版.md"
            self.assertTrue(expected_copy.exists())
            self.assertIn("新修订版", expected_copy.read_text(encoding="utf-8"))

    def test_strict_four_checks_blocks_both_manual_apply_and_auto_pipeline(self):
        # 启用 strict_four_checks 时，手工 apply 与自动流水线使用同一套证据校验，不满足时均先拦截不入库
        from novelkit.profile import BookProfile
        save_chapter_text(self.db, self.pid, 1, GOOD_TEXT_V1, "一")
        ext_no_checks = _sample_extract(1)  # 缺少 four_checks
        strict_profile = BookProfile(slug="demo", strict_four_checks=True)
        with mock.patch("novelkit.profile.load_profile", return_value=strict_profile):
            with self.assertRaises(ExtractionError):
                apply_extraction_checked(self.db, self.pid, 1, ext_no_checks, slug="demo")
            self.assertEqual(self.db.val("SELECT COUNT(*) FROM timeline_event WHERE project_id=?", (self.pid,), 0), 0)

            llm_missing = ScriptedLLM(extract_behavior="ok")
            r = pipeline.run_chapter(self.db, self.pid, self.project, self.cfg, llm_missing, 1, stream=False)
            self.assertTrue(r.get("extract_failed"))
            self.assertEqual(self.db.val("SELECT COUNT(*) FROM timeline_event WHERE project_id=?", (self.pid,), 0), 0)

            # 补齐有效证据（引用须出自正文）后两者均可正常入库
            ext_ok = _sample_extract(1)
            ext_ok["fanqie_four_checks"] = {
                "persona_anchor": {"pass": True, "quote": "陆沉挽起袖子在院中算清今日菜钱", "logic": "通过算菜钱与敲蒲扇的日常动作锚定陆沉务实怕麻烦的凡人底色"},
                "antagonist_iq": {"pass": True, "quote": "山道外隐约传来脚步声，他并未多问", "logic": "来客未贸然叫嚣而是先在山道外试探，陆沉克制应对未强行降智"},
                "protagonist_agency": {"pass": True, "quote": "只提前将门闩查验一遍，低声道", "logic": "陆沉未等变故发生才被动挨打，而是提前查验门闩做好防备"},
                "supporting_agenda": {"pass": True, "quote": "姜璃提着竹扫把从灶房走出，拍着胸脯说", "logic": "姜璃主动揽下归置柴火的活计以保住伙食与道观安稳"},
            }
            apply_extraction_checked(self.db, self.pid, 1, ext_ok, slug="demo")
            self.assertEqual(self.db.val("SELECT COUNT(*) FROM timeline_event WHERE project_id=?", (self.pid,), 0), 1)

    def test_legacy_v3_db_pending_extraction_compatibility(self):
        # 构造一个模拟旧库（v3，无 text_hash/extract_status 列）：第 1 章已抽取，第 2 章有正文无抽取
        legacy_path = self.root / "data" / "legacy.db"
        conn = sqlite3.connect(legacy_path)
        conn.executescript((Path(__file__).resolve().parent.parent / "novelkit" / "schema.sql").read_text(encoding="utf-8"))
        conn.execute("PRAGMA user_version=3")
        conn.execute("INSERT INTO project(id,slug,title) VALUES(1,'old','旧书')")
        conn.execute("INSERT INTO chapter(project_id,no,title,status,text,summary,word_count) VALUES(1,1,'一','drafted',?,'已有摘要',100)", (GOOD_TEXT_V1,))
        conn.execute("INSERT INTO chapter(project_id,no,title,status,text,summary,word_count) VALUES(1,2,'二','drafted',?,'',100)", (GOOD_TEXT_V2,))
        conn.commit()
        conn.close()

        # 打开时自动迁到 v4，并正确识别第 1 章 done、第 2 章 pending
        ldb = DB(legacy_path)
        try:
            self.assertEqual(ldb.user_version, 5)
            self.assertEqual(pending_extract_chapters(ldb, 1), [2])
            self.assertEqual(pipeline.next_chapter_no(ldb, 1), 2)
            ch1 = ldb.one("SELECT extract_status, text_hash, extracted_hash FROM chapter WHERE project_id=1 AND no=1")
            self.assertEqual(ch1["extract_status"], "done")
            self.assertEqual(ch1["text_hash"], ch1["extracted_hash"])
        finally:
            ldb.close()


if __name__ == "__main__":
    unittest.main()
