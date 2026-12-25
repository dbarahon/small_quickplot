#!/usr/bin/env python3
"""Persistent five-slot GEOS tuning driver; never edits model source."""
import argparse
import datetime as dt
import fcntl
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager

from score import evaluate
from write_agcm import write_agcm
from reporting import write_dashboard, public_snapshot

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
SEASONS = {'ANN', 'DJF', 'MAM', 'JJA', 'SON'}
TERMINAL = {'complete', 'blocked'}
MODEL_PHASES = {'running', 'postprocessing', 'waiting_for_output', 'waiting_for_resubmission'}
ACTIVE_STATES = {'PENDING','RUNNING','COMPLETING','CONFIGURING','REQUEUED','REQUEUE_FED','REQUEUE_HOLD','RESIZING','SUSPENDED','SIGNALING','STAGE_OUT'}


def read_json(path):
    return json.loads(Path(path).read_text())


def atomic_json(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        json.dump(obj, f, indent=2, allow_nan=False)
        f.write('\n')
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def digest(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda: f.read(1024*1024), b''):
            h.update(block)
    return h.hexdigest()


def command(args, cwd=None, env=None):
    return subprocess.run(args, cwd=cwd, env=env, check=True,
                          text=True, capture_output=True).stdout


def job_id(text):
    value = text.strip().split(';',1)[0]
    if not value.isdigit():
        raise RuntimeError('Unrecognized sbatch response: ' + text)
    return value


def queue():
    rows = command(['squeue','--noheader','--user',getpass.getuser(),'--format=%i|%T|%Z|%j'])
    jobs = []
    for line in rows.splitlines():
        parts = line.split('|',3)
        if len(parts) != 4 or not parts[0] or not parts[2].startswith('/'):
            raise RuntimeError('Cannot establish Slurm work directory: ' + line)
        jobs.append(dict(id=parts[0],state=parts[1],cwd=parts[2],name=parts[3]))
    return jobs


def slot_job_kind(slot, job):
    name = job.get('name','')
    if name == slot.name+'_RUN' or name.startswith(slot.name+'_RUN_'):
        return 'integration'
    if name.startswith(slot.name+'_POST_'):
        return 'postprocessing'
    return 'other'


def slot_jobs(slot, jobs):
    slot = Path(slot).resolve()
    return [j for j in jobs if slot_job_kind(slot,j)!='other'
            or (j.get('cwd') and Path(j['cwd']).resolve().is_relative_to(slot))]


def campaign_jobs(created):
    # Recover short-lived child jobs missed by squeue, scoped to the batch.
    start = dt.datetime.fromisoformat(created).astimezone(dt.timezone.utc).replace(tzinfo=None)
    env = dict(os.environ,TZ='UTC',SLURM_TIME_FORMAT='standard')
    output = command(['sacct','-X','-n','-P','--user',getpass.getuser(),
                      '-S',start.strftime('%Y-%m-%dT%H:%M:%S'),
                      '--format=JobIDRaw,JobName%256,WorkDir%1024,Submit,State,ExitCode'],env=env)
    jobs = []
    for line in output.splitlines():
        parts = line.split('|')
        if len(parts)<6 or not parts[0].isdigit():
            continue
        jid,name,cwd,submitted,state,exitcode = parts[:6]
        try:
            stamp = dt.datetime.fromisoformat(submitted)
        except ValueError:
            continue
        if stamp < start.replace(microsecond=0):
            continue
        jobs.append(dict(id=jid,name=name,cwd=cwd,state=state.split()[0].rstrip('+'),exitcode=exitcode))
    return jobs


def job_states(ids):
    ids = set(map(str,ids))
    if not ids:
        return {}
    output = command(['sacct','-X','-n','-P','-j',','.join(sorted(ids)),
                      '--format=JobIDRaw,State,ExitCode'])
    result = {}
    for line in output.splitlines():
        parts = line.split('|')
        if len(parts) >= 3 and parts[0] in ids:
            result[parts[0]] = (parts[1].split()[0].rstrip('+'),parts[2])
    return result


def cap_end_date(cap_file):
    match = re.search(r'(?mi)^\s*END_DATE\s*:\s*(\d{8})(?:\s+(\d{6}))?',Path(cap_file).read_text())
    if not match:
        raise ValueError(f'Cannot read END_DATE: {cap_file}')
    return match[1]


def monthly_inventory(slot, collection):
    pattern = re.compile(r'\.monthly\.(\d{6})\.nc4?$')
    inventory = {}
    for p in (Path(slot)/collection).rglob('*'):
        m = pattern.search(p.name)
        if m and p.is_file() and p.stat().st_size > 0:
            inventory.setdefault(m[1], []).append(p)
    return inventory


def restart_stamp(path):
    match = re.search(r'\b(\d{8})\b',Path(path).read_text())
    if not match:
        raise ValueError(f'Cannot read restart date: {path}')
    return match.group(1)


class Controller:
    def __init__(self, config):
        self.config = config
        self.scripts = Path(config.get('scripts_dir') or REPO).expanduser().resolve()
        if self.scripts != REPO:
            raise ValueError(f'Use controller from configured script copy: {self.scripts/"tuning_agent/controller.py"}')
        self.root = Path(config['project_root']).resolve()
        self.slots = [self.root/name for name in config['slots']]
        if len(self.slots)!=5 or len(set(self.slots))!=5 or any(p.parent!=self.root or p.resolve()!=p for p in self.slots):
            raise ValueError('Exactly five distinct, real, direct child slots are required')
        self.results = self.project_path(config['results_dir'])
        self.state_dir = self.project_path(config['state_dir'])
        self.state_path = self.state_dir/'campaign.json'
        self.baseline = self.project_path(config['baseline_results'])
        self.baseline_source = self.project_path(config['baseline_source'])
        self.template = self.project_path(config['reference_template'])
        self.reset_script = self.project_path(config['reset_script'])
        self.restart_dir = Path(config['restart_dir']).resolve()
        self.obs = (self.scripts/config['observations']).resolve()
        self.registry = read_json(HERE/'tuning_parameters.json')
        inventory = monthly_inventory(self.baseline_source, config['collection'])
        self.months = sorted(inventory)
        if not self.months:
            raise ValueError(f'No monthly output in {self.baseline_source/config["collection"]}')
        self.final_date = cap_end_date(self.slots[0]/'CAP.rc')
        if self.baseline_source in self.slots or any(p.is_relative_to(s) for p in (self.results,self.state_dir,self.baseline,self.template,self.reset_script) for s in self.slots):
            raise ValueError('Baseline, reset script, state and reference template must be outside reusable slots')
        if not self.baseline.is_relative_to(self.results):
            raise ValueError('Baseline results must be under results_dir')
        self.env = dict(os.environ,GEOSUTIL=config['geosutil'],GEOS_VERIFICATION_ROOT=config['verification_root'])

    def project_path(self, name):
        path = (self.root/name).resolve()
        if not path.is_relative_to(self.root):
            raise ValueError('Path outside project: '+str(path))
        return path

    @contextmanager
    def locked(self):
        self.state_dir.mkdir(parents=True,exist_ok=True)
        with (self.state_dir/'controller.lock').open('a') as lock:
            try:
                fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise RuntimeError('Another controller operation is active') from exc
            yield

    def state(self):
        if self.state_path.exists():
            return read_json(self.state_path)
        return {'batches':[],'experiments':{}}

    def save(self,state):
        atomic_json(self.state_path,state)

    def batch_limit(self,state):
        limit = self.config['max_batches']
        if type(limit) is not int or limit<1:
            raise ValueError('max_batches must be a positive integer')
        if state['batches'] and state['batches'][0]['config']['max_batches']!=limit:
            raise ValueError('Initial max_batches changed; use the extend command')
        for extension in state.get('budget_extensions',[]):
            extra = extension.get('additional_batches')
            if (type(extra) is not int or extra<1
                    or extension.get('previous_max_batches')!=limit
                    or extension.get('batches_completed')!=limit
                    or extension.get('max_batches')!=limit+extra):
                raise ValueError('Invalid campaign budget extension history')
            limit += extra
        if len(state['batches'])>limit:
            raise ValueError('Campaign has exceeded its authorized budget')
        return limit

    def check_campaign_inputs(self,state):
        if not state['batches']:
            return
        first = state['batches'][0]
        if first['template_sha256']!=digest(self.template) or first['registry_sha256']!=digest(HERE/'tuning_parameters.json'):
            raise ValueError('Template or registry changed since campaign start; stop for review')
        if first.get('reset_sha256')!=digest(self.reset_script) or first.get('initial_cap_sha256')!=digest(self.restart_dir/'cap_restart'):
            raise ValueError('Reset script or initial cap_restart changed; stop for review')
        if first.get('observations_sha256')!=digest(self.obs):
            raise ValueError('Observation configuration changed since campaign start; stop for review')
        if first.get('config')!=self.config or first.get('months')!=self.months or first.get('final_date')!=self.final_date:
            raise ValueError('Campaign config changed; stop for review')

    def extend(self,batches,execute):
        state = self.state()
        if type(batches) is not int or batches<1:
            raise ValueError('Additional batches must be a positive integer')
        if not state['batches']:
            raise ValueError('No existing campaign to extend')
        self.check_campaign_inputs(state)
        limit = self.batch_limit(state)
        if len(state['batches'])!=limit:
            raise ValueError('Use the remaining authorized batches before extending the budget')
        expected = [eid for batch in state['batches'] for eid in batch['experiments']]
        if (len(expected)!=5*limit or len(set(expected))!=len(expected)
                or set(expected)!=set(state['experiments'])
                or any(e['phase']!='complete' for e in state['experiments'].values())):
            raise ValueError('All authorized experiments must be verified and complete before extension')
        jobs = queue()
        if any(slot_jobs(s,jobs) for s in self.slots):
            raise ValueError('A reusable slot still has active jobs')
        status, reason = self.verifier_status(self.baseline,jobs)
        if status!='complete':
            raise ValueError('Baseline verification not complete: '+reason)
        evaluate(self.config,self.baseline,self.baseline)
        print(f'Campaign budget: {limit} -> {limit+batches} batches; {5*batches} additional experiments')
        if not execute:
            print('Dry run; no state change or job submission')
            return
        state.setdefault('budget_extensions',[]).append({
            'previous_max_batches':limit,'additional_batches':batches,
            'max_batches':limit+batches,'batches_completed':len(state['batches']),
            'created':dt.datetime.now(dt.timezone.utc).isoformat(),
            'approved_by':getpass.getuser()})
        self.save(state)
        print('Budget extended; existing experiments and configuration unchanged; no jobs submitted')

    def check_slot(self,slot):
        if slot not in self.slots or slot.resolve()!=slot or not slot.is_dir():
            raise ValueError('Not an authorized slot: '+str(slot))
        for name in ('AGCM.rc','CAP.rc','HISTORY.rc','GEOSgcm.x','gcm_run.j'):
            if not (slot/name).is_file():
                raise ValueError(f'Missing {slot/name}')
            if name!='GEOSgcm.x' and (slot/name).is_symlink():
                raise ValueError(f'Refusing linked slot configuration: {slot/name}')
        # Check both scripts, including Slurm job names and postprocessing source paths.
        for path in (slot/'gcm_run.j',slot/'post'/'gcm_post.j'):
            if not path.is_file():
                raise ValueError(f'Missing {path}')
            script = '\n'.join(line for line in path.read_text().splitlines()
                               if not line.lstrip().startswith('#') or line.lstrip().startswith('#SBATCH'))
            for other in [*self.slots,self.baseline_source]:
                if other!=slot and re.search(r'(?<![\w])'+re.escape(other.name)+r'(?![a-zA-Z0-9])',script):
                    raise ValueError(f'{path} references another slot: {other.name}')
        if cap_end_date(slot/'CAP.rc')!=self.final_date:
            raise ValueError(f'{slot.name}: CAP.rc END_DATE must be {self.final_date}')

    def preflight(self):
        for path in (self.template,self.reset_script,self.obs,self.scripts/'launch_tuning.py'):
            if not path.is_file():
                raise ValueError('Required file missing: '+str(path))
        for path in (self.root,self.restart_dir,Path(self.config['geos_source']),
                     Path(self.config['geosutil']),Path(self.config['verification_root'])):
            if not path.is_dir():
                raise ValueError('Required directory missing: '+str(path))
        for exe in ('tcsh','sbatch','squeue','sacct'):
            if not shutil.which(exe):
                raise ValueError('Required executable missing: '+exe)
        restart_stamp(self.restart_dir/'cap_restart')
        for slot in self.slots:
            self.check_slot(slot)
            for name in ('CAP.rc','HISTORY.rc'):
                reference = self.template.parent/name
                if reference.is_file() and digest(reference)!=digest(slot/name):
                    print(f'NOTICE: {slot.name}/{name} differs from baseline snapshot; verify equivalent settings')
        jobs = queue()
        for slot in self.slots:
            print(f'{slot.name}: {len(slot_jobs(slot,jobs))} active jobs')
        print(f'Preflight OK: {len(self.slots)} slots, {self.months[0]}-{self.months[-1]}, source and template available')

    def complete_model(self,slot):
        inv = monthly_inventory(slot,self.config['collection'])
        missing = set(self.months)-set(inv)
        if missing:
            return False, 'missing monthly output: '+','.join(sorted(missing))
        if any(len(inv[month])!=1 for month in self.months):
            return False, 'duplicate monthly output'
        path = slot/'cap_restart'
        try:
            final = restart_stamp(path)
        except (ValueError,OSError) as exc:
            return False, f'Cannot read final cap_restart: {exc}'
        if final!=self.final_date:
            return False, 'final cap_restart date not reached'
        return True,f'all {len(self.months)} reference months and final cap_restart present'

    def verify_command(self,source,output,refresh=False):
        cmd = [sys.executable,str(self.scripts/'launch_tuning.py'),'--experiment',str(source),
                '--collection',self.config['collection'],'--begdate',self.months[0],
                '--enddate',self.months[-1],'--output',str(output),'--observations',str(self.obs),
                '--levels',self.config['levels']]
        if refresh:
            cmd.append('--refresh')
        return cmd

    def baseline_submit(self,execute):
        refresh = self.baseline.exists()
        if refresh:
            status, reason = self.verifier_status(self.baseline,queue())
            print(f'Baseline: {status}: {reason}')
            if status=='verifying':
                return
            if status=='complete':
                try:
                    evaluate(self.config,self.baseline,self.baseline)
                    if digest(self.baseline/'observations.json')!=digest(self.obs):
                        raise ValueError('Observation config changed')
                except (ValueError,OSError) as exc:
                    print(f'Baseline needs refreshed verification: {exc}')
                else:
                    print('Baseline score is available')
                    return
            if self.state()['batches']:
                raise ValueError('Cannot refresh baseline after campaign submissions; stop for review')
        if not self.baseline_source.is_dir() or not self.template.is_file():
            raise ValueError('Baseline source or archived template missing')
        if digest(self.baseline_source/'AGCM.rc')!=digest(self.template):
            raise ValueError('Baseline source AGCM.rc differs from EXP001 template')
        if slot_jobs(self.baseline_source,queue()):
            raise ValueError('Baseline source still has active jobs')
        done, reason = self.complete_model(self.baseline_source)
        if not done:
            raise ValueError('Baseline not ready: '+reason)
        cmd = self.verify_command(self.baseline_source,self.baseline,refresh=refresh)
        if not execute:
            print(shlex.join(cmd)+' --dry-run')
            return
        # Refresh must pass the launcher's prior-job and snapshot checks.
        print(command(cmd,cwd=self.scripts,env=self.env),end='')

    def verifier_status(self,output,jobs):
        ledger = output/'logs'/'job_ids.tsv'
        if not ledger.is_file():
            return 'blocked','verification job ledger missing'
        entries = {}
        for line in ledger.read_text().splitlines()[1:]:
            season, separator, jid = line.partition('\t')
            if not separator or season in entries:
                return 'blocked','malformed verification ledger'
            entries[season] = job_id(jid)
        if set(entries)!=SEASONS:
            return 'blocked','not all five verification jobs were submitted'
        ids = set(entries.values())
        if ids & {j['id'] for j in jobs}:
            return 'verifying','verification jobs active'
        states = job_states(ids)
        if set(states)!=ids:
            return 'verifying','waiting for Slurm accounting'
        if any(v!=('COMPLETED','0:0') for v in states.values()):
            if any(v[0] in {'PENDING','RUNNING','COMPLETING','CONFIGURING','REQUEUED','SUSPENDED'} for v in states.values()):
                return 'verifying','verification jobs not terminal'
            return 'blocked','verification job failed: '+str(states)
        missing = sorted(s for s in SEASONS if not (output/f'summary_{s}.json').is_file())
        if missing:
            return 'blocked','missing seasonal summaries: '+','.join(missing)
        return 'complete','all five verification jobs completed'

    def submit(self,batch_file,execute):
        self.preflight()
        batch = read_json(batch_file)
        proposals = batch.get('experiments',[])
        if len(proposals)!=5 or {p.get('slot') for p in proposals}!={s.name for s in self.slots}:
            raise ValueError('Batch must contain exactly one proposal for each configured slot')
        state = self.state()
        self.check_campaign_inputs(state)
        limit = self.batch_limit(state)
        if len(state['batches'])>=limit:
            raise ValueError('Campaign batch limit reached')
        if any(e['phase']!='complete' for e in state['experiments'].values()):
            raise ValueError('Previous experiments are not all verified and complete; inspect state')
        jobs = queue()
        if any(slot_jobs(s,jobs) for s in self.slots):
            raise ValueError('A reusable slot still has active jobs')
        status, reason = self.verifier_status(self.baseline,jobs)
        if status!='complete':
            raise ValueError('Baseline verification not complete: '+reason)
        evaluate(self.config,self.baseline,self.baseline)
        reference_obs = self.baseline/'observations.json'
        if not reference_obs.is_file() or digest(reference_obs)!=digest(self.obs):
            raise ValueError('Observation configuration differs from scoring baseline')
        existing = [int(p.name[3:]) for p in self.results.glob('EXP*') if re.fullmatch(r'EXP\d+',p.name)]
        existing.extend(int(x[3:]) for x in state['experiments'])
        start = max([1,*existing])+1
        prepared = []
        with tempfile.TemporaryDirectory() as tmp:
            for i, proposal in enumerate(proposals):
                eid = f'EXP{start+i:03d}'
                if not str(proposal.get('rationale','')).strip() or not str(proposal.get('physics_check','')).strip():
                    raise ValueError('Each proposal requires rationale and physics_check')
                values = proposal['parameters']
                stage = Path(tmp)/eid
                write_agcm(self.template,self.registry,values,stage)
                prepared.append((eid,proposal,stage))
                print(f'{eid} -> {proposal["slot"]}: {len(values)} parameters')
            if not execute:
                print('Dry run; no reset, submission or state change')
                return
            if not batch.get('approved_ranges_and_budget'):
                raise ValueError('Initial range and compute budget approval must be recorded')
            self.results.mkdir(parents=True,exist_ok=True)
            manifest = {'experiments':[e for e,_,_ in prepared],
                        'config':self.config,
                        'months':self.months,
                        'final_date':self.final_date,
                        'approved_ranges_and_budget':True,
                         'authorized_max_batches':limit,
                        'created':dt.datetime.now(dt.timezone.utc).isoformat(),
                        'template_sha256':digest(self.template),
                        'registry_sha256':digest(HERE/'tuning_parameters.json'),
                        'observations_sha256':digest(self.obs),
                        'reset_sha256':digest(self.reset_script),
                        'initial_cap_sha256':digest(self.restart_dir/'cap_restart')}
            state['batches'].append(manifest)
            for eid,proposal,stage in prepared:
                evidence = self.state_dir/eid
                evidence.mkdir(parents=False,exist_ok=False)
                shutil.copy2(stage,evidence/'AGCM.rc')
                atomic_json(evidence/'proposal.json',proposal)
                state['experiments'][eid] = {'phase':'planned','slot':proposal['slot'],
                                             'idle_since':None,'job_ids':[]}
            self.save(state)
            for eid,_,_ in prepared:
                self.start_model(state,eid)

    def start_model(self,state,eid):
        entry = state['experiments'][eid]
        slot = self.root/entry['slot']
        self.check_slot(slot)
        batch = next(b for b in state['batches'] if eid in b['experiments'])
        if any(batch.get(key)!=digest(path) for key,path in (
                ('template_sha256',self.template),('registry_sha256',HERE/'tuning_parameters.json'),
                ('observations_sha256',self.obs),('reset_sha256',self.reset_script),
                ('initial_cap_sha256',self.restart_dir/'cap_restart'))):
            raise RuntimeError('Campaign input changed before reset')
        if batch.get('config')!=self.config or batch.get('months')!=self.months or batch.get('final_date')!=self.final_date:
            raise RuntimeError('Campaign config changed before reset')
        if slot_jobs(slot,queue()):
            raise RuntimeError('Slot has active jobs: '+str(slot))
        for src in self.restart_dir.iterdir():
            if src.is_file() and (slot/src.name).is_symlink():
                raise RuntimeError('Refusing linked restart destination: '+str(slot/src.name))
        entry['phase']='preparing'
        self.save(state)
        try:
            # Source the existing csh reset script after validating the exact slot.
            reset = 'set nonomatch; source '+shlex.quote(str(self.reset_script))
            reset_result = subprocess.run(['tcsh','-f','-c',reset],cwd=slot,text=True,capture_output=True)
            (self.state_dir/eid/'reset.log').write_text(reset_result.stdout+reset_result.stderr)
            if reset_result.returncode or re.search(r'(?m)^cp:',reset_result.stderr):
                raise RuntimeError(f'Reset failed; see {self.state_dir/eid/"reset.log"}')
            if monthly_inventory(slot,self.config['collection']):
                raise RuntimeError('Reset left old monthly files')
            for src in self.restart_dir.iterdir():
                if src.is_file():
                    dest = slot/src.name
                    if not dest.is_file() or dest.stat().st_size!=src.stat().st_size:
                        raise RuntimeError('Reset did not restore '+src.name)
            if (slot/'cap_restart').read_bytes()!=(self.restart_dir/'cap_restart').read_bytes():
                raise RuntimeError('Reset did not restore initial cap_restart')
            staged = self.state_dir/eid/'AGCM.rc'
            if (slot/'AGCM.rc').is_symlink():
                raise RuntimeError('AGCM.rc became a symlink')
            with tempfile.NamedTemporaryFile(dir=slot,delete=False) as handle:
                tmp_agcm=Path(handle.name)
            try:
                shutil.copy2(staged,tmp_agcm)
                os.replace(tmp_agcm,slot/'AGCM.rc')
            finally:
                tmp_agcm.unlink(missing_ok=True)
            if digest(staged)!=digest(slot/'AGCM.rc'):
                raise RuntimeError('AGCM.rc copy verification failed')
            shutil.copy2(slot/'CAP.rc',self.state_dir/eid/'CAP.rc')
            shutil.copy2(slot/'HISTORY.rc',self.state_dir/eid/'HISTORY.rc')
            entry['phase']='submitting'
            self.save(state)
            jid = job_id(command(['sbatch','--parsable','--chdir='+str(slot),'gcm_run.j'],cwd=slot))
            entry.update(phase='running',job_ids=[jid])
            self.save(state)
            print(f'{eid}: submitted GEOS {jid}',flush=True)
        except Exception as exc:
            entry.update(phase='blocked',reason=str(exc))
            self.save(state)
            print(f'{eid}: blocked: {exc}',flush=True)

    def monthly_progress(self,slot):
        inv = monthly_inventory(slot,self.config['collection'])
        return {
            'available_months':[m for m in self.months if m in inv],
            'missing_months':[m for m in self.months if m not in inv],
            'duplicate_months':[m for m in self.months if len(inv.get(m,[]))>1],
        }

    def advance(self,execute):
        state = self.state()
        jobs = queue()
        histories = {}
        for eid,entry in state['experiments'].items():
            phase = entry['phase']
            if phase in TERMINAL:
                continue
            slot = self.root/entry['slot']
            output = self.results/eid
            if phase in MODEL_PHASES:
                progress = self.monthly_progress(slot)
                batch = next(b for b in state['batches'] if eid in b['experiments'])
                if batch['created'] not in histories:
                    histories[batch['created']] = campaign_jobs(batch['created'])
                history = slot_jobs(slot,histories[batch['created']])
                active = slot_jobs(slot,jobs)
                tracked = set(entry['job_ids'])
                active_ids = {x['id'] for x in active} | ({x['id'] for x in jobs} & tracked)
                ids = tracked | {x['id'] for x in history} | active_ids
                states = job_states(ids)
                done, reason = self.complete_model(slot)
                try:
                    final = restart_stamp(slot/'cap_restart') == self.final_date
                except (ValueError,OSError):
                    final = False
                now = time.time()
                old_idle = entry.get('idle_since')
                idle = None if active_ids else (old_idle if old_idle is not None else now)
                phase = 'running' if not final else 'postprocessing'
                if not active_ids:
                    phase = 'waiting_for_output' if final else 'waiting_for_resubmission'
                if execute:
                    entry.update(phase=phase,progress=progress,job_ids=sorted(ids),
                                 idle_since=idle,accounting=states,reason=reason)
                    self.save(state)
                count = len(progress['available_months'])
                if active_ids:
                    print(f'{eid}: {phase} ({count}/{len(self.months)} archived months; {len(active_ids)} active jobs)')
                    continue
                if now-idle<self.config['idle_grace_seconds']:
                    print(f'{eid}: {phase}; settling')
                    continue
                if set(states)!=ids or any(v[0] in ACTIVE_STATES for v in states.values()):
                    print(f'{eid}: {phase}; waiting for Slurm accounting')
                    continue
                failed = {k:v for k,v in states.items() if v!=('COMPLETED','0:0')}
                if failed or progress['duplicate_months']:
                    reason = 'Slurm job failure: '+str(failed) if failed else 'duplicate monthly output'
                    if execute:
                        entry.update(phase='blocked',reason=reason)
                        self.save(state)
                    print(f'{eid}: blocked: {reason}')
                    continue
                if not done:
                    # A queue gap or delayed archive is not evidence of failure.
                    print(f'{eid}: {phase}; {reason} (all known jobs successful; review if stalled)')
                    continue
                if not execute:
                    print(f'{eid}: ready for verification (dry run)')
                    continue
                if slot_jobs(slot,queue()):
                    print(f'{eid}: new slot job detected; wait')
                    entry['idle_since']=None
                    self.save(state)
                    continue
                if output.exists():
                    entry.update(phase='blocked',reason='Unexpected result directory; not resubmitting')
                    self.save(state)
                    continue
                entry.update(phase='verification_submitting',reason='model and postprocessing complete')
                self.save(state)
                try:
                    if digest(self.baseline/'observations.json')!=digest(self.obs):
                        raise RuntimeError('Observation configuration changed since baseline')
                    if digest(slot/'AGCM.rc')!=digest(self.state_dir/eid/'AGCM.rc'):
                        raise RuntimeError('Slot configuration changed during run')
                    print(command(self.verify_command(slot,output),cwd=self.scripts,env=self.env),end='')
                    entry['phase']='verifying'
                except Exception as exc:
                    entry.update(phase='blocked',reason=str(exc))
                self.save(state)
            elif phase=='planned':
                if execute:
                    self.start_model(state,eid)
                else:
                    print(f'{eid}: pending first submission (dry run)')
            elif phase=='verifying':
                status, reason = self.verifier_status(output,jobs)
                print(f'{eid}: {status}: {reason}')
                if execute and status=='complete':
                    try:
                        result = evaluate(self.config,self.baseline,output)
                        atomic_json(output/'score.json',result)
                        atomic_json(output/'logs'/'model_jobs.json',{'job_ids':entry['job_ids'],'slot':entry['slot']})
                        for jid in entry['job_ids']:
                            if not str(jid).isdigit():
                                continue
                            for log in (slot/f'gcm_run.o{jid}',slot/f'gcm_run.e{jid}',slot/f'slurm-{jid}.out'):
                                target = output/'logs'/log.name
                                if log.is_file() and not log.is_symlink() and not target.exists():
                                    shutil.move(str(log),str(target))
                        for name in ('proposal.json','reset.log'):
                            shutil.copy2(self.state_dir/eid/name,output/'logs'/name)
                        entry.update(phase='complete',score=result['score'])
                    except Exception as exc:
                        entry.update(phase='blocked',reason='Scoring/archive: '+str(exc))
                    self.save(state)
                elif execute and status=='blocked':
                    entry.update(phase='blocked',reason=reason)
                    self.save(state)
            else:
                print(f'{eid}: {phase}: uncertain or unstarted operation; manual reconciliation required')
        return state

    def recover(self,execute):
        state = self.state()
        for eid,entry in state['experiments'].items():
            if entry['phase']!='blocked' or not entry.get('reason','').startswith(
                    ('missing monthly output','final cap_restart date not reached','Cannot read final cap_restart')):
                continue
            slot = self.root/entry['slot']
            evidence = self.state_dir/eid
            if slot not in self.slots or not entry.get('job_ids') or (self.results/eid).exists():
                print(f'{eid}: recovery refused: unexpected slot, jobs or result directory')
                continue
            if any(not (evidence/name).is_file() or digest(slot/name)!=digest(evidence/name)
                   for name in ('AGCM.rc','CAP.rc','HISTORY.rc')):
                print(f'{eid}: recovery refused: slot configuration differs from archived configuration')
                continue
            states = job_states(entry['job_ids'])
            if set(states)!=set(entry['job_ids']) or any(
                    v!=('COMPLETED','0:0') and v[0] not in ACTIVE_STATES for v in states.values()):
                print(f'{eid}: recovery refused: unsuccessful or missing accounting')
                continue
            print(f'{eid}: recover monitoring only; {self.complete_model(slot)[1]}')
            if execute:
                entry.update(phase='running',idle_since=None,progress=self.monthly_progress(slot),
                             recovery_reason=entry['reason'],reason='recovered for revalidation')
                self.save(state)

    def progress_snapshot(self):
        state = self.state()
        jobs = queue()
        status, reason = self.verifier_status(self.baseline,jobs) if self.baseline.exists() else ('pending','not submitted')
        rows = [dict(experiment='EXP001',slot=self.baseline_source.name,phase=status,
                     reason=reason,progress=self.monthly_progress(self.baseline_source),job_ids=[])]
        if status=='complete':
            try:
                rows[0]['score_data']=evaluate(self.config,self.baseline,self.baseline)
            except (ValueError,OSError,KeyError) as exc:
                rows[0].update(phase='blocked',reason=str(exc))
        for eid,e in sorted(state['experiments'].items()):
            row = dict(e,experiment=eid)
            if e['phase'] in MODEL_PHASES or (e['phase']=='blocked' and e.get('reason','').startswith(('missing monthly output','final cap_restart date not reached','Cannot read final cap_restart'))):
                row['progress']=self.monthly_progress(self.root/e['slot'])
                row['active_jobs']=[j for j in slot_jobs(self.root/e['slot'],jobs)]
            elif e['phase']=='complete':
                try:
                    row['score_data']=read_json(self.results/eid/'score.json')
                except (ValueError,OSError) as exc:
                    row['reason']='Score unavailable: '+str(exc)
            rows.append(row)
        return dict(updated=dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds'),
                    months=self.months,groups=list(self.config['groups']),
                    batches=len(state['batches']),max_batches=self.batch_limit(state),experiments=rows)

    def report(self,publish=False,internal=False):
        raw = self.progress_snapshot()
        snapshot = raw if internal and not publish else public_snapshot(raw)
        print(f"Campaign: {snapshot['batches']}/{snapshot['max_batches']} authorized batches used")
        for row in snapshot['experiments']:
            progress = row.get('progress',{})
            count = len(progress.get('available_months',[]))
            score_data = row.get('score_data',{})
            score = score_data.get('score')
            improvement = score_data.get('improvement_pct')
            detail = (f' score={score:.4f}' if score is not None else '')
            if improvement is not None:
                detail += f' improvement={improvement:+.1f}%'
            print(f"{row['experiment']}"+(f" {row['slot']}" if internal and not publish else "")
                  + f" {row['phase']} {count}/{len(self.months)} months"
                  + (' jobs='+','.join(row['job_ids']) if row.get('job_ids') else '')
                  + detail + (' '+row['reason'] if row.get('reason') else ''))
            if row['phase']=='blocked' and progress.get('missing_months'):
                print('  Missing months: '+','.join(progress['missing_months']))
        if publish:
            write_dashboard(raw,self.results/'dashboard')
            print('Dashboard updated')
        return snapshot

    def publish_progress(self):
        try:
            self.report(publish=True)
        except Exception:
            print('WARNING: Dashboard update failed; check internal status and local files',file=sys.stderr)

    def rank(self):
        base = evaluate(self.config,self.baseline,self.baseline)
        rows = [{'experiment':'EXP001','score':base['score'],'groups':base['groups']}]
        for eid,e in self.state()['experiments'].items():
            if e['phase']=='complete':
                result = evaluate(self.config,self.baseline,self.results/eid)
                rows.append(dict(experiment=eid,score=result['score'],improvement_pct=result['improvement_pct'],groups=result['groups']))
        rows.sort(key=lambda x:x['score'])
        atomic_json(self.state_dir/'leaderboard.json',rows)
        for r in rows:
            print(f"{r['experiment']}: {r['score']:.4f}")


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--config',default=str(HERE/'config.json'))
    sub=p.add_subparsers(dest='action',required=True)
    sub.add_parser('preflight')
    status_parser = sub.add_parser('status')
    status_parser.add_argument('--internal',action='store_true',help='Show private scheduler and diagnostic details')
    sub.add_parser('report')
    sub.add_parser('rank')
    for action in ('baseline','submit','advance','watch','recover','extend'):
        q=sub.add_parser(action)
        q.add_argument('--execute',action='store_true',help='Permit scheduler and filesystem side effects')
        if action=='submit':
            q.add_argument('batch')
        elif action=='extend':
            q.add_argument('--batches',type=int,required=True,help='Additional five-experiment batches')
    a=p.parse_args()
    try:
        ctl=Controller(read_json(a.config))
        if a.action=='preflight':
            ctl.preflight()
        elif a.action=='status':
            ctl.report(internal=a.internal)
        elif a.action=='report':
            with ctl.locked():
                ctl.report(publish=True)
        elif a.action=='rank':
            with ctl.locked():
                ctl.rank()
        elif a.action=='baseline':
            with ctl.locked():
                ctl.baseline_submit(a.execute)
                if a.execute:
                    ctl.publish_progress()
        elif a.action=='submit':
            with ctl.locked():
                ctl.submit(a.batch,a.execute)
                if a.execute:
                    ctl.publish_progress()
        elif a.action=='extend':
            with ctl.locked():
                ctl.extend(a.batches,a.execute)
                if a.execute:
                    ctl.publish_progress()
        elif a.action=='recover':
            with ctl.locked():
                ctl.recover(a.execute)
                if a.execute:
                    ctl.publish_progress()
        elif a.action=='advance':
            with ctl.locked():
                ctl.advance(a.execute)
                if a.execute:
                    ctl.publish_progress()
        elif a.action=='watch':
            if not a.execute:
                p.error('watch needs --execute; use advance for dry run')
            while True:
                with ctl.locked():
                    state=ctl.advance(True)
                    ctl.publish_progress()
                if all(e['phase'] in TERMINAL or e['phase'] not in MODEL_PHASES | {'planned','verifying'} for e in state['experiments'].values()):
                    break
                time.sleep(ctl.config['poll_seconds'])
    except (ValueError,RuntimeError,OSError,subprocess.CalledProcessError) as exc:
        if a.action=='report' or (a.action=='status' and not a.internal):
            print('ERROR: Report unavailable; use status --internal for private diagnostics',file=sys.stderr)
            return 1
        print(f'ERROR: {exc}',file=sys.stderr)
        if isinstance(exc,subprocess.CalledProcessError) and exc.stderr:
            print(exc.stderr,file=sys.stderr)
        return 1
    return 0


if __name__=='__main__':
    sys.exit(main())




