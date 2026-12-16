"""第二批回归测试：规则行号/对比章证据、编辑审读引文与版本校验、相邻改稿读取、朱雀版本对比与质量合表。"""
from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from novelkit import cli, context, detect, review, scorer
from novelkit.config import load_config
from novelkit.db import DB, text_digest


CH41_SAMPLE = (
    "# 第41章 廊下试竹\n\n"
    "姜璃重重点头，习惯性伸手往空空如也的腰间一摸，没摸着剑，转头瞧见廊下的青竹枝。\n\n"
    + ("山风拂过廊柱，青石阶上落了一层松针。" * 4)
)
CH42_SAMPLE = (
    "# 第42章 问剑山门\n\n"
    "姜璃拿手里青竹枝虚点了他一下，习惯性往空空如也的腰间一摸，回头偷瞄山顶炊烟。\n\n"
    + ("石阶外云雾翻涌，几名外来弟子屏住呼吸。" * 4)
)
CH43_SAMPLE = (
    "# 第43章 青竹一拨退青霄\n\n"
    "山风骤起，剑光如霜。\n\n"
    "面对迎面罩落的三十六道森然剑影，姜璃习惯性地伸左手往空空如也的腰间一摸，随即扑嗤一笑。\n\n"
    + ("青竹枝轻点剑脊，脆响传出半里山道。" * 4)
)

CH47_SAMPLE = (
    "# 第47章 琉璃金丹与守界古铃\n\n"
    "古铃内壁显露出一行苍劲微雕古篆：\n\n"
    "“太古大劫，百兽奉铃，随守界人战于天渊，铃缺而天路绝。”\n\n"
    "在这十六个古篆末尾的空白处，还烙着半枚残缺方形印记。\n\n"
    + ("晚风穿过松林，秦宝儿捏紧青铜古铃久久未语。" * 4)
)

CH31_QIN_SAMPLE = (
    "# 第31章 密账借势\n\n"
    "秦宝儿合上泛黄的秘账，没有当场拆穿万宝楼执事虚报灵米单价的猫腻。\n\n"
    "她故意把盖着缺角木印的货单推到桌沿，微笑道：“这批货按旧价结，但东荒七宗的粮道折子，我要先看底册。”\n\n"
    "执事额头渗出冷汗，当场交出三家分号的暗账，事后反被总阁追责丢了管事印。\n"
)


class Batch2ReviewAndDetectTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        self.db_path = self.root / "novel.db"
        self.db = DB(self.db_path)
        self.pid = self.db.create_project("demo", "无为观测试", genre="修仙", premise="凡人观主与脑补徒弟")
        self.project = dict(self.db.project("demo"))
        self.cfg = load_config()
        self.cfg["paths"]["db"] = str(self.db_path)

        # 构造第 1-5 章数据库记录，用于测试紧邻前章来源标注与不剧透后文
        chapters = [
            (1, "破观立威", "陆沉在观里算菜钱，姜璃用竹扫把扫退来犯者。"),
            (2, "地契留痕", "黑风谷退走，数据库旧版第二章正文。"),
            (3, "青溪卖菜", "数据库旧版第三章：姜璃卖菜遇见少女，未提引水草图垫筐。"),
            (4, "巷口护账", "第4章待审正文：秦宝儿抱紧账册，认出姜璃背筐底下的引水草图与落霞山泥。"),
            (5, "后文剧透章", "第5章才出现的太古禁碑秘密。"),
        ]
        for no, title, txt in chapters:
            self.db.ex(
                "INSERT INTO chapter(project_id,no,title,status,text,summary,word_count) VALUES(?,?,?,'drafted',?,?,?)",
                (self.pid, no, title, txt, f"第{no}章摘要：{txt[:20]}", len(txt)),
            )
        # 世界观道具：第 2 章已知地契，第 5 章才出现的后文禁碑
        self.db.ex(
            "INSERT INTO world_entry(project_id,category,name,detail,importance,first_chapter) VALUES(?,?,?,?,?,?)",
            (self.pid, "item", "黑风谷地契", "第2章姜璃捡到的盖印地契", 4, 2),
        )
        self.db.ex(
            "INSERT INTO world_entry(project_id,category,name,detail,importance,first_chapter) VALUES(?,?,?,?,?,?)",
            (self.pid, "item", "万年寒玉禁碑", "第5章才立起的禁碑，严禁提前剧透", 5, 5),
        )
        self.db.ex(
            "INSERT INTO timeline_event(project_id,chapter_no,seq,story_time,title,detail,participants) VALUES(?,?,?,?,?,?,?)",
            (self.pid, 3, 1, "深秋初三", "姜璃下山卖菜", "姜璃背菜下山抄近路", "姜璃"),
        )
        self.db.ex(
            "INSERT INTO timeline_event(project_id,chapter_no,seq,story_time,title,detail,participants) VALUES(?,?,?,?,?,?,?)",
            (self.pid, 5, 1, "立冬次日", "青松谷立禁碑", "后文大事件，不能出现在第4章提示词里", "清虚真人"),
        )
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self._tmp.cleanup()

    def test_ch43_repeated_action_and_ch47_quote_count_show_line_numbers_and_compare_chapters(self):
        # 1) 第 43 章重复摸腰：应精确检出触发行号与对比前章（第 41、42 章）
        rep43 = scorer.score_chapter(
            CH43_SAMPLE,
            chapter_no=43,
            prev_texts=[(41, CH41_SAMPLE), (42, CH42_SAMPLE)],
            prev_sources=[{"no": 41, "source": "数据库收录正文"}, {"no": 42, "source": "数据库收录正文"}],
            min_score=60,
        )
        cross_deds = [d for d in rep43["deductions"] if d.get("rule") == "CROSS_CHAPTER_REPEAT"]
        self.assertTrue(cross_deds, "应检出跨章重复动作『往空空如也的腰间一摸』")
        self.assertIn(5, cross_deds[0]["lines"])  # CH43_SAMPLE 第 5 行
        self.assertEqual(cross_deds[0]["compare_chapters"], [41, 42])
        rendered43 = scorer.format_score_report(rep43, verbose=True)
        self.assertIn("行号:L5", rendered43)
        self.assertIn("对比:第41、42章", rendered43)
        self.assertIn("往空空如也的腰间一摸", rendered43)

        # 2) 第 47 章铭文字数：应精确检出“标为16字，实际22字”与原始行号 L5
        rep47 = scorer.score_chapter(CH47_SAMPLE, chapter_no=47, min_score=60)
        q_deds = [d for d in rep47["deductions"] if d.get("rule") == "QUOTE_COUNT"]
        self.assertTrue(q_deds, "应检出第47章铭文字数矛盾")
        self.assertEqual(q_deds[0]["lines"], [5])  # CH47_SAMPLE 第 5 行是古篆原句
        rendered47 = scorer.format_score_report(rep47, verbose=True)
        self.assertIn("行号:L5", rendered47)
        self.assertIn("标为16字，实际为22个汉字", rendered47)

    def test_editorial_review_validates_choices_consequences_and_rejects_bad_quotes_or_stale_hash(self):
        # 以第 31 章秦宝儿的选择与后果为例：支持离线回读 JSON 并校验引文和正文版本
        body = review.get_text(None, str(self._write_tmp("ch0031_draft.md", CH31_QIN_SAMPLE)))
        h = text_digest(body)
        good_review = {
            "chapter_no": 31,
            "text_hash": h,
            "four_questions": {
                "action": {"answer": "秦宝儿未当场拆穿虚报单价，而是借缺角木印货单逼出暗账", "evidence": "秦宝儿合上泛黄的秘账，没有当场拆穿万宝楼执事虚报灵米单价的猫腻。"},
                "payoff": {"answer": "缺角木印再次作为威慑筹码推进", "evidence": "她故意把盖着缺角木印的货单推到桌沿"},
                "hook": {"answer": "总阁追责后万宝楼势必反扑", "evidence": "事后反被总阁追责丢了管事印。"},
                "reward": {"answer": "拿到三家分号暗账与粮道底册", "evidence": "执事额头渗出冷汗，当场交出三家分号的暗账"},
            },
            "character_choices": [
                {
                    "character": "秦宝儿",
                    "choice": "不直接揭穿小额虚报，而是顺势施压索要东荒七宗粮道底册",
                    "consequence": "执事被迫交出三家分号暗账并在事后丢掉管事印",
                    "evidence": "她故意把盖着缺角木印的货单推到桌沿，微笑道：“这批货按旧价结，但东荒七宗的粮道折子，我要先看底册。”",
                }
            ],
            "repetition": [],
            "continuity_issues": [],
            "style": {"score": 8, "evidence": "执事额头渗出冷汗，当场交出三家分号的暗账", "reason": "动作克制，有商战算计感"},
            "ai_tone": {"score": 2, "evidence": "", "reason": "套话较少"},
            "issues": [],
            "item_events": [],
        }
        validated = review.validate(good_review, body, mode="editor", chapter_no=31)
        self.assertEqual(validated["verified_text_hash"], h)
        self.assertEqual(validated["character_choices"][0]["character"], "秦宝儿")

        # 伪造引文必须被拦截
        bad_quote = json.loads(json.dumps(good_review))
        bad_quote["character_choices"][0]["evidence"] = "正文里根本不存在的一句假引文"
        with self.assertRaisesRegex(ValueError, "审查引文未出现在当前版本正文"):
            review.validate(bad_quote, body, mode="editor", chapter_no=31)

        # 旧版本 text_hash 必须被拦截
        stale_hash = json.loads(json.dumps(good_review))
        stale_hash["text_hash"] = "0000000000000000"
        with self.assertRaisesRegex(ValueError, "正文版本"):
            review.validate(stale_hash, body, mode="editor", chapter_no=31)

    def test_review_prefers_adjacent_revised_draft_labels_source_and_avoids_future_spoilers(self):
        # 候选目录只有精修后的第 3 章（新增了“引水草图垫筐”），没有第 2 章
        cand_dir = self.root / "candidates"
        cand_dir.mkdir()
        revised_ch3 = "# 第3章 精修卖菜\n\n姜璃用老观主的引水草图垫住菜筐底，三文一斤叫卖，见官道堵车才抄近路。\n"
        (cand_dir / "ch0003_draft.md").write_text(revised_ch3, encoding="utf-8")

        ch4 = self.db.one("SELECT text FROM chapter WHERE project_id=? AND no=4", (self.pid,))
        _, user_with_dir = review.build_prompt(
            self.db, self.pid, self.project, self.cfg, 4, ch4["text"], mode="editor", draft_dir=cand_dir
        )
        # 第 3 章应读候选目录精修稿，第 2 章应回退数据库收录正文，并清楚标明来源
        self.assertIn("引水草图垫住菜筐底", user_with_dir)
        self.assertIn("来源：候选目录", user_with_dir)
        self.assertIn("来源：数据库收录正文（第2章）", user_with_dir)
        # 携带前文已定道具与时间线（黑风谷地契 / 深秋初三），且绝不剧透第 5 章（万年寒玉禁碑 / 青松谷立禁碑）
        self.assertIn("黑风谷地契", user_with_dir)
        self.assertIn("深秋初三", user_with_dir)
        self.assertNotIn("万年寒玉禁碑", user_with_dir)
        self.assertNotIn("青松谷立禁碑", user_with_dir)

        # 不传候选目录时，第 3 章回退数据库旧版正文
        _, user_db_only = review.build_prompt(
            self.db, self.pid, self.project, self.cfg, 4, ch4["text"], mode="editor", draft_dir=None
        )
        self.assertIn("数据库旧版第三章", user_db_only)
        self.assertIn("来源：数据库收录正文（第3章）", user_db_only)

        # 写作上下文 build_context 同样不能把第 5 章的高重要度世界观词条剧透给第 4 章
        ctx4 = context.build_context(self.db, self.pid, 4, self.cfg, self.project)
        self.assertNotIn("万年寒玉禁碑", ctx4["sections"].get("world", ""))

    def test_zhuque_versioned_compare_and_side_by_side_quality_report_with_mock_api(self):
        before_json = self.root / "before_zhuque.json"
        combined_md = self.root / "combined_quality.md"
        rev_json = self.root / "ch4_review.json"

        ch4_body = self.db.val("SELECT text FROM chapter WHERE project_id=? AND no=4", (self.pid,))
        rev_data = {
            "chapter_no": 4,
            "verified_text_hash": text_digest(ch4_body),
            "four_questions": {
                "action": {"answer": "秦宝儿抱紧账册借机求援", "evidence": "秦宝儿抱紧账册"},
                "payoff": {"answer": "承接引水草图", "evidence": "引水草图"},
                "hook": {"answer": "账册秘密待揭", "evidence": "秦宝儿抱紧账册"},
                "reward": {"answer": "顺利接上落霞山线", "evidence": "落霞山泥"},
            },
            "character_choices": [
                {"character": "秦宝儿", "choice": "护住账册不交", "consequence": "保住商战底牌", "evidence": "秦宝儿抱紧账册"}
            ],
            "repetition": [{"chapter_no": 3, "detail": "小巷追逐节奏略近", "evidence": "认出姜璃背筐底下的引水草图"}],
            "continuity_issues": [],
            "style": {"score": 8, "evidence": "秦宝儿抱紧账册", "reason": "干脆利落"},
            "ai_tone": {"score": 3, "evidence": "", "reason": "较自然"},
            "issues": [{"severity": "low", "kind": "节奏", "message": "可删去重复解释", "evidence": "落霞山泥", "fix": "留一眼认出即可"}],
        }
        rev_json.write_text(json.dumps(rev_data, ensure_ascii=False, indent=2), encoding="utf-8")

        res_before = {"human": 0.10, "ai": 0.70, "suspected": 0.20, "tokens": 300,
                      "segments": [{"text": "旧版测试片段", "label": 1, "conf": 0.88}]}
        res_after = {"human": 0.55, "ai": 0.25, "suspected": 0.20, "tokens": 310,
                     "segments": [{"text": "改稿后测试片段", "label": 0, "conf": 0.91}]}

        with mock.patch.dict(os.environ, {"MAKERS_MODELS_KEY": "fake-key"}):
            with mock.patch("novelkit.zhuque.classify", return_value=res_before):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc1 = cli.main(["--db", str(self.db_path), "-p", "demo", "detect", "--chapter", "4", "--zhuque", "--out", str(before_json)])
                self.assertEqual(rc1, 0)

            # 改写第 4 章正文后再次显式跑朱雀，并对比旧报告 + 附加编辑审读 JSON
            new_ch4 = ch4_body + "\n\n她抬眼扫过巷口石阶，把账册折角按进袖袋里。"
            self.db.ex("UPDATE chapter SET text=? WHERE project_id=? AND no=4", (new_ch4, self.pid))
            self.db.commit()

            with mock.patch("novelkit.zhuque.classify", return_value=res_after):
                buf2 = io.StringIO()
                with redirect_stdout(buf2):
                    rc2 = cli.main([
                        "--db", str(self.db_path), "-p", "demo", "detect",
                        "--chapter", "4", "--zhuque",
                        "--compare", str(before_json),
                        "--review-json", str(rev_json),
                        "--out", str(combined_md),
                    ])
                self.assertEqual(rc2, 0)

        before_rep = json.loads(before_json.read_text(encoding="utf-8"))
        self.assertEqual(before_rep["chapters"][0]["text_hash"], text_digest(ch4_body))
        self.assertEqual(before_rep["chapters"][0]["zhuque"]["ai"], 0.70)

        md = combined_md.read_text(encoding="utf-8")
        self.assertIn("改稿前后版本对比", md)
        self.assertIn("10.00%→55.00% (+45.00%)", md)
        self.assertIn("70.00%→25.00% (-45.00%)", md)
        self.assertIn("质量合表：朱雀检测与编辑审读并排对照", md)
        # 各自保留独立证据
        self.assertIn("朱雀检测证据", md)
        self.assertIn("改稿后测试片段", md)
        self.assertIn("编辑审读证据", md)
        self.assertIn("人物选择·秦宝儿", md)
        self.assertIn("秦宝儿抱紧账册", md)

    def _write_tmp(self, name: str, content: str) -> Path:
        p = self.root / name
        p.write_text(content, encoding="utf-8")
        return p


if __name__ == "__main__":
    unittest.main()
