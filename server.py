"""Local shop server. Loopback by default; the shop network is an explicit option."""
import hashlib
from zipfile import BadZipFile, ZipFile
import zlib
import json
import os
import secrets
import subprocess
import sys
import threading
import time
import uuid
import copy
import socket
import shutil
import sqlite3
import ssl
import workload
import nest_counter
import jeez_insights
import output_gate
import output_pairing
import output_link
import output_remote
import telemetry
import telemetry_sender
import stock_output
import material_inventory
import macos_service_runtime
import illustrator_bridge
import shop_auth
import shop_members
import job_workspaces
import job_drafts
import sticker_library
from import_limits import request_limit
import print_export
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs, unquote
from production import manifest, make_package
from folder_queue import FolderQueue, real_directory
from output_folder import OutputFolder, stage_pack
from nesting import validate_fill_jobs_shape, validate_request
from shop_profiles import validate_profile, inspect_output
from app_info import VERSION
from shop_deploy import OUTPUT_NOTE, WARNING, approve_source_root, default_hot_folder, host_name, issues_url, lan_addresses, load_shop, output_network_status, output_status, peek_latest, pull_latest, save_shop, shop_name_allowed, support_email, updates_allowed, EZ_PRESET

ROOT = Path(__file__).resolve().parent
_STATIC_CACHE = {}


def remove_import_temp(path):
    """Windows may briefly retain a scan/worker handle on a large upload."""
    for attempt in range(50):
        try:
            path.unlink(missing_ok=True)
            return
        except PermissionError:
            if attempt == 49:
                raise
            time.sleep(0.1)


def static_bytes(name):
    """Read a shop file, retrying when Windows briefly locks it."""
    cached = _STATIC_CACHE.get(name)
    if cached is not None:
        return cached
    path = ROOT / name
    last = None
    for _ in range(8):
        try:
            data = path.read_bytes()
        except OSError as error:
            last = error
            time.sleep(0.05)
            continue
        _STATIC_CACHE[name] = data
        return data
    raise last


WORK = Path(os.environ.get('EZ_NEST_DATA', ROOT / '.local')).resolve()
WORK.mkdir(parents=True, exist_ok=True)
TOKEN = secrets.token_urlsafe(32)
LOCK = threading.Lock()
OPERATIONS = threading.RLock()
from update_queue import UpdateQueue
UPDATE_QUEUE = UpdateQueue()
UPDATE_CHECK = {}
UPDATE_WAKE = threading.Event()
STATE = {'status': 'idle'}
PROCESS = None
PORT = int(os.environ.get('EZ_NEST_PORT', '8765'))
HOST = os.environ.get('EZ_NEST_HOST', '127.0.0.1')
LAN = os.environ.get('EZ_NEST_LAN', '') == '1'
TLS = False
TLS_CONTEXT = None


def _protect_tls_key(path):
    """Refuse a POSIX key other accounts can read. On Windows, tighten the ACL."""
    if os.name == 'nt':
        command = ['icacls', str(path), '/inheritance:r', '/grant:r', '*S-1-5-18:(R)', '*S-1-5-32-544:(R)']
        user = os.environ.get('USERNAME', '')
        if user and all(mark not in user for mark in '*?"<>|'):
            command.extend(['/grant:r', user + ':(R)'])
        service = subprocess.run(command + ['/grant:r', 'eznest-svc:(R)'], capture_output=True)
        if service.returncode != 0:
            narrowed = subprocess.run(command, capture_output=True)
            if narrowed.returncode != 0:
                raise ValueError(
                    'Could not restrict the TLS private key. Run: '
                    'icacls KEY /inheritance:r /grant:r *S-1-5-18:(R) *S-1-5-32-544:(R) eznest-svc:(R)'
                )
        return
    if path.stat().st_mode & 0o077:
        raise ValueError(
            'The TLS private key is readable by the group or by other accounts. '
            f'Run: chmod 600 {path}'
        )


def configure_tls(cert=None, key=None):
    """Optional local HTTPS. Both files are required. Empty values leave HTTP."""
    global TLS, TLS_CONTEXT
    cert = (cert or '').strip()
    key = (key or '').strip()
    if not cert and not key:
        TLS = False
        TLS_CONTEXT = None
        return
    if not cert or not key:
        raise ValueError('Set both the TLS certificate and the TLS key, or neither.')
    cert_path, key_path = Path(cert), Path(key)
    if not cert_path.is_file() or not key_path.is_file() or cert_path.is_symlink() or key_path.is_symlink():
        raise ValueError('The TLS certificate and key must be regular files on this computer.')
    _protect_tls_key(key_path)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))
    TLS_CONTEXT = context
    TLS = True


def _approved_source_roots():
    return load_shop(WORK)['sourceRoots']


FOLDER = FolderQueue(WORK / 'production-folder.json', approved=_approved_source_roots)
FOLDER_LOCK = threading.Lock()
OUTPUT = OutputFolder(WORK / 'output-folder.json')
DOCUMENT_LOCK = threading.Lock()


def job_state():
    workspace = job_workspaces.CURRENT.get()
    return workspace.state if workspace is not None else STATE


def job_root():
    workspace = job_workspaces.CURRENT.get()
    return workspace.directory if workspace is not None else WORK


def job_lock():
    workspace = job_workspaces.CURRENT.get()
    return workspace.lock if workspace is not None else LOCK


def job_process():
    workspace = job_workspaces.CURRENT.get()
    return workspace.process if workspace is not None else PROCESS


def set_job_process(process):
    global PROCESS
    workspace = job_workspaces.CURRENT.get()
    if workspace is None:
        PROCESS = process
    else:
        workspace.process = process


def shop_work_state():
    """Updates must consider every designer, not only the host's own layout."""
    states = [STATE] + [item.state for item in job_workspaces.all_for(WORK)]
    if any(state.get('status') == 'running' for state in states) or DOCUMENT_LOCK.locked():
        return {'status': 'running'}
    if any(state.get('status') == 'ready' and not state.get('deliveryCompleted') for state in states):
        return {'status': 'ready', 'deliveryCompleted': False}
    return {'status': 'idle'}


def active_search_count():
    processes = [PROCESS] + [item.process for item in job_workspaces.all_for(WORK)]
    return sum(process is not None and process.poll() is None for process in processes)


def shop_status():
    saved = load_shop(WORK)
    build_id = ''
    if getattr(sys, 'frozen', False):
        try:
            trial = json.loads((Path(sys.executable).parent.parent / 'BUILD.json').read_text(encoding='utf-8'))
            value = trial.get('buildId', '')
            if isinstance(value, str) and len(value) <= 64 and all(c.isalnum() or c in '-._' for c in value):
                build_id = value
        except (OSError, ValueError):
            pass
    running = LAN and HOST == '0.0.0.0'
    name = host_name()
    named_shop = shop_members.configured(WORK)
    return {
        'version': VERSION,
        'buildId': build_id,
        'onyxPc': saved['onyxPc'],
        'lan': saved['lan'],
        'updates': saved['updates'],
        'channel': saved['channel'],
        'testChannel': saved['channel'] == 'test',
        'outputNetwork': saved['outputNetwork'],
        'outputNote': OUTPUT_NOTE,
        'outputShare': output_network_status(saved),
        'setupComplete': saved['setupComplete'],
        'setupDismissed': saved['setupDismissed'],
        'printer': saved['printer'],
        'units': saved['units'],
        'thru': saved['thru'],
        'kiss': saved['kiss'],
        'hotFolder': saved['hotFolder'],
        'preset': EZ_PRESET,
        'issuesUrl': issues_url(WORK),
        'supportEmail': support_email(),
        'runningLan': running,
        'restart': saved['lan'] != running,
        'lanWaiting': os.environ.get('EZ_NEST_LAN_WAITING') == 'pin' and not running,
        'shopCreated': named_shop,
        'port': PORT,
        'name': name,
        'addresses': lan_addresses(),
        'url': f'http://{name}:{PORT}/web',
        'warning': 'Invite teammates from Your shop. Joined members can use shared stock and send jobs. Keep guest WiFi separate.' if named_shop else WARNING,
        'hotFolderDefault': default_hot_folder(saved['onyxPc']),
        'shareStockSummary': saved['shareStockSummary'],
        'showRollNames': saved['showRollNames'],
        **output_status(WORK),
    }


def apply_web_export(job, data):
    """Apply gear choices to the first freeze. Later sends reuse the same bytes."""
    if not isinstance(data, dict):
        return
    settings = job.setdefault('settings', {})
    if 'autoBleedMm' in data and data['autoBleedMm'] is not None:
        value = data['autoBleedMm']
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError('Auto bleed must be from 0 to 25 mm.')
        value = float(value)
        if value != value or value < 0 or value > 25:
            raise ValueError('Auto bleed must be from 0 to 25 mm.')
        settings['autoBleedMm'] = value
    if 'drawRegmarks' in data and data['drawRegmarks'] is not None:
        if not isinstance(data['drawRegmarks'], bool):
            raise ValueError('Registration marks are on or off.')
        settings['drawRegmarks'] = data['drawRegmarks']
    if data.get('cutMapping') and isinstance(job.get('outputProfile'), dict):
        from cut_mapping import validate
        job['outputProfile']['cutMapping'] = validate(data['cutMapping'])


def batch_output_check(job):
    if job.get('documentSources'):
        from pdf_io import output_check
        return output_check(job, job_root()/'documents')
    return inspect_output(job['outputProfile']) if job.get('outputProfile') else None


def persist_state():
    if job_state().get('status') == 'ready':
        snapshot = {k:v for k,v in job_state().items() if k not in ('output','incumbent')}
        temporary = job_root() / 'session.tmp'
        temporary.write_text(json.dumps(snapshot), encoding='utf-8')
        temporary.replace(job_root() / 'session.json')


def record_workload(kind):
    # A statistics failure must not turn a successful delivery into a failed Send.
    try:
        ident = illustrator_bridge.tracking_id(job_state().get('job', {}), job_state()['id'])
        workload.record(WORK, ident, kind, job_state()['result'])
        job_state().pop('trackingWarning', None)
    except (OSError, sqlite3.Error, ValueError):
        job_state()['trackingWarning'] = 'Local activity could not be saved. Check available disk space and folder permissions.'
    if kind == 'prepared':
        record_telemetry('nest.committed')
    elif kind == 'sent_to_folder':
        # A default save folder may be ordinary storage, not a RIP queue.
        try:
            hot = load_shop(WORK).get('hotFolder')
            is_hot = bool(hot and OUTPUT.root and Path(hot).resolve() == OUTPUT.root.resolve())
        except Exception:
            is_hot = False
        record_telemetry('nest.sent_to_print' if is_hot else 'nest.exported')
    elif kind == 'removed_from_folder':
        record_telemetry('nest.removed_from_folder')


def telemetry_paused():
    if UPDATE_QUEUE.stopping:
        return True
    # The optional Mac shop-service companion closes admission durably across
    # restart/recovery. Its absence in a claimed service environment fails closed.
    if os.environ.get('EZ_NEST_MACOS_SERVICE') == '1':
        try:
            from macos_service_runtime import maintenance
        except ImportError:
            return True
        return maintenance()
    return False


def record_telemetry(kind):
    if kind == 'nest.exported':
        jeez_insights.record(WORK,'exports')
    # Observability cannot break a valid nest, export or print-folder delivery.
    try:
        telemetry.observe(WORK, job_state()['id'], job_state()['job'], job_state()['result'], kind)
        job_state().pop('telemetryWarning', None)
    except Exception:
        job_state()['telemetryWarning'] = 'Local job tracking could not be saved. The layout and file operation are unaffected.'


def restore_state():
    try:
        saved = json.loads((job_root() / 'session.json').read_text(encoding='utf-8'))
        if saved.get('status') == 'ready':
            from engine import validate_result
            validate_result(saved['job'], saved['result'])
            job_state().update(saved)
    except (OSError, ValueError, KeyError, TypeError):
        pass


def finish_search(payload):
    incumbent = job_state().pop('incumbent', None)
    if not payload.get('ok'):
        jeez_insights.record(WORK, 'nestErrors')
    search_seconds = job_state().get('job', {}).get('settings', {}).get('seconds')
    def score(result):
        fillers = sum(s['pieces'] for s in result.get('fillSummary', []))
        return (-fillers, result['usedLength'])
    extends_gang_run = (incumbent and incumbent['result'].get('fillSummary') is not None
                       and payload.get('ok') and payload['result']['usedLength'] > incumbent['result']['usedLength'] + .001)
    if incumbent and (not payload.get('ok') or extends_gang_run or score(payload['result']) >= score(incumbent['result'])):
        job_state().clear()
        job_state().update(incumbent)
        job_state()['note'] = 'Kept your best layout; this search did not improve it.' if payload.get('ok') else 'Kept your best layout; the new search could not return a valid improvement.'
    else:
        job_state().update(status='ready' if payload['ok'] else 'error', **payload)
        if incumbent:
            job_state()['note'] = 'Found a better layout.'
    if incumbent and job_state().get('status') == 'ready':
        if search_seconds is not None:
            job_state()['job']['settings']['seconds'] = search_seconds
            if job_state().get('requestJob'):
                job_state()['requestJob']['settings']['seconds'] = search_seconds
        # Only compare equal quantities. Filler jobs can trade length for more
        # pieces, which is not a like-for-like material saving.
        if score(job_state()['result'])[0] == score(incumbent['result'])[0]:
            baseline = incumbent.get('nestSavings', {}).get('baselineLengthMm', incumbent['result']['usedLength'])
            saved = max(0, baseline - job_state()['result']['usedLength'])
            job_state()['nestSavings'] = {'baselineLengthMm': baseline, 'savedLengthMm': saved,
                                    'percent': 100 * saved / baseline if baseline > 0 else 0}
        else:
            job_state().pop('nestSavings', None)
    if job_state().get('status') == 'ready' and job_state().get('job', {}).get('productionJobs'):
        job_state()['manifest'] = manifest(job_state()['job'], job_state()['result'], job_state()['id'])
        check=batch_output_check(job_state()['job'])
        if check: job_state()['manifest']['outputCheck']=check
    if job_state().get('status') == 'ready':
        if payload.get('ok'):
            jeez_insights.record(WORK, 'improvements' if incumbent else 'layouts',
                *(['gangRuns'] if not incumbent and job_state().get('result', {}).get('fillSummary') else []))
        record_telemetry('nest.created')
        try:
            nest_counter.record(WORK, job_state()['id'], (incumbent or {}).get('id'))
            job_state().pop('counterWarning', None)
        except Exception:
            job_state()['counterWarning'] = 'Your layout is ready, but the shop counter could not be saved.'
    persist_state()


class Handler(BaseHTTPRequestHandler):
    # HTTP/1.1 so a stylesheet or script queued on the same connection is answered.
    # Closing after the page was dropping that next file on Windows.
    protocol_version = 'HTTP/1.1'
    timeout = 30

    def log_message(self, *args):
        pass

    def send(self, status, data, mime='application/json', filename=None, extra_headers=None):
        body = json.dumps(data).encode() if mime == 'application/json' else data
        self.send_response(status)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        if filename:
            self.send_header('Content-Disposition', f'attachment; filename="{filename}"')
        for key, value in extra_headers or ():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)
        self.wfile.flush()

    SECURITY_HEADERS = (
        ('X-Content-Type-Options', 'nosniff'),
        ('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'"),
    )

    def end_headers(self):
        # Every response, including errors the base class writes itself (HEAD, bad requests).
        for key, value in self.SECURITY_HEADERS:
            self.send_header(key, value)
        super().end_headers()

    def local_name(self, value):
        name, separator, port = (value or '').partition(':')
        if not separator:
            return False
        if name in ('127.0.0.1', 'localhost'):
            return port == str(PORT)
        if not LAN or port != str(PORT):
            return False
        return shop_name_allowed(name)

    def allowed(self):
        # This server accepts direct connections only. A proxy running on the
        # host must not inherit host authority from its loopback socket.
        for name in self.headers:
            name = name.lower()
            if name in ('forwarded', 'via', 'x-real-ip') or name.startswith(('cf-', 'x-forwarded-')):
                self.close_connection = True
                return False
        return self.local_name(self.headers.get('Host'))

    def client_ip(self):
        address = getattr(self, 'client_address', None)
        if not address:
            return '127.0.0.1'
        return shop_auth.normalize_ip(address[0])

    def loopback_client(self):
        if not getattr(self, 'client_address', None):
            return True
        return self.client_ip() in ('127.0.0.1', '::1')

    def host_browser_on_lan(self):
        """Recognize the host's own LAN connection, never a forwarded header.

        Only used to redirect its welcome page to loopback. API authorization
        stays loopback-only and joined members keep their existing workspace.
        """
        if not LAN or TLS or self.loopback_client():
            return False
        try:
            local = shop_auth.normalize_ip(self.connection.getsockname()[0])
            return local not in ('0.0.0.0', '::', '127.0.0.1', '::1') and self.client_ip() == local
        except (AttributeError, OSError, ValueError):
            return False

    def route_path(self):
        path = urlparse(self.path).path or '/'
        if path == '/web/':
            return '/web'
        return path

    def token_ok(self):
        supplied = self.headers.get('X-EZ-Token') if self.headers else None
        if not isinstance(supplied, str) or not supplied:
            return False
        try:
            return secrets.compare_digest(supplied, TOKEN)
        except (TypeError, ValueError):
            return False

    def cookie_ok(self):
        try:
            if shop_members.configured(WORK):
                token = shop_auth.read_cookie(self.headers.get('Cookie'), shop_members.COOKIE)
                return shop_members.member(WORK, token) is not None
        except (OSError, sqlite3.Error):
            return False
        if not shop_auth.lan_sessions_allowed(WORK):
            # PIN removed, damaged or replaced while running: no shop-network session stays valid.
            return False
        header = self.headers.get('Cookie') if self.headers else None
        return shop_auth.session_valid(shop_auth.read_cookie(header), self.client_ip())

    def authenticated(self):
        # The write token stays on the host. A designer browser uses the PIN cookie.
        if self.loopback_client() and self.token_ok():
            return True
        return self.cookie_ok()

    def origin_ok(self, origin):
        scheme = 'https://' if TLS else 'http://'
        if not isinstance(origin, str) or not origin.startswith(scheme):
            return False
        rest = origin[len(scheme):]
        if not rest or '/' in rest:
            return False
        return self.local_name(rest)

    def browser_site_ok(self, method=None):
        """Accept a page that is actually this computer.

        HTTPS and localhost send Sec-Fetch-Site. A plain network address does
        not, and a same-origin GET there also omits Origin. A request that
        names another site, including Origin: null, is refused. A state
        change still needs a matching Origin or Sec-Fetch-Site: same-origin,
        unless it comes from this computer with neither header (the launcher,
        Illustrator, or the update helper).
        """
        origin = self.headers.get('Origin') if self.headers else None
        fetch_site = (self.headers.get('Sec-Fetch-Site') or '').strip().casefold() if self.headers else ''
        origin_matches = bool(origin) and self.origin_ok(origin)
        fetch_matches = fetch_site == 'same-origin'
        if origin and not origin_matches:
            return False
        if fetch_site and not fetch_matches:
            return False
        if origin_matches or fetch_matches:
            return True
        if method is None:
            method = getattr(self, 'command', '')
        if not origin and not fetch_site and method in ('GET', 'HEAD'):
            return True
        return self.loopback_client()

    def access_removed(self):
        """A member cookie is present, but that person is no longer in the shop."""
        if not shop_members.configured(WORK):
            return False
        token = shop_auth.read_cookie(self.headers.get('Cookie') if self.headers else None, shop_members.COOKIE)
        if not token:
            return False
        try:
            return shop_members.member(WORK, token) is None
        except (OSError, sqlite3.Error):
            return False

    def session_body(self):
        local = self.loopback_client()
        body = {
            'app': 'eznest',
            'version': VERSION,
            'pid': os.getpid(),
            'shopService': macos_service_runtime.active(),
            'maintenance': macos_service_runtime.maintenance(),
            'localSave': local and print_export.native_save_available(),
            'localPC': local,
            'authenticated': bool(local or self.authenticated()),
            'pinConfigured': shop_auth.pin_configured(WORK),
            'pinWeak': shop_auth.pin_is_weak(WORK),
            'tls': TLS,
            'shopIdentity': shop_members.status(WORK),
            'shopNetwork': LAN,
            'shopAddress': f'{"https" if TLS else "http"}://{host_name()}:{PORT}/' if local and LAN else None,
            'outputConnection': output_gate.public_status(WORK, local),
            'outputLink': output_gate.link_status(WORK, local),
            'accessRemoved': (not local) and self.access_removed(),
            'recoveryState': shop_members.recovery_state(WORK, shop_auth.read_cookie(self.headers.get('Cookie'), shop_members.RECOVERY_COOKIE)) if not local else None,
        }
        if local:
            body['localDataId'] = os.environ.get('EZ_NEST_LOCAL_ID')
            body['token'] = TOKEN
            body['pinAlert'] = shop_auth.alert_status()
        return body

    def workspace_owner(self):
        header = self.headers.get('Cookie') if self.headers else None
        if shop_members.configured(WORK):
            member = shop_members.member(WORK, shop_auth.read_cookie(header, shop_members.COOKIE))
            if member:
                return 'member-' + member['id']
        elif not self.loopback_client() and self.cookie_ok():
            # Legacy PIN shops have a separate working job per signed-in browser.
            cookie = shop_auth.read_cookie(header)
            return 'browser-' + hashlib.sha256(cookie.encode()).hexdigest()
        # Preserve the host's pre-upgrade job and Illustrator integration at WORK.
        # Unauthenticated remote requests are rejected before any job route runs.
        return None

    def do_GET(self):
        try:
            with job_workspaces.select(WORK, self.workspace_owner(), restore_state):
                return self._get()
        except (OSError, sqlite3.Error):
            return self.send(503, {'error':'Your job workspace is temporarily unavailable. Try again shortly.'})

    def _get(self):
        if not self.allowed():
            return self.send(403, {'error': 'Invalid host'})
        path = self.route_path()
        if path in ('/', '/web') and self.host_browser_on_lan() and not self.cookie_ok():
            query = urlparse(self.path).query
            target = f'http://127.0.0.1:{PORT}/' + ('?' + query if query else '')
            return self.send(307, b'', 'text/plain; charset=utf-8',
                             extra_headers=(('Location', target),))
        if path == '/web':
            # Older installers and Illustrator links keep working at the one app entry.
            query = urlparse(self.path).query
            target = '/' + ('?' + query if query else '')
            return self.send(307, b'', 'text/plain; charset=utf-8',
                             extra_headers=(('Location', target),))
        if path == '/api/session':
            if not self.browser_site_ok('GET'):
                return self.send(403, {'error': 'Invalid session'})
            token = shop_auth.read_cookie(self.headers.get('Cookie'), shop_members.COOKIE)
            remembered = shop_members.member(WORK, token, renew=True)
            headers = [('Set-Cookie', shop_members.cookie(token, secure=TLS))] if remembered else None
            return self.send(200, self.session_body(), extra_headers=headers)
        if path.startswith('/api/'):
            if path == '/api/health':
                if not self.loopback_client():
                    return self.send(403, {'error': 'Open health on the shop computer.'})
                return self.send(200, {'ok': True, 'app': 'eznest'})
            if not self.loopback_client() and not self.authenticated():
                if self.access_removed():
                    note = 'Your access was removed.'
                elif shop_members.configured(WORK):
                    note = 'Open Your shop to join with a new invitation.'
                else:
                    note = 'Enter the shop PIN on this computer.'
                return self.send(403, {'error': note})
            if not self.loopback_client() and (path == '/api/shop' or path == '/api/folder' or path.startswith('/api/folder/')):
                return self.send(403, {'error': 'Open this on the shop computer.'})
        if path == '/api/changelog':
            import installer_update
            return self.send(200, {'version': VERSION, 'entries': installer_update.changelog_entries(ROOT)})
        if path == '/api/shop-members':
            try:
                return self.send(200, shop_members.status(WORK, admin=self.loopback_client(), include_members=True))
            except (OSError, sqlite3.Error):
                return self.send(503, {'error': 'Shop access is unavailable. Check the host PC.'})
        if path == '/api/update':
            if macos_service_runtime.active():
                import macos_update
                try:
                    info = macos_update.start(WORK) if parse_qs(urlparse(self.path).query).get('refresh') == ['1'] else macos_update.status(WORK)
                except (OSError, ValueError, subprocess.SubprocessError):
                    info = macos_update.status(WORK)
                info.update(localPC=self.loopback_client(), serverPid=os.getpid())
                return self.send(200, info)
            import installer_update
            refresh = parse_qs(urlparse(self.path).query).get('refresh', ['0'])[0] == '1'
            if refresh and self.loopback_client():
                info = peek_latest(WORK, VERSION)
            else:
                info = {'ok': True, 'current': VERSION, 'updateAvailable': False, 'latest': VERSION, 'message': '', 'error': None}
                if updates_allowed(WORK):
                    info.update(UPDATE_CHECK)
            info.update(installer_update.local_state(WORK, installer_update.install_root()))
            import managed_update
            info['managedSupported'] = managed_update.supported(installer_update.install_root())
            with OPERATIONS:
                info.update(UPDATE_QUEUE.status())
            info['localPC'] = self.loopback_client()
            info['checksEnabled'] = updates_allowed(WORK)
            info['serverPid'] = os.getpid()
            info['managedResult'] = installer_update.read_json(WORK/'updates'/'managed-result.json')
            info['notes'] = installer_update.current_notes(ROOT, VERSION)
            info['issuesUrl'] = issues_url(WORK)
            info['supportEmail'] = support_email()
            if info.get('rollback'):
                info['message'] = info['rollback'].get('reason') or info['message']
            elif info.get('applyOnRestart'):
                info['message'] = f"{info['stagedVersion']} is checked and installs the next time eznest starts. Settings and the hot folder stay."
                info['error'] = None
            elif info.get('staged'):
                info['message'] = 'A checked update is saved. Automatic installation is unavailable for this installation. The current app stays running.'
            if info.get('staged') and info.get('portableSupported'):
                info['message'] = 'Update ready. Save the current job, then update on the host PC. Everyone using this host will get the new version.'
            if info.get('queued'):
                info['message'] = 'Update approved. Finish sending the current job or choose Start over. You can cancel before installation starts.'
            elif info.get('staged') and info['managedSupported']:
                info['message'] = 'Update ready. Choose Install when finished on this PC and approve the Windows prompt.'
            elif info.get('managedResult') and not info.get('staged'):
                info['message'] = info['managedResult'].get('message', '')
            return self.send(200, info)
        if path == '/api/macos-update/package':
            if not self.loopback_client() or not self.token_ok():
                return self.send(403, {'error':'Open the update on the shop Mac.'})
            import macos_update
            try:
                with macos_update.LOCK:
                    package, info = macos_update.package_path(WORK)
                    with os.fdopen(os.open(package, os.O_RDONLY | os.O_NOFOLLOW), 'rb') as handle:
                        content = handle.read(macos_update.MAX_BYTES + 1)
                    if len(content) != info['size'] or hashlib.sha256(content).hexdigest() != info['sha256']:
                        raise ValueError('The checked package changed.')
                return self.send(200, content, 'application/octet-stream', 'eznest-update.pkg')
            except (OSError, ValueError):
                return self.send(409, {'error':'The checked Mac update is unavailable. Download it again.'})
        if path == '/api/shop':
            return self.send(200, shop_status())
        if path == '/api/stock/output':
            if not self.loopback_client():
                return self.send(403, {'error': 'Open stock sharing on the shop computer.'})
            names = parse_qs(urlparse(self.path).query).get('names', [None])[0]
            if names not in (None, '', '0', '1'):
                return self.send(400, {'error': 'Choose whether roll names are included.'})
            override = None if names in (None, '') else names == '1'
            try:
                return self.send(200, stock_output.public_status(WORK, names=override))
            except (OSError, sqlite3.Error):
                return self.send(503, {'error': 'Shop inventory is unavailable. Check disk space and folder permissions.'})
        if path == '/api/materials':
            try:
                return self.send(200, material_inventory.read(WORK))
            except (OSError, sqlite3.Error):
                return self.send(503, {'error': 'Shop inventory is unavailable. Check disk space and folder permissions.'})
        if path == '/api/sticker-mixes':
            try:
                return self.send(200, sticker_library.read(WORK))
            except (OSError, sqlite3.Error, ValueError, TypeError, KeyError):
                return self.send(503, {'error': 'Saved mixes are unavailable. Your job is unchanged.'})
        if path.startswith('/api/illustrator/'):
            if not self.loopback_client():
                return self.send(403, {'error': 'Illustrator pilot requires this PC.'})
            try:
                return self.send(200, illustrator_bridge.read(job_root(), path.rsplit('/', 1)[-1]))
            except (OSError, ValueError):
                return self.send(404, {'error': 'Illustrator handoff not found or changed. Export again.'})
        if path == '/api/workload':
            try:
                info = workload.summary(WORK)
                info['warning'] = job_state().get('trackingWarning')
                return self.send(200, info)
            except (OSError, sqlite3.Error):
                return self.send(503, {'error': 'Local activity is unavailable. Check disk space and folder permissions.'})
        if path == '/api/nest-counter':
            try:
                return self.send(200, nest_counter.status(WORK))
            except (OSError, sqlite3.Error):
                return self.send(503, {'error': 'Shop counter unavailable. Your jobs and inventory are unaffected.'})
        if path in ('/api/telemetry', '/api/telemetry/events', '/api/telemetry/output'):
            if not self.loopback_client() or not self.token_ok():
                return self.send(403, {'error': 'Local session required for job tracking.'})
            try:
                if path.endswith('/output'):
                    return self.send(200, telemetry_sender.status(WORK, paused=telemetry_paused))
                if path.endswith('/events'):
                    return self.send(200, {'schema': telemetry.SCHEMA, 'events': telemetry.pending(WORK)})
                info = telemetry.status(WORK)
                delivery = telemetry_sender.status(WORK, paused=telemetry_paused)
                info.update(localOnly=not delivery['enabled'], hubConnected=None if delivery['enabled'] else False, outputDelivery=delivery)
                info.update(eventTypes=telemetry.KINDS, warning=job_state().get('telemetryWarning'))
                return self.send(200, info)
            except (OSError, sqlite3.Error):
                return self.send(503, {'error': 'Local job tracking is unavailable.'})
        if path == '/api/output':
            return self.send(200, OUTPUT.status())
        if path == '/api/folder':
            with FOLDER_LOCK:
                return self.send(200, FOLDER.scan())
        if path == '/api/folder/file':
            try:
                query = parse_qs(urlparse(self.path).query)
                with FOLDER_LOCK:
                    content = FOLDER.read(query.get('id',[''])[0], query.get('revision',[''])[0])
                return self.send(200, {'text': content})
            except (ValueError, OSError) as error:
                return self.send(409, {'error': str(error)})
        if path.startswith(('/api/batch/', '/api/print/')):
            ident = path.rsplit('/',1)[-1]
            if len(ident) != 32 or any(c not in '0123456789abcdef' for c in ident):
                return self.send(404, {'error':'Batch not found'})
            source = job_root() / 'batches' / (ident+'.zip')
            if not source.exists():
                return self.send(404, {'error':'Batch not found'})
            if path.startswith('/api/print/'):
                query = parse_qs(urlparse(getattr(self, 'path', path)).query, keep_blank_values=True)
                modes = query.get('cutMode', ['original'])
                if len(modes) != 1:
                    return self.send(400, {'error': 'Choose one PDF cut option.'})
                try:
                    with ZipFile(source) as archive:
                        content = print_export.pdf_content(archive, modes[0])
                except ValueError as error:
                    return self.send(409, {'error': str(error)})
                except (BadZipFile, zlib.error, EOFError, RuntimeError):
                    return self.send(409, {'error': 'The saved layout is damaged. Review and freeze it again.'})
                # Release the Windows file handle before the client receives the response.
                filename = 'Print - print only.pdf' if modes[0] == 'ink' else 'Print.pdf'
                headers = [('X-EZ-Cut-Mode', modes[0])] if 'cutMode' in query else None
                return self.send(200, content, 'application/pdf', filename, extra_headers=headers)
            return self.send(200, source.read_bytes(), 'application/zip', 'EZ-Nest-Batch-'+ident[:8]+'.zip')
        if path == '/api/work/draft':
            with job_lock():
                try: return self.send(200, job_drafts.public(job_root()))
                except (OSError, ValueError, KeyError, TypeError):
                    return self.send(503, {'error': 'Your saved draft is unavailable. It has been kept on the shop PC. Try again.'})
        if path.startswith('/api/document/source/'):
            ident = path.rsplit('/', 1)[-1]
            if len(ident) != 64 or any(c not in '0123456789abcdef' for c in ident):
                return self.send(404, {'error': 'Source not found'})
            source = job_root()/'documents'/(ident+'.source.pdf')
            if not source.is_file(): return self.send(404, {'error': 'Source not found'})
            return self.send(200, source.read_bytes(), 'application/pdf')
        if path == '/api/state':
            with job_lock():
                if job_state().get('status') == 'running' and job_process().poll() is not None:
                    output = Path(job_state()['output'])
                    if output.exists():
                        payload = json.loads(output.read_text())
                        finish_search(payload)
                    else:
                        finish_search({'ok': False, 'error': 'The engine stopped without returning a layout.'})
                public = {k: v for k, v in job_state().items() if k not in ('output', 'incumbent')}
                if public.get('status') == 'running' and job_state().get('output'):
                    progress = Path(job_state()['output']).with_name('progress.json')
                    try:
                        live = json.loads(progress.read_text(encoding='utf-8'))
                        if live.get('ok') and live.get('result'):
                            public['live'] = live['result']
                    except (OSError, ValueError):
                        pass
            return self.send(200, public)
        if path == '/api/selection':
            source = job_root() / 'selection.json'
            if not source.exists():
                return self.send(404, {'error': 'Capture paths in Illustrator first, or load the sample job.'})
            try:
                return self.send(200, json.loads(source.read_text(encoding='utf-8-sig')))
            except Exception:
                return self.send(400, {'error': 'Illustrator capture could not be read.'})
        # Keep old full/simple links and handoff queries on the single workspace.
        static = {'/': ('web.html', 'text/html'), '/app.js': ('app.js', 'text/javascript'), '/style.css': ('style.css', 'text/css'), '/sample.json': ('sample.json', 'application/octet-stream')}
        static.update({'/svg-io.js': ('svg-io.js', 'text/javascript'), '/sample-artwork.svg': ('sample-artwork.svg', 'image/svg+xml')})
        static.update({'/queue-app.js': ('queue-app.js','text/javascript'), '/queue-core.js': ('queue-core.js','text/javascript'), '/queue.css': ('queue.css','text/css')})
        static['/production-features.js']=('production-features.js','text/javascript')
        static['/layout-comparison.js']=('layout-comparison.js','text/javascript')
        static['/cut-mapping.js']=('cut-mapping.js','text/javascript')
        static['/shop-profiles.js'] = ('shop-profiles.js','text/javascript')
        for asset in ('app-theme.css', 'inventory-panel.css', 'material-profile.js', 'inventory-panel.js', 'queue-inventory.js'):
            static['/' + asset] = (asset, 'text/css' if asset.endswith('.css') else 'text/javascript')
        static['/web.css'] = ('web.css', 'text/css')
        static['/web.js'] = ('web.js', 'text/javascript')
        static['/browser-crypto.js'] = ('browser-crypto.js', 'text/javascript')
        static['/shop-team.js'] = ('shop-team.js', 'text/javascript')
        static['/shop-team.css'] = ('shop-team.css', 'text/css')
        for name, mime in [('startup.css', 'text/css'), ('startup.js', 'text/javascript'), ('startup-nesting.mp4', 'video/mp4'), ('startup-nesting-poster.png', 'image/png'), ('startup-companion.png', 'image/png')]:
            static['/' + name] = (name, mime)
        static['/workspace-mode.css'] = ('workspace-mode.css', 'text/css')
        for name in ('onboarding-upload.webp', 'onboarding-stickers.webp', 'onboarding-file.webp'):
            static['/' + name] = (name, 'image/webp')
        static['/tester-results.js'] = ('tester-results.js', 'text/javascript')
        static['/fonts/Archivo.ttf'] = ('fonts/Archivo.ttf', 'font/ttf')
        static['/fonts/rajdhani-700.woff2'] = ('fonts/rajdhani-700.woff2', 'font/woff2')
        static['/fonts/red-hat-display-400.woff2'] = ('fonts/red-hat-display-400.woff2', 'font/woff2')
        static['/fonts/red-hat-display-700.woff2'] = ('fonts/red-hat-display-700.woff2', 'font/woff2')
        for name, mime in (('favicon.ico', 'image/x-icon'), ('favicon.svg', 'image/svg+xml'), ('apple-touch-icon.png', 'image/png'), ('icon-192.png', 'image/png'), ('icon-512.png', 'image/png')):
            static['/' + name] = (name, mime)
        if os.environ.get('EZ_NEST_TEST_UI') == '1':
            static.update({'/tests/svg-tests.html': ('tests/svg-tests.html', 'text/html'), '/tests/svg-tests.js': ('tests/svg-tests.js', 'text/javascript')})
        if path not in static:
            return self.send(404, {'error': 'Not found'})
        name, mime = static[path]
        return self.send(200, static_bytes(name), mime)

    def import_document(self, data, upload_size=None):
        if not DOCUMENT_LOCK.acquire(blocking=False):
            raise ValueError('Wait for the current document import to finish.')
        ident = uuid.uuid4().hex
        request, output = job_root()/(ident+'-import.json'), job_root()/(ident+'-import-result.json')
        upload = job_root()/(ident+'-upload.pdf')
        began = time.monotonic()
        try:
            if upload_size is not None:
                if upload_size == 0:
                    raise ValueError('The selected file is empty.')
                # Allow the upload plus a working copy, leaving space for the shop.
                if upload_size * 2 + 256_000_000 > shutil.disk_usage(job_root()).free:
                    raise ValueError('The shop PC needs more free disk space to prepare this file. Free some space and try again.')
                # Read bounded chunks straight to disk. No base64 or full-file
                # allocation in the HTTP server; the isolated worker parses it.
                remaining = upload_size
                with upload.open('xb') as target:
                    while remaining:
                        chunk = self.rfile.read(min(1_048_576, remaining))
                        if not chunk:
                            raise ValueError('Upload was interrupted. Please try the file again.')
                        target.write(chunk)
                        remaining -= len(chunk)
            # Never accept a local path from JSON or upload metadata.
            options = {key: data[key] for key in ('content', 'bleedMm', 'cutSpot', 'cutMapping', 'preserveArtwork', 'guideApproval', 'cutApproval', 'duplicateApproval') if key in data}
            if upload_size is not None:
                options.pop('content', None)
            request.write_text(json.dumps(options), encoding='utf-8')
            worker = [sys.executable, '--document-worker'] if getattr(sys, 'frozen', False) else [sys.executable, str(ROOT/'pdf_io.py')]
            args = [*worker, str(request), str(output)]
            if upload_size is not None:
                args.append(str(upload))
            subprocess.run(args, cwd=job_root(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=300 if upload_size is not None else 120, check=True, creationflags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0)
            payload = json.loads(output.read_text(encoding='utf-8'))
            if payload.get('cutReview'):
                status, response = 409, {'error':payload['error'], 'cutReview':payload['cutReview']}
            elif payload.get('guideReview'):
                status, response = 409, {'error':payload['error'], 'guideReview':payload['guideReview']}
            elif not payload['ok']:
                raise ValueError(payload['error'])
            else:
                status, response = 200, payload['document']
            elapsed = time.monotonic() - began
            jeez_insights.record(WORK,'imports' if status == 200 else 'reviews',
                'under5s' if elapsed < 5 else 'under30s' if elapsed < 30 else 'over30s')
        except subprocess.TimeoutExpired:
            jeez_insights.record(WORK, 'timeouts')
            raise ValueError('PDF processing took too long. Try a print-only PDF without Illustrator editing data.') from None
        except Exception:
            jeez_insights.record(WORK, 'importErrors')
            raise
        finally:
            try:
                remove_import_temp(request)
                remove_import_temp(output)
                remove_import_temp(upload)
                remove_import_temp(upload.with_name(upload.stem + '-print.pdf'))
            finally:
                DOCUMENT_LOCK.release()
        return self.send(status, response)

    def do_POST(self):
        return self.handle_post()

    def handle_post(self):
        try:
            with job_workspaces.select(WORK, self.workspace_owner(), restore_state):
                return self._handle_post()
        except (OSError, sqlite3.Error):
            return self.send(503, {'error':'Your job workspace is temporarily unavailable. Try again shortly.'})

    def _handle_post(self):
        if not self.allowed() or not self.browser_site_ok('POST'):
            return self.send(403, {'error': 'Invalid session'})
        path = self.route_path()
        access_data = None
        if path in ('/api/login', '/api/shop-members/join', '/api/shop-members/recover', '/api/shop-members/recovery-status'):
            if UPDATE_QUEUE.stopping or macos_service_runtime.maintenance():
                return self.send(503, {'error': 'Installing an update. Wait for eznest to restart.'})
            if path == '/api/login' and shop_members.configured(WORK):
                return self.send(403, {'error': 'Use an invitation from the shop host to join this shop.'})
            # A client can pause its upload before authenticating. Read the
            # small public body before taking the shared operations lock.
            try:
                access_data = self._read_shop_request()
            except (ValueError, TypeError):
                error = 'Could not sign in.' if path == '/api/login' else 'Check the shop name, teammate name, or invitation and try again.'
                return self.send(400, {'error': error})
        if path == '/api/insights':
            if UPDATE_QUEUE.stopping or macos_service_runtime.maintenance():
                return self.send(503, {'error':'Maintenance in progress.'})
            return self._dispatch_post(path, access_data)
        # Hold admission through import, save and delivery. An update claim cannot
        # slip between a busy check and a new operation starting on another PC.
        with OPERATIONS:
            if (UPDATE_QUEUE.stopping or macos_service_runtime.maintenance()) and path != '/api/macos-service/cancel':
                return self.send(503, {'error': 'Installing an update. Wait for eznest to restart.'})
            return self._dispatch_post(path, access_data)

    def _read_shop_request(self):
        size = int(self.headers.get('Content-Length', '0'))
        if not 0 <= size <= 4000:
            raise ValueError('Shop request is too large.')
        return json.loads(self.rfile.read(size) or b'{}')

    def _login(self, data):
        if shop_members.configured(WORK):
            return self.send(403, {'error': 'Use an invitation from the shop host to join this shop.'})
        pin = data.get('pin') if isinstance(data, dict) else ''
        result = shop_auth.login_attempt(WORK, self.client_ip(), pin if isinstance(pin, str) else '')
        if result == 'unreadable':
            return self.send(503, {'error': "The shop PIN file can't be read right now. Check the shop computer, then try again."})
        if result == 'missing':
            return self.send(403, {'error': 'The shop PIN is not set. Set it on the shop computer.'})
        if result == 'locked':
            return self.send(429, {'error': 'Too many tries from this computer. Wait and try again.'})
        if result != 'ok':
            return self.send(401, {'error': 'That PIN is not right.'})
        sid = shop_auth.issue_session(self.client_ip())
        return self.send(200, {'ok': True, 'authenticated': True}, extra_headers=[('Set-Cookie', shop_auth.cookie_header(sid, secure=TLS))])

    def _logout(self):
        shop_members.logout(WORK, shop_auth.read_cookie(self.headers.get('Cookie'), shop_members.COOKIE))
        shop_members.cancel_recovery(WORK, shop_auth.read_cookie(self.headers.get('Cookie'), shop_members.RECOVERY_COOKIE))
        shop_auth.revoke_session(shop_auth.read_cookie(self.headers.get('Cookie') if self.headers else None))
        return self.send(200, {'ok': True}, extra_headers=[('Set-Cookie', shop_auth.clear_cookie_header(secure=TLS)), ('Set-Cookie', shop_members.cookie('', secure=TLS)), ('Set-Cookie', shop_members.recovery_cookie('', secure=TLS))])

    def _membership(self, path, access_data):
        joining = path == '/api/shop-members/join'
        recovering = path in ('/api/shop-members/recover', '/api/shop-members/recovery-status')
        if not joining and not recovering and not (self.loopback_client() and self.token_ok()):
            return self.send(403, {'error': 'Manage the shop and invitations on the host PC.'})
        try:
            data = access_data if joining or recovering else self._read_shop_request()
            if not isinstance(data, dict):
                raise ValueError('Supply a shop request.')
            if recovering:
                if not LAN or not shop_members.configured(WORK):
                    return self.send(409, {'error': 'Open the existing shop on its shop-network address.'})
                if self.cookie_ok():
                    return self.send(200, {'state': 'restored'})
                proof = shop_auth.read_cookie(self.headers.get('Cookie'), shop_members.RECOVERY_COOKIE)
                if path.endswith('/recover'):
                    result = shop_members.request_recovery(WORK, data.get('name'), self.client_ip(), proof)
                    if 'error' in result:
                        return self.send(result['status'], {'error': result['error']})
                    return self.send(200, {'state': result['state']}, extra_headers=[('Set-Cookie', shop_members.recovery_cookie(result['proof'], secure=TLS))])
                result = shop_members.finish_recovery(WORK, proof)
                headers = None
                if result['state'] == 'restored':
                    headers = [('Set-Cookie', shop_members.cookie(result['token'], secure=TLS)),
                               ('Set-Cookie', shop_members.recovery_cookie('', secure=TLS))]
                return self.send(200, {'state': result['state']}, extra_headers=headers)
            if joining:
                result = shop_members.join(WORK, data.get('code'), data.get('name'), self.client_ip())
                if 'error' in result:
                    return self.send(result['status'], {'error': result['error']})
                shop_members.cancel_recovery(WORK, shop_auth.read_cookie(self.headers.get('Cookie'), shop_members.RECOVERY_COOKIE))
                return self.send(200, {'ok': True, 'member': result['member']}, extra_headers=[('Set-Cookie', shop_members.cookie(result['token'], secure=TLS)), ('Set-Cookie', shop_members.recovery_cookie('', secure=TLS))])
            if path == '/api/shop-members/create':
                return self.send(200, shop_members.create(WORK, data.get('name')))
            if path == '/api/shop-members/invite':
                if not LAN:
                    return self.send(409, {'error': 'Set up this PC as a shop host and restart with shop network enabled before inviting teammates.'})
                return self.send(200, shop_members.invite(WORK))
            if path == '/api/shop-members/revoke':
                return self.send(200, shop_members.revoke(WORK, data.get('id')))
            if path == '/api/shop-members/cancel-invites':
                return self.send(200, shop_members.cancel_invites(WORK))
            if path == '/api/shop-members/approve-recovery':
                if not isinstance(data.get('member'), str) or not data['member']:
                    raise ValueError('Choose the existing member.')
                return self.send(200, shop_members.decide_recovery(WORK, data.get('id'), data['member']))
            if path == '/api/shop-members/deny-recovery':
                return self.send(200, shop_members.decide_recovery(WORK, data.get('id')))
            return self.send(404, {'error': 'Shop action not found.'})
        except (ValueError, TypeError):
            return self.send(400, {'error': 'Check the shop name, teammate name, or invitation and try again.'})
        except (OSError, sqlite3.Error):
            return self.send(503, {'error': 'Shop access is unavailable. Check the host PC.'})

    def _dispatch_post(self, path, access_data):
        if path.startswith('/api/shop-members/'):
            return self._membership(path, access_data)
        if path == '/api/login':
            return self._login(access_data)
        if path == '/api/logout':
            return self._logout()
        if not self.authenticated():
            if self.access_removed():
                return self.send(403, {'error': 'Your access was removed.'})
            return self.send(403, {'error': 'Invalid session'})
        try:
            size = int(self.headers.get('Content-Length', '0'))
            limit = request_limit(path)
            if size < 0 or (limit is not None and size > limit):
                raise ValueError('Job is too large.')
            if path == '/api/insights':
                if not self.loopback_client() or not self.token_ok():
                    return self.send(403, {'error':'Only the shop host can manage insights.'})
                if size > 1024:
                    return self.send(413, {'error':'Invalid preferences.'})
                try:
                    prefs = json.loads(self.rfile.read(size))
                    info = jeez_insights.status(WORK) if prefs == {} else jeez_insights.configure(WORK,prefs)
                    return self.send(200, info)
                except Exception:
                    return self.send(400, {'error':'Could not load or save sharing choices.'})
            if path == '/api/document/import-file':
                header = self.headers.get('X-EZ-Import', '{}')
                if len(header) > 16_000:
                    raise ValueError('Import options are too large.')
                options = json.loads(unquote(header))
                if not isinstance(options, dict):
                    raise ValueError('Invalid import options.')
                return self.import_document(options, upload_size=size)
            data = json.loads(self.rfile.read(size) or '{}')
            uses_staging = (
                (path == '/api/release' and data.get('downloadOnly') is not True)
                or (path == '/api/export/save' and data.get('destination') == 'folder')
            )
            if uses_staging and data.get('stagingFolder') and not (self.loopback_client() and self.token_ok()):
                return self.send(403, {'error': 'Choose the extra copy folder on the PC running Ez Nest.'})
            if path in ('/api/macos-service/claim', '/api/macos-service/cancel'):
                if not self.loopback_client():
                    return self.send(403, {'error': 'Approve updates on the server Mac.'})
                if not isinstance(data, dict) or set(data) != {'ticket'}:
                    raise ValueError('Supply the administrator update ticket.')
                macos_service_runtime.authorize_claim(data['ticket'])
                if path.endswith('/cancel'):
                    if UPDATE_QUEUE.ticket not in (None, data['ticket']):
                        raise ValueError('Another update owns admission.')
                    UPDATE_QUEUE.stopping = False
                    UPDATE_QUEUE.cancel()
                    return self.send(200, {'ok': True})
                UPDATE_QUEUE.queue(data['ticket'])
                with job_lock():
                    ready = UPDATE_QUEUE.claim(data['ticket'], shop_work_state())
                    if ready:
                        persist_state()
                # launchd owns the process lifetime. The privileged installer
                # stops it only after this admission lock has closed new work.
                return self.send(200, {'ok': True, 'ready': ready, 'pid': os.getpid()})
            if path.startswith('/api/telemetry/'):
                if not self.loopback_client():
                    return self.send(403, {'error': 'Local session required for job tracking.'})
                if not isinstance(data, dict):
                    raise ValueError('Supply a tracking request object.')
                if path == '/api/telemetry/output/consent':
                    if set(data) != {'revision', 'version', 'configurationId', 'confirmed'}:
                        raise ValueError('Review and explicitly approve the sharing disclosure.')
                    return self.send(200, telemetry_sender.consent(WORK, **data))
                if path == '/api/telemetry/output/revoke':
                    if data:
                        raise ValueError('Stopping sharing takes no additional data.')
                    return self.send(200, telemetry_sender.revoke(WORK))
                if path == '/api/telemetry/output/pair':
                    if set(data) != {'code'}:
                        raise ValueError('Paste the pairing code from OUTPUT.')
                    # The exchange is network IO. Do not hold the job lock.
                    # reason is a short category. The pairing code and credential are not returned.
                    try:
                        return self.send(200, output_pairing.connect(WORK, data.get('code'), paused=telemetry_paused()))
                    except output_pairing.PairingError as error:
                        return self.send(400, {'error': str(error), 'reason': error.reason})
                if path.startswith('/api/telemetry/output/link/'):
                    action = path.rsplit('/', 1)[-1]
                    if action == 'start' and data:
                        raise ValueError('Starting a connection takes no additional data.')
                    if action in ('status', 'cancel') and (set(data) != {'attemptId'} or not isinstance(data['attemptId'], str)):
                        raise ValueError('Choose the current connection request.')
                    try:
                        if action == 'start':
                            return self.send(200, output_link.start(WORK, paused=telemetry_paused()))
                        if action == 'status':
                            return self.send(200, output_link.status(WORK, data['attemptId'], paused=telemetry_paused()))
                        if action == 'cancel':
                            return self.send(200, output_link.cancel(WORK, data['attemptId']))
                    except output_pairing.PairingError as error:
                        return self.send(400, {'error': str(error), 'reason': error.reason})
                    return self.send(404, {'error': 'Connection action not found.'})
                if path == '/api/telemetry/output/disconnect':
                    if data:
                        raise ValueError('Disconnect takes no additional data.')
                    return self.send(200, output_pairing.disconnect(WORK, paused=telemetry_paused()))
                if path == '/api/telemetry/output/check-in':
                    if data:
                        raise ValueError('Check-in takes no additional data.')
                    return self.send(200, output_gate.check_in(WORK, local=True))
                with job_lock():
                    if path == '/api/telemetry/link':
                        if set(data) - {'id', 'jobCodes', 'rollId'}:
                            raise ValueError('Only job codes and an opaque roll ID may be linked.')
                        if job_state().get('status') != 'ready' or data.get('id') != job_state().get('id') or job_state().get('released'):
                            raise ValueError('Link the current finished layout before freezing it.')
                        record_telemetry('nest.created')
                        telemetry.link(WORK, data.get('id'), data.get('jobCodes'), data.get('rollId'))
                    elif path == '/api/telemetry/status':
                        if set(data) - {'id', 'action', 'confirmed'} or data.get('confirmed') is not True:
                            raise ValueError('Explicitly confirm the queue, print or cancellation observation.')
                        telemetry.transition(WORK, data.get('id'), data.get('action'))
                    elif path == '/api/telemetry/stock':
                        if set(data) != {'rollId', 'materialKey', 'remainingMm', 'requestId', 'expectedRevision'}:
                            raise ValueError('Supply roll ID, material key, measured remaining mm, request ID and expected revision.')
                        telemetry.record_stock(WORK, data['rollId'], data['materialKey'], data['remainingMm'],
                                               data['requestId'], data['expectedRevision'])
                    else:
                        raise ValueError('Unknown tracking operation.')
                return self.send(200, {'ok': True})
            if path.startswith('/api/update/'):
                import installer_update
                if not self.loopback_client():
                    return self.send(403, {'error': 'Approve updates on the server PC.'})
                if path == '/api/update/install':
                    if not installer_update.updates_enabled(WORK):
                        raise ValueError('Updates are off.')
                    if not installer_update.local_state(WORK, installer_update.install_root()).get('portableSupported'):
                        raise ValueError('Use the approved installer for this installation.')
                    pending = installer_update.pending_state(WORK)
                    if not pending or pending.get('channel') != load_shop(WORK)['channel']:
                        raise ValueError('Download an update for the selected channel first.')
                    if UPDATE_QUEUE.status()['queued']:
                        raise ValueError('An update is already waiting.')
                    with job_lock():
                        if shop_work_state().get('status') != 'idle':
                            raise ValueError('Save the current print file or choose Start over before updating.')
                        persist_state()
                    result = installer_update.begin_apply(WORK, installer_update.install_root())
                    UPDATE_QUEUE.stopping = True
                    self.send(200, result)
                    threading.Thread(target=self.server.shutdown, daemon=True).start()
                    return
                if path == '/api/update/cancel':
                    UPDATE_QUEUE.cancel()
                    return self.send(200, {'ok': True, 'message': 'Update cancelled. The app stays running.'})
                if path == '/api/update/result':
                    pending = installer_update.pending_state(WORK)
                    if pending and pending['sha256'] == data.get('sha256'):
                        (WORK/'updates'/'pending.json').unlink(missing_ok=True)
                    installer_update.write_json(WORK/'updates'/'managed-result.json', {'message': str(data.get('message', ''))[:500]})
                    return self.send(200, {'ok': True})
                if path in ('/api/update/queue', '/api/update/claim'):
                    if not installer_update.updates_enabled(WORK):
                        UPDATE_QUEUE.cancel()
                        raise ValueError('Updates are off.')
                    pending = installer_update.pending_state(WORK)
                    if not pending or pending['sha256'] != data.get('sha256'):
                        raise ValueError('The staged update changed. Open the update helper again.')
                    if pending.get('channel') != load_shop(WORK)['channel']:
                        UPDATE_QUEUE.cancel()
                        raise ValueError('The update channel changed. Download an update for the selected channel.')
                    if path.endswith('/queue'):
                        UPDATE_QUEUE.queue(data.get('ticket'))
                        return self.send(200, {'ok': True, 'queued': True})
                    with job_lock():
                        ready = UPDATE_QUEUE.claim(data.get('ticket'), shop_work_state())
                        if ready:
                            persist_state()
                    self.send(200, {'ok': True, 'ready': ready, 'pid': os.getpid()})
                    if ready:
                        threading.Thread(target=self.server.shutdown, daemon=True).start()
                    return
                raise ValueError('Unknown update operation.')
            if path == '/api/illustrator/intake':
                if not self.loopback_client():
                    return self.send(403, {'error': 'Illustrator pilot requires this PC.'})
                with job_lock():
                    info = illustrator_bridge.accept(job_root(), data)
                return self.send(200, {'ok': True, 'id': info['id'], 'url': f'http://127.0.0.1:{PORT}/web?illustrator=' + info['id']})
            if path == '/api/document/import':
                return self.import_document(data)
            if path == '/api/export/pick':
                if not self.loopback_client():
                    return self.send(403, {'error': 'Use browser download on another computer.'})
                target = print_export.pick_save_path(data.get('name'), data.get('format'))
                return self.send(200, {'path': target, 'cancelled': target is None})
            if path == '/api/export/receipt':
                # A browser-owned picker cannot report a full local path. Keep
                # the confirmed filename in this designer's saved job instead.
                filename = print_export.export_filename(data.get('name'), data.get('format'))
                with job_lock():
                    if (job_state().get('status') != 'ready' or not job_state().get('released')
                            or data.get('id') != job_state().get('id')
                            or data.get('sha256') != job_state().get('sha256')):
                        raise ValueError('The layout changed. Keep the file you saved and refresh the job.')
                    job_state()['exportReceipt'] = {'path': filename, 'destination': 'browser', 'format': data['format']}
                    persist_state()
                    record_telemetry('nest.exported')
                return self.send(200, {'ok': True})
            if path == '/api/export/folders':
                if not self.loopback_client():
                    return self.send(403, {'error': 'Browse folders on the PC running Ez Nest.'})
                return self.send(200, print_export.browse_folders(data.get('path'), OUTPUT.root))
            if path == '/api/export/save':
                with job_lock():
                    if job_state().get('status') != 'ready' or data.get('id') != job_state().get('id') or not job_state().get('released'):
                        raise ValueError('Review and freeze the current layout before saving.')
                    package = (job_root()/'batches'/(job_state()['id']+'.zip')).read_bytes()
                    if hashlib.sha256(package).hexdigest() != data.get('sha256'):
                        raise ValueError('The saved layout changed. Review it again.')
                mode = data.get('destination')
                cut_mode = data.get('cutMode', 'original') if data.get('format') == 'pdf' else 'original'
                if mode == 'folder' and cut_mode == 'ink':
                    raise ValueError('Save a print-only PDF to My computer. The default print folder requires cut lines.')
                name, content = print_export.export_content(package, data.get('name'), data.get('format'), cut_mode)
                expected = data.get('replaceSha256')
                if mode == 'choose':
                    if not self.loopback_client():
                        return self.send(403, {'error': 'Choose a location on the PC running Ez Nest, or use browser download.'})
                    selected = data.get('path')
                    if not isinstance(selected, str) or len(selected) > 1000 or not Path(selected).is_absolute():
                        raise ValueError('Choose a file in the Windows save window first.')
                    target = Path(selected)
                    if target.suffix.lower() != Path(name).suffix:
                        raise ValueError('Keep the selected PDF or ZIP file extension.')
                    print_export.export_filename(target.name, data.get('format'))
                elif mode == 'folder':
                    if not OUTPUT.root:
                        raise ValueError('Choose your default print folder in Settings first.')
                    target = OUTPUT.root / name
                else:
                    raise ValueError('Choose the default print folder or My computer.')
                with FOLDER_LOCK:
                    saved = print_export.save_file(target, content, WORK, expected, FOLDER.root)
                if data['format'] == 'pdf':
                    saved = dict(saved, cutMode=cut_mode)
                if saved.get('exists'):
                    return self.send(200, saved)
                if mode == 'folder':
                    with FOLDER_LOCK:
                        stage_pack(data.get('stagingFolder') or '', job_state()['id'], package, FOLDER.root)
                with job_lock():
                    job_state()['exportReceipt'] = {'path': saved['path'], 'destination': mode, 'format': data['format']}
                    if mode == 'folder':
                        job_state()['deliveryCompleted'] = True
                        record_workload('sent_to_folder')
                    else:
                        record_telemetry('nest.exported')
                    persist_state()
                return self.send(200, dict(saved, ok=True))
            if path == '/api/pin':
                if not self.loopback_client():
                    return self.send(403, {'error': 'Set the shop PIN on the shop computer.'})
                shop_auth.set_pin(WORK, data.get('pin') if isinstance(data, dict) else None)
                return self.send(200, {'ok': True, 'pinConfigured': True, 'pinWeak': False})
            if path == '/api/pin/alert/ack':
                if not self.loopback_client():
                    return self.send(403, {'error': 'Review PIN failures on the shop computer.'})
                return self.send(200, shop_auth.acknowledge_alert())
            if path in ('/api/output/connect', '/api/output/pick'):
                if not self.loopback_client():
                    return self.send(403, {'error': 'Choose this folder on the PC running Ez Nest.'})
                if path.endswith('/pick'):
                    if not self.loopback_client():
                        return self.send(403, {'error': 'Choose this folder on the PC running Ez Nest.'})
                    data = {'path': pick_folder('Select where eznest will save print packs')}
                    if not data['path']:
                        return self.send(200, {'cancelled': True})
                with FOLDER_LOCK:
                    return self.send(200, OUTPUT.connect(data.get('path',''), FOLDER.root))
            if path == '/api/setup':
                if not self.loopback_client():
                    return self.send(403, {'error': 'Finish setup on the shop computer.'})
                from shop_deploy import validate_setup
                setup = validate_setup(data)
                if setup['hotFolder']:
                    with FOLDER_LOCK:
                        OUTPUT.connect(setup['hotFolder'], FOLDER.root)
                current = load_shop(WORK)
                save_shop(WORK, data.get('onyxPc') is True, current['lan'], setupComplete=True, **setup)
                return self.send(200, shop_status())
            if path == '/api/nest-counter/sharing':
                if not (self.loopback_client() and self.token_ok()):
                    return self.send(403, {'error': 'Change count sharing on the shop host PC.'})
                nest_counter.set_sharing(WORK, data.get('enabled'))
                return self.send(200, nest_counter.status(WORK))
            if path == '/api/shop':
                if not self.loopback_client():
                    return self.send(403, {'error': 'Change shop settings on the shop computer.'})
                current = load_shop(WORK)
                updates = current['updates'] if 'updates' not in data else data.get('updates') is True
                fields = {}
                if data.get('shareStockSummary') is True and not output_remote.READY:
                    return self.send(403, {'error': 'Stock summaries cannot be shared until OUTPUT can receive them.'})
                for key in ('channel', 'outputNetwork', 'setupComplete', 'setupDismissed', 'printer', 'units', 'thru', 'kiss', 'hotFolder', 'outputUrl', 'shareStockSummary', 'showRollNames'):
                    if key in data:
                        fields[key] = data.get(key)
                before = current
                after = save_shop(WORK, data.get('onyxPc') is True, data.get('lan') is True, updates, **fields)
                stock_output.apply_settings(WORK, before, after)
                UPDATE_CHECK.clear()
                UPDATE_WAKE.set()
                return self.send(200, shop_status())
            if path == '/api/materials/touch':
                return self.send(200, material_inventory.touch(WORK, data.get('id')))
            if path == '/api/sticker-mixes/artwork':
                return self.send(200, sticker_library.stage(WORK, job_root(), data.get('data')))
            if path == '/api/sticker-mixes/save':
                return self.send(200, sticker_library.save(WORK, data))
            if path == '/api/sticker-mixes/load':
                with job_lock():
                    return self.send(200, sticker_library.load(WORK, job_root(), data))
            if path == '/api/materials/save':
                saved = material_inventory.save(WORK, data.get('id'), data.get('profile'), data.get('revision'))
                stock_output.note_change(WORK)
                return self.send(200, saved)
            if path == '/api/materials/remove':
                saved = material_inventory.remove(WORK, data.get('id'), data.get('revision'))
                stock_output.note_change(WORK)
                return self.send(200, saved)
            if path == '/api/materials/reserve':
                with job_lock():
                    if job_state().get('status') != 'ready' or data.get('id') != job_state().get('id'):
                        raise ValueError('The layout changed. Reload and review the current layout before reserving stock.')
                    key = job_state()['job'].get('inventoryMaterialId')
                    if not key:
                        raise ValueError('Save the material to shop inventory and nest again before reserving stock.')
                    if not job_state().get('manifest', {}).get('productionReady'):
                        check = batch_output_check(job_state()['job'])
                        if check and not check.get('ready'):
                            raise ValueError('Resolve the print-file checks before reserving material.')
                    result = job_state()['result']
                    fingerprint = hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()
                    saved = material_inventory.reserve(WORK, key, job_state()['id'], result['usedLength'], result['width'], fingerprint)
                    stock_output.note_change(WORK)
                    return self.send(200, saved)
            if path == '/api/materials/transition':
                if job_workspaces.CURRENT.get() is not None:
                    ident = data.get('id')
                    if not isinstance(ident, str) or len(ident) != 32 or any(c not in '0123456789abcdef' for c in ident):
                        raise ValueError('Choose one of your own jobs to update its material usage.')
                    if ident != job_state().get('id') and not (job_root()/ident/'job.json').is_file():
                        raise ValueError('Choose one of your own jobs to update its material usage.')
                saved = material_inventory.transition(WORK, data.get('id'), data.get('action'))
                stock_output.note_change(WORK)
                return self.send(200, saved)
            if path == '/api/update':
                if not self.loopback_client():
                    return self.send(403, {'error': 'Download and approve updates on the shop host PC.'})
                if macos_service_runtime.active():
                    if not self.loopback_client():
                        return self.send(403, {'error':'Download and approve updates on the shop Mac.'})
                    import macos_update
                    return self.send(200, macos_update.start(WORK, 'download'))
                if UPDATE_QUEUE.status()['queued']:
                    raise ValueError('Cancel the waiting update before downloading another.')
                with job_lock():
                    if shop_work_state().get('status') == 'running':
                        raise ValueError('Stop the current search before updating.')
                    if data.get('when') == 'now' and shop_work_state().get('status') == 'ready':
                        raise ValueError('Save the current print file or choose Start over before updating.')
                import installer_update
                result = pull_latest(WORK, VERSION, when=data.get('when') or 'restart', install_root=installer_update.install_root())
                if result.get('restarting'):
                    UPDATE_QUEUE.stopping = True
                    self.send(200, result)
                    threading.Thread(target=self.server.shutdown, daemon=True).start()
                    return
                return self.send(200, result)
            if path.startswith('/api/folder/'):
                if not self.loopback_client():
                    return self.send(403, {'error': 'Choose the source folder on the shop computer.'})
                if path == '/api/folder/pick':
                    if os.name != 'nt':
                        raise ValueError('Use the folder path field on this platform.')
                    folder_path = powershell_folder_picker('Select your print-ready SVG production folder', show_new=False)
                    if not folder_path:
                        return self.send(200, {'cancelled': True})
                    data = {'path':folder_path}
                with FOLDER_LOCK:
                    if path in ('/api/folder/connect','/api/folder/pick'):
                        root = real_directory(data['path'])
                        if OUTPUT.root and OUTPUT.root.resolve().is_relative_to(root):
                            raise ValueError('The source folder must not contain your output folder.')
                        approve_source_root(WORK, root)
                        result = FOLDER.connect(str(root))
                    elif path == '/api/folder/disconnect':
                        FOLDER.disconnect()
                        result = {'connected':False,'files':[]}
                    else:
                        raise ValueError('Unknown folder action.')
                return self.send(200,result)
            with job_lock():
                if path in ('/api/work/draft', '/api/work/draft/artwork'):
                    if job_state().get('status') == 'running':
                        raise job_drafts.Conflict('This job is nesting in another tab. Wait for it, then refresh.')
                    if path.endswith('/artwork'):
                        return self.send(200, job_drafts.stage_artwork(job_root(), data))
                    result = job_drafts.save(job_root(), data)
                    job_state().clear(); job_state().update(status='idle')
                    (job_root()/'session.json').unlink(missing_ok=True)
                    return self.send(200, result)
                if path in ('/api/solve', '/api/improve'):
                    if job_state().get('status') == 'running':
                        raise ValueError('Your job is already nesting. Stop it before starting another layout.')
                    if active_search_count() >= 2:
                        raise ValueError('The shop PC is preparing two layouts. Your upload is kept; try nesting again when one finishes.')
                    if path == '/api/solve':
                        saved_draft = job_drafts.read(job_root())
                        revision = data.pop('draftRevision', None)
                        if saved_draft['draft'] is not None or revision is not None:
                            job_drafts.check(job_root(), revision)
                    incumbent = None
                    if path == '/api/improve':
                        if job_state().get('status') != 'ready' or data.get('id') != job_state().get('id'):
                            raise ValueError('Calculate a current layout before improving it.')
                        if job_state().get('released'):
                            raise ValueError('This batch is frozen. Start a new layout to make changes.')
                        seconds = data.get('seconds')
                        if seconds is not None and (type(seconds) is not int or seconds not in (5, 30, 90)):
                            raise ValueError('Choose Quick, Balanced or Best fit.')
                        incumbent = copy.deepcopy(job_state())
                        data = copy.deepcopy(job_state().get('requestJob', job_state()['job']))
                        data['settings']['seed'] = secrets.randbelow(2147483647)
                        data['settings']['seconds'] = seconds if seconds is not None else max(30, data['settings']['seconds'])
                    validate_fill_jobs_shape(data.get('fillJobs', []))
                    for part in data.get('parts', []) + [p for fill in data.get('fillJobs', []) for p in fill['parts']]:
                        part.pop('nestingPoints', None)
                    validate_request(data)
                    if data.get('illustrator'):
                        handoff = illustrator_bridge.read(job_root(), data['illustrator']['id'])
                        # Match the source PDF, not a client-supplied tracking identity.
                        sources = data.get('documentSources', [])
                        if len(sources) != 1:
                            raise ValueError('Nest the Illustrator handoff separately.')
                        data['illustrator'] = {k: handoff[k] for k in ('id', 'sourceId', 'revision')}
                    documents = None
                    if data.get('documentSources'):
                        from pdf_io import load_documents
                        complete={**data,'productionJobs':data.get('productionJobs',[])+[f['source'] for f in data.get('fillJobs',[])],
                                  'parts':data['parts']+[p for f in data.get('fillJobs',[]) for p in f['parts']]}
                        documents = load_documents(complete,job_root()/'documents')
                        if data.get('illustrator') and any(meta['sourceHash'] != data['illustrator']['revision'] for _, meta in documents.values()):
                            raise ValueError('Illustrator source does not match this handoff.')
                        from sticker_compatibility import prepare as prepare_sticker_compatibility
                        prepare_sticker_compatibility(data, documents)
                    from pdf_io import prepare_nesting_geometry
                    prepare_nesting_geometry(data, documents)
                    validate_request(data)
                    if 'outputProfile' in data:
                        data['outputProfile'] = validate_profile(data['outputProfile'])
                    run_id = uuid.uuid4().hex
                    directory = job_root() / run_id
                    directory.mkdir()
                    request, output = directory / 'job.json', directory / 'result.json'
                    request.write_text(json.dumps(data), encoding='utf-8')
                    revision = job_drafts.bind(job_root(), run_id)
                    worker = [sys.executable, '--nest-worker'] if getattr(sys, 'frozen', False) else [sys.executable, str(ROOT / 'nesting.py')]
                    set_job_process(subprocess.Popen([*worker, str(request), str(output)], cwd=directory, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0))
                    job_state().clear()
                    job_state().update(status='running', id=run_id, output=str(output), job=data)
                    if incumbent:
                        job_state()['incumbent'] = incumbent
                    return self.send(200, {'ok': True, 'draftRevision': revision})
                elif path == '/api/cancel':
                    keep = data.get('keepBest') is True
                    if job_process() and job_process().poll() is None:
                        job_process().terminate()
                        job_process().wait(timeout=5)
                    live = None
                    if keep and job_state().get('status') == 'running' and job_state().get('output'):
                        try:
                            payload = json.loads(Path(job_state()['output']).with_name('progress.json').read_text(encoding='utf-8'))
                            if payload.get('ok') and payload.get('result'):
                                live = payload['result']
                        except (OSError, ValueError):
                            live = None
                    if live:
                        job_state().pop('output', None)
                        # Stopping a retry must not replace the previous best
                        # with a worse intermediate arrangement.
                        finish_search({'ok':True, 'result':live})
                        job_state()['note'] = 'Stopped. Your best layout is retained.'
                    else:
                        incumbent = job_state().get('incumbent')
                        job_state().clear()
                        job_state().update(incumbent or {'status': 'cancelled', 'note': 'Stopped before a layout was ready.'})
                        if incumbent:
                            job_state()['note'] = 'Search cancelled; your best layout is retained.'
                    persist_state()
                elif path == '/api/output/undo':
                    if job_state().get('status') != 'ready' or not job_state().get('released') or data.get('id') != job_state().get('id'):
                        raise ValueError('Send a layout before undoing it.')
                    if not OUTPUT.root:
                        raise ValueError('No hot folder is set.')
                    import shutil
                    root = OUTPUT.root.resolve(strict=True)
                    destination = root / ('eznest-' + job_state()['id'])
                    if not destination.is_dir() or destination.is_symlink() or not destination.resolve().is_relative_to(root):
                        raise ValueError('That file is no longer in the hot folder.')
                    shutil.rmtree(destination)
                    record_workload('removed_from_folder')
                    job_state().update(savedPath='', deliveryCompleted=False)
                    persist_state()
                    return self.send(200, {'ok': True})
                elif path == '/api/shutdown':
                    if not (self.loopback_client() and self.token_ok()):
                        return self.send(403, {'error': 'Stop Ez Nest on the PC running it.'})
                    if macos_service_runtime.active():
                        raise ValueError('The shop host stays available when a browser closes. The administrator controls its system service.')
                    if shop_work_state().get('status') == 'running':
                        raise ValueError('Wait for all designers to finish nesting before closing Ez Nest.')
                    persist_state()
                    self.send(200, {'ok': True})
                    threading.Thread(target=self.server.shutdown, daemon=True).start()
                    return
                elif path == '/api/work/discard':
                    if job_state().get('status') == 'running':
                        raise ValueError('Stop the search before starting over.')
                    if job_drafts.read(job_root())['draft'] is not None or 'draftRevision' in data:
                        job_drafts.check(job_root(), data.get('draftRevision'))
                    revision = job_drafts.clear(job_root())
                    job_state().clear()
                    job_state().update(status='idle')
                    (job_root()/'session.json').unlink(missing_ok=True)
                    return self.send(200, {'ok': True, 'draftRevision': revision})
                elif path == '/api/release':
                    if job_state().get('status') != 'ready' or data.get('id') != job_state().get('id'):
                        raise ValueError('Calculate and review the current layout before exporting.')
                    export_job = copy.deepcopy(job_state()['job'])
                    if not job_state().get('released'):
                        apply_web_export(export_job, data)
                    check = batch_output_check(export_job)
                    if check and not check['ready'] and data.get('workingOnly') is not True:
                        raise ValueError('This layout does not meet the shop output requirements. Save working files explicitly or use a supported output profile.')
                    if not job_state().get('released'):
                        documents=None
                        if export_job.get('documentSources'):
                            from pdf_io import load_documents
                            documents=load_documents(export_job,job_root()/'documents')
                        from pdf_io import prepare_nesting_geometry, validate_auto_bleed_export
                        prepare_nesting_geometry(export_job, documents)
                        validate_auto_bleed_export(export_job, job_state()['result'], documents)
                        content, details = make_package(export_job,job_state()['result'],job_state()['id'],data.get('artwork'),data['map'],documents,check)
                        directory = job_root() / 'batches'
                        directory.mkdir(exist_ok=True)
                        temporary = directory / (job_state()['id']+'.tmp')
                        temporary.write_bytes(content)
                        temporary.replace(directory / (job_state()['id']+'.zip'))
                        job_state().update(job=export_job, released=True, manifest=details, deliveryCompleted=False)
                        persist_state()
                    package = (job_root()/'batches'/(job_state()['id']+'.zip')).read_bytes()
                    record_workload('prepared')
                    digest = hashlib.sha256(package).hexdigest()
                    with FOLDER_LOCK:
                        saved = None if data.get('downloadOnly') is True else OUTPUT.save(job_state()['id'], package, FOLDER.root)
                        if saved:
                            record_workload('sent_to_folder')
                        if data.get('downloadOnly') is not True:
                            stage_pack(data.get('stagingFolder') or '', job_state()['id'], package, FOLDER.root)
                    job_state().update(deliveryCompleted=bool(saved) or job_state().get('deliveryCompleted',False), savedPath=saved or (job_state().get('savedPath') if data.get('downloadOnly') is True else None), sha256=digest)
                    persist_state()
                    return self.send(200, {'ok':True,'id':job_state()['id'],'url':'/api/batch/'+job_state()['id'], 'savedPath':saved,'outputCheck':check,'deliveryCompleted':job_state()['deliveryCompleted'],'sha256':digest})
                elif path == '/api/delivery/complete':
                    if job_state().get('status')!='ready' or data.get('id')!=job_state().get('id') or not job_state().get('released') or not (job_root()/'batches'/(job_state()['id']+'.zip')).is_file():
                        raise ValueError('Download the current frozen batch before completing its delivery.')
                    job_state()['deliveryCompleted']=True
                    persist_state()
                    return self.send(200,{'ok':True})
                elif path == '/api/prepare-apply':
                    if job_state().get('status') != 'ready' or data.get('id') != job_state().get('id'):
                        raise ValueError('Calculate a current validated layout first.')
                    if not job_state()['job'].get('captureId'):
                        raise ValueError('Sample jobs cannot be applied to Illustrator. Capture your own paths first.')
                    payload = {'captureId': job_state()['job']['captureId'], 'runId': job_state()['id'], 'result': job_state()['result']}
                    (job_root() / 'apply.json').write_text(json.dumps(payload), encoding='utf-8')
                else:
                    return self.send(404, {'error': 'Not found'})
            self.send(200, {'ok': True})
        except job_drafts.Conflict as error:
            self.send(409, {'error': str(error), 'code': 'draft_conflict'})
        except Exception as error:
            self.send(400, {'error': str(error)})


def powershell_folder_picker(description, show_new=True):
    """Ask Windows for a folder. The label is an environment variable, not script text."""
    if os.name != 'nt':
        raise ValueError('Enter the folder path on this platform.')
    prompt = description if isinstance(description, str) else ''
    if not prompt or len(prompt) > 200 or any(ord(char) < 32 for char in prompt):
        prompt = 'Select a folder'
    script = (
        "Add-Type -AssemblyName System.Windows.Forms; "
        "$picker=New-Object System.Windows.Forms.FolderBrowserDialog; "
        "$picker.Description=$env:EZ_NEST_FOLDER_PROMPT; "
    )
    if not show_new:
        script += "$picker.ShowNewFolderButton=$false; "
    script += "if($picker.ShowDialog() -eq 'OK'){[Console]::OutputEncoding=[Text.Encoding]::UTF8; [Console]::Write($picker.SelectedPath)}"
    env = os.environ.copy()
    env['EZ_NEST_FOLDER_PROMPT'] = prompt
    flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    selected = subprocess.run(
        ['powershell.exe', '-NoProfile', '-STA', '-Command', script],
        capture_output=True, env=env, creationflags=flags, timeout=300)
    return selected.stdout.decode('utf-8-sig').strip()


def pick_folder(description):
    return powershell_folder_picker(description, show_new=True)


class LocalServer(ThreadingHTTPServer):
    # Browsers load many assets together, and several designers can reconnect
    # after an update. Python 3.12's five-slot default drops those bursts.
    request_queue_size = 128
    # POSIX needs SO_REUSEADDR to restart while accepted sockets are in
    # TIME_WAIT. This does not enable SO_REUSEPORT or a second live listener.
    # Windows retains exclusive ownership instead of its weaker reuse flag.
    allow_reuse_address = os.name != 'nt'

    def server_bind(self):
        if os.name == 'nt':
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()
        if TLS_CONTEXT is not None:
            self.socket = TLS_CONTEXT.wrap_socket(self.socket, server_side=True)


def check_updates(stop):
    global UPDATE_CHECK
    while not stop.is_set():
        UPDATE_WAKE.clear()
        try:
            channel = load_shop(WORK)['channel']
            if macos_service_runtime.active():
                import macos_update
                info = macos_update.start(WORK)
            else:
                info = peek_latest(WORK, VERSION)
            if load_shop(WORK)['channel'] == channel:
                UPDATE_CHECK = info
        except Exception:
            # Network failure must not affect nesting or make the UI unusable.
            pass
        UPDATE_WAKE.wait(6 * 60 * 60)


def serve(open_browser=False, page='/'):
    configure_tls(os.environ.get('EZ_NEST_TLS_CERT'), os.environ.get('EZ_NEST_TLS_KEY'))
    if HOST not in ('127.0.0.1', '::1') and not (shop_auth.pin_configured(WORK) or shop_members.configured(WORK)):
        raise RuntimeError('Create your shop or set a shop PIN on this computer before opening the shop network.')
    restore_state()
    import installer_update
    service = LocalServer((HOST, PORT), Handler)
    update_stop = threading.Event()
    sender_thread = threading.Thread(target=telemetry_sender.run, args=(WORK, update_stop, telemetry_paused), daemon=True)
    sender_thread.start()
    counter_thread = threading.Thread(target=nest_counter.run, args=(WORK, update_stop, telemetry_paused), daemon=True)
    counter_thread.start()
    insight_thread = threading.Thread(target=jeez_insights.run,args=(WORK,update_stop,telemetry_paused),daemon=True)
    insight_thread.start()
    stock_thread = threading.Thread(target=stock_output.run, args=(WORK, update_stop, telemetry_paused), daemon=True)
    stock_thread.start()
    threading.Thread(target=output_gate.run, args=(WORK, update_stop), daemon=True).start()
    threading.Thread(target=check_updates, args=(update_stop,), daemon=True).start()
    if open_browser:
        import webbrowser
        from startup import browser_page
        webbrowser.open(f'http://127.0.0.1:{PORT}{browser_page(page)}')
    if sys.stdout:
        print(f'eznest ready: http://127.0.0.1:{PORT}{page}', flush=True)
        if LAN:
            print(f'Shop network: http://{socket.gethostname()}:{PORT}{page}', flush=True)
    try:
        # The listening socket and startup initialization must succeed first.
        installer_update.mark_healthy(WORK)
        service.serve_forever()
    finally:
        update_stop.set()
        UPDATE_WAKE.set()
        service.server_close()
        sender_thread.join(timeout=12)
        stock_thread.join(timeout=12)
        counter_thread.join(timeout=6)
        insight_thread.join(timeout=7)


if __name__ == '__main__':
    serve()


