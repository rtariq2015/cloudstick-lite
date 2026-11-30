"""Clock recovery policy with injected network, time and process operations."""
from email.message import Message
import importlib.util
from pathlib import Path
import types
import unittest
from unittest.mock import Mock, patch

spec=importlib.util.spec_from_file_location('clock_recovery',Path(__file__).parents[1]/'tools/clock_recovery.py')
clock=importlib.util.module_from_spec(spec);spec.loader.exec_module(clock)


class ClockRecoveryTests(unittest.TestCase):
    def runner(self,ntp='no'):
        return Mock(return_value=types.SimpleNamespace(stdout=ntp))

    def test_read_only_check_never_sets_clock(self):
        run=self.runner()
        result=clock.recover(False,lambda:(1100,10),run,wall=lambda:1000,monotonic=lambda:10)
        self.assertEqual(result['offset_before_seconds'],100)
        self.assertFalse(result['corrected'])
        self.assertEqual(run.call_count,1)

    def test_correction_requires_successful_independent_recheck(self):
        run=self.runner();reference=Mock(side_effect=[(1100,10),(1102,12)])
        result=clock.recover(True,reference,run,wall=Mock(side_effect=[1000,1000,1102,1102]),monotonic=Mock(side_effect=[10,10,12]))
        self.assertTrue(result['corrected'])
        self.assertEqual(run.call_args.args[0],['date','--utc','--set','@1100.000'])
        self.assertEqual(reference.call_count,2)

    def test_large_offset_and_unknown_ntp_do_not_set_clock(self):
        for ntp,stamp in [('no',50000),('unknown',1100)]:
            run=self.runner(ntp)
            with self.assertRaises(ValueError):
                clock.recover(True,lambda:(stamp,10),run,wall=lambda:1000,monotonic=lambda:10)
            self.assertEqual(run.call_count,1)

    def test_ntp_sync_skips_https_and_correction(self):
        run=self.runner('yes');reference=Mock()
        self.assertEqual(clock.recover(True,reference,run)['status'],'ntp-synchronized')
        reference.assert_not_called();self.assertEqual(run.call_count,1)

    def test_small_offset_does_not_step_clock(self):
        run=self.runner()
        self.assertFalse(clock.recover(True,lambda:(1001,10),run,wall=lambda:1000,monotonic=lambda:10)['corrected'])
        self.assertEqual(run.call_count,1)

    def test_disagreement_refuses_reference(self):
        with patch.object(clock,'sample',side_effect=[(100,10),(110,10)]):
            with self.assertRaises(ValueError):clock.reference(opener=Mock(),monotonic=lambda:10)

    def test_elapsed_time_is_accounted_between_sources(self):
        with patch.object(clock,'sample',side_effect=[(100,10),(102,12)]):
            self.assertEqual(clock.reference(opener=Mock(),monotonic=lambda:14),(104,14))

    def response(self,request,age='0',date='Sat, 21 Nov 2026 17:00:00 GMT',status=204,redirect=False):
        headers=Message();headers['Date']=date;headers['Age']=age
        response=Mock(status=status,headers=headers)
        response.geturl.return_value='https://other.example/' if redirect else request.full_url
        context=Mock();context.__enter__=Mock(return_value=response);context.__exit__=Mock(return_value=False)
        return context

    def test_fresh_date_response(self):
        opener=lambda request,**kw:self.response(request)
        stamp,measured=clock.sample(clock.SOURCES[0],opener,Mock(side_effect=[10,11]))
        self.assertEqual(measured,11);self.assertEqual(stamp%1,.5)

    def test_cached_redirected_invalid_or_slow_responses_rejected(self):
        for kwargs,elapsed in [({'age':'10'},1),({'redirect':True},1),({'status':403},1),({'date':'invalid'},1),({},6)]:
            with self.subTest(kwargs=kwargs,elapsed=elapsed),self.assertRaises(ValueError):
                clock.sample(clock.SOURCES[0],lambda request,**kw:self.response(request,**kwargs),Mock(side_effect=[10,10+elapsed]))

    def test_failed_post_correction_check_is_not_success(self):
        with self.assertRaises(ValueError):
            clock.recover(True,Mock(side_effect=[(1100,10),(1200,10)]),self.runner(),wall=Mock(side_effect=[1000,1000,1100]),monotonic=lambda:10)

    def test_ntp_synchronizes_during_https_check_no_extra_step(self):
        run=Mock(side_effect=[types.SimpleNamespace(stdout='no'),types.SimpleNamespace(stdout='yes')])
        result=clock.recover(True,lambda:(1100,10),run,wall=lambda:1000,monotonic=lambda:10)
        self.assertEqual(result,{'status':'ntp-synchronized','corrected':False,'checked_at':1000})
        self.assertEqual(run.call_count,2)

    def test_recalculated_small_offset_skips_extra_step(self):
        run=self.runner()
        result=clock.recover(True,lambda:(1100,10),run,wall=Mock(side_effect=[1000,1100,1100]),monotonic=lambda:10)
        self.assertFalse(result['corrected']);self.assertEqual(run.call_count,2)


if __name__=='__main__':unittest.main()
