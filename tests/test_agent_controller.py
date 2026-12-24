"""Controller, scoring and filesystem safety without Slurm or scientific dependencies."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tuning_agent'))
import controller as c
from score import evaluate


class AgentTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.cfg=c.read_json(ROOT/'tuning_agent/config.json')
        self.cfg.update(project_root=str(self.root),restart_dir=str(self.root/'initial'),
                        observations=str(self.root/'observations.json'))
        self.cfg['groups']={'toa':{'weight':100,'floor':.1,'pairs':{'OLR_IRRAD':'CERES_EBAF'}}}
        self.cfg['season_weights']={'ANN':1.}
        initial=self.root/'initial'
        initial.mkdir()
        (initial/'cap_restart').write_text('20090510 000000\n')
        (initial/'moist_internal_rst').write_text('restart')
        slot=self.root/self.cfg['slots'][0]
        slot.mkdir()
        (slot/'CAP.rc').write_text('END_DATE: 20100601 000000\n')
        archive=self.root/self.cfg['baseline_source']/self.cfg['collection']
        archive.mkdir(parents=True)
        for month in ['200906','200907','200908','200909','200910','200911','200912',
                      '201001','201002','201003','201004','201005']:
            (archive/f'baseline.geosgcm_surf.monthly.{month}.nc4').write_bytes(b'data')
        self.ctl=c.Controller(self.cfg)
        self.ctl.state_dir.mkdir()
        self.ctl.template.parent.mkdir(parents=True,exist_ok=True)
        self.ctl.template.write_text('CLDMICR_OPTION: MGB2_2M\nMGVERSION: 3\n')
        self.ctl.obs.write_text('{}')
        self.ctl.reset_script.parent.mkdir(exist_ok=True)
        self.ctl.reset_script.write_text('echo done\n')
        self.slot=self.ctl.slots[0]
        for name in ('AGCM.rc','GEOSgcm.x','HISTORY.rc','gcm_run.j'):
            (self.slot/name).write_text('x\n')
        (self.slot/'CAP.rc').write_text('END_DATE: 20100601 000000\n')
        self.eid='EXP002'
        self.evidence=self.ctl.state_dir/self.eid
        self.evidence.mkdir()
        (self.evidence/'AGCM.rc').write_text('CLDMICR_OPTION: MGB2_2M\nWBFFACTOR: 0.1\n')
        self.state={'batches':[{'experiments':[self.eid],'config':self.cfg,
             'months':self.ctl.months,'final_date':self.ctl.final_date,
             'template_sha256':c.digest(self.ctl.template),
             'registry_sha256':c.digest(ROOT/'tuning_agent/tuning_parameters.json'),
             'observations_sha256':c.digest(self.ctl.obs),
             'reset_sha256':c.digest(self.ctl.reset_script),
             'initial_cap_sha256':c.digest(self.ctl.restart_dir/'cap_restart')}],
             'experiments':{self.eid:{'slot':self.slot.name,'phase':'planned','job_ids':[],'idle_since':None}}}

    def summary(self,path,bias,rmse,count=100):
        path.mkdir(parents=True,exist_ok=True)
        c.atomic_json(path/'summary_ANN.json', {'results':[{
            'task':'geosgcm_surf_OLR_IRRAD_map_vs_CERES_EBAF','state':'ok',
            'months':[200906],'reference_period':['200906','201005'],'climatology':False,
            'metrics':{'bias':bias,'rmse':rmse,'valid_cells':count,'model_mean':242,'reference_mean':240}}]})

    def test_dates_inferred_from_baseline_archive(self):
        self.assertNotIn('begdate',self.cfg)
        self.assertNotIn('enddate',self.cfg)
        self.assertEqual(self.ctl.months[0],'200906')
        self.assertEqual(self.ctl.months[-1],'201005')
        self.assertEqual(self.ctl.final_date,'20100601')
        (self.ctl.restart_dir/'cap_restart').write_text('20090510 120000\n')
        (self.slot/'CAP.rc').write_text('END_DATE: 20100610 120000\n')
        other=c.Controller(self.cfg)
        self.assertEqual(other.months,self.ctl.months)
        self.assertEqual(other.final_date,'20100610')
        other.check_slot(self.slot)
        self.assertEqual(other.baseline,self.root/'results'/'EXP001')

    def test_scoring_coverage_and_missing(self):
        self.summary(self.ctl.baseline,2,5)
        candidate=self.ctl.results/'EXP002'
        self.summary(candidate,1,2.5)
        result=evaluate(self.cfg,self.ctl.baseline,candidate)
        self.assertAlmostEqual(result['score'],.5)
        self.assertAlmostEqual(result['improvement_pct'],50.)
        self.summary(candidate,1,2.5,count=90)
        with self.assertRaisesRegex(ValueError,'coverage'):
            evaluate(self.cfg,self.ctl.baseline,candidate)
        self.summary(candidate,1,2.5)
        (candidate/'summary_ANN.json').unlink()
        with self.assertRaises(FileNotFoundError):
            evaluate(self.cfg,self.ctl.baseline,candidate)

    def test_active_slot_refused(self):
        jobs=[{'id':'123','state':'RUNNING','cwd':str(self.slot)}]
        with patch.object(c,'queue',return_value=jobs):
            with self.assertRaisesRegex(RuntimeError,'active jobs'):
                self.ctl.start_model(self.state,self.eid)
        self.assertEqual(self.state['experiments'][self.eid]['phase'],'planned')

    def test_submit_and_record(self):
        def reset(*args,**kwargs):
            for f in self.ctl.restart_dir.iterdir():
                (self.slot/f.name).write_bytes(f.read_bytes())
            return subprocess.CompletedProcess(args,0,'done','')
        with patch.object(c,'queue',return_value=[]), patch.object(c.subprocess,'run',side_effect=reset), patch.object(c,'command',return_value='123\n'):
            self.ctl.start_model(self.state,self.eid)
        self.assertEqual(self.ctl.state()['experiments'][self.eid]['phase'],'running')
        self.assertEqual(self.ctl.state()['experiments'][self.eid]['job_ids'],['123'])
        self.assertEqual((self.slot/'AGCM.rc').read_bytes(),(self.evidence/'AGCM.rc').read_bytes())

    def test_model_completion_requires_archive_and_cap(self):
        dest=self.slot/self.cfg['collection']; dest.mkdir()
        for month in self.ctl.months:
            (dest/f'slot.geosgcm_surf.monthly.{month}.nc4').touch()
        (self.slot/'cap_restart').write_text('20100601 000000\n')
        self.assertFalse(self.ctl.complete_model(self.slot)[0])
        for f in dest.iterdir():
            f.write_bytes(b'nonempty')
        self.assertTrue(self.ctl.complete_model(self.slot)[0])
        # An extra initial spin-up month is not part of verification.
        (dest/'slot.geosgcm_surf.monthly.200905.nc4').write_bytes(b'data')
        self.assertTrue(self.ctl.complete_model(self.slot)[0])
        (self.slot/'cap_restart').write_text('20100501 000000\n')
        self.assertFalse(self.ctl.complete_model(self.slot)[0])

    def test_dry_advance_no_write(self):
        entry=self.state['experiments'][self.eid]
        entry.update(phase='running',job_ids=['123'],idle_since=time.time()-2000)
        self.ctl.save(self.state)
        snapshot=self.ctl.state_path.read_bytes()
        with patch.object(c,'queue',return_value=[]), patch.object(c,'job_states',return_value={'123':('COMPLETED','0:0')}), patch.object(self.ctl,'complete_model',return_value=(True,'ok')), patch.object(c,'command') as cmd:
            self.ctl.advance(False)
        cmd.assert_not_called()
        self.assertEqual(snapshot,self.ctl.state_path.read_bytes())

    def test_runtime_copy_mismatch(self):
        cfg=dict(self.cfg,scripts_dir=str(self.root/'other-copy'))
        with self.assertRaisesRegex(ValueError,'configured script copy'):
            c.Controller(cfg)

    def test_crash_records_missing_months_and_accounting(self):
        dest=self.slot/self.cfg['collection']
        dest.mkdir()
        (dest/'slot.geosgcm_surf.monthly.200906.nc4').write_bytes(b'data')
        (dest/'slot.geosgcm_surf.monthly.200907.nc4').touch()
        entry=self.state['experiments'][self.eid]
        entry.update(phase='running',job_ids=['123'],idle_since=time.time()-2000)
        self.ctl.save(self.state)
        with patch.object(c,'queue',return_value=[]), patch.object(c,'job_states',return_value={'123':('FAILED','1:0')}):
            self.ctl.advance(True)
        e=self.ctl.state()['experiments'][self.eid]
        self.assertEqual(e['phase'],'blocked')
        self.assertEqual(e['progress']['available_months'],['200906'])
        self.assertIn('200907',e['progress']['missing_months'])
        self.assertEqual(e['accounting']['123'],['FAILED','1:0'])
        with patch.object(c,'queue',return_value=[]):
            self.ctl.report(publish=True)
        report=self.ctl.results/'dashboard'
        self.assertIn('200907',(report/'index.html').read_text())
        self.assertIn('FAILED',(report/'progress.json').read_text())
        self.assertFalse((report/'scores.png').exists())

    def test_score_dashboard(self):
        from reporting import write_dashboard
        from importlib.util import find_spec
        if find_spec('matplotlib') is None:
            self.skipTest('matplotlib unavailable')
        base={'score':1.,'groups':{'toa':1.},'improvement_pct':0.}
        other={'score':.8,'groups':{'toa':.8},'improvement_pct':20.}
        report=self.root/'dashboard'
        write_dashboard({'updated':'now','months':['200906'],'groups':['toa'],
                         'batches':1,'max_batches':3,'experiments':[
            {'experiment':'EXP001','slot':'base','phase':'complete','score_data':base},
            {'experiment':'EXP002','slot':'slot','phase':'complete','score_data':other}]},report)
        self.assertTrue((report/'scores.png').is_file())
        self.assertIn('Best: EXP002',(report/'index.html').read_text())
        self.assertEqual(set(p.name for p in report.iterdir()),{'index.html','scores.png','progress.json'})

    def test_other_slot_path_rejected(self):
        (self.slot/'gcm_run.j').write_text('cd ../v1112rc1_c90_t2\n')
        with self.assertRaisesRegex(ValueError,'another slot'):
            self.ctl.check_slot(self.slot)

    def test_ledger_not_complete_on_failure(self):
        dest=self.ctl.results/'EXP002'
        (dest/'logs').mkdir(parents=True)
        (dest/'logs'/'job_ids.tsv').write_text('season\tjob_id\n'+'\n'.join(f'{s}\t{i+1}' for i,s in enumerate(sorted(c.SEASONS)))+'\n')
        states={str(i+1):('COMPLETED','0:0') for i in range(5)}
        states['2']=('FAILED','1:0')
        with patch.object(c,'job_states',return_value=states):
            self.assertEqual(self.ctl.verifier_status(dest,[])[0],'blocked')


if __name__=='__main__':
    unittest.main()


