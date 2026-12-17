"""Link reviewed study to tentative craft cases and original blind trials."""
from __future__ import annotations

import argparse
from contextlib import closing
import json
from pathlib import Path
import re
import secrets
import sqlite3

from . import benchmark, craft_memory as cm, deep_study as ds, learning, study_reaudit as ra
from .db import DB
from .external import read_json, write_json
from .workflow import digest


def init(db):
    db.ex("""CREATE TABLE IF NOT EXISTS study_craft_link (
        case_id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL, study_db TEXT NOT NULL,
        plan_id TEXT NOT NULL, unit INTEGER NOT NULL, version_id TEXT NOT NULL, target TEXT NOT NULL)""")
    db.ex("""CREATE TABLE IF NOT EXISTS study_craft_result (
        trial_id TEXT PRIMARY KEY, case_id INTEGER NOT NULL, pair_key TEXT UNIQUE NOT NULL,
        outcome TEXT NOT NULL, result TEXT NOT NULL)""")


def link(db,pid,cid):
    if not db.val("SELECT 1 FROM sqlite_master WHERE type='table' AND name='study_craft_link'"):
        return None
    return db.one("SELECT * FROM study_craft_link WHERE project_id=? AND case_id=?", (pid,cid))


def source_live(row):
    try:
        with closing(sqlite3.connect(Path(row['study_db']).resolve().as_uri()+'?mode=ro',uri=True,timeout=1)) as study:
            meta=study.execute("SELECT plan_id FROM meta WHERE id=1").fetchone()
            real=study.execute("""SELECT 1 FROM study_formal f JOIN study_audit a ON a.candidate_id=f.candidate_id
                                WHERE f.unit=? AND f.candidate_id=? AND a.decision='pass'""",
                               (row['unit'],row['version_id'])).fetchone()
            return meta==(row['plan_id'],) and bool(real)
    except (OSError,sqlite3.Error,ValueError):
        return False


def proposed_case(db,pid,filename,plan_path,study_path,unit,observation,data):
    if Path(study_path).resolve()==Path(db.path).resolve():
        raise ValueError('研读库与写作库必须分离')
    if not isinstance(data,dict) or 'evidence' in data:
        raise ValueError('提炼只用抽象手法，不存原著引文')
    useful=cm._validate('lesson',data)
    m=read_json(plan_path); text=ds.verified(filename,m)
    with closing(ds.connect(study_path,m)) as study:
        history=[];ds.prefix(study,m,text,history=history)
        if type(unit) is not int or not 1<=unit<=len(history):
            raise ValueError('不是有效的研读单元')
        if type(observation) is not int or not 1<=observation<=len(history[unit-1]['observations']):
            raise ValueError('观察编号从1开始')
        key,kind=ra.active_id(study,unit)
        if kind!='formal':raise ValueError('旧版或候选稿未通过双审，不能提炼为经验')
        target=f'observations[{observation-1}]'
        review=json.loads(study.execute("SELECT report FROM study_audit WHERE candidate_id=?",(key,)).fetchone()[0])
        if not any(x['target']==target and x['status']=='pass' for x in review['creative']['checks']):
            raise ValueError('该观察未通过创作价值审核')
        # Guard substantial literal carryover. This check does not prove originality.
        u=m['units'][unit-1];body=text[u['start']:u['end']]
        def zh(x):return ''.join(re.findall('[㐀-鿿]',x))
        orig=zh(body)
        for value in [useful[k] for k in cm.FIELDS]+useful['tags']:
            plain=zh(value)
            if any(plain[i:i+16] in orig for i in range(len(plain)-15)):
                raise ValueError('经验含长段原文措辞，需换成可迁移的抽象描述')
        with db.transaction():
            init(db)
            source='study:'+m['plan_id']+':'+key+':'+target
            cid=cm.add(db,pid,'lesson',useful,source)
            db.ex("""INSERT OR IGNORE INTO study_craft_link VALUES(?,?,?,?,?,?,?)""",
                  (cid,pid,str(Path(study_path).resolve()),m['plan_id'],unit,key,target))
        return dict(case_id=cid,version_id=key,status='pending')



def relink(db,pid,cid,new_path):
    """Replace only a moved, version-identical private study database path."""
    with db.transaction():
        row=link(db,pid,cid)
        target=Path(new_path).resolve()
        if not row or not target.is_file() or target==Path(db.path).resolve():
            raise ValueError('需要原经验及可访问的独立研读库')
        proposed=dict(row,study_db=str(target))
        if not source_live(proposed):
            raise ValueError('原报告版本、研读计划或有效状态不同，不能重绑')
        db.ex("UPDATE study_craft_link SET study_db=? WHERE project_id=? AND case_id=?",
              (str(target),pid,cid))
        return dict(case_id=cid,version_id=row['version_id'],status='relinked')


def trial_copies(db,pid,cid,control,treatment):
    row=link(db,pid,cid)
    case=db.one('SELECT status FROM craft_case WHERE project_id=? AND id=?',(pid,cid))
    if not row or not source_live(row) or not case or case['status'] not in ('pending','approved'):
        raise ValueError('经验无效、已淘汰或来源不再有效')
    v1,v2=map(lambda p:Path(p).resolve(),(control,treatment))
    if v1==v2 or any(x.exists() or x==Path(db.path).resolve() for x in (v1,v2)):
        raise ValueError('实验需要两个不存在的独立库路径')
    trial=secrets.token_hex(16)
    made=[]
    try:
        for role,p in (('control',v1),('treatment',v2)):
            p.parent.mkdir(parents=True,exist_ok=True)
            with p.open('xb'):pass
            made.append(p)
            with closing(sqlite3.connect(p)) as copy:
                db.conn.backup(copy)
                with copy:
                    copy.execute("""CREATE TABLE IF NOT EXISTS study_trial_marker (
                        id INT PRIMARY KEY CHECK(id=1), trial_id TEXT, case_id INT, project_id INT,
                        role TEXT, master TEXT)""")
                    copy.execute("DELETE FROM study_trial_marker")
                    copy.execute("INSERT INTO study_trial_marker VALUES(1,?,?,?,?,?)",
                                 (trial,cid,pid,role,str(Path(db.path).resolve())))
                    copy.execute("UPDATE craft_case SET status=? WHERE project_id=? AND id=?",
                                 ('approved' if role=='treatment' else 'pending',pid,cid))
    except (OSError,sqlite3.Error):
        for p in made:p.unlink(missing_ok=True)
        raise
    return dict(trial_id=trial,control=str(v1),treatment=str(v2))


def trial_allowed(db,pid,cid):
    if not db.val("SELECT 1 FROM sqlite_master WHERE type='table' AND name='study_trial_marker'"):
        return False
    x=db.one("SELECT * FROM study_trial_marker WHERE id=1 AND case_id=? AND project_id=?",(cid,pid))
    return bool(x and x['role']=='treatment' and Path(x['master']).resolve()!=Path(db.path).resolve())


def evidence(db,cid):
    if not db.val("SELECT 1 FROM sqlite_master WHERE type='table' AND name='study_craft_result'"):return []
    return [r['outcome'] for r in db.q("SELECT outcome FROM study_craft_result WHERE case_id=?",(cid,))]


def eligible(db,pid,cid):
    info=link(db,pid,cid)
    if not info:return True
    if not source_live(info):return False
    if trial_allowed(db,pid,cid):return True
    outcomes=evidence(db,cid)
    return outcomes.count('positive')>=2 and outcomes.count('negative')<2


def prepare_blind(db,pid,cid,control,treatment,slug,start,end,out):
    link_row=link(db,pid,cid)
    if not link_row or not source_live(link_row):raise ValueError('找不到有效研读来源')
    marks=[];runs=[]
    for path,role in ((control,'control'),(treatment,'treatment')):
        with closing(DB(path,readonly=True)) as b:
            p=b.project(slug); mark=b.one("SELECT * FROM study_trial_marker WHERE id=1")
            if not p or not mark or mark['role']!=role or mark['case_id']!=cid or mark['project_id']!=pid or p['id']!=pid or Path(mark['master']).resolve()!=Path(db.path).resolve():
                raise ValueError('不是为该经验创建的原创新稿试验库')
            current=[r for r in learning.runs(b,pid) if r['current'] and start<=r['chapter']<=end]
            if not current or (role=='control' and any(cid in r['cases'] for r in current)) or (role=='treatment' and not any(cid in r['cases'] for r in current)):
                raise ValueError('缺少当前版本真实创作记录，或对照/实验的经验使用不符')
            marks.append(mark['trial_id']);runs.append([r['id'] for r in current])
    if marks[0]!=marks[1]:raise ValueError('两个副本不属于同一轮试验')
    blind=benchmark.prepare(control,treatment,slug,start,end,out)
    out=Path(out)
    key=read_json(out/'private_key.json')
    write_json(out/'study_craft_binding.json',dict(trial_id=marks[0],case_id=cid,project_id=pid,
               version_id=link_row['version_id'],key_hash=digest(key),runs=runs))
    return blind


def record(db,pid,out,ratings):
    out=Path(out)
    binding=read_json(out/'study_craft_binding.json');key=read_json(out/'private_key.json')
    if binding['project_id']!=pid or binding['key_hash']!=digest(key):
        raise ValueError('盲评项目或正文版本不符')
    cid=binding['case_id']; info=link(db,pid,cid)
    if not info or info['version_id']!=binding['version_id'] or not source_live(info):
        raise ValueError('实验经验的研读来源已失效')
    result=benchmark.aggregate(out,ratings);n=result['reviewers']
    if n<2:raise ValueError('至少两份独立填写的人工盲评；不能用生成模型代填')
    votes=result['preferences'];delta=result['delta_v2_minus_v1']
    outcome='inconclusive'
    if votes['V2']>n/2 and delta['read_on']>0 and delta['continuity']>=0:outcome='positive'
    if (votes['V1']>n/2 and delta['read_on']<0) or delta['continuity']<=-1:outcome='negative'
    pair_key=digest(sorted(key['hashes'].values()))
    with db.transaction():
        init(db)
        if db.val("SELECT 1 FROM study_craft_result WHERE trial_id=? OR pair_key=?", (binding['trial_id'],pair_key)):
            raise ValueError('重复的试验或正文对，不能重复计票')
        db.ex("INSERT INTO study_craft_result VALUES(?,?,?,?,?)",
              (binding['trial_id'],cid,pair_key,outcome,life_json(result)))
        if evidence(db,cid).count('negative')>=2:
            cm.decide(db,pid,cid,'retired')
    return dict(case_id=cid,outcome=outcome,result=result,eligible_for_manual_approval=eligible(db,pid,cid))


def life_json(result):
    return json.dumps(result,ensure_ascii=False,sort_keys=True)


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--db',type=Path,required=True);p.add_argument('--project',required=True)
    sub=p.add_subparsers(dest='cmd',required=True)
    a=sub.add_parser('propose')
    for k in ('file','plan','study-db','lesson'):
        a.add_argument('--'+k,type=Path,required=True)
    a.add_argument('--unit',type=int,required=True);a.add_argument('--observation',type=int,required=True)
    for cmd in ('copies','blind'):
        a=sub.add_parser(cmd);a.add_argument('--case',type=int,required=True)
        a.add_argument('--control',type=Path,required=True);a.add_argument('--treatment',type=Path,required=True)
        if cmd=='blind':
            a.add_argument('--start',type=int,required=True);a.add_argument('--end',type=int,required=True)
            a.add_argument('--out',type=Path,required=True)
    a=sub.add_parser('relink');a.add_argument('--case',type=int,required=True);a.add_argument('--study-db',type=Path,required=True)
    a=sub.add_parser('record');a.add_argument('--out',type=Path,required=True)
    a.add_argument('--rating',action='append',type=Path,required=True)
    a=p.parse_args(argv)
    try:
        if not a.db.is_file():raise ValueError('写作库不存在')
        with closing(DB(a.db)) as db:
            project=db.project(a.project)
            if not project:raise ValueError('找不到写作项目')
            pid=project['id']
            if a.cmd=='propose':r=proposed_case(db,pid,a.file,a.plan,a.study_db,a.unit,a.observation,read_json(a.lesson))
            elif a.cmd=='relink':r=relink(db,pid,a.case,a.study_db)
            elif a.cmd=='copies':r=trial_copies(db,pid,a.case,a.control,a.treatment)
            elif a.cmd=='blind':r=dict(blind=str(prepare_blind(db,pid,a.case,a.control,a.treatment,a.project,a.start,a.end,a.out)))
            else:r=record(db,pid,a.out,a.rating)
        print(json.dumps(r,ensure_ascii=True));return 0
    except (ValueError,KeyError,TypeError,OSError,sqlite3.Error) as e:
        print(json.dumps(dict(status='blocked',error=str(e)),ensure_ascii=True));return 1


if __name__=='__main__':
    raise SystemExit(main())
