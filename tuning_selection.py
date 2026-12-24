"""Default tuning comparisons; optional JSON overrides extend or replace individual pairs."""

DEFAULT_COMPARISONS = {
    'precip': ['GPCP'],
    'CLDHI:SOLAR': ['ISCCP'],
    'CLDMD:SOLAR': ['ISCCP'],
    'CLDLO:SOLAR': ['ISCCP'],
    'CLDTT:SOLAR': ['ISCCP'],
    'IWP:MOIST': ['IIR_IWP'],
    'LWP:MOIST': ['MAC-LWP'],
    'OLR:IRRAD': ['CERES_EBAF'],
    'OSR:SOLAR': ['CERES_EBAF'],
    'olrcf': ['CERES_EBAF'],
    'osrcf': ['CERES_EBAF'],
    'RSRS:SOLAR': ['SRB'],
    'SLRSF:SOLAR': ['SRB'],
    'SLRSFC:SOLAR': ['SRB'],
    'MDSCLDSZWTR:SATSIM': ['MODIS_REFF'],
    'MDSCLDSZICE:SATSIM': ['MODIS_REFF'],
}


def comparison_selection(config):
    selection = DEFAULT_COMPARISONS.copy()
    overrides = config.get('tuning_comparisons', {})
    if not isinstance(overrides, dict):
        raise ValueError('tuning_comparisons must map variable names to lists of dataset names')
    for key, names in overrides.items():
        if not isinstance(names, list) or any(not isinstance(n, str) or not n for n in names):
            raise ValueError(f'Invalid tuning_comparisons entry: {key}')
        selection[key] = names
    return {key: names for key, names in selection.items() if names}


def task_label(key):
    return ':'.join(key) if isinstance(key, tuple) else key

