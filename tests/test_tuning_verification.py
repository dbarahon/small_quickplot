import numpy as np
import xarray as xr
from diagnostics import calculate, compatible
from verification import Observation, catalog


def test_modis_mask_and_iir_clip(tmp_path):
    path=tmp_path/'obs.nc'
    raw=xr.DataArray(
        [[[-1., 0.], [20., np.nan]], [[-2., -1.], [40., np.nan]]],
        dims=('time','lat','lon'),
        coords={'time':np.array(['2009-01-01','2009-02-01'],dtype='datetime64[ns]'),
                'lat':[-1.,1.],'lon':[0.,1.]})
    raw.to_dataset(name='x').to_netcdf(path)
    specs={
        'MODIS_REFF':{'MDSCLDSZWTR:SATSIM':dict(path=str(path),variable='x',mask_gt=0,units='um')},
        'IIR_IWP':{'IWP:MOIST':dict(path=str(path),variable='x',clip_min=0,scale=.001,units='kg m-2')}
    }
    obs={o.name:o for o in catalog(None,tmp_path,('200901','200902','ANN'),specs)}
    modis=obs['MODIS_REFF'].get(('MDSCLDSZWTR','SATSIM'))
    iwp=obs['IIR_IWP'].get(('IWP','MOIST'))
    assert np.isnan(modis.values[0,0,0])
    assert modis.values[0,1,0]==20
    assert iwp.values[0,0,0]==0
    assert np.isclose(iwp.values[0,1,0],.02)
    assert np.isnan(iwp.values[0,1,1])


def test_radius_units():
    a=xr.DataArray([10.],attrs={'units':'microns'})
    b=xr.DataArray([1e-5],attrs={'units':'m'})
    assert np.allclose(compatible(a,b),a)


def test_precip_prefers_total_export():
    class Source:
        def get(self,key,preferred=None):
            value = 4.0 if key == ('TPREC','MOIST') else 1.0
            return xr.DataArray([value/86400],attrs={'units':'kg m-2 s-1'})
    result=calculate(Source(),'precip')
    assert np.isclose(result.item(),4.0)
    assert result.attrs['units']=='mm/day'


def test_satsim_radius_metadata():
    class Model:
        def __init__(self, units, values):
            self.data = xr.DataArray(values, attrs={'units': units})

        def get(self, key, preferred=None):
            return self.data

    obs = xr.DataArray([12., 32.], attrs={'units': 'um'})
    for name in ('MDSCLDSZWTR', 'MDSCLDSZICE'):
        for units in ('1', 'm', ''):
            model = Model(units, [1.e-5, 3.e-5])
            field = calculate(model, (name, 'SATSIM'))
            assert field.attrs['units'] == 'um'
            assert np.allclose(field.values, [10., 30.])
            assert np.array_equal(model.data.values, [1.e-5, 3.e-5])
            assert model.data.attrs['units'] == units
            assert np.array_equal(compatible(field, obs).values, obs.values)
        field = calculate(Model('um', [10., 30.]), (name, 'SATSIM'))
        assert np.array_equal(field.values, [10., 30.])
        assert field.attrs['units'] == 'um'
    assert calculate(Model('1', [.5]), ('CLDTT', 'SOLAR')).attrs['units'] == '1'
