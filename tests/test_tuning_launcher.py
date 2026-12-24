"""Test monthly discovery and launcher settings without Slurm."""
import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import launch_tuning as launcher


class LauncherTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.exp = self.root/'slot'
        self.collection = self.exp/'geosgcm_surf'
        self.collection.mkdir(parents=True)
        (self.exp/'HISTORY.rc').touch()
        (self.collection/'xdf.tabl').touch()
        self.obs = self.root/'observations.json'
        self.obs.write_text(json.dumps({'verification': {'MODIS_REFF': {}, 'IIR_IWP': {}}}))
        self.settings = dict(launcher.SETTINGS, experiment=str(self.exp),
                             output=str(self.root/'results'), observations=str(self.obs))
        for year, month in [(2009, m) for m in range(6, 13)] + [(2010, m) for m in range(1, 6)]:
            (self.collection/f'slot.geosgcm_surf.monthly.{year}{month:02d}.nc4').touch()

    def test_auto_and_explicit(self):
        begin, end = launcher.resolve_dates(self.exp, 'geosgcm_surf', 'auto', 'auto')
        self.assertEqual((begin.strftime('%Y%m'), end.strftime('%Y%m')), ('200906', '201005'))
        begin, end = launcher.resolve_dates(self.exp, 'geosgcm_surf', '200909', 'auto')
        self.assertEqual(begin.strftime('%Y%m'), '200909')
        self.assertEqual(end.strftime('%Y%m'), '201005')

    def test_gap(self):
        (self.collection/'slot.geosgcm_surf.monthly.200910.nc4').unlink()
        with self.assertRaisesRegex(ValueError, '200910'):
            launcher.resolve_dates(self.exp, 'geosgcm_surf', 'auto', 'auto')

    def test_missing_collection(self):
        with self.assertRaisesRegex(ValueError, 'No monthly'):
            launcher.resolve_dates(self.exp, 'other', 'auto', 'auto')

    def dry_run(self, argv):
        stream = io.StringIO()
        with patch.dict(launcher.SETTINGS, self.settings), patch.dict(os.environ, {'GEOSUTIL': str(self.root)}), contextlib.redirect_stdout(stream):
            self.assertEqual(launcher.main([*argv, '--dry-run']), 0)
        self.assertFalse((self.root/'results').exists())
        return stream.getvalue()

    def test_defaults(self):
        out = self.dry_run([])
        self.assertIn('200906-201005, 12 months', out)
        self.assertEqual(out.count('sbatch'), 5)
        self.assertIn('/results/logs/slurm_ANN_%j.out', out)
        self.assertIn('--tuning', out)
        self.assertNotIn('/results/ANN', out)
        self.assertNotIn('--special-plots', out)

    def test_named_overrides(self):
        out = self.dry_run(['--begdate', '200906', '--enddate', '200908'])
        self.assertIn('200906-200908, 3 months', out)
        self.assertEqual(out.count('sbatch'), 2)

    def test_collection_override(self):
        other = self.exp/'other'
        other.mkdir()
        (other/'slot.other.monthly.201001.nc4').touch()
        out = self.dry_run(['--collection', 'other'])
        self.assertIn('other, 201001-201001, 1 months', out)

    def test_output_layout(self):
        with patch.dict(launcher.SETTINGS, self.settings), patch.dict(os.environ, {'GEOSUTIL': str(self.root)}), patch('launch_tuning.subprocess.run') as run:
            run.return_value.stdout = '123'
            self.assertEqual(launcher.main([]), 0)
        output = self.root/'results'
        self.assertTrue((output/'plots').is_dir())
        self.assertTrue((output/'logs'/'job_ids.tsv').is_file())
        self.assertFalse((output/'ANN').exists())

    def test_refresh_preserves_experiment_and_replaces_verification(self):
        output=self.root/'results'
        (output/'plots').mkdir(parents=True)
        (output/'logs').mkdir()
        (self.exp/'AGCM.rc').write_text('CLDMICR_OPTION: MGB2_2M\n')
        (output/'AGCM.rc').write_text((self.exp/'AGCM.rc').read_text())
        (output/'HISTORY.rc').touch()
        (output/'observations.json').write_text(self.obs.read_text())
        old_plot=output/'plots'/'geosgcm_surf_precip_map_vs_GPCP_ANN.png'
        old_plot.touch()
        (output/'plan_ANN.json').write_text(json.dumps({'options':{'source':str(self.exp),'collections':['geosgcm_surf'],'begdate':'200906','enddate':'201005'}}))
        (output/'summary_ANN.json').write_text('{}')
        (output/'logs'/'job_ids.tsv').write_text('season\tjob_id\nANN\t123\n')
        def run(cmd,**kwargs):
            from subprocess import CompletedProcess
            return CompletedProcess(cmd,0,{'squeue':'','sacct':'123|COMPLETED\n','sbatch':'456\n'}[cmd[0]],'')
        with patch.dict(launcher.SETTINGS,self.settings), patch.dict(os.environ,{'GEOSUTIL':str(self.root)}), patch('launch_tuning.subprocess.run',side_effect=run):
            self.assertEqual(launcher.main(['--refresh']),0)
        self.assertFalse(old_plot.exists())
        self.assertFalse((output/'summary_ANN.json').exists())
        self.assertTrue((output/'logs'/'previous_verification.json').is_file())
        self.assertIn('456',(output/'logs'/'job_ids.tsv').read_text())
        self.assertEqual((output/'AGCM.rc').read_text(),(self.exp/'AGCM.rc').read_text())

    def test_refresh_refuses_active_prior_job(self):
        output=self.root/'results'
        (output/'plots').mkdir(parents=True)
        (output/'logs').mkdir()
        (self.exp/'AGCM.rc').touch()
        (output/'AGCM.rc').touch()
        (output/'logs'/'job_ids.tsv').write_text('season\tjob_id\nANN\t123\n')
        with patch('launch_tuning.subprocess.run') as run:
            run.return_value.stdout='123\n'
            with self.assertRaisesRegex(ValueError,'still active'):
                launcher.refresh_preflight(output,self.exp,'geosgcm_surf','200906','201005')
        self.assertIn('123',(output/'logs'/'job_ids.tsv').read_text())

    def test_legacy(self):
        out = self.dry_run([str(self.exp), '200906', '200908', str(self.root/'results'), str(self.obs)])
        self.assertIn('200906-200908, 3 months', out)


if __name__ == '__main__':
    unittest.main()


