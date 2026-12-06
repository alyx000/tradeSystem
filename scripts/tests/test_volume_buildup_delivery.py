import contextlib,io,json,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from tools.volume_buildup import deliver_enriched as D
from tools.volume_buildup.enrich import strict_reasons
class DeliveryTests(unittest.TestCase):
    def test_volume_boundary_and_no_ma_gate(self):
        self.assertEqual(strict_reasons({'volume_ratio':2},None),[])
        self.assertEqual(strict_reasons({'volume_ratio':2},{'ma20_rising':False}),[])
        self.assertTrue(strict_reasons({'volume_ratio':1.999999},None))
    def test_utf8_chunks_lossless(self):
        text=('中文🙂 abc\n'*12000)
        chunks=D.chunks_of(text)
        self.assertEqual(''.join(chunks),text)
        self.assertTrue(all(len(x.encode())<=12500 for x in chunks))
    def test_whole_line_too_long_rejected(self):
        with self.assertRaises(AssertionError):D.chunks_of('中'*5000)
    def invoke(self,run,sender):
        r={'date':'2026-11-02'}
        with patch.object(D,'load_verified',return_value=r),patch.object(D,'prepare_persistence',return_value=({},str(run/'enhanced-v2/report.json'))),patch.object(D,'prepare_recent_shapes',return_value=({},str(run/'enhanced-v2/report.json'))),patch.object(D,'prepare_daily_comparison',return_value=('测试\n'*5000,str(run/'enhanced-v2/report.json'),{})),patch('dotenv.load_dotenv'),patch('pushers.dingtalk_pusher.DingTalkPusher',return_value=sender),contextlib.redirect_stdout(io.StringIO()):
            D.main(run,'codex_automation',True)
    def prepare(self,root):
        run=Path(root)/'2026-11-02';(run/'enhanced-v2').mkdir(parents=True);(run/'enhanced-v2/report.json').write_text('{}');return run
    def test_success_deduplicates(self):
        from unittest.mock import Mock
        sender=Mock();sender.initialize.return_value=True;sender.send_markdown.return_value=True
        with tempfile.TemporaryDirectory() as td:
            run=self.prepare(td);self.invoke(run,sender);n=sender.send_markdown.call_count;self.assertGreater(n,1)
            self.invoke(run,sender);self.assertEqual(sender.send_markdown.call_count,n)
            ledger=json.loads(next((run/'enhanced-v2/dingtalk').glob('*.json')).read_text());self.assertEqual(ledger['status'],'sent');self.assertEqual(len(ledger['sent_parts']),ledger['total_parts'])
    def test_unknown_blocks_resend(self):
        from unittest.mock import Mock
        sender=Mock();sender.initialize.return_value=True;sender.send_markdown.side_effect=[True,False]
        with tempfile.TemporaryDirectory() as td:
            run=self.prepare(td)
            with self.assertRaises(SystemExit):self.invoke(run,sender)
            ledger=json.loads(next((run/'enhanced-v2/dingtalk').glob('*.json')).read_text());self.assertEqual(ledger['status'],'delivery_unknown');self.assertEqual(ledger['sent_parts'],[0])
            with self.assertRaises(RuntimeError):self.invoke(run,sender)
            self.assertEqual(sender.send_markdown.call_count,2)
if __name__=='__main__':unittest.main()
