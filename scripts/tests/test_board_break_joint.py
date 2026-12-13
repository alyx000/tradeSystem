"""盘中联合评估。隔离模型、行情及推送。"""
from copy import deepcopy
import json
import pytest

from services.board_break_intraday import data, final_copy, astra_api, joint, pk, pk_evidence
from tests.test_board_break_intraday import wired  # noqa: F401
from tests.test_board_break_intraday_pk_evidence import batch, CODE, PRIOR


def source(stage='tail'):
    r = batch(stage)
    r.update(context=dict(as_of=PRIOR, handwritten=dict(date=PRIOR, raw='测试股是前排。私人内容不要发'),
                          feedback=[], gaps=[], open_days=[PRIOR]),
             rules={}, excluded=[], gaps=[], status='complete', selected_codes=[])
    r['model_input'] = {k: r[k] for k in ('stage','date','mode','cutoff','rules','context','candidates')}
    r['pk'] = pk.run(pk_evidence.build_evidence(r))
    r['analysis_version'] = joint.VERSION
    return r


def reply(r):
    return dict(environment='谨慎', summary='样本偏少，冲高后仍需确认承接。',
                candidates=[dict(code=CODE, assessment='不纳入', reason='独自入围缺少横向对照，留意均价能否守住。', front_quote='')],
                evidence_sha256=data.digest(r['model_input']))


@pytest.mark.parametrize('stage', ['tail','open-review','open-review-5m'])
def test_prompt_once_and_render_from_verified_facts(monkeypatch,stage):
    r = source(stage)
    payload = deepcopy(r['model_input'])
    calls = []
    def generate(prompt, *, timeout, schema, audit):
        calls.append(prompt)
        assert 0 < timeout <= 50 and schema
        assert '私人内容' not in prompt and '测试股是前排' in prompt
        assert 'rows_sha256' not in prompt and 'trade_time' not in prompt
        return json.dumps(reply(r))
    monkeypatch.setattr(astra_api,'generate',generate)
    r['evaluation'] = joint.evaluate(r, 48)
    assert r['evaluation']['status']=='complete'
    assert r['evaluation']['model'] == 'gpt-6.3-astra'
    assert r['evaluation']['reasoning_effort'] == 'high'
    pages,audit = final_copy.generate(r,60)
    assert len(calls)==1 and r['model_input']==payload
    assert '测试业' in pages[0] and '独自入围' in pages[0] and '第1名' in pages[0]
    assert audit['requests']==0 and audit['status']=='complete'
    assert final_copy.generate(r,60,True)[0] is None
    assert len(calls)==1


@pytest.mark.parametrize('bad',['涨幅99%','胜率百分之九十','并列第一','000888.SZ','明天建议买入','题材催化大涨','[跳转](http://x)'])
def test_unsafe_narrative_cannot_reach_phone(monkeypatch,bad):
    r=source()
    obj=reply(r)
    obj['candidates'][0]['reason'] += bad
    monkeypatch.setattr(astra_api,'generate',lambda *a,**kw: json.dumps(obj))
    r['evaluation']=joint.evaluate(r,48)
    assert r['evaluation']['status']=='failed'
    r.update(status='partial', gaps=['LLM未完成有效结构化评估'])
    pages, receipt = final_copy.generate(r,90)
    assert receipt['status']=='facts_only' and bad not in pages[0] and '第1名' in pages[0]


def test_invalid_identity_and_timeout_never_retry(monkeypatch):
    r=source()
    obj=reply(r)
    obj['candidates'][0].update(assessment='观察',front_quote='虚构的测试股核心')
    calls=[]
    def invalid(*args,**kwargs):
        calls.append(1)
        return json.dumps(obj)
    monkeypatch.setattr(astra_api,'generate',invalid)
    assert joint.evaluate(r,3)['error']=='insufficient_time' and not calls
    assert joint.evaluate(r,40)['error']=='content_validation_failed'
    assert len(calls)==1
    def timeout(*a,**kw):
        calls.append(1)
        raise astra_api.AstraError('timeout')
    monkeypatch.setattr(astra_api,'generate',timeout)
    r.update(status='partial', gaps=['LLM未完成有效结构化评估'],evaluation=joint.evaluate(r,45))
    pages,audit=final_copy.generate(r,20)
    assert len(calls)==2 and audit['requests']==0
    assert '超时' in pages[0] and '正式观察待核' in pages[0]


@pytest.mark.parametrize('defect',['rank','name','wins','code','selected','minute','gap','summary'])
def test_tampered_batch_not_sent(monkeypatch,defect):
    r=source()
    monkeypatch.setattr(astra_api,'generate',lambda *a,**kw: json.dumps(reply(r)))
    r['evaluation']=joint.evaluate(r,45)
    if defect=='selected':
        r['selected_codes']=[CODE]
    elif defect=='minute':
        r['candidates'][0]['minute']['rows'][-1]['close']=9
    elif defect=='gap':
        r['gaps'].append('未核验')
    elif defect=='summary':
        r['evaluation']['response']['summary']='资金流入大涨'
    else:
        r['pk']['rows'][0][defect]=99
    with pytest.raises(data.EvidenceError):
        final_copy.generate(r,20)


def test_live_assessment_and_final_copy_once_with_receipt(wired,tmp_path,monkeypatch):
    from services.board_break_intraday import service, store
    from tests.test_board_break_intraday import DAY
    from tests.test_board_break_intraday_push import Pusher
    from datetime import datetime
    calls=[]
    def respond(prompt,*,timeout,schema=None,audit=None):
        calls.append(timeout)
        if schema is None:
            facts = json.loads(prompt.split('\n\n', 1)[1])
            assert facts['PK名次'][0]['名称'] == '文投控股'
            assert '文投控股是短剧前排' not in prompt
            assert facts['补充事实'] == ['09:40对照未核全，变化待核。']
            return '\n'.join(['环境谨慎，数值候选1只，正式观察 1 只。',
                               *facts['补充事实'], *facts['数据缺口'],
                               '第1名 文投控股（600715.SH），纳入正式观察。' + facts['PK名次'][0]['逐股判断']])
        assert '文投控股是短剧前排' in prompt
        audit.update(requests=1,usageMetadata=dict(promptTokenCount=42))
        return json.dumps(dict(environment='谨慎',summary='缺可比同行，仍需看均价能否守住。',
                               candidates=[dict(code='600715.SH',assessment='观察',reason='前排身份明确，留意均价支撑。',front_quote='文投控股是短剧前排')],
                               evidence_sha256=schema['properties']['evidence_sha256']['enum'][0]))
    monkeypatch.setattr(astra_api,'generate',respond)
    now=datetime.fromisoformat(DAY+'T14:50:00+08:00')
    r=service.run(None,stage='tail',day=DAY,mode='live',input_by='USER',root=tmp_path,
                  handwritten_root=tmp_path,source_factory=wired[0],now=now)
    assert r['status']=='complete' and r['selected_codes']==['600715.SH'], r.get('gaps')
    assert r['timings_ms']['scan']>=r['timings_ms']['analysis_and_copy']
    manifest=store.save(tmp_path,r,service.render(r))
    pusher=Pusher()
    first=store.deliver(tmp_path,manifest,'USER',pusher_factory=lambda:pusher,now=now)
    second=store.deliver(tmp_path,manifest,'USER',pusher_factory=lambda:pusher,now=now)
    assert first['status']=='sent' and first['final_copy']['requests']==1
    assert first['final_copy']['source']=='astra' and first['final_copy']['reasoning_effort']=='high'
    assert second['status']=='already_attempted' and len(calls)==2 and len(pusher.calls)==1
    assert '文投控股' in pusher.calls[0][1] and '正式观察 1 只' in pusher.calls[0][1]


@pytest.mark.parametrize('bad', ['候选共九场全胜，夺冠。','市场仅有一 位入选，留意缩量。',
    '行业数据齐全可作验证。','观察名单为空，建议观望。','业绩预增带动，持续涨停。','量价走弱，建议追高。'])
def test_prose_cannot_add_quantities_or_triggers(bad):
    r=source()
    obj=reply(r)
    obj['summary']=bad
    with pytest.raises(ValueError):
        joint.validate(obj,r)


@pytest.mark.parametrize('field', ['comparison_notes','theme_evidence','excluded','projection'])
def test_extra_facts_bound_even_at_deadline(monkeypatch, field):
    r=source()
    monkeypatch.setattr(astra_api,'generate',lambda *a,**kw: json.dumps(reply(r)))
    r['evaluation']=joint.evaluate(r,40)
    if field=='projection':
        r['evaluation']['projection'].clear()
    else:
        r[field]=['错误变动']
    with pytest.raises(data.EvidenceError):
        final_copy.generate(r,1)


def test_affirmative_identity_minimal_and_no_side_channel():
    from services.board_break_intraday import brief_evidence
    r=source()
    notes=r['context']['handwritten']
    notes['raw']='测试股（600100）是前排，私下借款四万。测试股不是核心。'
    assert brief_evidence._identity(notes,'测试股',CODE)==['测试股（600100）是前排']
    assert '借款' not in brief_evidence.encode(brief_evidence.project(r))
    obj=reply(r)
    obj['candidates'][0].update(assessment='观察', front_quote='测试股不是核心')
    with pytest.raises(ValueError):
        joint.validate(obj,r)
    obj['candidates'][0]['front_quote']='测试股（600100）是前排'
    assert joint.validate(obj,r)==obj


def test_only_matching_previous_day_members(monkeypatch):
    from services import course_intraday_universe as universe
    from services.board_break_intraday import brief_evidence
    r=source()
    monkeypatch.setattr(universe,'_theme_groups',lambda *a: ([
        (dict(code='t',name='已核题材'),{CODE:'测试股'}),
        (dict(code='t2',name='错名'),{CODE:'其他股票'})],dict(date=PRIOR),[]))
    assert brief_evidence.themes({},r)['by_code']=={CODE:['已核题材']}
    def bad(*a):
        raise ValueError('错日')
    monkeypatch.setattr(universe,'_theme_groups',bad)
    assert not brief_evidence.themes({},r)['by_code']


@pytest.mark.parametrize('statement', ['该股高开后需验证承接。','价格平稳但末段缩量。'])
def test_reject_untrue_price_or_volume(statement):
    r=source()
    obj=reply(r)
    obj['candidates'][0]['reason']=statement
    with pytest.raises(ValueError):
        joint.validate(obj,r)


def test_no_cross_source_price_comparison():
    from services.board_break_intraday import mobile_brief
    current=source('open-review')
    current['opening_comparison']=dict(status='complete', changes=[], gaps=[], ranks=[dict(code=CODE)])
    cards={CODE:dict(name='测试股',path={'09:35':-1.2},pct_chg=2.1)}
    assert '-1.20%→+2.10%' in mobile_brief._opening_moves(current,cards)[0]
    current['opening_comparison']['changes']=[{'code':CODE}]
    assert not mobile_brief._opening_moves(current,cards)


@pytest.mark.parametrize('stage', ['open-review-5m', 'open-review', 'tail'])
def test_live_astra_high_requests_through_verified_copy(monkeypatch, stage):
    """在 HTTP 边界核对三次请求，文案只有经原批证据复验后才能采用。"""
    from types import SimpleNamespace

    r = source(stage)
    r['mode'] = r['model_input']['mode'] = 'live'
    second = deepcopy(r['candidates'][0])
    second.update(code='600101.SH', name='乙样本')
    for i, bar in enumerate(second['minute']['rows']):
        price = 10 - i * .001
        bar.update(open=price, close=price, high=price+.01, low=price-.01, amount=bar['vol']*price)
    second['minute']['raw_sha256'] = data.digest(second['minute']['rows'])
    r['candidates'].append(second)
    r['candidate_count'] = 2
    if 'parent' in r:
        r['parent']['candidate_codes'].append(second['code'])
        r['parent']['selected_codes'] = []
    if stage == 'open-review':
        r['opening_comparison'] = dict(status='complete', compared=10, changes=[], gaps=[],
            ranks=[dict(name=s['name'], before=2-i, after=1+i) for i, s in enumerate(r['candidates'])])
    calls = []

    def post(url, **kwargs):
        body = kwargs['json']
        assert body['model'] == 'gpt-6.3-astra' and body['reasoning'] == {'effort': 'high'}
        assert body['store'] is False and 'tools' not in body
        prompt = body['input']
        assert '私人内容' not in prompt
        if not calls:
            facts = json.loads(prompt.split('输入证据：')[1])
            assert 'scores' not in facts and facts['pairs'] == [[1, 1, 2]]
            assert all({'走势', '承接', '成交额对照'} <= card.keys() for card in facts['cards'])
            assert all('行业' not in card for card in facts['cards'])
            assert not {'剔己行业快照', '行业口径', '行业缺口'}.intersection(facts)
            text = json.dumps(dict(evidence_sha256=facts['evidence_sha256'],
                                   matches=[dict(id=1, winner=1, basis='走势')]))
        elif len(calls) == 1:
            obj = reply(r)
            obj['candidates'][0]['reason'] = '承接较稳，仍需看均价能否守住。'
            obj['candidates'].append(dict(code=second['code'], assessment='不纳入',
                                          reason='走势偏弱，留意承接能否修复。', front_quote=''))
            text = json.dumps(obj)
        else:
            facts = json.loads(prompt.split('\n\n', 1)[1])
            assert '测试股是前排' not in prompt
            assert [row['名次'] for row in facts['PK名次']] == [1, 2]
            text = '\n'.join(['环境谨慎，数值候选2只，正式观察0只，PK 1场。',
                              *facts['补充事实'], *facts['数据缺口'],
                              '第1名 测试股（600100.SH）不纳入。承接较稳，仍需看均价能否守住。',
                              '第2名 乙样本（600101.SH）不纳入。走势偏弱，留意承接能否修复。'])
        calls.append('text' in body)
        message = dict(type='message', status='completed', content=[dict(type='output_text', text=text)])
        return SimpleNamespace(status_code=200, json=lambda: dict(
            model=body['model'], status='completed', output=[message]))

    monkeypatch.setenv('OPENAI_API_KEY', 'test')
    monkeypatch.setattr(astra_api.api.requests, 'post', post)
    monkeypatch.setattr(astra_api, 'generate', lambda prompt, **kw: astra_api._request(
        prompt, timeout=kw['timeout'], schema=kw.get('schema')))
    r['pk'] = pk.run_model(pk_evidence.build_evidence(r))
    r['evaluation'] = joint.evaluate(r, 60)
    pages, audit = final_copy.generate(r, 60)
    assert calls == [True, True, False]
    assert pages and audit['status'] == 'complete' and audit['source'] == 'astra'
