"""Opt-in book, volume and arc competition; produces proposals, never canon."""
from __future__ import annotations

import argparse
from contextlib import closing
import json
from pathlib import Path
import re
import unicodedata

from .creative_competition import _blind, _strings
from .workflow import digest

SCOPES = {
    'book': '比较整书核心卖点、主角长期欲望、阶段兑现后的发展空间；测试不新增金手指、不依赖拖延谜团时能否继续。',
    'volume': '比较一卷的阶段目标、对手独立诉求、跨章积累与高潮，以及卷末处境变化；不靠反复升级敌人。',
    'arc': '比较连续事件的主动发起者、冲突机制、具体行动、结果与后续因果；不是只换地图和道具。',
}
PITCH = ('id', 'development', 'mechanism', 'protagonist', 'opposition', 'appeal', 'payoff', 'future', 'stress_test')
STAGE = ('goal', 'event', 'payoff', 'consequence', 'bridge')
CHAPTER = ('title', 'goal', 'conflict', 'turn', 'hook')


def normalized(text):
    return ''.join(c for c in unicodedata.normalize('NFKC', text).casefold() if c.isalnum())


def _json(data):
    return json.dumps(data, ensure_ascii=False)


def _input(scope, brief, start, count):
    if scope not in SCOPES or type(start) is not int or start < 1 or type(count) is not int or not 1 <= count <= 20:
        raise ValueError('范围无效：book/volume/arc；起始章>=1，每次1至20章')
    if not isinstance(brief, dict):
        raise ValueError('策划简报必须为对象')
    _strings(brief, ('genre', 'premise', 'goal'), 8000)
    if len(_json(brief)) > 40000:
        raise ValueError('策划简报超过40000字符，请先整理历史证据')
    if scope == 'book' and start != 1:
        raise ValueError('整书竞争从第1章开始；已有正文使用卷级或剧情级')
    return dict(scope=scope, brief=brief, start=start, count=count)


def propose(llm, request):
    basis = digest(request)
    system = ('你是小说创意作者，不负责选稿。简报中的已确认事实与作者约束不可改写，已有大纲只是候选计划。'
              + SCOPES[request['scope']] + ' 提出三个真正不同的故事方向。允许成功和享受成果，不强制代价或和解。'
              'stress_test写出删掉惯用解法、新敌人或新设定后的具体可发展事件，而非宣称能写百万字。'
              '返回JSON：basis（照抄），pitches:[{id,development,mechanism,protagonist,opposition,appeal,payoff,future,stress_test}]。')
    data = llm.json(system, _json(dict(basis=basis, **request)), task='story_diverge')
    rows = data.get('pitches') if isinstance(data, dict) and data.get('basis') == basis else None
    if not isinstance(rows, list) or len(rows) != 3:
        raise ValueError('高层创意需要三个候选及正确版本')
    for row in rows:
        _strings(row, PITCH)
    for key in ('id', 'development', 'mechanism'):
        values = [normalized(r[key]) for r in rows]
        if not all(values) or len(set(values)) != 3:
            raise ValueError('候选编号、剧情或机制重复')
    return [{k: r[k] for k in PITCH} for r in rows]


def select(llm, request, rows):
    mapping, public = _blind(rows)
    basis = digest([request, public])
    system = ('你是匿名选稿编辑，比较实际阅读价值而不只是逻辑完整。检查主角是否不可替代、卖点是否兑现、'
              '情绪及后续故事是否有吸引力。逐项给出具体优势、最大风险及候选原文中的逐字证据。'
              '逐对检查事件机制是否实质不同，不能用文字差异代替故事差异。'
              '若无值得发展的候选，或仍存在机制重复，可不选。'
              'JSON：basis（照抄）, assessments:[{label,feasible,appeal,risk,evidence}], '
              'pairs:[{labels:[A,B],distinct,reason}]（覆盖AB、AC、BC），winner（A/B/C或null）, reason。')
    data = llm.json(system, _json(dict(basis=basis, request=request, candidates=public)), task='story_select')
    _strings(data, ('basis', 'reason'))
    if data['basis'] != basis or 'winner' not in data or (data['winner'] is not None and (not isinstance(data['winner'], str) or data['winner'] not in mapping)):
        raise ValueError('选稿版本或胜出标签无效')
    assessments, pairs = data.get('assessments'), data.get('pairs')
    if not isinstance(assessments, list) or len(assessments) != 3 or not isinstance(pairs, list) or len(pairs) != 3:
        raise ValueError('必须评价三个候选和三组机制差异')
    seen, feasible = set(), set()
    for r in assessments:
        _strings(r, ('label', 'appeal', 'risk', 'evidence'))
        label = r['label']
        if label not in mapping or label in seen or type(r.get('feasible')) is not bool:
            raise ValueError('候选评价无效')
        if len(r['evidence'].strip()) < 4 or not any(r['evidence'] in v for v in public[label].values()):
            raise ValueError('选稿证据不是对应候选的原文')
        seen.add(label)
        if r['feasible']:
            feasible.add(label)
    seen_pairs = set()
    for r in pairs:
        _strings(r, ('reason',))
        labels = r.get('labels')
        if not isinstance(labels, list) or len(labels) != 2 or not all(isinstance(x, str) and x in mapping for x in labels) or labels[0] == labels[1] or type(r.get('distinct')) is not bool:
            raise ValueError('机制比较无效')
        pair = tuple(sorted(labels))
        if pair in seen_pairs:
            raise ValueError('机制比较重复')
        seen_pairs.add(pair)
    winner = data['winner']
    if winner is not None and winner not in feasible:
        raise ValueError('不得选中不可行方案')
    # A valid negative decision is a result, not a retry loop.
    distinct = all(r['distinct'] for r in pairs)
    return dict(selected_id=mapping[winner]['id'] if winner is not None and distinct else None,
                labels={k: v['id'] for k, v in mapping.items()}, report=data,
                blocked_reason='mechanism_overlap' if not distinct else 'no_winner' if winner is None else '')


def expand(llm, request, selected):
    basis = digest([request, selected])
    system = ('扩展已选方案，不改核心机制或已确认事实。'
              + SCOPES[request['scope']] + ' 给出2至7个连续阶段（整书为长线阶段，卷为阶段事件，arc为连续事件），'
              '每个阶段写具体事件、兑现、处境变化和通向下一阶段的因果；最后一项可为收束。'
              '另给指定起始章及准确数量的近期章节大纲，长线阶段不是全部章节，不写正文。'
              'JSON：basis（照抄）, stages:[{goal,event,payoff,consequence,bridge}], '
              'chapters:[{no,title,goal,conflict,turn,hook}]。')
    data = llm.json(system, _json(dict(basis=basis, request=request, selected=selected)), task='story_expand')
    if not isinstance(data, dict) or data.get('basis') != basis:
        raise ValueError('扩展未绑定胜出方案')
    stages, chapters = data.get('stages'), data.get('chapters')
    if not isinstance(stages, list) or not 2 <= len(stages) <= 7 or not isinstance(chapters, list) or len(chapters) != request['count']:
        raise ValueError('阶段或章节数量无效')
    for row in stages:
        _strings(row, STAGE)
    if len({normalized(r['event']) for r in stages}) != len(stages):
        raise ValueError('阶段事件重复')
    for no, row in enumerate(chapters, request['start']):
        _strings(row, CHAPTER)
        if type(row.get('no')) is not int or row['no'] != no:
            raise ValueError('章号必须准确且连续')
        if len(row['title']) > 40:
            raise ValueError('章名超过现有大纲存储上限')
    return dict(stages=[{k: r[k] for k in STAGE} for r in stages],
                chapters=[{k: r[k] for k in ('no', *CHAPTER)} for r in chapters])


def run(llm, scope, brief, start=1, count=5):
    request = _input(scope, brief, start, count)
    rows = propose(llm, request)
    selection = select(llm, request, rows)
    result = dict(schema='story-competition-v1', request=request, pitches=rows, selection=selection,
                  status='blocked', stages=[], chapters=[])
    if selection['selected_id'] is None:
        return result
    chosen = next(r for r in rows if r['id'] == selection['selected_id'])
    result.update(expand(llm, request, chosen), status='proposed')
    return result


def project_brief(db, project, brief, scope, start, count, cfg):
    """Attach existing context for forward planning; never plan over written chapters."""
    from .context import build_context
    pid = project['id']
    last = db.val("SELECT COALESCE(MAX(no),0) FROM chapter WHERE project_id=? AND trim(text)<>''", (pid,))
    if start != last + 1 or (scope == 'book' and last):
        raise ValueError('项目策划只允许从最后一篇已有正文的下一章开始')
    ctx = build_context(db, pid, start, cfg, project=project)
    planned = [dict(r) for r in db.q('SELECT no,title,outline FROM chapter WHERE project_id=? AND no BETWEEN ? AND ? ORDER BY no', (pid, start, start+count-1))]
    return dict(brief, project=project['slug'], genre=project['genre'] or brief.get('genre'),
                premise=project['premise'] or brief.get('premise'),
                project_context=ctx['sections'], existing_plans=planned,
                context_note='项目上下文来自现有记忆，可能有未核实摘要；已有大纲不是正文事实。简报中的作者确认事实优先。')


def main(argv=None):
    from .config import load_config
    from .db import DB
    from .llm import MockLLM, build_llm
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--scope', choices=tuple(SCOPES), required=True)
    ap.add_argument('--brief', type=Path, required=True)
    ap.add_argument('--start', type=int, default=1)
    ap.add_argument('--count', type=int, default=5)
    ap.add_argument('--db', type=Path)
    ap.add_argument('--project')
    ap.add_argument('--out', type=Path, required=True)
    a = ap.parse_args(argv)
    if bool(a.db) != bool(a.project):
        ap.error('--db 与 --project 必须同时提供')
    if a.out.exists():
        ap.error('输出已存在，不覆盖旧报告')
    brief = json.loads(a.brief.read_text(encoding='utf-8-sig'))
    _input(a.scope, brief, a.start, a.count)
    cfg = load_config()
    if a.db:
        if not a.db.is_file():
            ap.error('项目数据库不存在')
        with closing(DB(a.db, readonly=True)) as db:
            project = db.project(a.project)
            if not project:
                ap.error('项目不存在')
            brief = project_brief(db, project, brief, a.scope, a.start, a.count, cfg)
    model = build_llm(cfg)
    if isinstance(model, MockLLM):
        ap.error('需要真实模型接口；离线演示不生成创作报告')
    result = run(model, a.scope, brief, a.start, a.count)
    a.out.parent.mkdir(parents=True, exist_ok=True)
    with a.out.open('x', encoding='utf-8') as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(_json(dict(status=result['status'], output=str(a.out))))
    return 0 if result['status'] == 'proposed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
