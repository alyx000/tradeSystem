import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import pandas as pd
from tools.volume_buildup import persistence as P
from tools.volume_buildup import deliver_enriched as D


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        self.days=pd.bdate_range('2026-01-01',periods=30).strftime('%Y-%m-%d').tolist()

    def rows(self, volumes, code='x'):
        return [dict(trade_date=d,vol=v,ts_code=code) for d,v in zip(self.days,volumes)]

    def test_rolling_denominator_and_strict_increases(self):
        x=P.metrics(self.rows([10.]*25+[20.]*5),self.days)
        self.assertEqual(x['ratio5'],2)
        self.assertEqual(x['last5'][0]['ratio'],2)
        self.assertAlmostEqual(x['last5'][1]['ratio'],20/10.5)
        self.assertEqual(x['increases'],0)
        self.assertEqual(x['streaks']['2']['days'],0)
        self.assertEqual(x['above_2_last5'],1)

    def test_gap_invalid_and_duplicate_never_zero(self):
        rows=self.rows([10.]*30)
        for altered in (rows[:-1],rows+rows[-1:]):
            self.assertEqual(P.metrics(altered,self.days)['status'],'missing-data')
        rows[-1]['vol']=0
        self.assertEqual(P.metrics(rows,self.days)['reason'],'invalid_volume')

    def test_capped_streak_is_lower_bound(self):
        x=P.metrics(self.rows([10.]*20+[100.*(2**i) for i in range(10)]),self.days)
        self.assertEqual(x['streaks']['2'],dict(days=10,at_least=True))
        self.assertEqual(x['increases'],10)
        self.assertTrue(x['increases_at_least'])

    def test_exact_decimal_two_inclusive(self):
        base=[228.9,549.02,927.01,145.24,363.23,814.16,362.71,717.33,903.24,257.05,596.35,331.25,781.53,485.41,294.81,985.62,920.58,563.28,428.04,476.44]
        rows=self.rows([100.]*9+base+[1113.12])
        x=P.metrics(rows,self.days)
        self.assertEqual(x['last5'][-1]['ratio'],2)
        self.assertEqual(x['streaks']['2']['days'],1)

    def test_relocated_evidence_links(self):
        with tempfile.TemporaryDirectory() as td:
            run=Path(td);old=run/'enhanced-v2';new=old/'persistence';new.mkdir(parents=True)
            targets={'peer-comparison.png':old/'peer-comparison.png','../comparison.md':run/'comparison.md','report.json':old/'report.json','../report.md':run/'report.md'}
            for target,path in targets.items():
                path.write_text('test')
                moved=P.relocate_links('[test]('+target+')',old,new).split('](')[1][:-1]
                self.assertEqual((new/moved).resolve(),path.resolve())
                self.assertTrue((new/moved).exists())

    def test_board_denominator_includes_non_candidates_and_ties(self):
        peers=[dict(code=c,name=c,industry='行业') for c in ['a','b','c','missing']]
        candidates=[dict(code='a',stage='A',volume_ratio=2)]
        r=dict(date=self.days[-1],status='partial',peers=peers,candidates=candidates,counts={'A':1,'B':0})
        daily=pd.DataFrame(self.rows([10.]*25+[20.]*5,'a')+self.rows([10.]*25+[20.]*5,'b')+self.rows([10.]*30,'c'))
        with patch('tools.volume_buildup.volume_focus.build',return_value={'selected':[{'code':'a'}]}):
            s=P.build(r,daily,self.days)
        x=s['candidates'][0]
        self.assertEqual((x['median5'],x['rank5'],x['valid_n'],x['members']),(2,1,3,4))
        self.assertEqual(P.verify(s,r,daily)['valid_peers'],3)
        self.assertIn('3/4只',P.mobile_section(s))

    def test_supplement_does_not_touch_daily_and_deduplicates(self):
        with tempfile.TemporaryDirectory() as td:
            run=Path(td)/'2026-11-16';out=run/'enhanced-v2';out.mkdir(parents=True)
            (out/'report.json').write_text('{}');(out/'dingtalk').mkdir()
            old=out/'dingtalk/old.json';old.write_text('{"status":"sent"}')
            sender=Mock();sender.initialize.return_value=True;sender.send_markdown.return_value=True
            with patch.object(D,'load_verified',return_value={'date':run.name}),patch.object(D,'prepare_persistence',return_value=({},str(out/'report.json'))),patch.object(P,'mobile_section',return_value='补充内容\n'),patch('dotenv.load_dotenv'),patch('pushers.dingtalk_pusher.DingTalkPusher',return_value=sender),contextlib.redirect_stdout(io.StringIO()):
                D.main(run,'codex_automation',True,True)
                D.main(run,'codex_automation',True,True)
            self.assertEqual(sender.send_markdown.call_count,1)
            self.assertEqual(old.read_text(),'{"status":"sent"}')
            ledger=json.loads(next((out/'dingtalk-persistence').glob('*.json')).read_text())
            self.assertEqual(ledger['delivery_kind'],'persistence_supplement')
            self.assertEqual(ledger['sent_parts'],[0])


if __name__=='__main__':unittest.main()
