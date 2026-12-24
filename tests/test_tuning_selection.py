import unittest

from tuning_selection import comparison_selection


class TuningSelectionTests(unittest.TestCase):
    def test_default_pairs(self):
        pairs = comparison_selection({})
        self.assertEqual(len(pairs), 16)
        self.assertEqual(pairs['CLDTT:SOLAR'], ['ISCCP'])
        self.assertEqual(pairs['MDSCLDSZWTR:SATSIM'], ['MODIS_REFF'])
        self.assertEqual(pairs['RSRS:SOLAR'], ['SRB'])
        self.assertEqual(pairs['SLRSF:SOLAR'], ['SRB'])
        self.assertEqual(pairs['SLRSFC:SOLAR'], ['SRB'])
        self.assertFalse(any('ERA5' in refs or 'MERRA-2' in refs for refs in pairs.values()))

    def test_override_pairs(self):
        pairs = comparison_selection({'tuning_comparisons': {
            'Q:MOIST': ['ERA5'], 'osrcf': []
        }})
        self.assertEqual(pairs['Q:MOIST'], ['ERA5'])
        self.assertEqual(pairs['precip'], ['GPCP'])
        self.assertNotIn('osrcf', pairs)

    def test_invalid_config(self):
        with self.assertRaises(ValueError):
            comparison_selection({'tuning_comparisons': {'precip': 'GPCP'}})

