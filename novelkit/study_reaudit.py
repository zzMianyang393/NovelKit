"""Bounded, evidence-bound audits of active study versions; no implicit provider usage."""
from __future__ import annotations

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from . import deep_study as ds, study_lifecycle as life, study_quality as quality
from .external import read_json
from .workflow import digest


def install(db):
    db.execute("""CREATE TABLE IF NOT EXISTS study_extra_audit (
        id TEXT PRIMARY KEY, unit INTEGER NOT NULL, version_id TEXT NOT NULL, epoch INTEGER NOT NULL,
        declared_reviewer TEXT NOT NULL, reviewer_key TEXT NOT NULL, decision TEXT NOT NULL, review TEXT NOT NULL,
        recorded_at TEXT DEFAULT CURRENT_TIMESTAMP, UNIQUE(version_id,reviewer_key))""")


def active_id(db, unit):
    formal=db.execute("SELECT candidate_id FROM study_formal WHERE unit=?",(unit,)).fetchone()
    if formal:return formal[0], 'formal'
    _, cutoff=life.clock(db)
    if cutoff is not None and unit>cutoff:raise ValueError('报告已隔离')
    old=db.execute("SELECT report_id FROM study WHERE unit=?",(unit,)).fetchone()
    if not old:raise ValueError('单元没有有效报告')
    return old[0], 'legacy_unreviewed'


def plan(db,m,text,*,rate=5,limit=3,scope='all'):
    if type(limit) is not int or not 1<=limit<=30 or type(rate) is not int or not 0<=rate<=100 or scope not in ('all','formal','legacy_unreviewed'):
        raise ValueError('抽查上限、比例或范围无效')
    history=[];ds.prefix(db,m,text,history=history)
    candidates=[]
    for n,r in enumerate(history,1):
        key,state=active_id(db,n)
        if scope!='all' and scope!=state:continue
        reviewed=db.execute("SELECT 1 FROM study_extra_audit WHERE version_id=? LIMIT 1",(key,)).fetchone()
        if reviewed:continue
        reasons=quality.audit_selection(m['plan_id'],n,r,sample_rate=rate)['reasons']
        if not reasons:continue
        risk=sum(x!='deterministic_sample' for x in reasons)
        candidates.append(((-risk,digest([m['plan_id'],n,'reaudit-order-v1'])),
                           dict(unit=n,version_id=key,layer=state,reasons=reasons)))
    candidates.sort(key=lambda x:x[0])
    return dict(eligible=len(candidates), limit=limit, sample_rate=rate, units=[x[1] for x in candidates[:limit]])


def request(db,m,text,unit,model):
    reviewer=ds.field(model,120).strip()
    history=[];ds.prefix(db,m,text,history=history)
    if type(unit) is not int or not 1<=unit<=len(history):raise ValueError('抽查须对应当前有效单元')
    key,state=active_id(db,unit)
    if db.execute("SELECT 1 FROM study_extra_audit WHERE version_id=? AND reviewer_key=?",(key,reviewer.casefold())).fetchone():
        raise ValueError('同一版本和声明标签已经抽查，不重复计入')
    epoch,_=life.clock(db)
    r=history[unit-1]
    p=ds.packet(m,text,unit,None)
    p['basis']=r['basis']
    inner=quality.review_request(p,r,version_id=key)
    envelope=dict(task='study_reaudit',unit=unit,version_id=key,epoch=epoch,
                  layer=state,declared_reviewer=reviewer,identity_verified=False,
                  system=inner['system'],payload=inner['payload'])
    return dict(envelope,request_id=digest(envelope)),inner


def submit(db,m,text,unit,model,request_id,reply,*, quarantine_on_revise=False):
    with life.atomic(db):
        req,inner=request(db,m,text,unit,model)
        if req['request_id']!=request_id:raise ValueError('抽查请求已失效；重新取得抽查任务')
        review=quality.validate_review(reply,inner)
        version=req['version_id']; model=req['declared_reviewer']; key=digest([request_id,review])
        db.execute("""INSERT INTO study_extra_audit
            (id,unit,version_id,epoch,declared_reviewer,reviewer_key,decision,review) VALUES(?,?,?,?,?,?,?,?)""",
            (key,unit,version,req['epoch'],model,model.casefold(),review['decision'],life.packed(review)))
        isolation=None
        if review['decision']=='revise' and quarantine_on_revise:
            isolation=life.invalidate(db,unit,'附加复核拒绝：'+key)
        return dict(status='recorded', audit_id=key, decision=review['decision'],
                    version_id=version, isolation=isolation, identity_verified=False)


def comparison(db,unit):
    rows=db.execute("""SELECT version_id,declared_reviewer,decision,review FROM study_extra_audit
                       WHERE unit=? ORDER BY version_id,rowid""",(unit,))
    by_version={}
    for key,model,decision,raw in rows:
        r=json.loads(raw)
        claims={x['target']:x['verdict'] for x in r['factual']['checks']}
        craft={x['target']:x['status'] for x in r['creative']['checks']}
        by_version.setdefault(key,[]).append(dict(declared_reviewer=model,decision=decision,factual=claims,creative=craft))
    return [dict(version_id=key,reviews=results,
                 decision_disagreement=len({x['decision'] for x in results})>1,
                 factual_disagreements=sorted(t for t in results[0]['factual']
                     if len({x['factual'][t] for x in results})>1),
                 creative_disagreements=sorted(t for t in results[0]['creative']
                     if len({x['creative'][t] for x in results})>1),
                 identity_verified=False) for key,results in by_version.items()]


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('file',type=Path);p.add_argument('plan',type=Path);p.add_argument('--db',type=Path,required=True)
    sub=p.add_subparsers(dest='cmd',required=True)
    a=sub.add_parser('shortlist');a.add_argument('--sample-rate',type=int,default=5)
    a.add_argument('--limit',type=int,default=3);a.add_argument('--scope',choices=('all','formal','legacy_unreviewed'),default='all')
    for name in ('next','submit','compare'):
        a=sub.add_parser(name);a.add_argument('--unit',type=int,required=True)
        if name!='compare':a.add_argument('--model',required=True)
        if name=='submit':
            a.add_argument('--response',type=Path,required=True)
            a.add_argument('--quarantine-on-revise',action='store_true')
    a=p.parse_args(argv)
    try:
        m=read_json(a.plan);text=ds.verified(a.file,m)
        with closing(ds.connect(a.db,m)) as db:
            install(db)
            if a.cmd=='shortlist':r=plan(db,m,text,rate=a.sample_rate,limit=a.limit,scope=a.scope)
            elif a.cmd=='compare':r=dict(unit=a.unit,versions=comparison(db,a.unit))
            elif a.cmd=='next':r=dict(status='waiting', request=request(db,m,text,a.unit,a.model)[0])
            else:
                reply=read_json(a.response)
                r=submit(db,m,text,a.unit,a.model,reply['request_id'],reply['report'],quarantine_on_revise=a.quarantine_on_revise)
        print(json.dumps(r,ensure_ascii=True));return 0
    except (ValueError,TypeError,KeyError,OSError,sqlite3.Error) as e:
        print(json.dumps(dict(status='blocked',error=str(e)),ensure_ascii=True));return 1


if __name__=='__main__':raise SystemExit(main())
