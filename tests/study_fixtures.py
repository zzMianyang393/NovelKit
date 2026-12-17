"""Synthetic review envelopes for deterministic integration tests, not model evidence."""


def audit(p, failure=None):
    evidence = p['candidate']['observations'][0]['evidence']
    facts = [dict(target=t, verdict='supported', evidence=evidence,
                  note='合成验证条件', repair='') for t in p['factual_targets']]
    if failure in ('after_cutoff', 'contradicted'):
        facts[0].update(verdict=failure, note='切点后的结果或与原文矛盾',repair='只写当下动作')
    craft = [dict(target=t,status='pass',mechanism='对话延迟结果',
                  application='用在不同人物选择',counterfactual='删去等待会减少悬念',
                  limitation='单个片段不证明读者反应',repair='') for t in p['creative_targets']]
    if failure=='creative':
        craft[0].update(status='revise',repair='加上手法与结果的联系')
    return dict(request_id=p['request_id'],
                factual=dict(status='revise' if failure and failure!='creative' else 'pass',checks=facts),
                creative=dict(status='revise' if failure=='creative' else 'pass',checks=craft,scope_note='仅供验证'),
                decision='revise' if failure else 'pass')
