"""Project-scoped preference ledger; pending craft cases, never self-approved."""
from __future__ import annotations

import json

from . import craft_memory, preference_learning as pl
from .workflow import digest

ACTION = 'aesthetic_preference_v2'


def list_records(db, pid):
    cases = {r['id']: r['status'] for r in craft_memory.list_cases(db,pid)}
    return [dict(r, case_status=cases.get(r['case_id'])) for r in (
        json.loads(row['detail']) for row in db.q('SELECT detail FROM run_log WHERE project_id=? AND action=? ORDER BY id',(pid,ACTION)))]


def queue(db, pid, pair, report):
    p = pl.verify(pair)
    r = pl.validate_report(p,report)
    if report != r:
        raise ValueError('报告状态或规范字段无效')
    rid = digest(r)
    with db.transaction():
        # Same pair cannot manufacture independent support by repeated votes or reversed input.
        for old in list_records(db,pid):
            if old['pair_id'] == p['pair_id']:
                if old['report_id'] != rid:
                    raise ValueError('该比较已有记录；不能覆盖或重复累计支持')
                return old
        case_id = None
        if r['lesson'] is not None:
            l = r['lesson']
            reason = l['reason']+'；适用：'+l['conditions']+'；例外：'+l['exceptions']
            if len(reason)>500:
                raise ValueError('经验及适用范围过长')
            data = dict(situation=l['situation'],weak=l['weak'],preferred=l['preferred'],reason=reason,tags=l['tags'])
            case_id = craft_memory.add(db,pid,'case',data,'aesthetic:'+p['pair_id']+':'+rid)
        row = dict(pair_id=p['pair_id'], report_id=rid, kind=p['kind'], versions=[digest(t) for t in p['texts']],
                   status=r['status'], evaluator=r['evaluator'], winner=r['winner'], case_id=case_id,
                   votes=r['votes'], lesson=r['lesson'])
        db.log(pid,ACTION,json.dumps(row,ensure_ascii=False))
        return dict(row,case_status='pending' if case_id is not None else None)
