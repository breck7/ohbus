#!/usr/bin/env python3
#!/usr/bin/env python3
"""Build og.svg and og.png from the same ScrollSets the app uses.

Usage:
  python3 tools/buildOg.py

Reads thebus.scroll and oahu.scroll, places buses at a Friday 4:30 PM HST
snapshot, and renders og.png with headless Chrome when available.
"""
import math, re, subprocess, os, sys, tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

def parse_scrollset(path):
    concepts = []
    cur = None
    for line in open(path, encoding='utf-8'):
        line = line.rstrip('\n')
        if line.startswith('id '):
            if cur: concepts.append(cur)
            cur = {'id': line[3:].strip()}
        elif cur is not None and line and not line.startswith(' '):
            parts = line.split(' ', 1)
            cur[parts[0]] = parts[1] if len(parts) > 1 else ''
    if cur: concepts.append(cur)
    return concepts

def parse_path(s):
    out = []
    for pair in s.split(' '):
        if not pair: continue
        a, b = pair.split(',')
        out.append((float(a), float(b)))
    return out

def dist(a, b):
    dlat = (b[0] - a[0]) * 110540
    dlon = (b[1] - a[1]) * 111320 * math.cos((a[0] + b[0]) * 0.5 * math.pi / 180)
    return math.hypot(dlat, dlon)

def build_shape(pts):
    cum = [0.0]
    for i in range(1, len(pts)):
        cum.append(cum[-1] + dist(pts[i-1], pts[i]))
    return pts, cum

def point_at(shape, cum, d):
    if d <= 0: return shape[0]
    if d >= cum[-1]: return shape[-1]
    lo, hi = 0, len(cum) - 1
    while lo + 1 < hi:
        mid = (lo + hi) // 2
        if cum[mid] <= d: lo = mid
        else: hi = mid
    seg = cum[hi] - cum[lo]
    f = (d - cum[lo]) / seg if seg > 0 else 0
    a, b = shape[lo], shape[hi]
    return (a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f)

def heading_at(shape, cum, d):
    a = point_at(shape, cum, d - 14)
    b = point_at(shape, cum, d + 14)
    if a == b:
        a = point_at(shape, cum, d - 40); b = point_at(shape, cum, d + 40)
    dx = (b[1] - a[1]) * 111320 * math.cos((a[0] + b[0]) * 0.5 * math.pi / 180)
    dy = (b[0] - a[0]) * 110540
    return math.degrees(math.atan2(dx, dy))

# --- load app data ---
thebus = parse_scrollset(os.path.join(ROOT, 'thebus.scroll'))
oahu = parse_scrollset(os.path.join(ROOT, 'oahu.scroll'))
coast = [parse_path(c['path']) for c in oahu if c.get('kind') == 'coast']
roads = [(c['class'], parse_path(c['path'])) for c in oahu if c.get('kind') == 'road']
places = [(c['name'], float(c['lat']), float(c['lon']), int(c['rank'])) for c in oahu if c.get('kind') == 'place']

shapes_raw = {c['shape']: parse_path(c['path']) for c in thebus if c.get('kind') == 'shape'}
shapes = {k: build_shape(v) for k, v in shapes_raw.items()}
patterns = {}
for c in thebus:
    if c.get('kind') == 'pattern':
        patterns[int(c['pattern'])] = {'route': c['route'], 'dir': c['dir'], 'shape': c['shape'],
            'stops': c['stops'].split(), 'dists': [int(x) for x in c['dist'].split()]}
routes = {c['route']: c for c in thebus if c.get('kind') == 'route'}
services = {c['service']: c for c in thebus if c.get('kind') == 'service'}
stations = sorted([c for c in thebus if c.get('kind') == 'station'], key=lambda c: int(c['order']))
trips = []
for c in thebus:
    if c.get('kind') == 'trip':
        t = c['times']; n = len(t) // 2
        offsets = [int(t[i*2:i*2+2], 36) for i in range(n)]
        trips.append({'id': c['id'], 'pattern': int(c['pattern']), 'service': c['service'], 'start': int(c['start']),
                      'offsets': offsets, 'end': int(c['start']) + offsets[-1], 'block': c['block']})
print('loaded', len(trips), 'trips', len(shapes), 'shapes')

def is_active(s, date_int, dow):
    days = s.get('days', '0000000'); start = int(s.get('start') or 0); end = int(s.get('end') or 0)
    on = days[dow] == '1' and start <= date_int <= end
    for tok in s.get('exceptions', '').split():
        d, typ = tok.split(':')
        if int(d) == date_int:
            on = (typ == '1')
    return on

date_int = 20261218; dow = 4  # Friday
active = {sid for sid, s in services.items() if is_active(s, date_int, dow)}
now_min = 16 * 60 + 30
active_items = []
for tr in trips:
    if tr['service'] not in active: continue
    if not (tr['start'] <= now_min < tr['end']): continue
    pat = patterns[tr['pattern']]
    shape, cum = shapes[pat['shape']]
    rel = now_min - tr['start']; offs = tr['offsets']; n = len(offs)
    lo, hi = 0, n - 1
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if offs[mid] <= rel: lo = mid
        else: hi = mid - 1
    if lo >= n - 1: lo = n - 2
    t0, t1 = offs[lo], offs[lo+1]
    f = (rel - t0) / (t1 - t0) if t1 > t0 else 0
    d = pat['dists'][lo] + (pat['dists'][lo+1] - pat['dists'][lo]) * f
    lat, lon = point_at(shape, cum, d)
    active_items.append({'trip': tr, 'pat': pat, 'route': routes[pat['route']], 'lat': lat, 'lon': lon, 'heading': heading_at(shape, cum, d)})
print('active items', len(active_items))

# --- projection / layout ---
W, H = 1200, 630
ISLAND = {'west': -158.2806, 'east': -157.6486, 'south': 21.2548, 'north': 21.7120}
REF_COS = math.cos(21.45 * math.pi / 180)
s = 1215.0
map_cx = 818.0
map_cy = 318.0
def proj(lat, lon):
    return (map_cx + (lon - ((ISLAND['west'] + ISLAND['east']) / 2)) * REF_COS * s,
            map_cy - (lat - ((ISLAND['south'] + ISLAND['north']) / 2)) * s)
# shift so island bbox centered at map_cx/map_cy
bx0, by1 = proj(ISLAND['south'], ISLAND['west'])
bx1, by0 = proj(ISLAND['north'], ISLAND['east'])
# center of bbox in px:
cx0, cy0 = (bx0 + bx1) / 2, (by0 + by1) / 2
dx, dy = map_cx - cx0, map_cy - cy0
def proj(lat, lon):
    x = map_cx + (lon - ((ISLAND['west'] + ISLAND['east']) / 2)) * REF_COS * s + dx
    y = map_cy - (lat - ((ISLAND['south'] + ISLAND['north']) / 2)) * s + dy
    return (x, y)

def svg_path(pts, close=False):
    ps = [proj(la, lo) for la, lo in pts]
    d = 'M' + ' L'.join(f'{x:.1f},{y:.1f}' for x, y in ps)
    return d + (' Z' if close else '')

# --- choose buses ---
PALETTE = ['#d9482b', '#b45309', '#7c3aed', '#0f766e', '#be123c', '#1d4ed8', '#a21caf', '#4d7c0f', '#c2410c', '#0369a1', '#9d174d', '#15803d', '#6d28d9', '#b91c1c', '#0e7490', '#854d0e']
def label_of(route):
    return re.sub(r'\s+LINE$', '', route.get('short') or route.get('name') or route['route'])

# selected: route 60 in direction with most active trips
rs = [it for it in active_items if it['route'].get('agency') != 'Skyline' and label_of(it['route']) == '60']
sel_bus = None
if rs:
    # pick the bus near Kaneohe so the selected route sweeps up the windward coast
    rs.sort(key=lambda it: abs(it['lat'] - 21.44) + abs(it['lon'] + 157.88))
    sel_bus = rs[0]
    sel_shape = sel_bus['pat']['shape']

chosen = []
if sel_bus:
    x, y = proj(sel_bus['lat'], sel_bus['lon']); chosen.append((x, y, sel_bus))
others = [it for it in active_items if not it['route'].get('agency') == 'Skyline' and it is not sel_bus]
# prefer buses away from the selected one and spread out
others.sort(key=lambda it: (len(label_of(it['route'])), it['route']['route']))
for it in others:
    if len(chosen) >= 21: break
    x, y = proj(it['lat'], it['lon'])
    if x < 60 or x > W - 20 or y < 30 or y > H - 20: continue
    # avoid crowding Honolulu core so the map reads cleanly
    if 730 < x < 860 and 500 < y < 590: continue
    if any(math.hypot(x - cx, y - cy) < 74 for cx, cy, _ in chosen): continue
    # don't repeat a route label too much
    lab = label_of(it['route'])
    if sum(1 for _, _, c in chosen if label_of(c['route']) == lab) >= 2: continue
    chosen.append((x, y, it))
print('chosen buses', [(label_of(c['route']), round(x), round(y)) for x, y, c in chosen])

trains = [it for it in active_items if it['route'].get('agency') == 'Skyline']
train_svg = []
if trains:
    # pick up to 3 spaced trains
    picked = []
    for it in trains:
        x, y = proj(it['lat'], it['lon'])
        if all(math.hypot(x - px, y - py) > 110 for px, py, _ in picked):
            picked.append((x, y, it))
        if len(picked) >= 3: break
    for x, y, it in picked:
        ang = it['heading']
        train_svg.append(f'<g transform="translate({x:.1f} {y:.1f}) rotate({ang:.1f})"><path d="M0 -21 L9 -7 L-9 -7 Z" fill="#142e57" stroke="#fff" stroke-width="3" stroke-linejoin="round"/></g>')
        train_svg.append(f'<g transform="translate({x-10.5:.1f} {y-10.5:.1f}) scale(0.88)"><path fill="#142e57" stroke="#fff" stroke-width="4" transform="translate(-1.2 -1.2) scale(1.1)" d="M12 2c-4 0-8 .5-8 4v9.5C4 17.43 5.57 19 7.5 19L6 20.5v.5h2.23l2-2H14l2 2h2v-.5L16.5 19c1.93 0 3.5-1.57 3.5-3.5V6c0-3.5-3.58-4-8-4z"/><rect x="6" y="6" width="5" height="4" rx="1" fill="#142e57"/><rect x="13" y="6" width="5" height="4" rx="1" fill="#142e57"/><circle cx="7.5" cy="15.5" r="1.5" fill="#142e57"/><circle cx="16.5" cy="15.5" r="1.5" fill="#142e57"/></g>')

# --- assemble SVG ---
out = []
A = out.append
A(f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}">')
A('<defs><linearGradient id="water" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#b3dcea"/><stop offset="1" stop-color="#96c9da"/></linearGradient><linearGradient id="holo" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#12a3a0"/><stop offset="0.5" stop-color="#0c8191"/><stop offset="1" stop-color="#0a5d7c"/></linearGradient></defs>')
A(f'<rect width="{W}" height="{H}" fill="url(#water)"/>')
# faint map grid of waves? keep clean
# land
for ring in coast:
    A(f'<path d="{svg_path(ring, True)}" fill="#e7ecd8" stroke="#8ea895" stroke-width="2" stroke-linejoin="round"/>')
# roads
for cls in ['p', 't', 'm']:
    rs = [pts for c, pts in roads if c == cls]
    if not rs: continue
    d = ' '.join(svg_path(pts) for pts in rs)
    base = {'p': 2.0, 't': 2.5, 'm': 3.0}[cls]
    A(f'<path d="{d}" fill="none" stroke="#b1c2b1" stroke-width="{base + 1.6:.1f}" stroke-linecap="round" stroke-linejoin="round"/>')
    A(f'<path d="{d}" fill="none" stroke="#fffef8" stroke-width="{base:.1f}" stroke-linecap="round" stroke-linejoin="round"/>')
# selected route 60 line
if sel_bus:
    sh, _ = shapes[sel_shape]
    d = svg_path(sh)
    A(f'<path d="{d}" fill="none" stroke="#fffefc" stroke-width="11" stroke-linecap="round" stroke-linejoin="round"/>')
    A(f'<path d="{d}" fill="none" stroke="#1d4ed8" stroke-width="6.5" stroke-linecap="round" stroke-linejoin="round"/>')
# Skyline track
sky_candidates = [k for k in shapes if k.startswith('SKY')]
sky_id = max(sky_candidates, key=lambda k: shapes[k][1][-1])
A(f'<path d="{svg_path(shapes[sky_id][0])}" fill="none" stroke="#fffefc" stroke-width="10" stroke-linecap="round" stroke-linejoin="round"/>')
A(f'<path d="{svg_path(shapes[sky_id][0])}" fill="none" stroke="#142e57" stroke-width="5.5" stroke-linecap="round" stroke-linejoin="round"/>')
# place labels
for name, lat, lon, rank in places:
    if name in ('Hawaiʻi Kai', 'Waimānalo', 'Nānākuli', 'Laʻie', 'Kahuku', 'Aiea', 'Pearl City', 'Waipahu', 'Ewa Beach'):
        continue
    x, y = proj(lat, lon)
    if not (30 < x < W - 30 and 20 < y < H - 20): continue
    fs = 19 if rank == 1 else 15
    A(f'<text x="{x:.1f}" y="{y:.1f}" text-anchor="middle" font-family="Inter, -apple-system, Helvetica, Arial, sans-serif" font-size="{fs}" font-weight="{"800" if rank == 1 else "700"}" fill="#3c5446" stroke="#f6f9ef" stroke-width="4" paint-order="stroke" stroke-linejoin="round">{name}</text>')
# choose label coords: Honolulu overlaps buses; skip Honolulu label or move it
# stations (coordinates come from stops in thebus.scroll)
stops = {c['stop']: (float(c['lat']), float(c['lon'])) for c in thebus if c.get('kind') == 'stop'}
for st in stations:
    if st['stop'] not in stops: continue
    lat, lon = stops[st['stop']]
    x, y = proj(lat, lon)
    A(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="8.5" fill="#fff" stroke="#142e57" stroke-width="4"/>')
# buses
def marker_svg(x, y, heading, fill, label, selected=False):
    r = 18 if not selected else 19
    fs = 17 if len(label) <= 2 else 13.5
    parts = []
    parts.append(f'<g transform="translate({x:.1f} {y:.1f}) rotate({heading:.1f})"><path d="M0 {-r-13} L10 {-r+1} L-10 {-r+1} Z" fill="{fill}" stroke="#fff" stroke-width="3.2" stroke-linejoin="round"/></g>')
    parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r+4}" fill="#0c241b" fill-opacity="0.13"/>')
    parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r}" fill="{fill}" stroke="#fff" stroke-width="3.4"/>')
    if selected:
        parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r+8}" fill="none" stroke="{fill}" stroke-width="4"/>')
    parts.append(f'<text x="{x:.1f}" y="{y + (1 if len(label) <= 2 else 0):.1f}" text-anchor="middle" dominant-baseline="central" font-family="Inter, -apple-system, Helvetica, Arial, sans-serif" font-size="{fs}" font-weight="800" fill="#fff">{label}</text>')
    return ''.join(parts)

# draw trains beneath selected/bus? trains above stations but below buses except maybe
for it in others:
    pass
for x, y, it in chosen:
    if it is sel_bus: continue
    A(marker_svg(x, y, it['heading'], '#153d2c', label_of(it['route'])))
for t in train_svg:
    A(t)
if sel_bus:
    A(marker_svg(chosen[0][0], chosen[0][1], sel_bus['heading'], '#1d4ed8', label_of(sel_bus['route']), True))

# --- left text block ---
A('<g font-family="Inter, -apple-system, BlinkMacSystemFont, Segoe UI, Helvetica, Arial, sans-serif">')
A('<text x="66" y="112" font-size="17" font-weight="800" letter-spacing="3.2" fill="#38503f">OʻAHU, HAWAIʻI</text>')
A('<text x="62" y="252" font-size="128" font-weight="800" letter-spacing="-6" fill="#0f1c16">Ohbus</text>')
A('<text x="68" y="322" font-size="37" font-weight="700" letter-spacing="-0.6" fill="#173a2b">Every bus on Oʻahu,</text>')
A('<text x="68" y="368" font-size="37" font-weight="700" letter-spacing="-0.6" fill="#173a2b">right now.</text>')
# pill
A('<rect x="66" y="408" width="398" height="46" rx="23" fill="#fffffc" fill-opacity="0.86"/>')
A('<circle cx="94" cy="431" r="6" fill="#2f9e5b"/>')
A('<text x="110" y="437" font-size="19" font-weight="700" fill="#264538">TheBus · Skyline · Holo card · offline</text>')
# holo card graphic bottom-left small? nice touch
A('<g transform="translate(66 492)">')
A('<rect width="196" height="98" rx="13" fill="url(#holo)"/>')
A('<circle cx="165" cy="14" r="58" fill="#fff" fill-opacity="0.10"/>')
A('<text x="14" y="34" font-size="22" font-weight="800" letter-spacing="-1.2" fill="#fff">holo</text>')
A('<rect x="156" y="14" width="26" height="19" rx="4" fill="#e6c878"/>')
A('<text x="14" y="64" font-size="10" font-weight="700" letter-spacing="1.6" fill="#d7f1f3">BALANCE</text>')
A('<text x="14" y="86" font-size="23" font-weight="800" fill="#fff">$25.50</text>')
A('<text x="182" y="86" font-size="11" font-weight="600" text-anchor="end" fill="#d7f1f3">···· 4821</text>')
A('</g>')
A('<text x="286" y="530" font-size="21" font-weight="700" fill="#173a2b">Knowbooks.com</text>')
A('<text x="286" y="560" font-size="18" font-weight="600" fill="#42604f">breck7.github.io/ohbus</text>')
A('<text x="286" y="586" font-size="15" font-weight="600" fill="#5b7868">Routes, stations, fares &amp; your Holo card.</text>')
A('</g>')
A('</svg>')

svg = '\n'.join(out)
open(os.path.join(ROOT, 'og.svg'), 'w', encoding='utf-8').write(svg)
html = f'<!DOCTYPE html><html><head><meta charset="utf-8"><style>html,body{{margin:0;padding:0;width:{W}px;height:{H}px;overflow:hidden;background:#a9d6e5}}svg{{display:block}}</style></head><body>{svg}</body></html>'
with tempfile.TemporaryDirectory() as tmp:
    harness = os.path.join(tmp, 'og.html')
    open(harness, 'w', encoding='utf-8').write(html)
    chrome = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'
    if os.path.exists(chrome):
        subprocess.run([chrome, '--headless=new', '--disable-gpu', '--hide-scrollbars',
            '--force-device-scale-factor=1', '--window-size=1200,630',
            '--screenshot=' + os.path.join(ROOT, 'og.png'), 'file://' + harness],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        print('wrote og.svg and og.png')
    else:
        print('wrote og.svg (install Chrome or render og.html to og.png yourself)')
print('selected route', sel_bus and label_of(sel_bus['route']), 'trains', len(train_svg)//2, 'buses', len(chosen))
