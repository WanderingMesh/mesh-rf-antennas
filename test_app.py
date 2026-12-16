#!/usr/bin/env python3
"""
Test script for Longley-Rice RF Coverage Web Application

This script tests the core functionality of the application without
requiring the full web server to be running.
"""

import sys
import os
from pathlib import Path

# Add src directory to path
sys.path.append(str(Path(__file__).parent / "src"))

from src.splat_longley_rice import SPLATLongleyRice, calculate_splat_coverage_map
from src.dem_handler import DEMHandler, create_dem_bounds
from config import get_config

def test_longley_rice_model():
    """Test the SPLAT! compatible Longley-Rice model."""
    print("Testing SPLAT! compatible Longley-Rice model...")
    
    # Initialize model
    lr_model = SPLATLongleyRice(
        frequency_mhz=900.0,
        tx_power_dbm=30.0,
        tx_height_m=100.0
    )
    
    # Test path loss calculation
    distance_km = 10.0
    path_loss = lr_model.calculate_path_loss(distance_km)
    
    print(f"Path loss at {distance_km} km: {path_loss:.2f} dB")
    
    # Test received power calculation
    rx_power = lr_model.calculate_received_power(distance_km)
    print(f"Received power at {distance_km} km: {rx_power:.2f} dBm")
    
    # Test coverage viability
    is_viable = lr_model.is_coverage_viable(rx_power, -100.0, 3.0)
    print(f"Coverage viable: {is_viable}")
    
    print("✓ Longley-Rice model test passed\n")

def test_dem_handler():
    """Test the DEM handler."""
    print("Testing DEM handler...")
    
    # Initialize DEM handler
    dem_handler = DEMHandler(cache_dir="test_dem_cache", resolution=90)
    
    # Test bounds calculation
    bounds = create_dem_bounds(39.5296, -119.8138, 10.0)  # 10km radius around Reno
    print(f"DEM bounds: {bounds}")
    
    # Test coordinate conversion. rasterio requires a real Affine
    # transform — a bare tuple is misinterpreted as GCPs and raises.
    from rasterio.transform import Affine
    transform = Affine(0.001, 0, -120, 0, -0.001, 40)
    lat, lon = 39.5296, -119.8138
    row, col = dem_handler.latlon_to_pixel(lat, lon, transform)
    print(f"Pixel coordinates for ({lat}, {lon}): ({row}, {col})")
    
    # With this transform: col = (lon - west) / 0.001, row = (north - lat) / 0.001.
    # This also guards against the historical bug where row/col came back swapped.
    assert row == int((40 - lat) / 0.001), f"row {row} is wrong — row/col may be swapped"
    assert col == int((lon - (-120)) / 0.001), f"col {col} is wrong — row/col may be swapped"
    
    print("✓ DEM handler test passed\n")

def test_coverage_calculation():
    """Test coverage calculation with mock data."""
    print("Testing coverage calculation...")
    
    # Create mock DEM data
    import numpy as np
    dem_data = np.random.uniform(1000, 2000, (100, 100))  # 100x100 array with elevations 1000-2000m
    dem_transform = (0.001, 0, -120, 0, -0.001, 40)  # Mock transform
    
    # Test coverage calculation
    coverage_data = calculate_splat_coverage_map(
        tx_lat=39.5296,
        tx_lon=-119.8138,
        tx_elev_m=1500.0,
        dem_data=dem_data,
        dem_transform=dem_transform,
        frequency_mhz=900.0,
        tx_power_dbm=30.0,
        rx_sensitivity_dbm=-100.0,
        analysis_radius_km=5.0,
        pixel_size_km=0.1
    )
    
    # calculate_splat_coverage_map returns JSON-friendly nested lists;
    # convert back to arrays the same way coverage_calculator.py does.
    coverage_mask = np.array(coverage_data['coverage_mask'], dtype=bool)
    signal_strength = np.array(coverage_data['signal_strength'], dtype=np.float32)
    
    print(f"Coverage mask shape: {coverage_mask.shape}")
    print(f"Coverage pixels: {np.sum(coverage_mask)}")
    print(f"Signal strength range: {signal_strength.min():.1f} to {signal_strength.max():.1f} dBm")
    
    assert coverage_mask.shape == dem_data.shape
    assert signal_strength.shape == dem_data.shape
    
    print("✓ Coverage calculation test passed\n")

def test_single_site_keeps_splat_grid_bounds():
    """Single-site results must carry the bounds of the grid SPLAT! returned.

    Regression: the calculator used to overwrite them with the ±radius request
    box, so the frontend stretched SPLAT!'s larger, tile-edge-clipped crop over
    the wrong extent — squashing the overlay and moving its origin off the TX.
    """
    import numpy as np
    from rasterio.transform import Affine
    from src.coverage_calculator import CoverageCalculator

    lat, lon, radius_km = 39.43375, -119.8575, 50.0
    # Real crop SPLAT! produced for this site (north edge clipped at 40°N)
    splat_bounds = [-120.4994, 38.7930, -119.2166, 39.9992]
    grid_h, grid_w = 1448, 1540
    assert tuple(splat_bounds) != create_dem_bounds(lat, lon, radius_km)

    class StubSplat:
        def calculate_coverage(self, **kwargs):
            mask = np.zeros((grid_h, grid_w), dtype=bool)
            mask[700:720, 760:780] = True
            return {
                'coverage_mask': mask.tolist(),
                'signal_strength': np.where(mask, -90.0, -200.0).tolist(),
                'tx_lat': kwargs['tx_lat'],
                'tx_lon': kwargs['tx_lon'],
                'dem_bounds': splat_bounds,
            }

    calc = CoverageCalculator({'dem': {'analysis_radius_km': radius_km}})
    calc.splat_service = StubSplat()
    # Skip the network DEM fetch; the SPLAT! path doesn't use its pixels
    calc.dem_handler.get_dem_data = lambda bounds: (
        np.zeros((10, 10)), Affine(0.01, 0, bounds[0], 0, -0.01, bounds[3]))

    result = calc.calculate_single_site_coverage('TX', lat, lon, 3.0)
    assert list(result['dem_bounds']) == splat_bounds

    # 20x20 covered cells of 3 arc-seconds near 39.4°N ≈ 0.0925 km x 0.0715 km each
    expected_km2 = 400 * (1.2062 / grid_h * 111.0) * (1.2828 / grid_w * 111.0 * np.cos(np.radians(39.43)))
    assert abs(result['statistics']['coverage_area_km2'] - expected_km2) / expected_km2 < 0.01


def test_lora_sensitivity_lookup():
    """Test the per-SF/chipset LoRa sensitivity resolver."""
    import pytest
    from src.lora_link_budget import resolve_sensitivity

    # Datasheet anchor points at 125 kHz
    assert resolve_sensitivity('sx1262', 7, 125.0) == -124.0
    assert resolve_sensitivity('sx1262', 12, 125.0) == -137.0
    assert resolve_sensitivity('sx1276', 12, 125.0) == -136.0

    # Bandwidth scaling: doubling BW costs ~3 dB, halving gains ~3 dB.
    # SF11/250 (Meshtastic LongFast on SX1262) and SF7/62.5 (MeshCore US).
    assert resolve_sensitivity('sx1262', 11, 250.0) == -132.5
    assert resolve_sensitivity('sx1262', 7, 62.5) == -127.0

    # LLCC68 restrictions: -129 dBm floor, limited SF per BW, no 62.5 kHz
    assert resolve_sensitivity('llcc68', 9, 125.0) == -129.0
    with pytest.raises(ValueError):
        resolve_sensitivity('llcc68', 10, 125.0)   # SF10 needs >= 250 kHz
    with pytest.raises(ValueError):
        resolve_sensitivity('llcc68', 7, 62.5)     # BW unsupported

    # Input validation
    with pytest.raises(ValueError):
        resolve_sensitivity('nrf905', 7, 125.0)    # unknown chipset
    with pytest.raises(ValueError):
        resolve_sensitivity('sx1262', 6, 125.0)    # SF out of range
    with pytest.raises(ValueError):
        resolve_sensitivity('sx1262', 7, 100.0)    # invalid bandwidth

    print("✓ LoRa sensitivity lookup test passed\n")

def test_gpx_import():
    """Test GPX site parsing: namespaces, point types, validation, safety."""
    import pytest
    from src.gpx_import import parse_gpx

    # GPX 1.1 (namespaced): waypoints and route points are sites; the track
    # point must be ignored; the bad-coordinate and (0, 0) placeholder
    # waypoints are skipped and counted; the duplicate name gets a suffix;
    # the unnamed point gets a
    # fallback name; <cmt> stands in for a missing <desc>.
    gpx11 = b"""<?xml version="1.0" encoding="UTF-8"?>
<gpx version="1.1" creator="test" xmlns="http://www.topografix.com/GPX/1/1">
  <wpt lat="39.5296" lon="-119.8138"><ele>1373.5</ele><name>Peavine</name><desc>Existing repeater</desc></wpt>
  <wpt lat="39.60" lon="-119.90"><name>Peavine</name><cmt>Proposed</cmt></wpt>
  <wpt lat="95.0" lon="-119.0"><name>Bad latitude</name></wpt>
  <wpt lat="0.0" lon="0.0"><name>No location set</name></wpt>
  <wpt lat="39.70" lon="-119.95"><ele>not-a-number</ele></wpt>
  <rte><rtept lat="39.40" lon="-119.70"><name>Route site</name></rtept></rte>
  <trk><trkseg><trkpt lat="39.0" lon="-119.0"/></trkseg></trk>
</gpx>"""
    result = parse_gpx(gpx11)
    names = [s['name'] for s in result['sites']]
    assert names == ['Peavine', 'Peavine (2)', 'Site 3', 'Route site']
    assert result['skipped'] == 2
    assert result['sites'][0]['ground_elev_m'] == 1373.5
    assert result['sites'][0]['desc'] == 'Existing repeater'
    assert result['sites'][1]['desc'] == 'Proposed'
    assert result['sites'][2]['ground_elev_m'] is None   # malformed <ele>

    # GPX 1.0 uses a different namespace; must parse identically
    gpx10 = b"""<gpx version="1.0" xmlns="http://www.topografix.com/GPX/1/0">
  <wpt lat="40.0" lon="-118.0"><name>Old format</name></wpt></gpx>"""
    assert parse_gpx(gpx10)['sites'][0]['name'] == 'Old format'

    # Rejections: entity declarations (expansion attacks), non-GPX XML,
    # invalid XML, and files containing no usable points
    with pytest.raises(ValueError, match="DOCTYPE"):
        parse_gpx(b'<!DOCTYPE gpx [<!ENTITY a "aaaa">]><gpx><wpt lat="1" lon="1"/></gpx>')
    with pytest.raises(ValueError, match="not a GPX"):
        parse_gpx(b'<kml><Placemark/></kml>')
    with pytest.raises(ValueError, match="not valid XML"):
        parse_gpx(b'<gpx><wpt')
    with pytest.raises(ValueError, match="no waypoints"):
        parse_gpx(b'<gpx><trk><trkseg><trkpt lat="1" lon="1"/></trkseg></trk></gpx>')

    print("✓ GPX import test passed\n")

def test_configuration():
    """Test configuration loading."""
    print("Testing configuration...")
    
    config = get_config('default')
    print(f"RF frequency: {config['rf']['frequency_mhz']} MHz")
    print(f"TX power: {config['rf']['tx_power_dbm']} dBm")
    print(f"DEM resolution: {config['dem']['dem_resolution']} m")
    print(f"Analysis radius: {config['dem']['analysis_radius_km']} km")
    
    print("✓ Configuration test passed\n")

def main():
    """Run all tests."""
    print("="*60)
    print("LONGLEY-RICE RF COVERAGE APPLICATION - TEST SUITE")
    print("="*60)
    
    try:
        test_configuration()
        test_longley_rice_model()
        test_dem_handler()
        test_coverage_calculation()
        
        print("="*60)
        print("ALL TESTS PASSED! ✓")
        print("="*60)
        print("The application is ready to run.")
        print("Start the web server with: python app.py")
        
    except Exception as e:
        print(f"❌ Test failed: {e}")
        import traceback
        traceback.print_exc()
        return 1
    
    return 0

if __name__ == "__main__":
    sys.exit(main())
