"""Periodic evidence-bound phase review and persistent candidate clue lifecycle."""
from __future__ import annotations

import json
from . import deep_study as ds, study_lifecycle as life
from .external import ExternalLLM
from .llm import MockLLM
from .workflow import digest

SYSTEM = """你是长篇研读编辑。当前窗口是定期检查点，不是天然剧情阶段。只依据已研读报告及其原文证据，不补写未读内容。判断局部阶段仍open、已closed或uncertain，说明具体变化。追踪可检验的故事疑问或承诺：new须是本窗口建立的线索，progressed须有新进展，resolved须有明确兑现证据；没有变化则不更新。既有线索只引用offered中的id，不重复创建。对含糊证据不要标记resolved。所有结果均是候选解释而非事实认证。返回JSON：basis照抄,boundary(open/closed/uncertain),summary,updates:[{id,question,status(open/progressed/resolved),reason,refs:[{unit,observation}]}]。最多6项；新id为Q{end}-{从1开始的新增序号}；既有question原样保留。refs为当前窗口1至4条有效观察编号，证据来自不同观察，不得使用未读内容。可以不更新任何线索。"""


def window_size(every):
    if type(every) is not int or not 2 <= every <= 12:
        raise ValueError('阶段检查间隔须为2至12单元')
    return every


def payload(m, history, state, start, end):
    # Bounded offer: retain all other unresolved clues in state, not in this prompt.
    active = [x for x in state.values() if x['status'] != 'resolved']
    active.sort(key=lambda x: (x['created'], x['id']))
    if len(active)>16:
        # Round-robin rotation by window start, rather than permanently hiding middle entries.
        pos=(start-1)%len(active)
        active=(active[pos:]+active[:pos])[:16]
    def evidence(refs):
        return [dict(ref, evidence=history[ref['unit']-1]['observations'][ref['observation']-1]['evidence']) for ref in refs]
    offered=[dict(x,anchor_evidence=evidence(x['anchor']),latest_evidence=evidence(x['refs'])) for x in active]
    units = [dict(unit=i, report_id=digest(history[i-1]), report=history[i-1]) for i in range(start,end+1)]
    p = dict(plan_id=m['plan_id'], start=start, end=end, state_basis=digest(state), offered=offered, units=units)
    p['basis'] = digest([SYSTEM,p])
    return p


def validate(r,p,state):
    if not isinstance(r,dict) or r.get('basis') != p['basis'] or r.get('boundary') not in ('open','closed','uncertain'):
        raise ValueError('阶段报告版本或状态无效')
    updates=r.get('updates')
    if not isinstance(updates,list) or len(updates)>6:
        raise ValueError('线索更新数量无效')
    sources={(u['unit'],i) for u in p['units'] if u['report']['kind'] in ('fiction','mixed') for i,x in enumerate(u['report']['observations'],1) if x['dimension']!='paratext'}
    offered={x['id'] for x in p['offered']}; seen=set(); new=0; clean=[]
    questions={x['question'] for x in state.values()}
    for x in updates:
        if not isinstance(x,dict): raise ValueError('线索更新无效')
        key=ds.field(x.get('id'),50); question=ds.field(x.get('question'),200); status=x.get('status')
        if key in seen: raise ValueError('重复线索更新')
        seen.add(key)
        if key in state:
            if key not in offered or question != state[key]['question'] or status not in ('progressed','resolved'):
                raise ValueError('既有线索状态变更无效')
        else:
            new+=1
            if key!=f"Q{p['end']}-{new}" or status!='open' or question in questions:
                raise ValueError('新增线索编号或状态无效')
            questions.add(question)
        refs=x.get('refs')
        if not isinstance(refs,list) or not 1<=len(refs)<=4: raise ValueError('线索缺少当前证据')
        keys=[]
        for ref in refs:
            if not isinstance(ref,dict) or type(ref.get('unit')) is not int or type(ref.get('observation')) is not int: raise ValueError('线索证据无效')
            k=(ref['unit'],ref['observation'])
            if k not in sources or k in keys: raise ValueError('线索证据不在当前窗口或重复')
            keys.append(k)
        clean.append(dict(id=key,question=question,status=status,reason=ds.field(x.get('reason'),500),refs=[dict(unit=k[0],observation=k[1]) for k in keys]))
    return dict(basis=p['basis'],boundary=r['boundary'],summary=ds.field(r.get('summary'),1200),updates=clean)


def apply(state,r,end):
    for x in r['updates']:
        old=state.get(x['id'])
        state[x['id']]=dict(id=x['id'],question=x['question'],status=x['status'],created=old['created'] if old else end,
                           last=end,anchor=old['anchor'] if old else x['refs'],refs=x['refs'],reason=x['reason'])


def initialize(db,every):
    window_size(every)
    with db:
        db.execute('CREATE TABLE IF NOT EXISTS phase_config (id INTEGER PRIMARY KEY CHECK(id=1), every INTEGER NOT NULL)')
        db.execute('CREATE TABLE IF NOT EXISTS phase_review (end_unit INTEGER PRIMARY KEY, start_unit INTEGER NOT NULL, report TEXT NOT NULL, report_id TEXT NOT NULL, evaluator TEXT NOT NULL)')
        db.execute('INSERT OR IGNORE INTO phase_config VALUES(1,?)',(every,))
        if db.execute('SELECT every FROM phase_config WHERE id=1').fetchone()[0]!=every:
            raise ValueError('阶段检查间隔已绑定，不能静默更改')


def replay(db,m,history,every):
    initialize(db,every);life.assert_history(db,history);state={};cursor=0
    for end,start,raw,h,evaluator in db.execute('SELECT end_unit,start_unit,report,report_id,evaluator FROM phase_review ORDER BY end_unit'):
        if start!=cursor+1 or end!=min(cursor+every,len(m['units'])) or end>len(history):
            raise ValueError('阶段检查记录缺口或越界')
        p=payload(m,history,state,start,end);r=json.loads(raw)
        if validate(r,p,state)!=r or digest(r)!=h or not evaluator.strip(): raise ValueError('阶段检查记录损坏')
        apply(state,r,end);cursor=end
    return cursor,state


def advance(db,m,history,llm,evaluator,every=4):
    if isinstance(llm,MockLLM): raise ValueError('正式阶段分析不使用Mock模型')
    evaluator=ds.field(evaluator,150);cursor,state=replay(db,m,history,every)
    end=min(cursor+every,len(m['units']))
    if end<=cursor or end>len(history): return dict(cursor=cursor,new_phases=0,clues=len(state),due=False)
    p=payload(m,history,state,cursor+1,end);user=json.dumps(p,ensure_ascii=False)
    if len(SYSTEM)+len(user)>60000: raise ValueError('阶段报告输入超过60000字符')
    if isinstance(llm,ExternalLLM): llm.chapter=end
    r=validate(llm.json(SYSTEM,user,task='study_phase',retries=0),p,state)
    with life.atomic(db):
        life.assert_history(db,history)
        db.execute('INSERT INTO phase_review VALUES(?,?,?,?,?)',(end,cursor+1,json.dumps(r,ensure_ascii=False),digest(r),evaluator))
    apply(state,r,end)
    return dict(cursor=end,new_phases=1,clues=len(state),due=end<len(m['units']) and min(end+every,len(m['units']))<=len(history),boundary=r['boundary'])
