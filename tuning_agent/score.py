"""Area-weighted global bias and centered spatial RMSE, relative to a fixed baseline."""
import argparse
import json
import math
from pathlib import Path


def read_results(path, season):
    file = Path(path) / f'summary_{season}.json'
    data = json.loads(file.read_text())
    result = {}
    for row in data['results']:
        tag = row['task']
        if tag in result:
            raise ValueError(f'Duplicate task in {file}: {tag}')
        result[tag] = row
    return result


def metric(row):
    if row.get('state') != 'ok' or not row.get('metrics'):
        raise ValueError('Missing successful map metrics: ' + row['task'])
    m = row['metrics']
    bias, rmse = float(m['bias']), float(m['rmse'])
    if not math.isfinite(bias) or not math.isfinite(rmse) or rmse < 0 or abs(bias) > rmse + 1e-10:
        raise ValueError('Invalid metrics: ' + row['task'])
    return bias, rmse, math.sqrt(max(0., rmse**2-bias**2)), int(m['valid_cells'])


def evaluate(config, baseline, candidate):
    """Do not renormalize away missing fields, seasons or changing reference periods."""
    groups = config['groups']
    seasons = config['season_weights']
    wb, ws = config['bias_weight'], config['spatial_weight']
    if not math.isclose(wb+ws, 1.) or min(wb, ws) < 0:
        raise ValueError('Bias and spatial weights must sum to one')
    if not math.isclose(sum(seasons.values()), 1.) or min(seasons.values()) < 0:
        raise ValueError('Season weights must sum to one')
    if not math.isclose(sum(g['weight'] for g in groups.values()), 100.) or any(g['weight'] <= 0 for g in groups.values()):
        raise ValueError('Group weights must sum to 100')
    bmaps = {s:read_results(baseline,s) for s in seasons}
    cmaps = {s:read_results(candidate,s) for s in seasons}
    group_scores, baseline_scores, details = {}, {}, []
    for name, group in groups.items():
        vals, bases = [], []
        if group['floor'] <= 0 or not group['pairs']:
            raise ValueError(f'Invalid group: {name}')
        for var, obs in group['pairs'].items():
            tag = f"{config['collection']}_{var}_map_vs_{obs}"
            val, base = 0., 0.
            for season, weight in seasons.items():
                b, c = bmaps[season].get(tag), cmaps[season].get(tag)
                if b is None or c is None:
                    raise ValueError(f'Missing {season} {tag}')
                bb, br, bc, bn = metric(b)
                cb, cr, cc, cn = metric(c)
                for key in ('months','reference_period','climatology'):
                    if b.get(key) != c.get(key):
                        raise ValueError(f'Different {key}: {season} {tag}')
                if bn <= 0 or cn < bn*config['minimum_coverage_ratio']:
                    raise ValueError(f'Insufficient common-valid coverage: {season} {tag} ({cn}/{bn})')
                denom = max(wb*abs(bb)+ws*bc, group['floor'])
                v = (wb*abs(cb)+ws*cc)/denom
                bval = (wb*abs(bb)+ws*bc)/denom
                val += weight*v
                base += weight*bval
                details.append(dict(group=name,variable=var,obs=obs,season=season,
                                    score=v,baseline_score=bval,bias=cb,rmse=cr,centered_rmse=cc,
                                    baseline_bias=bb,baseline_rmse=br,valid_cells=cn,
                                    baseline_valid_cells=bn,model_mean=c['metrics'].get('model_mean'),
                                    reference_mean=c['metrics'].get('reference_mean')))
            vals.append(val)
            bases.append(base)
        group_scores[name] = sum(vals)/len(vals)
        baseline_scores[name] = sum(bases)/len(bases)
    total = sum(groups[g]['weight']*v for g,v in group_scores.items())/100
    base = sum(groups[g]['weight']*v for g,v in baseline_scores.items())/100
    return dict(score=total,baseline_score=base,improvement_pct=100*(base-total)/base if base else None,
                groups=group_scores,baseline_groups=baseline_scores,details=details)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--config',default=str(Path(__file__).with_name('config.json')))
    p.add_argument('--baseline',required=True)
    p.add_argument('--candidate',required=True)
    a=p.parse_args()
    print(json.dumps(evaluate(json.loads(Path(a.config).read_text()),a.baseline,a.candidate),indent=2,allow_nan=False))


if __name__=='__main__':
    main()
