import tempfile
import unittest
from pathlib import Path

from novelkit import corpus_study as cs, literary_study


class CorpusTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.path=Path(self.tmp.name)/'novel.txt'
        self.body='这是一段用于检查章节定位的测试文字。'*20
        self.path.write_bytes(('序章\r\n'+''.join(f'第{i}章 标题{i}\r\n{self.body}{i}\r\n' for i in range(1,9))).encode('gb18030'))

    def tearDown(self):
        self.tmp.cleanup()

    def test_encoding_offsets_and_bounded_packets(self):
        m=cs.index(self.path,'书','作者',expected_end=8)
        self.assertEqual(m['encoding'],'gb18030')
        self.assertEqual(len(m['segments']),8)
        self.assertEqual(m['missing_numbers'],[])
        self.assertEqual(m['segments'][0]['heading_line'],2)
        p=cs.sample(m,opening=2,strata=2,budget=3000)
        self.assertLessEqual(p['total_chars'],3000)
        self.assertEqual(p,cs.sample(m,opening=2,strata=2,budget=3000))
        packets=list(cs.packets(self.path,m,p,rights='authorized_for_analysis'))
        self.assertEqual(len(packets),len(p['selected']))
        self.assertTrue(all(literary_study.verify_source(x)==x for x in packets))
        self.assertTrue(all('normalized_offsets=' in x['locator'] for x in packets))

    def test_anomalies_preserved_not_renumbered(self):
        self.path.write_text(f'第1章 甲\n{self.body}\n第②章 乙\n{self.body}\n第2章 丙\n{self.body}乙\n    第99章\n短\n第4章 丁\n{self.body}丁',encoding='utf-8')
        m=cs.index(self.path,'书','作者',expected_end=4)
        self.assertEqual([r['number'] for r in m['segments']],[1,2,2,99,4])
        self.assertEqual(m['missing_numbers'],[3])
        self.assertIn('noncanonical_number',m['segments'][1]['flags'])
        self.assertIn('identical_body',m['segments'][0]['flags'])
        self.assertIn('possible_split_body',m['segments'][2]['flags'])
        self.assertIn('out_of_range',m['segments'][3]['flags'])
        self.assertEqual(cs.sample(m)['selected'],[])

    def test_mutated_source_and_plan_refused(self):
        m=cs.index(self.path,'书','作者',expected_end=8);p=cs.sample(m)
        with self.assertRaises(ValueError):list(cs.packets(self.path,m,dict(p,total_chars=0),rights='authorized_for_analysis'))
        with self.assertRaises(ValueError):list(cs.packets(self.path,m,p,rights='unknown'))
        self.path.write_bytes(self.path.read_bytes()+b'changed')
        with self.assertRaises(ValueError):list(cs.packets(self.path,m,p,rights='authorized_for_analysis'))

    def test_no_guess_for_unknown_format(self):
        self.path.write_text('没有可识别的章节格式',encoding='utf-8')
        with self.assertRaises(ValueError):cs.index(self.path,'书','作者')
