"""Submit annual/seasonal verification for one completed tuning experiment."""
import argparse
import datetime as dt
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


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    # Retain the original positional interface for existing callers.
    parser.add_argument('legacy', nargs='*', metavar='ARG')
    for key in SETTINGS:
        parser.add_argument('--'+key, help=f'Override SETTINGS[{key!r}]')
    parser.add_argument('--dry-run', action='store_true')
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
    if output.exists():
        parser.error('Output already exists; use a new experiment ID')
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
    if args.dry_run:
        for season, cmd in commands.items():
            print(season, shlex.join(cmd))
        return 0

    output.mkdir(parents=True, exist_ok=False)
    (output/'plots').mkdir()
    (output/'logs').mkdir()
    shutil.copy2(args.observations, output/'observations.json')
    for name in ('HISTORY.rc', 'AGCM.rc', 'CAP.rc'):
        if (source/name).is_file():
            shutil.copy2(source/name, output/name)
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
