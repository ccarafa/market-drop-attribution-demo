"""Exercise the attribution workbench in Edge through a GitHub Pages subpath."""
import base64
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import websocket


ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / '.runtime'
OUT.mkdir(exist_ok=True)
PREFIX = '/market-drop-attribution-demo/'
PAGE = 'index.html'
TOLERANCE = 1e-12


def asset_hashes():
    files = [ROOT / PAGE, ROOT / 'sources.html', ROOT / 'roadmap.html', ROOT / 'warning.html', *sorted((ROOT / 'data/warning').glob('*.json')), ROOT / 'data/roadmap.json', ROOT / 'data/sources.json', ROOT / 'data/attribution/index.json',
             *sorted((ROOT / 'assets').glob('*.js')), *sorted((ROOT / 'assets').glob('*.css')),
             *sorted((ROOT / 'data/attribution/events').glob('*.json'))]
    return {file.relative_to(ROOT).as_posix(): hashlib.sha256(file.read_bytes()).hexdigest() for file in files}


initial_asset_hashes = asset_hashes()


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def do_GET(self):
        if not self.path.startswith(PREFIX):
            self.send_error(404)
            return
        self.path = '/' + self.path[len(PREFIX):]
        if any(part.startswith('.') for part in urlsplit(self.path).path.split('/') if part):
            self.send_error(404)
            return
        super().do_GET()

    def log_message(self, *args):
        pass


server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
base = sys.argv[1] if len(sys.argv) > 1 else f'http://127.0.0.1:{server.server_port}{PREFIX}'
url = base + PAGE
site_origin = urlsplit(url).netloc
profile = Path(tempfile.mkdtemp(prefix='attribution-causes-browser-')).resolve()
browser = Path(os.environ.get('PROGRAMFILES(X86)', 'C:/Program Files (x86)')) / 'Microsoft/Edge/Application/msedge.exe'
proc = subprocess.Popen([
    str(browser), '--headless=new', '--disable-gpu', '--no-first-run',
    '--disable-background-networking', '--disable-extensions',
    '--remote-debugging-port=0', '--remote-debugging-address=127.0.0.1',
    '--user-data-dir=' + str(profile), 'about:blank',
], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
ws = None
counter = 0
errors = []
requests = []


def cdp(method, params=None):
    global counter
    counter += 1
    request_id = counter
    ws.send(json.dumps({'id': request_id, 'method': method, 'params': params or {}}))
    while True:
        response = json.loads(ws.recv())
        if response.get('method') == 'Runtime.exceptionThrown':
            details = response['params']['exceptionDetails']
            errors.append(details.get('exception', {}).get('description', details.get('text', 'Runtime error')))
        if response.get('method') == 'Network.requestWillBeSent':
            requests.append(response['params']['request']['url'])
        if response.get('id') == request_id:
            assert 'error' not in response, response
            return response.get('result', {})


def js(expression, promise=False):
    result = cdp('Runtime.evaluate', {'expression': expression, 'returnByValue': True, 'awaitPromise': promise})
    assert 'exceptionDetails' not in result, result
    return result['result'].get('value')


def screenshot(name):
    (OUT / (name + '.png')).write_bytes(base64.b64decode(cdp('Page.captureScreenshot', {'format': 'png'})['data']))


def wait(expression, timeout=40):
    deadline = time.time() + timeout
    while not js(expression):
        if time.time() > deadline:
            screenshot('causes-failure')
            raise AssertionError((expression, errors, js('document.body.innerText.slice(-1800)')))
        time.sleep(.15)


def click(selector):
    js('document.querySelector(' + json.dumps(selector) + ').click()')


def field(selector, value, event='change'):
    js('(()=>{const el=document.querySelector(' + json.dumps(selector) + ');el.value=' + json.dumps(value)
       + ';el.dispatchEvent(new Event(' + json.dumps(event) + ',{bubbles:true}));})()')


def hook(expression):
    return js('window.attributionCauses.' + expression)


def ready():
    wait("window.attributionCauses?.selected && document.querySelector('#attr-status').hidden")


def check_selected(direction=None, threshold=None):
    ready()
    event = hook('selected')
    shares = event['shares']
    causes = event['causes']
    assert len(shares) == 4 and all(0 <= part <= 1 for part in shares), shares  # market, industry, fine industry, stock-specific
    assert abs(sum(shares) - 1) < 1e-3, shares
    assert abs(sum(c['p'] for c in causes) - shares[3]) < 1e-3, (causes, shares)
    assert all(0 <= c['p'] <= 1 for c in causes)
    assert causes[-1]['p'] <= causes[0]['p'] and any(c['f'] == 'flow' for c in causes)
    if direction:
        assert (event['r'] < 0) if direction == 'down' else (event['r'] > 0)
    if threshold:
        assert abs(event['r']) > float(threshold) + TOLERANCE
    assert js("document.querySelectorAll('#attr-causes .cause-item').length") == len(causes)
    assert js("document.querySelector('#attr-share-bar').children.length") == 4
    assert js("document.querySelector('#attr-decomp-table').children.length") == 4
    assert js("document.querySelector('#attr-evidence').textContent.trim().length>0")
    check_relations(event)
    if js("document.querySelectorAll('#attr-evidence .evidence-toggle').length")>0:
        assert js("[...document.querySelectorAll('#attr-evidence .item-list')].every(ul=>[...ul.querySelectorAll('li:not([hidden])')].length<=3)")
        click('#attr-evidence .evidence-toggle')
        assert js("document.querySelector('#attr-evidence .evidence-toggle').previousElementSibling.querySelectorAll('li[data-extra][hidden]').length")==0
        click('#attr-evidence .evidence-toggle')
        assert js("document.querySelector('#attr-evidence .evidence-toggle').previousElementSibling.querySelectorAll('li[data-extra]:not([hidden])').length")==0
    return event


def check_relations(event):
    """The peer block lists exactly the event's movers, each with a strict same-day move and its own evidence."""
    ev, movers, news = event['ev'], hook('shard.movers'), hook('shard.news')
    sign = -1 if event['r'] < 0 else 1
    related = [pair[0] for pair in ev['related']]
    chain = ev.get('chain') or {}
    chain_movers = [item[0] for item in chain.get('mv', [])]
    listed = ev['peers'] + related + ev['peers_opp']
    assert js("[...document.querySelectorAll('#attr-relations [data-mover]')].map(li=>li.dataset.mover)") == listed + chain_movers
    # Supply chain: named partners are movers of the event's direction, never the stock itself, and never more than the counts say.
    assert js("document.querySelectorAll('#attr-chain').length") == 1
    if hook('index')['metadata']['supply_chain']['names_published'] is False:   # the public build names no partner
        assert not chain.get('mv') and not chain.get('fl'), chain
        assert js("document.querySelectorAll('#attr-chain [data-chain-withheld]').length") == (1 if chain and sum(chain['same']) + sum(chain['fil']) > 0 else 0)
    assert len(chain_movers) <= 6 and len(chain_movers) == len(set(chain_movers)) and event['symbol'] not in chain_movers
    for code, role, year in chain.get('mv', []):
        assert movers[code]['r'] * sign > 0.05 and role in ('customer', 'supplier', 'both') and 2000 < year < 2026, (code, role, year)
    if chain:
        assert sum(chain['same']) >= len(chain_movers) and chain['n'][0] + chain['n'][1] >= max(chain['same']) and len(chain['ind']) <= 4
        assert all(moved >= 2 and moved / stocks >= 0.2 and links >= 5 for _, stocks, moved, links in chain['ind'])
        assert 'CNRDS' in js("document.querySelector('#attr-chain').innerText")
    pre = event.get('pre', [])
    assert js("[...document.querySelectorAll('#attr-pre li[data-pre]')].map(li=>li.dataset.pre)") == pre
    assert all(f.startswith('lead_') for f in pre)
    assert len(ev['peers']) <= 6 and len(related) <= 4 and len(ev['peers_opp']) <= 3
    for code in listed:
        mover = movers[code]
        assert abs(mover['r']) > 0.05 + TOLERANCE and code != event['symbol'], (code, mover)
        assert (mover['r'] * sign > 0) != (code in ev['peers_opp']), (code, mover)
        assert all(str(key) in news for key in mover['n']), (code, mover)
    for code in ev['peers_opp']:
        assert movers[code]['a'] or movers[code]['n'], code       # contrary peers are listed only with their own evidence
    with_evidence = [bool(movers[code]['a'] or movers[code]['n']) for code in ev['peers']]
    assert with_evidence == sorted(with_evidence, reverse=True)   # peers that have their own news come first
    peers, same, same_with_evidence, opposite = event['pg']
    assert same >= len(ev['peers']) and same_with_evidence <= same <= peers and opposite >= len(ev['peers_opp'])
    for code, link in ev['related']:
        assert str(link) in news and news[str(link)]['time'][:10] <= str(event['date'])[:4] + '-' + str(event['date'])[4:6] + '-' + str(event['date'])[6:]
    credited = {c['f'].split(':')[0] for c in event['causes'] if c['f'] != 'flow'}
    table = hook('index')['calibration'][('down' if event['r'] < 0 else 'up') + ':' + str(event['t'])]['features']
    for cause in event['causes']:
        if cause['f'] != 'flow':   # every credited cause passed its admission rule, and benchmarks are never causes
            entry = table[cause['f']]
            assert cause['p'] > 0 and entry.get('admitted', True) and (entry['credit_ratio'] if 'credit_basis' in entry else entry['likelihood_ratio']) >= 1.5, cause
            assert not cause['f'].startswith('lead_own_prev')
    families = {}
    for cause in event['causes']:
        if cause.get('g'):
            families.setdefault(cause['g'], []).append(cause)
    for members in families.values():   # a family counts once: its total equals the share its largest weight alone would get
        flow = next(c for c in event['causes'] if c['f'] == 'flow')
        expected = max(c['w'] for c in members) / flow['w']   # shard values are rounded to six decimals
        assert len(members) > 1 and abs(sum(c['p'] for c in members) / flow['p'] - expected) < 5e-3 * max(1, expected), members
    if 'peer_cluster' in credited:
        assert same >= 2 and same / peers >= 0.2 and '同一交易日内' in js("document.querySelector('#attr-causes').innerText")
    if 'related_shock' in credited:
        assert related and '同一一级行业内' in js("document.querySelector('#attr-causes').innerText")


def exercise():
    cdp('Page.navigate', {'url': url})
    wait("document.querySelector('#attr-status') && /载入/.test(document.querySelector('#attr-status').textContent)")
    assert js("document.querySelector('#attr-export').disabled")
    ready()
    index = hook('index')
    summary = index['summary']
    assert summary['stock_days'] == 119652 and len(summary['dates']) == 23
    assert summary['strict_down5_events'] == 13246
    assert index['metadata']['calculation_type'] == 'retrospective_in_sample_association'
    assert index['schema_version'] == 3 and index['metadata']['industry_classification']['stocks'] > 5000
    assert index['metadata']['version'] == 'attribution-v3' and 'CNRDS' in index['metadata']['supply_chain']['citation']
    assert js("document.querySelectorAll('#attr-lead-table tr[data-lead]').length") >= 4
    assert summary['stocks_with_fine_group'] > 5000 and summary['cause_profile']['down:0.05']['peer_comovement'] > 0
    for key, table in index['calibration'].items():
        for feature, entry in table['features'].items():
            if entry.get('reason') == 'no_support':
                assert entry['events_with'] == 0 and entry['others_with'] == 0 and not entry['admitted'], (key, feature)
            elif 'credit_basis' in entry:   # the credited ratio is the smallest required ratio, or nothing when one is missing
                required = [entry['likelihood_ratio']] + [entry['ratios'][name] for name in entry['credit_basis'].split('+')]
                if any(x is None for x in required):
                    assert entry['credit_ratio'] is None and not entry['admitted'] and entry['reason'] == 'not_identified', (key, feature, entry)
                else:
                    assert abs(entry['credit_ratio'] - min(required)) < 1e-9, (key, feature, entry)
                    assert not entry['admitted'] or entry['credit_ratio'] >= 1.5, (key, feature, entry)
                if entry.get('placebo') and entry['admitted']:
                    assert entry['placebo']['true'] > entry['placebo']['p95'], (key, feature, entry['placebo'])
                if feature.startswith(('chain_', 'lead_', 'news_fine')) and entry['admitted']:
                    assert entry['interval'][0] > 1 and entry['reason'] is None, (key, feature, entry)
            else:
                assert entry['credit_ratio'] == entry['likelihood_ratio'], (key, feature)
    body = js('document.body.innerText')
    assert '样本内' in body and '不是因果' in body
    first = check_selected('down', '0.05')
    assert first['t'] == 0.05
    date_value = js("document.querySelector('#attr-date').value")
    assert str(first['date']) == date_value
    labels = index['feature_labels']
    for cause in first['causes']:
        if cause['f'] != 'flow':
            assert cause['f'] in labels, cause['f']
    screenshot('causes-desktop')

    # Direction and threshold filters, industry filter, search, sort and paging.
    field('#attr-direction', 'up')
    wait("window.attributionCauses.filtered.length>0")
    up_event = check_selected('up', '0.05')
    assert up_event['r'] > 0
    count_5 = len(hook('events'))
    field('#attr-threshold', '0.02')
    wait("window.attributionCauses.events.length>" + str(count_5))
    wait("window.attributionCauses.filtered.length>0")
    count_2 = len(hook('events'))
    assert all(abs(row['r']) > 0.02 + TOLERANCE for row in hook('filtered'))
    assert any(0.02 < abs(row['r']) <= 0.03 for row in hook('events'))
    field('#attr-direction', 'down')
    field('#attr-threshold', '0.03')
    wait("window.attributionCauses.events.length<" + str(count_2) + "&&window.attributionCauses.events.length>" + str(count_5) + "&&window.attributionCauses.filtered.length>0")
    assert all(row['r'] < -0.03 - TOLERANCE for row in hook('filtered'))
    assert not any(abs(row['r']) <= 0.03 for row in hook('events'))
    sample = hook('selected')
    for ref in sample['ev']['news_company'] + sample['ev']['news_industry']:
        assert str(ref['id']) in hook('shard.news'), ref
    industries = js("[...document.querySelectorAll('#attr-industry option')].map(o=>o.value).filter(Boolean)")
    assert industries
    field('#attr-industry', industries[0])
    wait("window.attributionCauses.filtered.length>0")
    assert all(row['industry'] == industries[0] for row in hook('filtered'))
    field('#attr-industry', '')
    field('#attr-search', 'NO_SUCH_STOCK', 'input')
    wait('window.attributionCauses.filtered.length===0')
    assert any(word in js("document.querySelector('#attr-event-list').textContent") for word in ['没有', '未找到'])
    assert js("document.querySelector('#attr-export').disabled")
    click('#attr-reset')
    wait('window.attributionCauses.filtered.length>0')
    target = check_selected('down', '0.05')
    field('#attr-search', target['symbol'], 'input')
    wait('window.attributionCauses.filtered.length>0')
    assert all(row['symbol'] == target['symbol'] for row in hook('filtered'))
    click('#attr-reset')
    wait('window.attributionCauses.filtered.length>0')
    first_page = js("[...document.querySelectorAll('#attr-event-list [data-event-id]')].map(el=>el.dataset.eventId)")
    if not js("document.querySelector('#attr-next').disabled"):
        click('#attr-next')
        second_page = js("[...document.querySelectorAll('#attr-event-list [data-event-id]')].map(el=>el.dataset.eventId)")
        assert second_page and second_page != first_page
        click('#attr-prev')
    field('#attr-sort', 'specific')
    specific = [row['shares'][3] for row in hook('filtered')]
    assert specific == sorted(specific, reverse=True)
    field('#attr-sort', 'top_cause')
    tops = [max(c['p'] for c in row['causes']) for row in hook('filtered')]
    assert tops == sorted(tops, reverse=True)
    field('#attr-sort', 'magnitude')
    magnitudes = [abs(row['r']) for row in hook('filtered')]
    assert magnitudes == sorted(magnitudes, reverse=True)

    # Another date loads a different shard; its events belong to that date.
    other_date = str(summary['dates'][0])
    field('#attr-date', other_date)
    wait("window.attributionCauses.shard && String(window.attributionCauses.shard.date)===" + json.dumps(other_date))
    ready()
    assert all(str(row['date']) == other_date for row in hook('events'))
    check_selected('down', '0.05')

    # Peer co-movement and a linked company are shown with the companies behind them.
    clustered = next((row['id'] for row in hook('events') if any(c['f'].startswith('peer_cluster') for c in row['causes'])), None)
    assert clustered, 'expected at least one event with a credited peer cluster on ' + other_date
    js('window.attributionCauses.selectEvent(' + json.dumps(clustered) + ')')
    cluster_event = check_selected()
    assert cluster_event['id'] == clustered and cluster_event['ev']['peers']
    assert js("document.querySelector('#attr-relations h4 small').textContent").count('只') >= 2
    chained = next((row['id'] for row in hook('events') if sum((row['ev'].get('chain') or {}).get('same', [0, 0])) > 0), None)
    assert chained, 'expected at least one event with a supply-chain partner that moved on ' + other_date
    js('window.attributionCauses.selectEvent(' + json.dumps(chained) + ')')
    chain_event = check_selected()
    assert chain_event['id'] == chained and '客户' in js("document.querySelector('#attr-chain').innerText")
    relation_seen = False
    for row in hook('events'):
        if row['ev']['related']:
            js('window.attributionCauses.selectEvent(' + json.dumps(row['id']) + ')')
            related_event = check_selected()
            link_id = str(related_event['ev']['related'][0][1])
            link_url = hook('shard.news')[link_id]['url']
            assert js("[...document.querySelectorAll('#attr-relations a[href]')].some(a=>a.href===" + json.dumps(link_url) + ")")
            relation_seen = True
            break
    js('window.attributionCauses.selectEvent(' + json.dumps(clustered) + ')')
    js('document.querySelector("#attr-selection").scrollIntoView({block:"start",behavior:"instant"})')
    screenshot('causes-detail')

    # Export payload equals the selected event and carries the calibration table.
    js("window._originalBlobURL=URL.createObjectURL;URL.createObjectURL=blob=>{window._exportPayload=blob.text();return window._originalBlobURL(blob);};window._anchorClick=HTMLAnchorElement.prototype.click;HTMLAnchorElement.prototype.click=function(){if(!this.download)return window._anchorClick.call(this);};")
    expected = hook('exportPayload()')
    click('#attr-export')
    payload = json.loads(js('window._exportPayload', True))
    assert payload['event'] == expected['event'] and payload['calibration'] == expected['calibration']
    exported = payload['event']['ev']
    assert set(payload['relations']['movers']) == set(exported['peers'] + exported['peers_opp'] + [pair[0] for pair in exported['related']]
                                                     + [item[0] for item in (exported.get('chain') or {}).get('mv', [])])
    assert payload['schema_version'] == 3 and all(m['return'] is not None for m in payload['relations']['movers'].values())
    assert payload['pre_open_signals'] == payload['event'].get('pre', []) and 'supply_chain' in payload
    assert payload['kind'] == 'daily_event_attribution' and payload['in_sample_association'] is True and payload['simulated'] is False
    assert payload['metadata']['limitations']

    cdp('Emulation.setDeviceMetricsOverride', {'width': 390, 'height': 844, 'deviceScaleFactor': 1, 'mobile': True})
    click('#attr-reset')
    ready()
    assert js('document.documentElement.scrollWidth<=window.innerWidth+1')
    js('document.querySelector("#attr-selection").scrollIntoView({block:"start",behavior:"instant"})')
    assert js('document.documentElement.scrollWidth<=window.innerWidth+1')
    assert js("(()=>{const a=document.querySelector('#attr-selection').getBoundingClientRect(),b=document.querySelector('#attr-causes').getBoundingClientRect(),c=document.querySelector('#attr-evidence').getBoundingClientRect();return a.top>=0&&a.top<40&&a.bottom<=b.top&&b.bottom<=c.top&&[a,b,c].every(r=>r.left>=0&&r.right<=innerWidth);})()")
    screenshot('causes-mobile-detail')
    js('window.scrollTo({top:0,left:0,behavior:"instant"})')
    screenshot('causes-mobile')

    # Network failure leaves a truthful error state; recovery restores the page.
    cdp('Network.setCacheDisabled', {'cacheDisabled': True})
    cdp('Network.setBlockedURLs', {'urls': ['*/data/*']})
    cdp('Page.reload', {'ignoreCache': True})
    wait("document.querySelector('#attr-status') && /失败|错误|不可用/.test(document.querySelector('#attr-status').textContent)")
    assert not js('Boolean(window.attributionCauses?.selected)')
    assert js("document.querySelector('#attr-export').disabled")
    cdp('Network.setBlockedURLs', {'urls': []})
    cdp('Page.reload', {'ignoreCache': True})
    ready()

    evidence = js("[...document.querySelectorAll('a[href]')].find(el=>el.getAttribute('href').split('?')[0]==='evidence.html')?.href")
    assert evidence and urlsplit(evidence).netloc == site_origin
    demo = js("[...document.querySelectorAll('a[href]')].find(el=>el.getAttribute('href').split('?')[0]==='demo.html')?.href")
    assert demo and urlsplit(demo).netloc == site_origin

    # The data-sources page lists every route, links token rotation to GitHub and never shows a secret.
    sources = js("[...document.querySelectorAll('a[href]')].find(el=>el.getAttribute('href').split('?')[0]==='sources.html')?.href")
    assert sources and urlsplit(sources).netloc == site_origin
    cdp('Page.navigate', {'url': sources})
    wait("window.attributionSources?.data && document.querySelector('#sources-status').hidden")
    manifest = js('window.attributionSources.data')
    assert len(manifest['sources']) >= 5 and js("document.querySelectorAll('#sources-list .source-card').length") == len(manifest['sources'])
    assert js("document.querySelector('#link-secrets').href").startswith('https://github.com/') and 'settings/secrets/actions' in js("document.querySelector('#link-secrets').href")
    assert 'actions/workflows/' in js("document.querySelector('#link-workflow').href")
    page_text = js('document.body.innerText')
    assert '数据接入' in page_text and 'DATAYES_API_TOKEN' in page_text
    import re as _re
    assert not _re.search(r'\b[0-9a-f]{32,}\b', page_text), 'secret-like string on sources page'
    assert js('document.documentElement.scrollWidth<=window.innerWidth+1')
    screenshot('sources-mobile')
    cdp('Emulation.setDeviceMetricsOverride', {'width': 1480, 'height': 1060, 'deviceScaleFactor': 1, 'mobile': False})
    cdp('Page.reload', {'ignoreCache': True})
    wait("window.attributionSources?.data && document.querySelector('#sources-status').hidden")
    assert js('document.documentElement.scrollWidth<=window.innerWidth+1')
    screenshot('sources-desktop')

    # The progress-and-roadmap page renders every requirement, the make-up adds to one, and the published tests match the index.
    roadmap = js("[...document.querySelectorAll('a[href]')].find(el=>el.getAttribute('href').split('?')[0]==='roadmap.html')?.href")
    assert roadmap and urlsplit(roadmap).netloc == site_origin
    cdp('Page.navigate', {'url': roadmap})
    wait("window.attributionRoadmap?.data && document.querySelector('#roadmap-status').hidden")
    plan = js('window.attributionRoadmap.data')
    assert len(plan['requirements']) == 14 and js("document.querySelectorAll('#roadmap-table .requirement').length") == 14
    assert all(r['status'] in ('done', 'partial', 'missing') and r['asks'] and r['now'] and r['can_do'] and r['needs'] for r in plan['requirements'])
    assert abs(plan['makeup']['total'] - 1) < 1e-4 and plan['makeup']['events'] == summary['strict_down5_events']
    assert js("document.querySelectorAll('#roadmap-makeup [data-makeup]').length") == len(plan['makeup']['rows'])
    assert js("document.querySelectorAll('#roadmap-tests tr[data-test]').length") == len(plan['tests']['rows']) + 1
    for row in plan['tests']['rows']:   # the page repeats the published calibration, it does not restate it from memory
        tag = {'lead_chain_filing': ('neg', 'pos')}.get(row['feature'], ('down', 'up'))
        for side, key, name in (('down', 'down:0.05', tag[0]), ('up', 'up:0.05', tag[1])):
            entry = index['calibration'][key]['features'][row['feature'] + ':' + name]
            assert row[side]['credit'] == entry['credit_ratio'] and row[side]['admitted'] == bool(entry.get('admitted')), (row['feature'], side)
    assert plan['tests']['admitted'] == sum(bool(e.get('admitted')) for t in index['calibration'].values() for f, e in t['features'].items()
                                            if f.split(':')[0].startswith(('chain_', 'lead_', 'news_fine')))
    text = js('document.body.innerText')
    assert '至少 5 个交易日' in text and '样本内' in text and '以原文为准' in text
    assert js('document.documentElement.scrollWidth<=window.innerWidth+1')
    screenshot('roadmap-desktop')
    cdp('Emulation.setDeviceMetricsOverride', {'width': 390, 'height': 844, 'deviceScaleFactor': 1, 'mobile': True})
    cdp('Page.reload', {'ignoreCache': True})
    wait("window.attributionRoadmap?.data && document.querySelector('#roadmap-status').hidden")
    assert js('document.documentElement.scrollWidth<=window.innerWidth+1')
    screenshot('roadmap-mobile')
    cdp('Emulation.setDeviceMetricsOverride', {'width': 1480, 'height': 1060, 'deviceScaleFactor': 1, 'mobile': False})

    # The early-warning pilot page repeats the result file: counts add up, every list has the same size, and the page says what it is not.
    cdp('Page.reload', {'ignoreCache': True})
    wait("window.attributionRoadmap?.data && document.querySelector('#roadmap-status').hidden")
    pilot_url = js("[...document.querySelectorAll('a[href]')].find(el=>el.getAttribute('href').split('?')[0]==='warning.html')?.href")
    assert pilot_url and urlsplit(pilot_url).netloc == site_origin
    cdp('Page.navigate', {'url': pilot_url})
    pilot_ready = "window.warningPilot?.state.results && document.querySelector('#warn-status').hidden"
    wait(pilot_ready)
    pilot = json.loads((ROOT / 'data/warning/results.json').read_text(encoding='utf-8'))
    lists_file = json.loads((ROOT / 'data/warning/lists.json').read_text(encoding='utf-8'))
    assert hashlib.sha256((ROOT / 'data/warning/lists.json').read_bytes()).hexdigest() == pilot['lists_sha256']
    days, names, size = pilot['warning_days'], pilot['list_names'], pilot['params']['list_size']
    assert len(days) == 8 and lists_file['warning_days'] == days and all(len(d['rankings'][n]) >= size for d in lists_file['daily'] for n in names)
    for spec in pilot['specs'].values():
        for entry in list(spec['lists'].values()) + list(spec['base'].values()):
            total = entry['total']
            assert sum(total[c] for c in pilot['classes']) == total['warnings'] and total['judged'] == total['early'] + total['late'] + total['none']
            assert sum(d['early'] for d in entry['per_day']) == total['early'] and sum(d['warnings'] for d in entry['per_day']) == total['warnings']
        assert all(spec['lists'][n]['total']['warnings'] == size * len(days) for n in names)
        assert spec['base']['pool']['total']['early'] == spec['base']['strong_pool']['total']['early']
    def result_rows():
        return js("[...document.querySelectorAll('#warn-results tbody tr')].map(tr=>[tr.dataset.list,...[...tr.cells].slice(1,8).map(td=>Number(td.innerText.replace(/,/g,'')))])")
    for spec_name in ('adaptive', 'uniform', 'single'):
        js(f"document.querySelector('#warn-specs button[data-spec=\"{spec_name}\"]').click()")
        wait(f"window.warningPilot.state.spec==='{spec_name}'")
        shown = result_rows()
        assert [row[0] for row in shown] == names + ['pool', 'strong_pool']
        for row in shown:
            total = (pilot['specs'][spec_name]['lists'].get(row[0]) or pilot['specs'][spec_name]['base'][row[0]])['total']
            assert row[1:] == [total[k] for k in ('warnings', 'judged', 'early', 'late', 'none', 'undetermined', 'unsellable')], (spec_name, row)
        assert js("document.querySelectorAll('#warn-diff tr[data-diff]').length") == len(pilot['specs'][spec_name]['differences'])
        assert js("document.querySelectorAll('#warn-events tr[data-list]').length") == len(names)
        assert js("document.querySelectorAll('#warn-days tbody tr').length") == len(names) + 3
    js("document.querySelector('#warn-specs button[data-spec=\"adaptive\"]').click()")
    pilot_warnings = json.loads((ROOT / 'data/warning/warnings.json').read_text(encoding='utf-8'))
    assert pilot_warnings['lists_sha256'] == pilot['lists_sha256']
    for day, saved in zip(pilot_warnings['days'], lists_file['daily']):      # the published warnings are the saved lists, in order
        assert day['date'] == saved['date'] and all([row[0] for row in day['lists'][n]] == saved['rankings'][n][:size] for n in names)
    assert js("document.querySelectorAll('#warn-viewer tbody tr').length") == size
    js("const s=document.querySelector('#warn-list');s.value='recent_fall';s.dispatchEvent(new Event('change'))")
    shown_codes = js("[...document.querySelectorAll('#warn-viewer tbody tr')].map(tr=>tr.dataset.code)")
    assert shown_codes == lists_file['daily'][0]['rankings']['recent_fall'][:size]
    assert js("document.querySelectorAll('#warn-viewer tr[data-class=early]').length") == 0     # a stock already falling is never an early detection
    assert js("document.querySelectorAll('#warn-samples .sample').length") == len(pilot['samples']) > 0
    text = js('document.body.innerText')
    assert all(pilot['events'][s]['detection'][n]['detected_and_classed_early'] <= pilot['events'][s]['detection'][n]['detected'] <= pilot['events'][s]['recall_upper_bound']
               for s in pilot['events'] for n in names)
    assert pilot['specs']['adaptive']['lists']['recent_fall']['not_weak'] == 0 and all(pilot['specs']['adaptive']['lists'][n]['not_weak'] == size * len(days) for n in names[2:])
    for phrase in ('不是对方法好坏的检验', '本页不评估', '以原文为准', '不是置信区间', '不表示因果', '定义造成的', '同一段行情'):
        assert phrase in text, phrase
    assert js('document.documentElement.scrollWidth<=window.innerWidth+1')
    screenshot('warning-desktop')
    cdp('Emulation.setDeviceMetricsOverride', {'width': 390, 'height': 844, 'deviceScaleFactor': 1, 'mobile': True})
    cdp('Page.reload', {'ignoreCache': True})
    wait(pilot_ready)
    assert js('document.documentElement.scrollWidth<=window.innerWidth+1')
    screenshot('warning-mobile')
    cdp('Emulation.setDeviceMetricsOverride', {'width': 1480, 'height': 1060, 'deviceScaleFactor': 1, 'mobile': False})
    return {
        'stock_days': summary['stock_days'], 'events_total': summary['events_total'],
        'strict_down5_events': summary['strict_down5_events'],
        'probability_mass_conserved': 'passed', 'filters_sort_pagination': 'passed',
        'peer_block_matches_movers': 'passed', 'supply_chain_block': 'passed', 'pre_open_signals': 'passed', 'linked_company_article_shown': 'passed' if relation_seen else 'no linked company on the checked date',
        'date_shards': 'passed', 'export_matches_selection': 'passed',
        'loading_and_fetch_failure': 'passed', 'mobile_width': 390, 'mobile_layout': 'passed',
        'sources_page_without_secrets': 'passed', 'roadmap_page': 'passed', 'warning_pilot_page': 'passed',
    }


try:
    deadline = time.time() + 20
    while not (profile / 'DevToolsActivePort').exists():
        assert time.time() < deadline, 'Browser startup failed'
        time.sleep(.2)
    port = (profile / 'DevToolsActivePort').read_text().splitlines()[0]
    targets = json.load(urllib.request.urlopen('http://127.0.0.1:' + port + '/json'))
    target = next(target for target in targets if target['type'] == 'page')
    ws = websocket.create_connection(target['webSocketDebuggerUrl'], suppress_origin=True, timeout=30)
    cdp('Runtime.enable')
    cdp('Network.enable')
    cdp('Page.enable')
    cdp('Emulation.setDeviceMetricsOverride', {'width': 1480, 'height': 1060, 'deviceScaleFactor': 1, 'mobile': False})
    checks = exercise()
    assert not errors, errors
    network = [request for request in requests if request.startswith(('http:', 'https:'))]
    assert all(urlsplit(request).netloc == site_origin for request in network), network
    assert not any('/api/' in urlsplit(request).path for request in network), network
    assert asset_hashes() == initial_asset_hashes, 'Site assets changed during browser checks; rerun checks.'
    report = {
        'status': 'passed', 'deployment': 'public_https' if url.startswith('https:') else 'local_subpath',
        **checks, 'api_network_requests': 0, 'external_network_requests': 0, 'javascript_errors': errors,
        'asset_sha256': initial_asset_hashes,
    }
    suffix = 'causes-browser-live' if url.startswith('https:') else 'causes-browser'
    (OUT / (suffix + '.json')).write_text(json.dumps(report, indent=2), encoding='utf-8')
    print(json.dumps({key: report[key] for key in ['status', 'deployment', 'events_total', 'strict_down5_events']}))
finally:
    if ws:
        try:
            cdp('Browser.close')
        except Exception:
            pass
        ws.close()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.terminate()
        proc.wait(timeout=5)
    server.shutdown()
    server.server_close()
    assert profile.parent == Path(tempfile.gettempdir()).resolve()
    assert profile.name.startswith('attribution-causes-browser-')
    shutil.rmtree(profile, ignore_errors=True)
