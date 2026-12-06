import copy
import unittest
from tools.volume_buildup.volume_focus import build, cutoff


def fixture():
    peers=[];candidates=[];sectors=[]
    for sector, ratios in [('甲',[6,5,4,3,2,1]),('乙',[3,2,1,1,1,1])]:
        sectors.append(dict(industry=sector,members=len(ratios)))
        for n,v in enumerate(ratios):
            code=sector+str(n)
            peers.append(dict(code=code,name=code,industry=sector,sw_l1='一级',board='20cm',volume_ratio_3_20=v,amount_yi=1,return_20d=0))
            if v>=2:candidates.append(dict(code=code,name=code,industry=sector,stage='A',volume_ratio=v,macd_class='均下零轴'))
    return dict(date='2026-11-05',status='partial',counts={'A':7,'B':0},peers=peers,candidates=candidates,sectors=sectors)


class FocusTests(unittest.TestCase):
    def test_peer_median_includes_non_candidates_and_no_input_mutation(self):
        r=fixture();old=copy.deepcopy(r);f=build(r)
        self.assertEqual(r,old)
        x=next(x for x in f['all_A_comparisons'] if x['code']=='乙0')
        self.assertEqual(x['sector_median'],1)
        self.assertEqual(x['relative_volume'],3)
        self.assertEqual(x['sector_volume_n'],6)
        self.assertEqual(len(f['selected']),5)
        self.assertEqual(sum(x['industry']=='甲' for x in f['selected']),3)
    def test_ties_are_preserved_without_code_tiebreak(self):
        rows=[dict(code=str(i),v=v) for i,v in enumerate([4,3,2,2,1])]
        self.assertEqual(len(cutoff(rows,'v',3)),4)
        r=fixture();r['peers'][1]['volume_ratio_3_20']=6;r['candidates'][1]['volume_ratio']=6
        f=build(r)
        self.assertEqual([x['sector_volume_rank'] for x in f['all_A_comparisons'] if x['code'] in ('甲0','甲1')],[1,1])
    def test_missing_peer_is_explicit_partial_not_zero(self):
        r=fixture();r['peers'][5]['volume_ratio_3_20']=None
        f=build(r)
        self.assertTrue(f['gaps'])
        x=next(x for x in f['all_A_comparisons'] if x['code']=='甲0')
        self.assertEqual(x['sector_median'],4)
        self.assertEqual((x['sector_volume_n'],x['sector_members']),(5,6))
        self.assertEqual(f['status'],'partial')
    def test_unclassified_or_empty_sector_not_ranked(self):
        r=fixture()
        for x in r['peers']:x['volume_ratio_3_20']=None
        self.assertEqual(build(r)['selected'],[])
    def test_b_excluded_from_current_window_ranking(self):
        r=fixture();r['candidates'][0]['stage']='B'
        f=build(r)
        self.assertEqual(f['B_count'],1)
        self.assertNotIn('甲0',{x['code'] for x in f['all_A_comparisons']})
    def test_drift_and_duplicates_rejected(self):
        r=fixture();r['candidates'][0]['volume_ratio']=100
        with self.assertRaises(AssertionError):build(r)
        r=fixture();r['peers'].append(r['peers'][0])
        with self.assertRaises(AssertionError):build(r)


if __name__=='__main__':unittest.main()
