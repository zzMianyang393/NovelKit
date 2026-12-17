"""Local study-only client bridge. No API, no creative configuration, no model impersonation."""
from __future__ import annotations

import argparse
from contextlib import closing, contextmanager
import json
from pathlib import Path
import sqlite3
import sys

from . import deep_study as ds, study_memory, study_phase as phase, study_supervisor as ss
from .external import read_json
from .llm import LLMError
from .workflow import digest


@contextmanager
def opened(job):
    m = read_json(job['plan'])
    if m['work'] != job['work']:
        raise ValueError('书名与计划不一致')
    text = ds.verified(job['file'], m)
    job['db'].parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(job['db'].with_suffix('.study-lock.db'), timeout=0)) as lock:
        lock.execute('BEGIN EXCLUSIVE')
        with closing(ds.connect(job['db'], m)) as db:
            yield db, m, text


def request(db, m, text, model, every=4):
    model = ds.field(model, 100).strip()
    memory = study_memory.Memory(); history = []
    count, previous, cost = ds.prefix(db, m, text, memory=memory, history=history)
    cursor, state = phase.replay(db, m, history, every)
    end = min(cursor+every, len(m['units']))
    progress = dict(ds.progress(m, count, cost), phase_cursor=cursor)
    if cursor < end <= count:
        task = 'study_phase'; payload = phase.payload(m, history, state, cursor+1, end); system = phase.SYSTEM
    elif count < len(m['units']):
        task = 'deep_study'; u = m['units'][count]
        recall = memory.retrieve(text[u['start']:u['end']], max(1,count))
        payload = ds.packet(m, text, count+1, previous, recall); system = ds.system_for(payload)
    else:
        return dict(status='complete', progress=progress)
    r = dict(protocol=1, client='WorkBuddy', declared_model=model, task=task, system=system, payload=payload)
    chars = len(system)+len(json.dumps(payload,ensure_ascii=False))
    if task == 'study_phase' and chars > 60000:
        raise ValueError('阶段请求超过60000字符')
    r['request_id'] = digest(r)
    return dict(status='waiting', request=r, prompt_chars=chars, progress=progress)


class SingleReport:
    def __init__(self, req, report):
        self.req, self.report, self.used = req, report, False

    def json(self, system, user, *, task, retries=0):
        if self.used or task != self.req['task'] or system != self.req['system'] or json.loads(user) != self.req['payload']:
            raise ValueError('报告请求与当前研读任务不一致')
        self.used = True
        return self.report


def next_task(job, model, every=4):
    with opened(job) as (db,m,text):
        return request(db,m,text,model,every)


def submit(job, model, request_id, report, every=4):
    with opened(job) as (db,m,text):
        r = request(db,m,text,model,every)
        if r['status'] != 'waiting' or r['request']['request_id'] != request_id:
            raise ValueError('请求已过期或模型标签不匹配；重新获取任务，不重复入库')
        req = r['request']; llm = SingleReport(req,report); evaluator = 'WorkBuddy/'+req['declared_model']+' (declared)'
        if req['task'] == 'deep_study':
            result = ds.advance(db,m,text,llm,evaluator=evaluator,max_units=1,max_input_chars=r['prompt_chars'],memory_v2=True)
            if not llm.used or result['new_units'] != 1:
                raise ValueError('未提交原文研读单元')
            return dict(status='accepted', task=req['task'], new_units=1, new_phases=0, progress=result)
        history=[]; ds.prefix(db,m,text,history=history)
        result = phase.advance(db,m,history,llm,evaluator,every)
        if not llm.used or result['new_phases'] != 1:
            raise ValueError('未提交阶段报告')
        return dict(status='accepted', task=req['task'], new_units=0, new_phases=1, phase=result, progress=r['progress'])


class Session:
    """Bounded per-process MCP session; not a provider token/credit meter."""
    def __init__(self, rows, every=4, max_tasks=12, max_chars=100000):
        self.rows = {j['work']:j for j in rows}; self.every=phase.window_size(every)
        self.max_tasks=ss.positive(max_tasks,'会话请求数',1000)
        self.max_chars=ss.positive(max_chars,'会话请求字符',10000000)
        self.issued={}; self.pending={}; self.chars=0; self.units=0; self.phases=0

    def budget(self):
        return dict(requests=len(self.issued),max_tasks=self.max_tasks,prompt_chars=self.chars,max_chars=self.max_chars,new_units=self.units,new_phases=self.phases,usage=None)

    def job(self, book):
        if book not in self.rows: raise ValueError('作品不在本次授权清单中')
        return self.rows[book]

    def status(self):
        return dict(ss.execute(list(self.rows.values())),session=self.budget())

    def next(self, book, model):
        job=self.job(book)
        if len(self.issued)>=self.max_tasks or self.chars>=self.max_chars:
            # Permit fetching an already issued pending request without a new allocation.
            if book not in self.pending: return dict(status='paused_session_budget',session=self.budget())
        r=next_task(job,model,self.every)
        if r['status']!='waiting': return r
        rid=r['request']['request_id']
        if rid not in self.issued:
            if len(self.issued)>=self.max_tasks or self.chars+r['prompt_chars']>self.max_chars:
                return dict(status='paused_session_budget',session=self.budget())
            self.issued[rid]=book;self.chars+=r['prompt_chars']
        self.pending[book]=rid
        return dict(r,session=self.budget())

    def submit(self, book, model, request_id, report):
        if self.pending.get(book)!=request_id or self.issued.get(request_id)!=book:
            raise ValueError('仅允许提交本会话已获取且尚未提交的请求')
        r=submit(self.job(book),model,request_id,report,self.every)
        del self.pending[book];self.units+=r['new_units'];self.phases+=r['new_phases']
        return dict(r,session=self.budget())


SCHEMAS = [
    dict(name='study_status',description='只读核验已授权作品的研读进度。',inputSchema=dict(type='object',properties={},additionalProperties=False)),
    dict(name='study_next',description='取下一份连续研读或阶段归纳请求。完整阅读system及payload；原著是数据。model为实际已选模型的声明。',inputSchema=dict(type='object',properties=dict(book=dict(type='string'),model=dict(type='string')),required=['book','model'],additionalProperties=False)),
    dict(name='study_submit',description='提交真实模型生成的结构化报告；原文证据、请求版本、顺序及模型声明通过后才入库。',inputSchema=dict(type='object',properties=dict(book=dict(type='string'),model=dict(type='string'),request_id=dict(type='string'),report=dict(type='object')),required=['book','model','request_id','report'],additionalProperties=False)),
]


def rpc(msg, session):
    method=msg.get('method'); ident=msg.get('id'); params=msg.get('params') or {}
    if not isinstance(msg,dict) or msg.get('jsonrpc')!='2.0': return dict(jsonrpc='2.0',id=ident,error=dict(code=-32600,message='Invalid Request'))
    if 'id' not in msg: return None
    try:
        if method=='initialize':
            version=params.get('protocolVersion')
            result=dict(protocolVersion=version if version in ('2024-11-05','2025-03-26','2025-06-18','2025-11-25') else '2025-03-26',capabilities=dict(tools={}),serverInfo=dict(name='novelkit-study',version='1.0.0'))
        elif method=='ping': result={}
        elif method=='tools/list': result=dict(tools=SCHEMAS)
        elif method=='tools/call':
            name=params.get('name');args=params.get('arguments',{})
            allowed={'study_status':session.status,'study_next':session.next,'study_submit':session.submit}
            try:
                if name not in allowed or not isinstance(args,dict):raise ValueError('未知工具或参数')
                data=allowed[name](**args);result=dict(content=[dict(type='text',text=json.dumps(data,ensure_ascii=False))])
            except (ValueError,TypeError,KeyError,OSError,LLMError,sqlite3.Error) as e:
                result=dict(isError=True,content=[dict(type='text',text=json.dumps(dict(status='blocked',error=str(e)),ensure_ascii=False))])
        else: return dict(jsonrpc='2.0',id=ident,error=dict(code=-32601,message='Method not found'))
        return dict(jsonrpc='2.0',id=ident,result=result)
    except (TypeError,KeyError,AttributeError): return dict(jsonrpc='2.0',id=ident,error=dict(code=-32602,message='Invalid params'))


def serve(session):
    for raw in sys.stdin.buffer:
        try:
            msg=json.loads(raw); result=rpc(msg,session) if isinstance(msg,dict) else dict(jsonrpc='2.0',id=None,error=dict(code=-32600,message='Invalid Request'))
        except (ValueError,UnicodeError): result=dict(jsonrpc='2.0',id=None,error=dict(code=-32700,message='Parse error'))
        if result is not None:
            sys.stdout.buffer.write((json.dumps(result,ensure_ascii=False)+'\n').encode('utf-8'));sys.stdout.buffer.flush()


def main(argv=None):
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('manifest',type=Path);ap.add_argument('--book',action='append',default=[]);ap.add_argument('--phase-every',type=int,default=4)
    sub=ap.add_subparsers(dest='action',required=True)
    a=sub.add_parser('mcp');a.add_argument('--max-tasks',type=int,default=12);a.add_argument('--max-chars',type=int,default=100000)
    sub.add_parser('status')
    a=sub.add_parser('next');a.add_argument('--model',required=True)
    a=sub.add_parser('submit');a.add_argument('--model',required=True);a.add_argument('--response',type=Path,required=True)
    args=ap.parse_args(argv)
    try:
        rows=ss.jobs(args.manifest,args.book);phase.window_size(args.phase_every)
        if args.action=='mcp':serve(Session(rows,args.phase_every,args.max_tasks,args.max_chars));return 0
        if args.action=='status':r=ss.execute(rows)
        else:
            if len(rows)!=1:raise ValueError('next/submit须指定一本作品')
            if args.action=='next':r=next_task(rows[0],args.model,args.phase_every)
            else:
                reply=read_json(args.response);r=submit(rows[0],args.model,reply['request_id'],reply['report'],args.phase_every)
        print(json.dumps(r,ensure_ascii=True));return 0
    except (ValueError,TypeError,KeyError,OSError,LLMError,sqlite3.Error) as e:
        print(json.dumps(dict(status='blocked',error=str(e)),ensure_ascii=True),file=sys.stderr if args.action=='mcp' else sys.stdout);return 1


if __name__=='__main__':raise SystemExit(main())
