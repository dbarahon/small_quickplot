"""Fixed-size static campaign dashboard; no web server or FTP credentials required."""
import html
import json
import math
import re
import os
from pathlib import Path
import tempfile


PUBLIC_GROUPS = {
    'toa_radiation','surface_radiation','cloud_fraction','precipitation',
    'iwp','lwp','effective_radius',
}
PUBLIC_PHASES = {
    'pending':'Not started', 'planned':'Planned',
    'preparing':'Preparing experiment', 'submitting':'Submitting experiment',
    'running':'Integration in progress', 'waiting_for_resubmission':'Waiting for next integration segment',
    'postprocessing':'Postprocessing', 'waiting_for_output':'Waiting for monthly output',
    'verification_submitting':'Preparing verification', 'verifying':'Verification in progress',
    'complete':'Complete', 'blocked':'Requires internal review',
}


def public_snapshot(snapshot):
    """Allowlist public fields; never copy raw scheduler or exception data."""
    months = [m for m in snapshot['months'] if isinstance(m,str) and re.fullmatch(r'[0-9]{4}(0[1-9]|1[0-2])',m)]
    groups = [g for g in snapshot['groups'] if g in PUBLIC_GROUPS]
    updated = snapshot.get('updated','')
    if not isinstance(updated,str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}[+]00:00',updated):
        updated = ''
    data = {'updated':updated,'months':months,'groups':groups,'experiments':[]}
    for key in ('batches','max_batches'):
        value = snapshot.get(key)
        if type(value) is not int or value<0:
            raise ValueError('Invalid campaign counts')
        data[key] = value
    for row in snapshot['experiments']:
        eid = row.get('experiment','')
        if not isinstance(eid,str) or not re.fullmatch(r'EXP[0-9]+',eid):
            continue
        phase = row.get('phase')
        if phase not in PUBLIC_PHASES:
            phase = 'blocked'
        progress = row.get('progress',{})
        public = {'experiment':eid,'phase':phase,'reason':PUBLIC_PHASES[phase],
                  'progress':{k:[m for m in months if m in progress.get(k,[])]
                              for k in ('available_months','missing_months','duplicate_months')}}
        score = row.get('score_data',{})
        if phase=='complete' and type(score.get('score')) in (int,float) and math.isfinite(score['score']):
            metrics = {'score':score['score']}
            for key in ('baseline_score','improvement_pct'):
                value = score.get(key)
                if type(value) in (int,float) and math.isfinite(value):
                    metrics[key] = value
            metrics['groups'] = {g:score['groups'][g] for g in groups
                                 if type(score.get('groups',{}).get(g)) in (int,float)
                                 and math.isfinite(score['groups'][g])}
            public['score_data'] = metrics
        data['experiments'].append(public)
    return data


def atomic_write(path, content):
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as f:
        temp = Path(f.name)
        f.write(content)
        os.fchmod(f.fileno(),0o644)
    os.replace(temp, path)


def score_plot(rows, groups, path):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    import numpy as np

    scored = [r for r in rows if r.get('score_data') and r['phase']=='complete']
    if not scored:
        path.unlink(missing_ok=True)
        return False
    fig, (ax, hx) = plt.subplots(2, 1, figsize=(max(8, min(18, len(scored)*.55)), 7),
                                 layout='constrained', gridspec_kw={'height_ratios':[1,1.5]})
    labels = [r['experiment'] for r in scored]
    scores = [r['score_data']['score'] for r in scored]
    base = next((r['score_data'] for r in scored if r['experiment']=='EXP001'), None)
    ax.plot(labels, scores, 'o-', color='#276589', label='Experiment score')
    ax.set_ylabel('Weighted loss (lower is better)')
    ax.tick_params(axis='x', labelrotation=45)
    ax.grid(axis='y', alpha=.25)
    if base:
        ax.axhline(base['score'], linestyle='--', color='#777777', label='EXP001')
        ax.legend(loc='best')
    values = np.array([[r['score_data']['groups'].get(g,np.nan) for r in scored] for g in groups])
    if base:
        values -= np.array([base['groups'].get(g,np.nan) for g in groups])[:,None]
    vmax = max(.01,float(np.nanmax(np.abs(values)))) if np.any(np.isfinite(values)) else 1.
    im = hx.imshow(values, aspect='auto', cmap='RdBu_r', vmin=-vmax, vmax=vmax)
    hx.set_xticks(range(len(labels)),labels,rotation=45,ha='right')
    hx.set_yticks(range(len(groups)),[g.replace('_',' ') for g in groups])
    fig.colorbar(im,ax=hx,label='Group loss difference vs EXP001' if base else 'Group loss')
    with tempfile.NamedTemporaryFile(dir=path.parent,suffix='.png',delete=False) as f:
        temp = Path(f.name)
    try:
        fig.savefig(temp,dpi=120)
        temp.chmod(0o644)
        os.replace(temp,path)
    finally:
        plt.close(fig)
        temp.unlink(missing_ok=True)
    return True


def write_dashboard(snapshot, directory):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    snapshot = public_snapshot(snapshot)
    rows, months = snapshot['experiments'], snapshot['months']
    atomic_write(directory/'progress.json',json.dumps(snapshot,indent=2,allow_nan=False)+'\n')
    esc = lambda value: html.escape(str(value))
    plot = directory/'scores.png'
    notice = ''
    try:
        has_plot = score_plot(rows,snapshot['groups'],plot)
    except Exception:
        plot.unlink(missing_ok=True)
        has_plot = False
        notice = '<p>Score plot unavailable.</p>'
    scored = [r for r in rows if r.get('score_data') and r['phase']=='complete']
    best = min(scored,key=lambda r:r['score_data']['score']) if scored else None
    best_text = (f"Best: {best['experiment']} ({best['score_data']['score']:.4f})"
                 if best else 'No scored experiments yet')
    cells = []
    for r in rows:
        p = r.get('progress',{})
        available = set(p.get('available_months',[]))
        duplicates = set(p.get('duplicate_months',[]))
        failed = r['phase']=='blocked'
        bars = ''.join(f'<span class="month {"bad" if m in duplicates or (failed and m not in available) else "ok" if m in available else "wait"}" title="{esc(m)}">{esc(m[4:])}</span>' for m in months)
        detail = r.get('reason','')
        if failed and p.get('missing_months'):
            detail += '; Missing: '+', '.join(p['missing_months'])
        sd = r.get('score_data',{})
        score = f"{sd['score']:.4f}" if 'score' in sd else '-'
        improvement = sd.get('improvement_pct')
        change = f'{improvement:+.1f}%' if improvement is not None else '-'
        fields = [r['experiment'],r['phase']]
        cells.append('<tr class="'+('failed' if failed else '')+'">'+''.join('<td>'+esc(v)+'</td>' for v in fields)
                     +f'<td>{len(available)}/{len(months)}<div class="months">{bars}</div></td>'
                     +f'<td>{score}</td><td>{change}</td><td>{esc(detail)}</td></tr>')
    document = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="refresh" content="120"><title>GEOS tuning progress</title>
<style>
body{{font:15px system-ui,sans-serif;color:#183047;background:#f5f7fa;margin:0;padding:32px}}
main{{max-width:1400px;margin:auto}} h1{{margin-bottom:8px}} .muted{{color:#52677a}}
section{{background:white;border:1px solid #dce3e9;border-radius:10px;padding:20px;margin:20px 0;overflow:auto}}
table{{border-collapse:collapse;width:100%;font-size:13px}} th,td{{text-align:left;padding:10px;border-bottom:1px solid #e0e6ec;vertical-align:top}}
th{{white-space:nowrap}} .failed td{{background:#fff1ef}} .months{{display:flex;gap:2px;margin-top:5px}}
.month{{font-size:10px;padding:3px;border-radius:3px}} .ok{{background:#cce8db;color:#205441}} .wait{{background:#e4e9ed;color:#52677a}} .bad{{background:#f8cec8;color:#8f211a}}
img{{max-width:100%;height:auto}} a{{color:#276589}}
</style></head><body><main><h1>GEOS tuning progress</h1>
<p class="muted">Updated {esc(snapshot['updated'])} | Batch {snapshot['batches']}/{snapshot['max_batches']} | {esc(months[0] if months else '-') } to {esc(months[-1] if months else '-')}</p>
<h2>{esc(best_text)}</h2>
<section><h2>Experiments</h2><table><thead><tr><th>Experiment</th><th>State</th><th>Archived months</th><th>Score</th><th>Improvement</th><th>Details</th></tr></thead>
<tbody>{''.join(cells)}</tbody></table><p class="muted">Green: nonempty monthly file; gray: not yet available; red: missing on failure or duplicate. Files still require successful verification.</p></section>
<section><h2>Score history</h2>{'<img src="scores.png" alt="Total loss and group loss differences">' if has_plot else '<p>Awaiting successful verification.</p>'}{notice}</section>
<p><a href="progress.json">Progress data (JSON)</a></p></main></body></html>"""
    atomic_write(directory/'index.html',document)

