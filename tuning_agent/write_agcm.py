#!/usr/bin/env python3
"""Apply one approved physical-value parameter vector to an immutable AGCM template."""

import argparse
import json
import math
import re
from pathlib import Path


MARKER = 'CLDMICR_OPTION'
PROTECTED = {'MGVERSION', 'CCNPARAM', 'INPARAM', 'IMMERSIONPARAM',
             'CLDMICR_OPTION', 'PDFSHAPE', 'WBF_MODE', 'FDROP_SOOT'}
SENTINELS = {'AUT_SCALE', 'TS_AUTO_ICE', 'TURNRHCRIT_UP', 'NPRE_FRAC'}
RESOURCE = re.compile(r'^([ \t]*)([A-Za-z_][A-Za-z0-9_]*)([ \t]*:[ \t]*)([^\r\n#!]*)([^\r\n]*)(\r?\n)?$')


def write_agcm(template, registry, values, output):
    """Write selected coefficients only; reject all unknown or non-candidate keys."""
    template, output = Path(template), Path(output)
    if template.resolve() == output.resolve():
        raise ValueError('Output must differ from the immutable template')
    candidates = registry['parameters']
    if not isinstance(values, dict) or not values:
        raise ValueError('Expected a nonempty JSON object of physical parameter values')
    if len({k.upper() for k in values}) != len(values):
        raise ValueError('Duplicate parameter names')
    lookup = {k.upper(): k for k in candidates}
    selected = {}
    for key, value in values.items():
        upper = key.upper()
        canonical = lookup.get(upper)
        if (canonical is None or upper in PROTECTED or upper.endswith('_OPTION')
                or upper.startswith(('USE_', 'DO_', 'DEBUG_'))
                or upper in {k.upper() for k in registry.get('excluded_parameters', {})}):
            raise ValueError(f'Parameter is not authorized for tuning: {key}')
        spec = candidates[canonical]
        if spec['status'] != 'candidate' or spec['type'] != 'real':
            raise ValueError(f'Parameter is not a continuous candidate: {key}')
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError(f'Expected a finite physical value for {key}')
        if not spec['min'] <= value <= spec['max']:
            raise ValueError(f'{key}={value} outside [{spec["min"]}, {spec["max"]}]')
        selected[canonical.upper()] = (canonical, float(value))

    with template.open(newline='') as handle:
        lines = handle.readlines()
    found = set()
    reference_values = {}
    marker_index = None
    for i, line in enumerate(lines):
        match = RESOURCE.fullmatch(line)
        if not match:
            continue
        indent, key, separator, old, comment, newline = match.groups()
        upper = key.upper()
        if upper in lookup:
            try:
                reference_values[upper] = float(old.strip().lower().replace('d', 'e'))
            except ValueError:
                if upper in selected:
                    raise ValueError(f'Cannot resolve original numeric value of {key}')
        if upper == MARKER:
            if marker_index is not None:
                raise ValueError(f'Duplicate insertion marker: {MARKER}')
            marker_index = i
        if upper not in selected:
            continue
        if upper in found:
            raise ValueError(f'Duplicate active resource: {key}')
        found.add(upper)
        trailing = old[len(old.rstrip()):] if comment else ''
        lines[i] = f'{indent}{key}{separator}{selected[upper][1]:.12g}{trailing}{comment}{newline or ""}'

    def reference(key):
        value = reference_values.get(key, candidates.get(lookup.get(key), {}).get('default'))
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError(f'Cannot resolve reference value for {key}')
        return value

    def effective(key):
        return selected[key][1] if key in selected else reference(key)

    # Preserve formulation-defining sentinel branches.
    for key in SENTINELS & selected.keys():
        original, proposed = reference(key), effective(key)
        if key == 'AUT_SCALE':
            changed_regime = (original < 0) != (proposed < 0)
        elif key == 'NPRE_FRAC':
            changed_regime = (original < 0) != (proposed < 0)
        else:
            changed_regime = (original <= 0) != (proposed <= 0)
        if changed_regime:
            raise ValueError(f'{key}: cannot cross a formulation sentinel ({original} -> {proposed})')

    for low, high in [('MIN_RI', 'MAX_RI'), ('MIN_RL', 'MAX_RL'), ('MIN_EXP', 'MAX_EXP')]:
        if {low, high} & selected.keys() and effective(low) > effective(high):
            raise ValueError(f'{low} must not exceed {high}')
    if {'TURNRHCRIT_UP', 'TURNRHCRIT'} & selected.keys():
        upper, lower = effective('TURNRHCRIT_UP'), effective('TURNRHCRIT')
        if not (upper == -1 or 0 < upper < lower):
            raise ValueError('TURNRHCRIT_UP must be -1 or between zero and TURNRHCRIT')

    missing = [v for k, v in selected.items() if k not in found]
    if missing:
        if marker_index is None:
            raise ValueError(f'Insertion marker {MARKER} not found')
        newline = '\r\n' if lines[marker_index].endswith('\r\n') else '\n'
        if not lines[marker_index].endswith(('\n', '\r')):
            lines[marker_index] += newline
        lines[marker_index+1:marker_index+1] = [
            f'{key}: {value:.12g}{newline}' for key, value in missing
        ]

    # Stage first; do not truncate the existing configuration on failure.
    import os
    import tempfile
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w', newline='', dir=output.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            handle.writelines(lines)
            handle.flush()
            os.fsync(handle.fileno())
        except Exception:
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.chmod(template.stat().st_mode & 0o777)
        os.replace(temporary, output)
    finally:
        temporary.unlink(missing_ok=True)
    return sorted(v[0] for v in selected.values())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--template', required=True)
    parser.add_argument('--registry', required=True)
    parser.add_argument('--values', required=True, help='JSON object of physical parameter values')
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    registry = json.loads(Path(args.registry).read_text())
    values = json.loads(Path(args.values).read_text())
    try:
        changed = write_agcm(args.template, registry, values, args.output)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print('Wrote ' + args.output + ': ' + ', '.join(changed))


if __name__ == '__main__':
    main()
