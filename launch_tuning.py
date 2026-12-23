"""Submit annual/seasonal verification for one completed tuning experiment."""
import argparse
import datetime as dt
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess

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


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('experiment', type=Path)
    parser.add_argument('begdate', type=date)
    parser.add_argument('enddate', type=date)
    parser.add_argument('output', type=Path)
    parser.add_argument('observations', type=Path)
    parser.add_argument('control', type=Path, nargs='?')
    parser.add_argument('--collection', default='geosgcm_surf', help='Single HISTORY collection')
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args(argv)

    root = Path(__file__).resolve().parent
    source = args.experiment.resolve()
    output = args.output.resolve()
    if not (source/'HISTORY.rc').is_file():
        parser.error('Missing experiment HISTORY.rc')
    if source == output or source in output.parents:
        parser.error('Output must be outside the resettable slot')
    if output.exists():
        parser.error('Output already exists; use a new experiment ID')
    if args.enddate < args.begdate:
        parser.error('End date must not precede start date')
    geosutil = os.environ.get('GEOSUTIL')
    if not geosutil:
        parser.error('Set GEOSUTIL')
    geosutil = str(Path(geosutil).resolve())
    config = json.loads(args.observations.read_text())
    if not {'MODIS_REFF', 'IIR_IWP'} <= set(config.get('verification', {})):
        parser.error('Observation config must define MODIS_REFF and IIR_IWP')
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
            '--output='+str(output/'slurm_%j.out'), 'gcm_python.j',
            str(source), args.collection, season, begin, end, '850,500,250',
            '--geosutil', geosutil, '--verification-root', verify_root,
            '--special-plots', '--config', str(output/'observations.json'),
            '--verification-period', 'SRB:198307:200506', '--verification-climatology', 'SRB',
            '--output', str(output/season),
        ]
        if control is not None:
            cmd.extend(['--compare', str(control)])
        commands[season] = cmd
    if args.dry_run:
        for season, cmd in commands.items():
            print(season, shlex.join(cmd))
        return 0

    output.mkdir(parents=True, exist_ok=False)
    shutil.copy2(args.observations, output/'observations.json')
    for name in ('HISTORY.rc', 'AGCM.rc', 'CAP.rc'):
        if (source/name).is_file():
            shutil.copy2(source/name, output/name)
    with (output/'job_ids.tsv').open('x') as ledger:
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
                print(f'Consult {output}/job_ids.tsv and Slurm before retrying.')
                return 1
            ledger.write(f'{season}\t{job_id}\n')
            ledger.flush()
            os.fsync(ledger.fileno())
            print(f'{season} {job_id}', flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
