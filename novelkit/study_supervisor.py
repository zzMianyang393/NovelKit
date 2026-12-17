"""Bounded multi-book study sessions, isolated databases and resumable external requests."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import copy
import json
from pathlib import Path
import sqlite3

from . import deep_study as ds, study_lifecycle as life
from .config import load_config
from .external import ExternalLLM, PendingExternal, read_json, write_json
from .llm import BudgetError, LLMError, MockLLM, build_llm


def jobs(manifest, selected=()):
    rows = read_json(manifest)
    if not isinstance(rows, list) or not 1 <= len(rows) <= 100:
        raise ValueError('研读任务清单必须为1至100本作品')
    out = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError('任务字段无效')
        work = ds.field(row.get('work'), 100)
        paths = {k: (manifest.parent / ds.field(row.get(k), 2000)).resolve() for k in ('file', 'plan', 'db')}
        if len(set(paths.values())) != 3:
            raise ValueError('原文、计划和数据库不能使用同一路径')
        out.append(dict(work=work, **paths))
    for key in ('work', 'db', 'plan', 'file'):
        if len({r[key] for r in out}) != len(out):
            raise ValueError('任务清单含重复作品或路径')
    inputs = {r[k] for r in out for k in ('file', 'plan')}
    outputs = {p for r in out for p in (r['db'], r['db'].with_suffix('.study-lock.db'), r['db'].with_suffix('.usage.jsonl'))}
    if inputs & outputs or len(outputs) != 3 * len(out):
        raise ValueError('任务输出路径冲突')
    if selected and not set(selected) <= {r['work'] for r in out}:
        raise ValueError('所选作品不在任务清单中')
    return [r for r in out if not selected or r['work'] in selected]


def positive(value, name, upper):
    if type(value) is not int or not 1 <= value <= upper:
        raise ValueError(name + ' 超出允许范围')
    return value


def api_factory(cfg, attempts, tokens):
    def make(job, plan):
        c = copy.deepcopy(cfg)
        for key, cap in (('max_api_attempts', attempts), ('max_reported_tokens', tokens)):
            old = c['llm'].get(key, 0)
            if type(old) is not int or old < 0:
                raise ValueError('模型预算配置无效')
            c['llm'][key] = min(old, cap) if old else cap
        llm = build_llm(c)
        if isinstance(llm, MockLLM):
            raise ValueError('正式研读不使用Mock模型')
        llm.usage_log = job['db'].with_suffix('.usage.jsonl')
        return llm
    return make


def one(job, factory, evaluator, max_units, max_chars, phase_every=0):
    db = lock = llm = None
    initial = None
    result = dict(work=job['work'])
    try:
        m = read_json(job['plan'])
        if m['work'] != job['work']:
            raise ValueError('清单书名与研读计划不一致')
        text = ds.verified(job['file'], m)
        job['db'].parent.mkdir(parents=True, exist_ok=True)
        # Separate process lock, held through model calls; not the progress DB.
        # All supervisor invocations cooperate; do not concurrently run old CLI on same DB.
        lock = sqlite3.connect(job['db'].with_suffix('.study-lock.db'), timeout=0)
        try:
            lock.execute('BEGIN EXCLUSIVE')
        except sqlite3.OperationalError:
            return dict(result, status='busy')
        db = ds.connect(job['db'], m)
        initial, _, cost = ds.prefix(db, m, text)
        result.update(ds.progress(m, initial, cost), **life.status(db))
        if factory is None:
            result['status'] = 'complete' if initial == len(m['units']) else 'ready'
        elif initial == len(m['units']) and not phase_every:
            result['status'] = 'complete'
        else:
            llm = factory(job, m)
            try:
                if phase_every:
                    from . import study_phase as phase
                    history=[];ds.prefix(db,m,text,history=history)
                    check=phase.advance(db,m,history,llm,evaluator,phase_every)
                    result['phase']=check
                    if check['due']:
                        result['status']='paused_phase'
                    elif initial == len(m['units']):
                        result['status']='complete'
                    else:
                        cap=min(max_units,min(check['cursor']+phase_every,len(m['units']))-initial)
                        result.update(ds.advance(db,m,text,llm,evaluator=evaluator,max_units=cap,max_input_chars=max_chars,memory_v2=True))
                        history=[];ds.prefix(db,m,text,history=history)
                        after=phase.advance(db,m,history,llm,evaluator,phase_every)
                        after['new_phases']+=check['new_phases'];result['phase']=after
                else:
                    result.update(ds.advance(db, m, text, llm, evaluator=evaluator,
                        max_units=max_units, max_input_chars=max_chars, memory_v2=True))
            except PendingExternal as e:
                result.update(status='waiting', request=str(e.request), response=str(e.response))
            except BudgetError:
                result.update(status='paused_model_budget')
            except (LLMError, ValueError, TypeError, KeyError, OSError, sqlite3.Error) as e:
                result.update(status='blocked', error_type=type(e).__name__)
            # Report durable progress even when a later unit failed or awaits a response.
            count, _, cost = ds.prefix(db, m, text)
            result.update(ds.progress(m, count, cost), new_units=count-initial)
    except (LLMError, ValueError, TypeError, KeyError, OSError, sqlite3.Error) as e:
        result.update(status='blocked', error_type=type(e).__name__)
    finally:
        if llm is not None:
            result['usage'] = {}
            for k in ('api_attempts', 'reported_tokens', 'unknown_usage'):
                value = getattr(llm, k, None)
                result['usage'][k] = value if type(value) is int and value >= 0 else None
        if db is not None:
            db.close()
        if lock is not None:
            lock.close()
    return result


def execute(rows, factory=None, *, evaluator='status', workers=1, max_units=20, max_chars=250000):
    positive(workers, '并行数', 4)
    positive(max_units, '每本单元预算', 100000)
    positive(max_chars, '每本输入字符预算', 200000000)
    ds.field(evaluator, 150)
    if not rows:
        raise ValueError('没有选定作品')
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(lambda j: one(j, factory, evaluator, max_units, max_chars), rows))
    return dict(books=results, book_count=len(results),
        allocated_units=len(rows)*max_units if factory else 0,
        allocated_validated_prompt_chars=len(rows)*max_chars if factory else 0,
        completed_units=sum(x.get('completed_units', 0) for x in results),
        new_units=sum(x.get('new_units', 0) for x in results),
        studied_chars=sum(x.get('studied_chars', 0) for x in results),
        total_chars_known=sum(x.get('total_chars', 0) for x in results),
        status_counts={s:sum(x['status']==s for x in results) for s in sorted({x['status'] for x in results})})


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('action', choices=('status', 'run'))
    ap.add_argument('manifest', type=Path)
    ap.add_argument('--book', action='append', default=[])
    ap.add_argument('--workers', type=int, default=1)
    ap.add_argument('--max-units', type=int, default=20)
    ap.add_argument('--max-input-chars', type=int, default=250000)
    ap.add_argument('--evaluator')
    ap.add_argument('--exchange', type=Path)
    ap.add_argument('--api', action='store_true', help='显式启用可能产生费用的真实API')
    ap.add_argument('--max-api-attempts', type=int)
    ap.add_argument('--max-reported-tokens', type=int)
    ap.add_argument('--out', type=Path)
    args = ap.parse_args(argv)
    try:
        rows = jobs(args.manifest, args.book)
        reserved = {p for r in jobs(args.manifest) for p in (r['file'], r['plan'], r['db'], r['db'].with_suffix('.study-lock.db'), r['db'].with_suffix('.usage.jsonl'))}
        if args.out and args.out.resolve() in reserved | {args.manifest.resolve()}:
            raise ValueError('报告不能覆盖输入或数据库')
        if args.out and args.out.exists():
            raise ValueError('报告已存在，请指定新路径')
        factory = None
        if args.action == 'run':
            ds.field(args.evaluator, 150)
            if bool(args.exchange) == args.api:
                raise ValueError('必须二选一：--exchange 或 --api')
            if args.api:
                attempts = positive(args.max_api_attempts, '每本API次数预算', 100000)
                tokens = positive(args.max_reported_tokens, '每本供应商报告Token预算', 1000000000)
                cfg = load_config()
                factory = api_factory(cfg, attempts, tokens)
            else:
                factory = lambda job, m: ExternalLLM(args.exchange, ['deep_study', m['plan_id'], args.evaluator])
        elif args.api or args.exchange:
            raise ValueError('status 不运行模型')
        result = execute(rows, factory, evaluator=args.evaluator or 'status', workers=args.workers,
                         max_units=args.max_units, max_chars=args.max_input_chars)
        if args.api:
            result.update(allocated_api_attempts=len(rows)*attempts, reported_token_soft_budget=len(rows)*tokens)
        if args.out:
            write_json(args.out, result)
        print(json.dumps(result, ensure_ascii=False))
        statuses = result['status_counts']
        if set(statuses)&{'blocked','blocked_review','busy'}:
            return 1
        return 75 if 'waiting' in statuses else 0
    except (ValueError, TypeError, KeyError, OSError, LLMError) as e:
        print(json.dumps(dict(status='blocked', error_type=type(e).__name__), ensure_ascii=False))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
