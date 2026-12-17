"""Foreground continuous study with a durable, fail-closed API attempt ledger."""
from __future__ import annotations

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import time

from . import study_supervisor as ss
from .config import load_config
from .external import ExternalLLM, read_json
from .llm import BudgetError, LLMError, OpenAICompat
from .workflow import digest


class Ledger:
    def __init__(self, path, scope, attempts, tokens):
        ss.positive(attempts, '累计请求预算', 1000000)
        ss.positive(tokens, '累计Token软预算', 10000000000)
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.spec = json.dumps(dict(scope=scope, attempts=attempts, tokens=tokens), sort_keys=True)
        self.attempts, self.tokens = attempts, tokens
        with closing(self.connect()) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS campaign (id INTEGER PRIMARY KEY CHECK(id=1), spec TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS attempt (id INTEGER PRIMARY KEY, work TEXT NOT NULL, state TEXT NOT NULL, tokens INTEGER)')
            db.execute('INSERT OR IGNORE INTO campaign VALUES(1,?)', (self.spec,))
            if db.execute('SELECT spec FROM campaign WHERE id=1').fetchone()[0] != self.spec:
                raise ValueError('累计预算库绑定的任务或上限不同；禁止静默重置')

    def connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.execute('PRAGMA synchronous=FULL')
        return db

    def _status(self, db):
        calls, tokens, unknown = db.execute("SELECT count(*), coalesce(sum(tokens),0), coalesce(sum(state!='known'),0) FROM attempt").fetchone()
        return dict(attempts=calls, reported_tokens=tokens, unresolved_attempts=unknown,
                    attempt_cap=self.attempts, token_soft_cap=self.tokens,
                    can_continue=not unknown and calls < self.attempts and tokens < self.tokens)

    def status(self):
        with closing(self.connect()) as db:
            return self._status(db)

    def reserve(self, work):
        # Commit before the network attempt. A killed process leaves an unresolved row.
        with closing(self.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            if not self._status(db)['can_continue']:
                raise BudgetError('累计预算耗尽或存在未核实用量')
            return db.execute("INSERT INTO attempt(work,state) VALUES(?,'pending')", (work,)).lastrowid

    def settle(self, key, tokens):
        if tokens is not None and (type(tokens) is not int or tokens < 0):
            raise ValueError('服务商Token用量无效')
        with closing(self.connect()) as db, db:
            if db.execute("UPDATE attempt SET state=?,tokens=? WHERE id=? AND state='pending'",
                          ('unknown' if tokens is None else 'known', tokens, key)).rowcount != 1:
                raise ValueError('请求预算凭据不存在或已结算')


class CampaignLLM(OpenAICompat):
    def __init__(self, cfg, ledger, work):
        super().__init__(cfg, extract_temperature=float(cfg.get('extract_temperature', 0.25)))
        self.ledger, self.work = ledger, work
        self.reservation = None

    def _check_budget(self):
        super()._check_budget()
        self.reservation = self.ledger.reserve(self.work)

    def _account(self):
        old_tokens, old_unknown = self.reported_tokens, self.unknown_usage
        super()._account()
        self.ledger.settle(self.reservation, None if self.unknown_usage != old_unknown else self.reported_tokens-old_tokens)
        self.reservation = None


def scope_for(rows, evaluator):
    return digest(dict(evaluator=evaluator, jobs=[dict(work=j['work'], plan=read_json(j['plan'])['plan_id'], db=str(j['db'])) for j in rows]))


def drive(rows, factory, *, evaluator, ledger=None, batch=20, rounds=100, chars=250000, retries=1, delay=2, emit=lambda x: None, phase_every=0):
    ss.positive(batch, '批次单元数', 1000)
    ss.positive(rounds, '最大轮次', 10000)
    ss.positive(chars, '每批输入字符预算', 200000000)
    if type(retries) is not int or not 0 <= retries <= 3 or not 0 <= delay <= 60:
        raise ValueError('重试参数无效')
    if phase_every:
        from .study_phase import window_size
        window_size(phase_every)
    active = list(rows); latest = {}; failures = {}; new_units = 0; new_phases = 0
    reason = 'round_limit'
    for turn in range(1, rounds+1):
        if not active:
            reason = 'finished_or_blocked'; break
        remaining = []
        for j in active:
            if ledger and not ledger.status()['can_continue']:
                reason = 'cumulative_budget'; break
            r = ss.one(j, factory, evaluator, batch, chars, phase_every=phase_every) if phase_every else ss.one(j, factory, evaluator, batch, chars)
            name = j['work']; latest[name] = r; new_units += r.get('new_units', 0)
            new_phases += r.get('phase',{}).get('new_phases',0)
            emit(dict(round=turn, **r))
            if (r['status'] == 'paused_budget' and (r.get('new_units', 0) > 0 or r.get('new_candidates',0)>0)) or (r['status'] == 'paused_phase' and r.get('phase',{}).get('new_phases',0)>0):
                remaining.append(j); failures[name] = 0
            elif r['status'] == 'blocked' and ledger and ledger.status()['can_continue'] and r.get('usage', {}).get('api_attempts', 0) and r.get('error_type') in ('LLMError', 'ValueError'):
                failures[name] = failures.get(name, 0)+1
                if failures[name] <= retries:
                    remaining.append(j)
                    if delay: time.sleep(delay)
        if reason == 'cumulative_budget': break
        active = remaining
        if not active:
            reason = 'finished_or_blocked'; break
    if ledger and not ledger.status()['can_continue']:
        reason = 'cumulative_budget'
    elif reason == 'finished_or_blocked':
        states = {r['status'] for r in latest.values()}
        reason = ('blocked' if states & {'blocked', 'blocked_review', 'busy'} else 'waiting' if 'waiting' in states
                  else 'complete' if states == {'complete'} else 'paused_no_progress')
    return dict(status=reason, books=list(latest.values()), new_units=new_units, new_phases=new_phases, budget=ledger.status() if ledger else None)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('manifest', type=Path); ap.add_argument('--book', action='append', default=[])
    ap.add_argument('--evaluator', required=True); ap.add_argument('--exchange', type=Path); ap.add_argument('--api', action='store_true')
    ap.add_argument('--ledger', type=Path); ap.add_argument('--max-api-attempts', type=int); ap.add_argument('--max-reported-tokens', type=int)
    ap.add_argument('--batch', type=int, default=20); ap.add_argument('--rounds', type=int, default=100)
    ap.add_argument('--max-input-chars', type=int, default=250000); ap.add_argument('--retries', type=int, default=1)
    ap.add_argument('--phase-every', type=int, default=0, help='每2至12单元自动检查阶段；0关闭')
    args = ap.parse_args(argv)
    try:
        if bool(args.exchange) == args.api: raise ValueError('必须二选一：--api 或 --exchange')
        rows = ss.jobs(args.manifest, args.book); ledger = None
        if args.api:
            if args.ledger is None: raise ValueError('API持续研读必须指定累计预算库')
            reserved = {p for j in ss.jobs(args.manifest) for p in (j['file'],j['plan'],j['db'],j['db'].with_suffix('.study-lock.db'),j['db'].with_suffix('.usage.jsonl'))}
            if args.ledger.resolve() in reserved | {args.manifest.resolve()}: raise ValueError('预算库不能覆盖研读资源')
            cfg = load_config()['llm']
            if not cfg.get('api_key') or not cfg.get('base_url') or cfg.get('provider','').lower() in ('mock','offline','demo'):
                raise ValueError('请先配置真实模型API；不会降级为Mock')
            ledger = Ledger(args.ledger, scope_for(rows,args.evaluator), args.max_api_attempts,args.max_reported_tokens)
            def factory(j,m):
                llm = CampaignLLM(cfg,ledger,j['work']);llm.usage_log=j['db'].with_suffix('.usage.jsonl');return llm
        else:
            if args.ledger or args.max_api_attempts is not None or args.max_reported_tokens is not None: raise ValueError('外部模式无法核算供应商用量')
            factory = lambda j,m: ExternalLLM(args.exchange,['deep_study',m['plan_id'],args.evaluator])
        result = drive(rows,factory,evaluator=args.evaluator,ledger=ledger,batch=args.batch,rounds=args.rounds,chars=args.max_input_chars,retries=args.retries,phase_every=args.phase_every,
                       emit=lambda r: print(json.dumps({k:r[k] for k in ('round','work','status','completed_units','total_units') if k in r},ensure_ascii=False),file=sys.stderr,flush=True))
        print(json.dumps(result,ensure_ascii=False));statuses={x['status'] for x in result['books']}
        return 1 if statuses & {'blocked', 'blocked_review', 'busy'} else 75 if 'waiting' in statuses else 0
    except (LLMError, ValueError, TypeError, KeyError, OSError, sqlite3.Error) as e:
        print(json.dumps(dict(status='blocked',error_type=type(e).__name__),ensure_ascii=False));return 1


if __name__ == '__main__':
    raise SystemExit(main())
