"""书籍配置化 / 备份恢复清理 / 数据库迁移 的回归测试（全部在临时目录内进行，不碰真实数据）。"""
import json
import os
import tempfile
import unittest
from pathlib import Path

from novelkit import db as dbmod
from novelkit import safety
from novelkit.db import DB
from novelkit.profile import load_profile, load_v1_reference
from novelkit.scorer import score_chapter


class InTempDir(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        self._cwd = os.getcwd()
        os.chdir(self.root)

    def tearDown(self):
        os.chdir(self._cwd)
        self._tmp.cleanup()

    def write_rules(self, slug, data):
        d = self.root / "设定" / slug
        d.mkdir(parents=True, exist_ok=True)
        (d / "rules.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


BODY = "# 第1章 夜行的人\n\n" + ("他沿着河岸慢慢往前走，风把芦苇吹得沙沙响。" * 40) + "\n\n他停下了脚步。"


class ProfileTests(InTempDir):
    def test_default_profile_is_generic(self):
        p = load_profile("nobook")
        self.assertIsNone(p.min_cn_chars)
        self.assertEqual(p.persona_ooc_rules, [])
        self.assertIsNone(p.spoiler_pattern)

    def test_no_length_veto_without_rules(self):
        rep = score_chapter(BODY, chapter_no=1, slug="nobook")
        codes = {v["code"] for v in rep["vetoes"]}
        self.assertNotIn("TOO_SHORT", codes)
        self.assertNotIn("TOO_LONG", codes)

    def test_length_veto_from_rules(self):
        self.write_rules("b1", {"min_cn_chars": 99999})
        rep = score_chapter(BODY, chapter_no=1, slug="b1")
        self.assertIn("TOO_SHORT", {v["code"] for v in rep["vetoes"]})
        self.write_rules("b2", {"max_cn_chars": 100})
        rep = score_chapter(BODY, chapter_no=1, slug="b2")
        self.assertIn("TOO_LONG", {v["code"] for v in rep["vetoes"]})

    def test_spoiler_lock_respects_until_chapter(self):
        self.write_rules("b3", {"spoiler_locks": {"pattern": "神秘真身", "until_chapter": 10}})
        text = BODY.replace("他停下了脚步。", "他想起了神秘真身的传闻。")
        early = score_chapter(text, chapter_no=1, slug="b3")
        self.assertIn("SPOILER_LOCK", {v["code"] for v in early["vetoes"]})
        late = score_chapter(text.replace("第1章", "第11章"), chapter_no=11, slug="b3")
        self.assertNotIn("SPOILER_LOCK", {v["code"] for v in late["vetoes"]})

    def test_persona_ooc_rule_applies_only_to_configured_book(self):
        rule = {"name": "阿宁", "desc": "阿宁不会卑微", "pattern": "阿宁.{0,6}卑微"}
        self.write_rules("b4", {"persona_ooc_rules": [rule]})
        text = BODY.replace("他停下了脚步。", "阿宁卑微地低下了头。")
        hit = score_chapter(text, chapter_no=1, slug="b4")
        self.assertTrue(any("人设崩塌" in d["dim"] for d in hit["deductions"]))
        other = score_chapter(text, chapter_no=1, slug="nobook")
        self.assertFalse(any("人设崩塌" in d["dim"] for d in other["deductions"]))

    def test_repeated_single_action_and_bad_quote_count_are_reported(self):
        action = "姜璃往空空如也的腰间一摸。"
        self.write_rules("repeat", {"tactic_groups": {"摸腰": "往空空如也的腰间一摸"}})
        raw = BODY + "\n\n" + action + "\n\n他指着“落霞山无为观”五个字。"
        report = score_chapter(raw, chapter_no=4, slug="repeat",
                               prev_texts=[(2, action), (3, action)])
        reasons = [d["reason"] for d in report["deductions"]]
        self.assertTrue(any("第2、3章" in reason and "摸腰" in reason for reason in reasons))
        self.assertTrue(any("实际为6个汉字" in reason for reason in reasons))
        earlier = score_chapter(raw, chapter_no=3, slug="repeat", prev_texts=[(2, action)])
        self.assertFalse(any("摸腰" in d["reason"] for d in earlier["deductions"]))

    def test_invalid_regex_gives_clear_error(self):
        self.write_rules("b5", {"spoiler_locks": {"pattern": "(", "until_chapter": 5}})
        with self.assertRaises(ValueError):
            load_profile("b5")

    def test_v1_reference_dir(self):
        ref = self.root / "旧稿" / "sub"
        ref.mkdir(parents=True)
        (ref / "ch0003_draft.md").write_text("旧稿正文", encoding="utf-8")
        self.write_rules("b6", {"v1_reference_dir": "旧稿"})
        prof = load_profile("b6")
        self.assertEqual(load_v1_reference(prof, 3), "旧稿正文")
        self.assertEqual(load_v1_reference(prof, 4), "")
        self.assertEqual(load_v1_reference(load_profile("nobook"), 3), "")


class SafetyTests(InTempDir):
    def make_project(self, slug="demo"):
        db = DB(self.root / "data" / "novel.db")
        pid = db.ex("INSERT INTO project(slug,title) VALUES(?,?)", (slug, "测试书"))
        db.ex("INSERT INTO chapter(project_id,no,title,text) VALUES(?,?,?,?)", (pid, 1, "一", "正文"))
        db.ex("INSERT INTO character(project_id,name) VALUES(?,?)", (pid, "甲"))
        cid = db.ex("INSERT INTO chunk(project_id,kind,ref_id,text) VALUES(?,?,?,?)", (pid, "chapter", 1, "片段"))
        db.ex("INSERT INTO chunk_fts(rowid,tokens) VALUES(?,?)", (cid, "片段"))
        db.commit()
        db.close()
        for d in ("设定", "稿件"):
            (self.root / d / slug).mkdir(parents=True, exist_ok=True)
            (self.root / d / slug / "a.md").write_text("内容", encoding="utf-8")
        return pid

    def count(self, table):
        db = DB(self.root / "data" / "novel.db")
        n = db.val(f"SELECT COUNT(*) FROM {table}", (), 0)
        db.close()
        return n

    def test_snapshot_and_restore_roundtrip(self):
        self.make_project()
        dbp = self.root / "data" / "novel.db"
        snap = safety.create_snapshot(dbp, None, "t", root=self.root)
        self.assertTrue(snap.exists())
        self.assertTrue(safety.snapshot_info(snap)["has_db"])
        plan = safety.plan_clean_project(dbp, "demo", self.root)
        safety.apply_clean_project(dbp, plan)
        self.assertEqual(self.count("chapter"), 0)
        safety.restore_snapshot(snap, dbp, None, root=self.root)
        self.assertEqual(self.count("chapter"), 1)
        self.assertTrue((self.root / "稿件" / "demo" / "a.md").exists())

    def test_clean_plan_is_read_only(self):
        self.make_project()
        dbp = self.root / "data" / "novel.db"
        plan = safety.plan_clean_project(dbp, "demo", self.root)
        self.assertEqual(plan["rows"]["chapter"], 1)
        self.assertEqual(self.count("chapter"), 1)  # 仅预览，未删除
        self.assertTrue((self.root / "设定" / "demo").exists())

    def test_clean_removes_only_target_project(self):
        self.make_project("demo")
        db = DB(self.root / "data" / "novel.db")
        other = db.ex("INSERT INTO project(slug,title) VALUES('keep','另一本')")
        db.ex("INSERT INTO chapter(project_id,no,title,text) VALUES(?,?,?,?)", (other, 1, "x", "保留"))
        db.commit()
        db.close()
        dbp = self.root / "data" / "novel.db"
        safety.apply_clean_project(dbp, safety.plan_clean_project(dbp, "demo", self.root))
        self.assertEqual(self.count("chapter"), 1)
        self.assertEqual(self.count("project"), 1)
        self.assertEqual(self.count("chunk"), 0)

    def test_restore_rejects_path_traversal(self):
        import zipfile
        z = self.root / "evil.zip"
        with zipfile.ZipFile(z, "w") as f:
            f.writestr("../evil.txt", "x")
        with self.assertRaises(ValueError):
            safety.restore_snapshot(z, self.root / "data" / "novel.db", None, root=self.root)


class MigrationTests(InTempDir):
    def test_new_db_gets_baseline_version(self):
        db = DB(self.root / "a.db")
        self.assertEqual(db.user_version, dbmod.CURRENT_VERSION)
        db.close()

    def test_migrations_apply_in_order_and_once(self):
        orig = list(dbmod.MIGRATIONS)
        try:
            dbmod.MIGRATIONS[:] = [
                (2, "CREATE TABLE IF NOT EXISTS t2(id INTEGER)"),
                (3, lambda c: c.execute("CREATE TABLE t3(id INTEGER)")),
            ]  # 测试里整体替换列表，不影响真实迁移
            db = DB(self.root / "b.db")
            self.assertEqual(db.user_version, 3)
            db.close()
            db = DB(self.root / "b.db")  # 再次打开不应重复执行（t3 重建会报错）
            self.assertEqual(db.user_version, 3)
            db.close()
        finally:
            dbmod.MIGRATIONS[:] = orig

    def test_failed_migration_rolls_back(self):
        orig = list(dbmod.MIGRATIONS)
        try:
            def bad(c):
                c.execute("CREATE TABLE half(id INTEGER)")
                raise RuntimeError("boom")
            dbmod.MIGRATIONS[:] = [(2, bad)]
            with self.assertRaises(RuntimeError):
                DB(self.root / "c.db")
        finally:
            dbmod.MIGRATIONS[:] = orig
        db = DB(self.root / "c.db")
        try:
            has = db.val("SELECT COUNT(*) FROM sqlite_master WHERE name='half'", (), 0)
            self.assertEqual(has, 0)  # 失败的迁移已回滚，不留半成品表
            self.assertEqual(db.user_version, dbmod.CURRENT_VERSION)  # 换回真实迁移后可正常升级
        finally:
            db.close()


class InsightTests(InTempDir):
    def setUp(self):
        super().setUp()
        self.db = DB(self.root / "i.db")
        self.pid = self.db.ex("INSERT INTO project(slug,title) VALUES('ins','测试书')")
        for no in range(1, 31):
            self.db.ex("INSERT INTO chapter(project_id,no,title,text,summary) VALUES(?,?,?,?,?)",
                       (self.pid, no, f"第{no}题", "正文", f"第{no}章发生了事情"))
        self.db.commit()

    def tearDown(self):
        self.db.close()
        super().tearDown()

    def test_parse_value(self):
        from novelkit.insight import parse_value
        self.assertEqual(parse_value("第七层"), 7.0)
        self.assertEqual(parse_value("十二"), 12.0)
        self.assertEqual(parse_value("1200灵石"), 1200.0)
        self.assertEqual(parse_value(3.5), 3.5)
        self.assertIsNone(parse_value("很多"))
        self.assertIsNone(parse_value(True))

    def test_metric_regression_and_jump_flags(self):
        from novelkit.insight import record_metrics
        rules = {"境界": {"monotonic": True, "max_step": 3}}
        mk = lambda v: [{"subject": "甲", "name": "境界", "value": v}]
        record_metrics(self.db, self.pid, mk(5), 1, rules)
        r = record_metrics(self.db, self.pid, mk(3), 2, rules)
        self.assertEqual(r["flags"], 1)  # 倒退
        r = record_metrics(self.db, self.pid, mk(9), 3, rules)
        self.assertEqual(r["flags"], 1)  # 相对第2章的 3 跳到 9，超过上限
        r = record_metrics(self.db, self.pid, mk(9), 3, rules)  # 重跑不重复报
        self.assertEqual(r["flags"], 0)
        self.assertEqual(self.db.val("SELECT COUNT(*) FROM flag", (), 0), 2)

    def test_metrics_without_rules_never_flag(self):
        from novelkit.insight import record_metrics
        record_metrics(self.db, self.pid, [{"subject": "甲", "name": "灵石", "value": 100}], 1)
        r = record_metrics(self.db, self.pid, [{"subject": "甲", "name": "灵石", "value": 1}], 2)
        self.assertEqual(r["flags"], 0)

    def test_revert_removes_chapter_metrics(self):
        from novelkit.insight import record_metrics, revert_metrics
        record_metrics(self.db, self.pid, [{"subject": "甲", "name": "年龄", "value": 18}], 4)
        self.assertEqual(revert_metrics(self.db, self.pid, 4), 1)
        self.assertEqual(self.db.val("SELECT COUNT(*) FROM metric", (), 0), 0)

    def test_foreshadow_health(self):
        from novelkit.insight import foreshadow_health
        ex = lambda code, planted, payoff: self.db.ex(
            "INSERT INTO foreshadow(project_id,code,title,planted_chapter,planned_payoff,status) VALUES(?,?,?,?,?,'open')",
            (self.pid, code, code, planted, payoff))
        ex("FS-1", 2, 10)   # 到期未收
        ex("FS-2", 3, 0)    # 久未提及
        ex("FS-3", 28, 0)   # 新埋的，不算搁置
        self.db.commit()
        h = foreshadow_health(self.db, self.pid, 30, 20)
        self.assertEqual([f["code"] for f in h["overdue"]], ["FS-1"])
        self.assertEqual([f["code"] for f in h["dormant"]], ["FS-2"])

    def test_recap_contains_key_sections(self):
        from novelkit.insight import recap, record_metrics
        cid = self.db.ex("INSERT INTO character(project_id,name,importance,first_chapter) VALUES(?,?,?,?)",
                         (self.pid, "甲", 5, 1))
        self.db.ex("INSERT INTO character_state(project_id,character_id,chapter_no,location,condition) VALUES(?,?,?,?,?)",
                   (self.pid, cid, 30, "山门", "负伤"))
        record_metrics(self.db, self.pid, [{"subject": "甲", "name": "境界", "value": 4}], 30)
        self.db.commit()
        text = recap(self.db, self.pid)
        self.assertIn("截至第30章", text)
        self.assertIn("甲", text)
        self.assertIn("山门", text)
        self.assertIn("境界", text)
        self.assertIn("截至第10章", recap(self.db, self.pid, at=10))

    def test_recap_empty_project(self):
        from novelkit.insight import recap
        pid = self.db.ex("INSERT INTO project(slug,title) VALUES('empty','空')")
        self.assertIn("暂无前情", recap(self.db, pid))

    def test_historical_recap_and_context_omit_future_global_summary(self):
        from novelkit.config import load_config
        from novelkit.context import build_context
        from novelkit.insight import recap
        self.db.ex("INSERT INTO summary(project_id,level,key,content,covers_to) "
                   "VALUES(?,'global','main','后文密信',20)", (self.pid,))
        project = dict(self.db.one("SELECT * FROM project WHERE id=?", (self.pid,)))
        self.assertNotIn("后文密信", recap(self.db, self.pid, at=10))
        self.assertIn("后文密信", recap(self.db, self.pid, at=20))
        for no in (10, 20):
            ctx = build_context(self.db, self.pid, no, load_config(), project)
            self.assertNotIn("后文密信", ctx["sections"]["recap"])
        ctx = build_context(self.db, self.pid, 21, load_config(), project)
        self.assertIn("后文密信", ctx["sections"]["recap"])

    def test_apply_extraction_records_metrics(self):
        from novelkit.knowledge import apply_extraction, revert_chapter
        stats = apply_extraction(self.db, self.pid, 5, {"summary": "s", "metrics": [
            {"subject": "甲", "name": "年龄", "value": "十八"}]})
        self.assertEqual(stats["metrics"], 1)
        revert_chapter(self.db, self.pid, 5)
        self.assertEqual(self.db.val("SELECT COUNT(*) FROM metric", (), 0), 0)


class RevisionAndNoteTests(InTempDir):
    def setUp(self):
        super().setUp()
        self.db = DB(self.root / "r.db")
        self.pid = self.db.ex("INSERT INTO project(slug,title) VALUES('rev','测试书')")
        self.db.commit()

    def tearDown(self):
        self.db.close()
        super().tearDown()

    def test_auto_snapshot_on_overwrite_and_revert(self):
        from novelkit.knowledge import revert_chapter, save_chapter_text
        from novelkit.revisions import diff_chapter, list_versions, rollback_version
        save_chapter_text(self.db, self.pid, 1, "第一版正文\n第二行", "初题")
        self.assertEqual(len(list_versions(self.db, self.pid, 1)), 0)
        # 相同内容重复写入不留空版本
        save_chapter_text(self.db, self.pid, 1, "第一版正文\n第二行", "初题")
        self.assertEqual(len(list_versions(self.db, self.pid, 1)), 0)
        # 覆盖不同内容自动存 v1
        save_chapter_text(self.db, self.pid, 1, "第二版正文\n改了这行", "新题")
        vers = list_versions(self.db, self.pid, 1)
        self.assertEqual(len(vers), 1)
        self.assertEqual(vers[0]["reason"], "overwrite")
        d = diff_chapter(self.db, self.pid, 1)
        self.assertIn("-第一版正文", d)
        self.assertIn("+第二版正文", d)
        # revert 前自动存 v2
        stats = revert_chapter(self.db, self.pid, 1)
        self.assertEqual(stats.get("saved_version"), 2)
        self.assertEqual(len(list_versions(self.db, self.pid, 1)), 2)
        # rollback 回 v1
        res = rollback_version(self.db, self.pid, 1, 1)
        self.assertEqual(res["restored_ver"], 1)
        ch = self.db.one("SELECT text, title FROM chapter WHERE project_id=? AND no=1", (self.pid,))
        self.assertEqual(ch["text"], "第一版正文\n第二行")
        self.assertEqual(ch["title"], "初题")

    def test_notes_crud_and_recap(self):
        from novelkit.insight import recap
        from novelkit.knowledge import save_chapter_text
        from novelkit.revisions import add_note, delete_note, list_notes, resolve_note
        save_chapter_text(self.db, self.pid, 1, "正文", "一")
        n1 = add_note(self.db, self.pid, "补写反派的动机", chapter_no=1, kind="todo")
        n2 = add_note(self.db, self.pid, "第三卷埋个大坑", chapter_no=0, kind="idea")
        self.assertEqual(len(list_notes(self.db, self.pid)), 2)
        self.assertIn("补写反派的动机", recap(self.db, self.pid))
        self.assertTrue(resolve_note(self.db, self.pid, n1))
        self.assertEqual(len(list_notes(self.db, self.pid)), 1)
        self.assertEqual(len(list_notes(self.db, self.pid, include_done=True)), 2)
        self.assertTrue(delete_note(self.db, self.pid, n2))
        self.assertEqual(len(list_notes(self.db, self.pid, include_done=True)), 1)

    def test_banned_words_typos_and_reader_review(self):
        from novelkit import review
        self.write_rules("rev", {
            "banned_words": ["违禁测试词"],
            "name_typos": {"错误宗门": "正确宗门"},
            "tracked_items": ["玄铁令"],
        })
        text = BODY.replace("他停下了脚步。", "他拿出玄铁令，走进错误宗门，念出违禁测试词。")
        rep = score_chapter(text, chapter_no=1, slug="rev")
        self.assertIn("BANNED_WORD", {v["code"] for v in rep["vetoes"]})
        self.assertTrue(any("专名误写" in d["reason"] for d in rep["deductions"]))

        # reader 模式校验 + 原文引文验证
        good = {
            "reader_questions": {
                "hook_pull": {"answer": "开篇悬念足够", "evidence": "他沿着河岸慢慢往前走"},
                "pacing": {"answer": "流畅", "evidence": ""},
                "payoff_feel": {"answer": "筹码铺垫自然", "evidence": ""},
                "drop_risk": {"answer": "无明显弃书点", "evidence": ""},
            },
            "willingness_to_continue": {"score": 8, "evidence": "", "reason": "想看后续"},
            "ai_tone": {"score": 2, "evidence": "", "reason": "自然"},
            "issues": [],
            "item_events": [{"name": "玄铁令", "holder": "甲", "action": "发动", "evidence": "拿出玄铁令"}],
        }
        valid = review.validate(good, text, mode="reader")
        checked = review.check_items(self.db, self.pid, {"slug": "rev"}, 1, text, valid)
        kinds = {i["kind"] for i in checked["issues"]}
        self.assertIn("名称", kinds)
        self.assertIn("道具", kinds)

        # 伪造引文应被拦截
        bad = json.loads(json.dumps(good))
        bad["reader_questions"]["hook_pull"]["evidence"] = "正文里根本不存在的一句话"
        with self.assertRaises(ValueError):
            review.validate(bad, text, mode="reader")


class PhaseFourTests(InTempDir):
    def setUp(self):
        super().setUp()
        self.db = DB(self.root / "p4.db")
        self.pid = self.db.ex("INSERT INTO project(slug,title,premise) VALUES('p4','长夜行','一段前提')")
        self.db.commit()
        self.cfg = {"paths": {"exports": str(self.root / "exports"), "chapters": str(self.root / "chapters")},
                    "writing": {"save_chapter_files": True},
                    "platform": {"chapters_per_day": 2}}

    def tearDown(self):
        self.db.close()
        super().tearDown()

    def test_split_and_import_and_docx_roundtrip(self):
        from novelkit import io_tools
        src = "第一章 雨夜归人\n\n雨下得很大。\n他推开了门。\n\n第十二章 终局\n\n一切尘埃落定。"
        chs = io_tools.split_chapters(src)
        self.assertEqual([c["no"] for c in chs], [1, 12])
        self.assertEqual(chs[0]["title"], "雨夜归人")

        st = io_tools.import_chapters(self.db, self.pid, self.cfg, "p4", chs)
        self.assertEqual(st, {"imported": 2, "overwritten": 0, "skipped": 0})
        # 不加 force 再次导入全部跳过
        st2 = io_tools.import_chapters(self.db, self.pid, self.cfg, "p4", chs)
        self.assertEqual(st2["skipped"], 2)

        # 导出 txt / epub / docx，并验证 docx 可被 read_source_text 反向读回
        txt_p = io_tools.export_txt(self.db, self.pid, self.cfg)
        epub_p = io_tools.export_epub(self.db, self.pid, self.cfg)
        docx_p = io_tools.export_docx(self.db, self.pid, self.cfg)
        self.assertTrue(txt_p.exists() and epub_p.exists() and docx_p.exists())
        import zipfile
        with zipfile.ZipFile(epub_p) as z:
            self.assertEqual(z.namelist()[0], "mimetype")
            self.assertIn("OEBPS/ch0001.xhtml", z.namelist())
        back_text = io_tools.read_source_text(docx_p)
        self.assertIn("第1章 雨夜归人", back_text)
        self.assertIn("一切尘埃落定", back_text)

    def test_finish_check_and_schedule(self):
        from novelkit.insight import finish_check, render_schedule, update_schedule
        from novelkit.knowledge import save_chapter_text
        save_chapter_text(self.db, self.pid, 1, "第一章正文", "起")
        save_chapter_text(self.db, self.pid, 3, "第三章正文", "承")  # 故意缺第 2 章
        self.db.ex("INSERT INTO foreshadow(project_id,code,title,planted_chapter,status,importance) VALUES(?,?,?,?,?,?)",
                   (self.pid, "FS-1", "旧玉佩", 1, "open", 4))
        self.db.ex("INSERT INTO character(project_id,name,role,status,last_chapter,importance) VALUES(?,?,?,?,?,?)",
                   (self.pid, "阿青", "配角", "missing", 1, 4))
        self.db.commit()
        rep = finish_check(self.db, self.pid)
        self.assertIn("缺失/空章", rep)
        self.assertIn("旧玉佩", rep)
        self.assertIn("missing", rep)

        update_schedule(self.db, self.pid, daily_chapters=2, target_chapters=100, published=2)
        board = render_schedule(self.db, self.pid, self.cfg)
        self.assertIn("断更预警", board)
        self.assertIn("2/100 章", board)


class CraftAndPlanningTests(InTempDir):
    def setUp(self):
        super().setUp()
        self.db = DB(self.root / "craft.db")
        self.pid = self.db.ex("INSERT INTO project(slug,title,genre,premise,platform) VALUES('c1','青灯记','悬疑','古巷旧案','fanqie')")
        self.db.commit()

    def tearDown(self):
        self.db.close()
        super().tearDown()

    def test_graph_pacing_dedupe_titles(self):
        from novelkit import craft
        c1 = self.db.ex("INSERT INTO character(project_id,name,role,arc,importance) VALUES(?,?,?,?,?)",
                        (self.pid, "沈砚", "主角", "从独行到布局", 5))
        c2 = self.db.ex("INSERT INTO character(project_id,name,role,importance) VALUES(?,?,?,?)",
                        (self.pid, "顾青", "搭档", 4))
        self.db.ex("INSERT INTO relation(project_id,a_id,b_id,kind,strength) VALUES(?,?,?,?,?)",
                   (self.pid, c1, c2, "亦敌亦友", 7))
        for ch in range(1, 6):
            self.db.ex("INSERT INTO character_state(project_id,character_id,chapter_no) VALUES(?,?,?)", (self.pid, c1, ch))
            self.db.ex("INSERT INTO character_state(project_id,character_id,chapter_no) VALUES(?,?,?)", (self.pid, c2, ch))
            outline = json.dumps({"tension": 4, "beat_type": "铺垫"}, ensure_ascii=False)
            same_open = "雨夜的青石板泛着冷光，沈砚站在巷口握紧了手里的铜灯，远处的打更声断断续续传来。"
            self.db.ex("INSERT INTO chapter(project_id,no,title,outline,text) VALUES(?,?,?,?,?)",
                       (self.pid, ch, "暗巷旧灯" if ch <= 2 else f"第{ch}夜雨", outline, same_open + f"第{ch}段正文。"))
        self.db.commit()

        g = craft.character_graph(self.db, self.pid)
        self.assertIn("```mermaid", g)
        self.assertIn("沈砚 × 顾青：5 章同场", g)

        pc = craft.pacing_report(self.db, self.pid)
        self.assertIn("连续 4 章缺乏爽点", pc)

        dd = craft.dedupe_report(self.db, self.pid, threshold=0.2)
        self.assertIn("相似开头", dd)

        tt = craft.analyze_titles(self.db, self.pid)
        self.assertIn("重复标题", tt)

    def test_lint_and_style_learn(self):
        from novelkit import craft
        sample = "他瞬间瞳孔骤缩，心中暗道这怎么可能！\n他缓缓站起，一切才刚刚开始。\n他推开门。"
        res = craft.lint_text(sample)
        kinds = {f["kind"] for f in res["findings"]}
        self.assertIn("AI高频副词", kinds)
        self.assertIn("旁白直译心理", kinds)
        self.assertIn("章末总结腔", kinds)

        sp = craft.learn_style(["他停下脚步。\n“你来了？”她没有回头。\n风吹过走廊，灯影晃了一下。"], slug="c1", save=True)
        self.assertTrue((self.root / "设定" / "c1" / "style_profile.json").exists())
        self.assertGreater(sp["dialogue_para_ratio"], 0)

    def test_structured_scenes_idea_recall_and_rank_scale(self):
        from novelkit.context import build_context, render_outline
        from novelkit.insight import parse_value
        from novelkit.revisions import add_note, resolve_note

        rendered = render_outline({
            "goal": "破局",
            "tension": 8,
            "beat_type": "反转",
            "scenes": [{"loc": "旧宅", "goal": "试探", "conflict": "反问", "turn": "亮底牌"}],
        })
        self.assertIn("[旧宅]｜试探", rendered)
        self.assertIn("张力 8/10｜反转", rendered)

        # 灵感箱写入 FTS 并在 build_context 召回，done 后不再召回
        nid = add_note(self.db, self.pid, "旧宅地窖藏着青铜灯的另一半钥匙", chapter_no=0, kind="idea")
        self.db.ex("INSERT INTO chapter(project_id,no,title,outline) VALUES(?,?,?,?)",
                   (self.pid, 1, "旧宅", json.dumps({"goal": "搜查旧宅地窖寻找青铜灯线索"}, ensure_ascii=False)))
        self.db.commit()
        ctx = build_context(self.db, self.pid, 1, {"writing": {"context_chars": 12000}})
        self.assertIn("相关待用灵感", ctx["sections"]["outline"])
        resolve_note(self.db, self.pid, nid)
        ctx2 = build_context(self.db, self.pid, 1, {"writing": {"context_chars": 12000}})
        self.assertNotIn("相关待用灵感", ctx2["sections"]["outline"])

        # 境界等级表映射
        scale = ("炼气一层", "炼气二层", "筑基初期", "筑基中期")
        self.assertEqual(parse_value("筑基初期", rank_scale=scale), 3.0)
        self.assertEqual(parse_value("刚突破到筑基中期", rank_scale=scale), 4.0)

    def test_blueprint_and_spinoff(self):
        from novelkit import craft
        self.db.ex("INSERT INTO world_entry(project_id,category,name,detail) VALUES(?,?,?,?)",
                   (self.pid, "location", "青灯巷", "旧城核心"))
        self.db.ex("INSERT INTO character(project_id,name,role) VALUES(?,?,?)", (self.pid, "沈砚", "主角"))
        self.db.commit()
        bp = craft.generate_blueprint({"slug": "c1", "title": "青灯记", "genre": "悬疑", "platform": "fanqie"}, {})
        self.assertTrue(bp.exists())
        self.assertIn("黄金三章设计", bp.read_text(encoding="utf-8"))

        res = craft.create_spinoff(self.db, self.pid, "c1_extra", "青灯记·番外")
        self.assertEqual(res["world_entries"], 1)
        self.assertEqual(res["characters"], 1)
        self.assertIsNotNone(self.db.project("c1_extra"))


if __name__ == "__main__":
    unittest.main()
