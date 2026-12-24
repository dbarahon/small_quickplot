"""Submit annual/seasonal verification for one completed tuning experiment."""
import argparse
import datetime as dt
import fcntl
import getpass
import json
import os
import re
from pathlib import Path
import shlex
import shutil
import subprocess
from tuning_selection import comparison_selection

# Edit these defaults, then run: tcsh launch_tuning.csh
# Paths are relative to the working directory; command-line options override them.
SETTINGS = {
    'experiment': '../your_experiment',
    'collection': 'geosgcm_surf',
    'begdate': 'auto',
    'enddate': 'auto',
    'output': '../results/EXP001',
    'observations': 'tuning_observations.json',
    'control': None,
    'levels': '850',
}

SEASONS = {
    'ANN': set(range(1, 13)), 'DJF': {12, 1, 2},
    'MAM': {3, 4, 5}, 'JJA': {6, 7, 8}, 'SON': {9, 10, 11}
}



def date(s):
    if len(s) != 6 or not s.isdigit():
        raise argparse.ArgumentTypeError('Use YYYYMM')
    try:
        return dt.datetime.strptime(s, '%Y%m')
    except ValueError as exc:
        raise argparse.ArgumentTypeError('Use YYYYMM') from exc


def monthly_dates(source, collection):
    """Find monthly NetCDF files in the selected collection."""
    pattern = re.compile(r'\.monthly\.(\d{6})\.nc4?$')
    dates = set()
    for path in (source/collection).rglob('*'):
        match = pattern.search(path.name)
        if match and path.is_file():
            dates.add(date(match.group(1)))
    return sorted(dates)


def resolve_dates(source, collection, begdate, enddate):
    available = monthly_dates(source, collection)
    if not available and 'auto' in (begdate, enddate):
        raise ValueError(f'No monthly NetCDF files in {source/collection}')
    begin = available[0] if begdate == 'auto' else date(begdate)
    end = available[-1] if enddate == 'auto' else date(enddate)
    if end < begin:
        raise ValueError('End date must not precede start date')
    if available:
        expected = []
        month = begin
        while month <= end:
            expected.append(month)
            month = dt.datetime(month.year + (month.month == 12), month.month % 12 + 1, 1)
        missing = set(expected) - set(available)
        if missing:
            raise ValueError('Missing monthly files: ' + ', '.join(
                m.strftime('%Y%m') for m in sorted(missing)))
    return begin, end



TERMINAL_STATES = {'COMPLETED','FAILED','CANCELLED','TIMEOUT','NODE_FAIL','OUT_OF_MEMORY',
                   'PREEMPTED','BOOT_FAIL','DEADLINE','REVOKED','SPECIAL_EXIT'}


def refresh_preflight(output, source, collection, begin, end):
    """Require matching model configuration and terminal old verification jobs."""
    if not (output/'AGCM.rc').is_file() or not (source/'AGCM.rc').is_file():
        raise ValueError('Refresh requires archived and source AGCM.rc')
    if (output/'AGCM.rc').read_bytes()!=(source/'AGCM.rc').read_bytes():
        raise ValueError('Source AGCM.rc differs from archived experiment')
    for name in ('CAP.rc','HISTORY.rc'):
        if (output/name).is_file() and (output/name).read_bytes()!=(source/name).read_bytes():
            raise ValueError(f'Source {name} differs from archived experiment')
    if not (output/'logs').is_dir() or not (output/'plots').is_dir():
        raise ValueError('Refresh requires an existing tuning result layout')
    ledger = output/'logs'/'job_ids.tsv'
    if not ledger.is_file():
        raise ValueError('Prior verification job ledger missing; inspect Slurm before refreshing')
    lines = ledger.read_text().splitlines()
    ids = []
    for line in lines[1:]:
        season, sep, jid = line.partition('\t')
        jid = jid.split(';',1)[0]
        if not sep or season not in SEASONS or not jid.isdigit():
            raise ValueError('Malformed prior verification job ledger')
        ids.append(jid)
    if not ids or len(ids)!=len(set(ids)):
        raise ValueError('Cannot establish prior verification jobs')
    active = subprocess.run(['squeue','--noheader','--user',getpass.getuser(),'--format=%i'],
                            check=True,capture_output=True,text=True).stdout.split()
    if set(ids)&set(active):
        raise ValueError('Prior verification jobs are still active')
    states = subprocess.run(['sacct','-X','-n','-P','-j',','.join(ids),'--format=JobIDRaw,State'],
                            check=True,capture_output=True,text=True).stdout
    terminal = {}
    for line in states.splitlines():
        parts = line.split('|')
        if len(parts)>=2 and parts[0] in ids and parts[1].strip():
            terminal[parts[0]] = parts[1].split()[0].rstrip('+')
    if set(terminal)!=set(ids) or any(v not in TERMINAL_STATES for v in terminal.values()):
        raise ValueError('Prior job termination not confirmed by Slurm accounting')
    plans = list(output.glob('plan_*.json'))
    if not plans:
        raise ValueError('Prior verification plan missing; inspect existing results')
    for plan in plans:
        opts = json.loads(plan.read_text())['options']
        if (Path(opts['source']).resolve()!=source or opts['collections']!=[collection]
                or opts['begdate']!=begin or opts['enddate']!=end):
            raise ValueError(f'Refresh source, collection or dates differ from {plan.name}')


def prepare_refresh(output, collection, seasons):
    """Archive lightweight metadata once; replace only matching verification products."""
    files = [output/'logs'/'job_ids.tsv',output/'observations.json',output/'score.json']
    for season in seasons:
        files.extend([output/f'plan_{season}.json',output/f'summary_{season}.json'])
    archive = {str(p.relative_to(output)):p.read_text() for p in files if p.is_file()}
    archive_path = output/'logs'/'previous_verification.json'
    temp = archive_path.with_suffix('.tmp')
    temp.write_text(json.dumps(archive,indent=2))
    os.replace(temp,archive_path)
    for season in seasons:
        (output/f'plan_{season}.json').unlink(missing_ok=True)
        (output/f'summary_{season}.json').unlink(missing_ok=True)
        for plot in (output/'plots').glob(f'{collection}_*_{season}.png'):
            plot.unlink()
    (output/'logs'/'job_ids.tsv').unlink()
    (output/'score.json').unlink(missing_ok=True)
    # The archived AGCM/CAP/HISTORY snapshots remain immutable.


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    # Retain the original positional interface for existing callers.
    parser.add_argument('legacy', nargs='*', metavar='ARG')
    for key in SETTINGS:
        parser.add_argument('--'+key, help=f'Override SETTINGS[{key!r}]')
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--refresh', action='store_true', help='Reverify an existing experiment in place after validating previous jobs')
    parsed = parser.parse_args(argv)
    settings = SETTINGS.copy()
    if parsed.legacy:
        if len(parsed.legacy) not in (5, 6):
            parser.error('Use five or six legacy positional arguments, or named options')
        settings.update(zip(
            ('experiment', 'begdate', 'enddate', 'output', 'observations', 'control'),
            parsed.legacy))
    settings.update({key: getattr(parsed, key) for key in SETTINGS
                     if getattr(parsed, key) is not None})
    args = argparse.Namespace(**settings, dry_run=parsed.dry_run)
    for key in ('experiment', 'output', 'observations', 'control'):
        if getattr(args, key):
            setattr(args, key, Path(getattr(args, key)))

    root = Path(__file__).resolve().parent
    source = args.experiment.resolve()
    output = args.output.resolve()
    if not (source/'HISTORY.rc').is_file():
        parser.error('Missing experiment HISTORY.rc')
    if source == output or source in output.parents:
        parser.error('Output must be outside the resettable slot')
    if output.exists() and not parsed.refresh:
        parser.error('Output already exists; use a new experiment ID or --refresh')
    if parsed.refresh and not output.is_dir():
        parser.error('--refresh requires an existing tuning results directory')
    try:
        args.begdate, args.enddate = resolve_dates(
            source, args.collection, args.begdate, args.enddate)
    except (ValueError, argparse.ArgumentTypeError) as exc:
        parser.error(str(exc))
    geosutil = os.environ.get('GEOSUTIL')
    if not geosutil:
        parser.error('Set GEOSUTIL')
    geosutil = str(Path(geosutil).resolve())
    config = json.loads(args.observations.read_text())
    try:
        selection = comparison_selection(config)
    except ValueError as exc:
        parser.error(str(exc))
    required = {'MODIS_REFF', 'IIR_IWP'} & {n for refs in selection.values() for n in refs}
    missing = required - set(config.get('verification', {}))
    if missing:
        parser.error('Observation config must define ' + ', '.join(sorted(missing)))
    control = args.control.resolve() if args.control else None
    if control is not None and not (control/'HISTORY.rc').is_file():
        parser.error('Missing control HISTORY.rc')
    begin = args.begdate.strftime('%Y%m')
    end = args.enddate.strftime('%Y%m')
    months = set()
    for n in range((args.enddate.year-args.begdate.year)*12 +
                   args.enddate.month-args.begdate.month+1):
        months.add((args.begdate.month-1+n)%12+1)
    verify_root = os.environ.get(
        'GEOS_VERIFICATION_ROOT',
        '/discover/nobackup/projects/gmao/share/gmao_ops/verification'
    )
    # The final --output overrides the worker's slot-local default.
    commands = {}
    for season, seasonal_months in SEASONS.items():
        if not months & seasonal_months:
            continue
        cmd = [
            'sbatch', '--parsable', '--job-name=verify_'+season,
            '--output='+str(output/'logs'/('slurm_'+season+'_%j.out')), 'gcm_python.j',
            str(source), args.collection, season, begin, end, args.levels,
            '--geosutil', geosutil, '--verification-root', verify_root,
            '--tuning', '--config', str(output/'observations.json'),
            '--verification-period', 'SRB:198307:200506', '--verification-climatology', 'SRB',
            '--output', str(output),
        ]
        if control is not None:
            cmd.extend(['--compare', str(control)])
        commands[season] = cmd
    print(f'{source.name}: {args.collection}, {begin}-{end}, '
          f'{(args.enddate.year-args.begdate.year)*12 + args.enddate.month-args.begdate.month+1} months')
    if parsed.refresh:
        try:
            refresh_preflight(output,source,args.collection,begin,end)
        except (ValueError,OSError,subprocess.CalledProcessError) as exc:
            parser.error(str(exc))
    if args.dry_run:
        for season, cmd in commands.items():
            print(season, shlex.join(cmd))
        return 0

    if not parsed.refresh:
        output.mkdir(parents=True, exist_ok=False)
        (output/'plots').mkdir()
        (output/'logs').mkdir()
    with (output/'logs'/'submission.lock').open('a') as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            parser.error('Another verification submission is in progress')
        if parsed.refresh:
            try:
                refresh_preflight(output,source,args.collection,begin,end)
                prepare_refresh(output,args.collection,commands)
            except (ValueError,OSError,subprocess.CalledProcessError) as exc:
                parser.error(str(exc))
        if args.observations.resolve()!=(output/'observations.json').resolve():
            shutil.copy2(args.observations, output/'observations.json')
        if not parsed.refresh:
            for name in ('HISTORY.rc', 'AGCM.rc', 'CAP.rc'):
                if (source/name).is_file():
                    shutil.copy2(source/name, output/name)
        return submit_commands(commands,output,root)


def submit_commands(commands,output,root):
    with (output/'logs'/'job_ids.tsv').open('x') as ledger:
        ledger.write('season\tjob_id\n')
        ledger.flush()
        for season, cmd in commands.items():
            try:
                result = subprocess.run(cmd, cwd=root, check=True, capture_output=True, text=True)
                job_id = result.stdout.strip()
                if not job_id or not job_id.split(';', 1)[0].isdigit():
                    raise RuntimeError('Unexpected sbatch result: '+job_id)
            except (subprocess.CalledProcessError, OSError, RuntimeError) as exc:
                print(f'{season}: submission failed: {exc}')
                if getattr(exc, 'stderr', None):
                    print(exc.stderr)
                print(f'Consult {output}/logs/job_ids.tsv and Slurm before retrying.')
                return 1
            ledger.write(f'{season}\t{job_id}\n')
            ledger.flush()
            os.fsync(ledger.fileno())
            print(f'{season} {job_id}', flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

