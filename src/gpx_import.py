#!/usr/bin/env python3
"""
GPX Site Import

Parses GPX files into transmitter site locations (existing or proposed
radios) so they can be displayed on the map and fed into multi-site
coverage calculations.

Only point features are imported:
  - <wpt>   waypoints — the normal way to mark a named location
  - <rtept> route points — some tools export planned sites as a route
<trkpt> track points are deliberately ignored: a track is a recorded
breadcrumb trail (often thousands of points), not a set of sites.

IMPORTANT: GPX <ele> is ground elevation above mean sea level, NOT antenna
height above ground. SPLAT! derives ground elevation from the DEM itself and
expects antenna height AGL, so <ele> is returned as ground_elev_m for display
only and must never be passed into a calculation as 'elev'.
"""

import xml.etree.ElementTree as ET
from typing import Dict, List, Optional

# Large enough for any realistic site list (a 10k-waypoint GPX is ~2 MB),
# small enough that a hostile upload can't tie up a worker thread parsing.
MAX_GPX_BYTES = 5 * 1024 * 1024

# Each site becomes a full SPLAT! run in a multi-site calculation, so a
# runaway import would be unusable anyway; better to fail loudly at import.
MAX_GPX_SITES = 500

# Point elements to import, by local tag name (namespace stripped)
_POINT_TAGS = ('wpt', 'rtept')


def _local_name(tag: str) -> str:
    """Strip the '{namespace}' prefix ElementTree puts on qualified tags.

    GPX 1.0 and 1.1 use different namespaces, and some exporters (Garmin,
    CalTopo, Gaia) add their own or omit it entirely. Matching on the local
    name handles all of them without a namespace table to maintain.
    """
    return tag.rsplit('}', 1)[-1]


def _child_text(element: ET.Element, name: str) -> Optional[str]:
    """Return the stripped text of the first direct child with this local
    name, or None when absent/empty."""
    for child in element:
        if _local_name(child.tag) == name and child.text and child.text.strip():
            return child.text.strip()
    return None


def _unique_name(base: str, used: Dict[str, int]) -> str:
    """Return base, or base with a ' (2)', ' (3)'... suffix if already used.

    Multi-site results are labelled by site name, so duplicates would make
    coverage layers impossible to tell apart.
    """
    count = used.get(base, 0) + 1
    used[base] = count
    return base if count == 1 else f"{base} ({count})"


def parse_gpx(raw: bytes) -> Dict:
    """
    Parse GPX bytes into a list of sites.

    Returns:
        {
          'sites':   [{'name', 'lat', 'lon', 'ground_elev_m', 'desc'}, ...],
          'skipped': number of points dropped for missing, invalid, or
                     placeholder (0, 0) coordinates
        }

    Raises:
        ValueError: file too large, not GPX, unsafe XML, or no usable points.
    """
    if len(raw) > MAX_GPX_BYTES:
        raise ValueError(f"file exceeds {MAX_GPX_BYTES // (1024 * 1024)} MB limit")

    # GPX never needs a DTD. Rejecting DOCTYPE/ENTITY outright closes off
    # entity-expansion ("billion laughs") attacks regardless of which expat
    # version the interpreter was built against.
    lowered = raw.lower()
    if b'<!doctype' in lowered or b'<!entity' in lowered:
        raise ValueError("DOCTYPE/ENTITY declarations are not allowed in GPX files")

    try:
        root = ET.fromstring(raw)
    except ET.ParseError as e:
        raise ValueError(f"not valid XML: {e}")

    if _local_name(root.tag) != 'gpx':
        raise ValueError("not a GPX file (root element is not <gpx>)")

    sites: List[Dict] = []
    used_names: Dict[str, int] = {}
    skipped = 0

    # iter() walks the whole tree, so route points nested in <rte> are found
    # alongside top-level waypoints, in document order.
    for element in root.iter():
        if _local_name(element.tag) not in _POINT_TAGS:
            continue

        try:
            lat = float(element.get('lat'))
            lon = float(element.get('lon'))
        except (TypeError, ValueError):
            skipped += 1
            continue
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            skipped += 1
            continue
        # Exactly (0, 0) is how exporters such as MeshCore write "no location
        # set". No real site is there, and plotting it would drag the map's
        # fit-to-sites zoom out to half the globe.
        if lat == 0 and lon == 0:
            skipped += 1
            continue

        # <ele> is optional and occasionally malformed; a bad value just
        # means no elevation to display, not a bad site.
        ground_elev_m = None
        ele_text = _child_text(element, 'ele')
        if ele_text is not None:
            try:
                ground_elev_m = float(ele_text)
            except ValueError:
                pass

        base_name = _child_text(element, 'name') or f"Site {len(sites) + 1}"
        sites.append({
            'name': _unique_name(base_name, used_names),
            'lat': lat,
            'lon': lon,
            'ground_elev_m': ground_elev_m,
            # <cmt> is the GPS-device comment; use it when <desc> is absent
            'desc': _child_text(element, 'desc') or _child_text(element, 'cmt'),
        })

        if len(sites) > MAX_GPX_SITES:
            raise ValueError(f"more than {MAX_GPX_SITES} sites in file")

    if not sites:
        raise ValueError("no waypoints or route points with valid coordinates found")

    return {'sites': sites, 'skipped': skipped}
