"""No inference: stale HERDR idle cannot end an unacknowledged bounded turn."""
import datetime
import json
import os
import unittest
import dev_supervisor as ds
import test_dev_supervisor as f


class IdleLeaseTests(unittest.TestCase):
    def setUp(self):
        self.state,self.usage,self.tmp=f.make_env();self.transport=ds.FakeTransport()
        self.sup=f.make_sup(self.state,self.usage,self.transport);f.init_op(self.sup)
        self.fresh(f.NOW);self.sup.tick(f.NOW)
        state=self.sup.load();assert state is not None;state['operation']['active_prompt_id']='unreported-fixture';state['operation']['dispatched_at']=ds.iso(f.NOW);self.sup.save(state)
    def fresh(self,now,percent=None):
        for provider,fixture in [('codex',f.CODEX_FIXTURE),('zai',f.ZAI_FIXTURE)]:
            record=f.fresh(fixture);record['updatedAt']=ds.iso(now)
            if provider=='codex' and percent is not None:record['limits'][0]['percent']=percent
            f.write_usage(self.usage,provider,record)
    def tick(self,seconds):
        now=f.NOW+datetime.timedelta(seconds=seconds);self.fresh(now);return self.sup.tick(now)
    def test_idle_at_two_minutes_does_not_recover_or_resubmit(self):
        state=self.tick(120)
        self.assertEqual(state['operation']['status'],'dispatched');self.assertEqual(state['operation']['attempt'],1)
        self.assertEqual(len(self.transport.sent),1);self.assertEqual(self.transport.interrupts,[])
    def test_restart_retains_full_ten_minute_lease(self):
        self.sup=f.make_sup(self.state,self.usage,self.transport)
        self.assertEqual(self.tick(599)['operation']['status'],'dispatched')
        self.assertEqual(len(self.transport.sent),1)
        self.assertEqual(self.tick(600)['operation']['status'],'receipt_pending')
        self.assertEqual(len(self.transport.sent),1)
    def test_acknowledged_prompt_keeps_short_idle_recovery(self):
        state=self.sup.load();assert state is not None;state['operation']['active_prompt_id']='real-prompt-id';self.sup.save(state)
        self.assertEqual(self.tick(31)['operation']['status'],'receipt_pending')
    def test_manual_pause_still_interrupts_before_lease(self):
        open(os.path.join(self.state,'pause.flag'),'w').close()
        self.assertEqual(self.tick(120)['state'],'PAUSED');self.assertEqual(len(self.transport.interrupts),1)
    def test_cutoff_still_interrupts_before_lease(self):
        now=f.NOW+datetime.timedelta(seconds=120);self.fresh(now,0.93)
        self.assertEqual(self.sup.tick(now)['state'],'WAITING_FOR_CODEX')
        self.assertEqual(len(self.transport.interrupts),1)
    def test_valid_receipt_accepts_without_waiting_for_lease(self):
        state=self.sup.load();assert state is not None;op=state['operation'];path=os.path.join(self.tmp,'proof.txt')
        with open(path,'w') as out:out.write('verified fixture')
        os.makedirs(os.path.dirname(op['receipt_path']),exist_ok=True)
        with open(op['receipt_path'],'w') as out:json.dump(dict(op_id=op['id'],attempt=op['attempt'],session=op['session'],outcome='accepted',evidence=dict(file_hashes={path:ds.sha256_file(path)},checks=['actual fixture'])),out)
        self.assertEqual(self.tick(120)['state'],'COMPLETE');self.assertEqual(len(self.transport.sent),1)


if __name__=='__main__':unittest.main()
