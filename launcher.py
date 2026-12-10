"""Portable entry point, also reused by the source launcher."""
import argparse
import hashlib
import json
import os
import ssl
from pathlib import Path
import sys
from urllib.request import urlopen
from urllib.error import URLError
from app_info import VERSION
from shop_deploy import data_directory, load_shop


def main():
    if sys.argv[1:] == ['--macos-update-worker']:
        from macos_update import worker_main
        return worker_main()
    if sys.argv[1:] in (['--request-macos-update'], ['eznest-update://install']):
        from macos_update import request_install
        return request_install()
    if sys.argv[1:2] == ['--macos-service-helper']:
        from macos_service_system import main as service_helper
        return service_helper(sys.argv[2:])
    if sys.argv[1:] == ['--telemetry-worker']:
        import telemetry_sender
        telemetry_sender.worker()
        return 0
    if len(sys.argv) > 1 and sys.argv[1] == '--request-shop-update':
        import managed_update
        return managed_update.request()
    if len(sys.argv) > 1 and sys.argv[1] == '--apply-update':
        import installer_update
        return installer_update.apply_cli(sys.argv[2:])
    if len(sys.argv) in (4, 5) and sys.argv[1] == '--document-worker':
        from pdf_io import worker
        worker(*sys.argv[2:])
        return 0
    if len(sys.argv) == 4 and sys.argv[1] == '--nest-worker':
        from nesting import worker
        worker(sys.argv[2], sys.argv[3])
        return 0
    parser = argparse.ArgumentParser(description='eznest local nesting workspace')
    parser.add_argument('--no-browser', action='store_true')
    parser.add_argument('--web', action='store_true', help='Compatibility flag; opens the main workspace')
    parser.add_argument('--host', default=None, help='127.0.0.1; use --lan for shop network access')
    parser.add_argument('--lan', action='store_true', help='Open the shop network on this computer')
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--tls-cert', default=None, help='Certificate for optional local HTTPS')
    parser.add_argument('--tls-key', default=None, help='Private key for optional local HTTPS')
    parser.add_argument('--data-dir', type=Path)
    parser.add_argument('--local-only', action='store_true', help='Use a separate per-user folder, with network and OUTPUT sharing off')
    parser.add_argument('--isolated', action='store_true', help='Require a separate data folder and refuse an existing server')
    parser.add_argument('--shop-test', action='store_true', help='Start a separate local trial with TEST output and updates off')
    parser.add_argument('--dev', action='store_true', help='Source checkout only. Labels dev mode. EZ_NEST_DEV_NO_OUTPUT=1 is ignored without it.')
    parser.add_argument('--update-confirm', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--shop-service', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.local_only:
        if args.lan or args.data_dir or args.shop_test or args.shop_service:
            raise ValueError('Local-only mode cannot use shop service, LAN, test mode, or a custom data folder.')
        local = os.environ.get('LOCALAPPDATA')
        if not local:
            raise ValueError('Windows could not locate your local app data folder.')
        args.data_dir = Path(local) / 'eznest-local'
        args.isolated = True
        # Local use keeps OUTPUT and LAN off. Update notices stay off until
        # Settings saves updates: true in shop.json. EZ_NEST_UPDATES=0 forces them off.
        if os.environ.get('EZ_NEST_OUTPUT_UPLOADS') != '0':
            os.environ.setdefault('EZ_NEST_COUNTER_UPLOADS', 'local-default')
        os.environ['EZ_NEST_OUTPUT_UPLOADS'] = '0'
        os.environ['EZ_NEST_LOCAL_ID'] = hashlib.sha256(os.path.normcase(str(args.data_dir.resolve())).encode()).hexdigest()
    else:
        os.environ.pop('EZ_NEST_LOCAL_ID', None)
    import macos_service_runtime
    # The ordinary app opens the one installed host. It must never create a
    # second per-user stock database when the system service is offline.
    service_client = macos_service_runtime.service_edition() and not args.shop_test
    os.environ.pop('EZ_NEST_MACOS_SERVICE', None)
    if args.shop_service:
        macos_service_runtime.validate_start(args)
    elif service_client and (args.data_dir is not None or args.port != 8765 or args.lan or args.isolated):
        raise ValueError('Open the installed shop host without custom server settings.')
    import output_gate
    if not output_gate.source_checkout():
        # Installed builds and the container image ignore the source-checkout escape hatch.
        os.environ.pop('EZ_NEST_DEV', None)
        os.environ.pop('EZ_NEST_DEV_NO_OUTPUT', None)
        os.environ.pop('EZ_NEST_OUTPUT_GATE_OPEN', None)
        if args.dev:
            raise ValueError('Dev mode is only for a source checkout. Installed builds always connect to OUTPUT.')
    elif args.dev:
        os.environ['EZ_NEST_DEV'] = '1'
    if args.shop_test:
        from shop_test import default_data_directory
        args.isolated = True
        args.data_dir = args.data_dir or default_data_directory()
    if args.isolated and (args.data_dir is None or args.lan):
        raise ValueError('An isolated test requires --data-dir and loopback access; do not use --lan.')
    if args.host is not None and args.host != '127.0.0.1':
        raise ValueError('Bind to 127.0.0.1 by default. Use --lan to open the shop network.')
    if not 1024 <= args.port <= 65535:
        raise ValueError('Choose a local port from 1024 to 65535.')
    if bool(args.tls_cert) != bool(args.tls_key):
        raise ValueError('Set both --tls-cert and --tls-key, or neither.')
    scheme = 'https' if args.tls_cert else 'http'
    address = f'{scheme}://127.0.0.1:{args.port}'
    page = '/'
    try:
        # The probe only checks this computer. A self-signed shop certificate is not a public CA.
        probe = ssl._create_unverified_context() if args.tls_cert else None
        with urlopen(address+'/api/session', timeout=2, context=probe) as response:
            existing = json.load(response)
    except (URLError, TimeoutError, OSError):
        existing = None
    if existing is not None:
        if args.shop_service:
            raise RuntimeError('The shop service port is already in use; no second host was started.')
        same_local = args.local_only and existing.get('localDataId') == os.environ.get('EZ_NEST_LOCAL_ID')
        if args.isolated and not same_local:
            raise RuntimeError(f'Port {args.port} is already in use. This isolated test will not open or change the running application.')
        if existing.get('app') != 'eznest' or existing.get('version') != VERSION:
            raise RuntimeError(f'Another application or eznest version is using port {args.port}. Close it before starting this build.')
        if service_client and existing.get('shopService') is not True:
            raise RuntimeError('The listener is not the installed shop service.')
        if not args.no_browser:
            import webbrowser
            from startup import browser_page
            webbrowser.open(address + browser_page(page))
        return 0
    if service_client and not args.shop_service:
        raise RuntimeError('The shop service is offline. Ask the administrator to restore it; no separate stock database was created.')
    package_root = Path(sys.executable).resolve().parent if getattr(sys, 'frozen', False) else Path(__file__).resolve().parent
    frozen = getattr(sys, 'frozen', False)
    data = data_directory(package_root, args.data_dir, frozen=frozen, program_files=os.environ.get('ProgramFiles'), program_data=os.environ.get('ProgramData'))
    if args.shop_test:
        from shop_test import prepare
        prepare(data)
        os.environ['EZ_NEST_UPDATES'] = '0'
        os.environ['EZ_NEST_OUTPUT_UPLOADS'] = '0'
        os.environ['EZ_NEST_COUNTER_UPLOADS'] = '0'
    saved = load_shop(data)
    if args.lan:
        import shop_auth
        import shop_members
        if shop_auth.pin_configured(data) or shop_members.configured(data):
            host, lan = '0.0.0.0', True
            os.environ.pop('EZ_NEST_LAN_WAITING', None)
        else:
            # Fail closed but keep running: a startup task with --lan and no PIN
            # used to exit, leaving no page on which to set the PIN.
            host, lan = '127.0.0.1', False
            os.environ['EZ_NEST_LAN_WAITING'] = 'pin'
            print('Shop network stays closed until a shop PIN is set on this computer. Set it, then restart Ez Nest.', file=sys.stderr)
    else:
        host, lan = '127.0.0.1', False
        os.environ.pop('EZ_NEST_LAN_WAITING', None)
    data.mkdir(parents=True, exist_ok=True)
    os.environ['EZ_NEST_DATA'] = str(data.resolve())
    os.environ['EZ_NEST_PORT'] = str(args.port)
    os.environ['EZ_NEST_HOST'] = host
    os.environ['EZ_NEST_LAN'] = '1' if lan else '0'
    if args.tls_cert:
        os.environ['EZ_NEST_TLS_CERT'] = str(Path(args.tls_cert).resolve())
        os.environ['EZ_NEST_TLS_KEY'] = str(Path(args.tls_key).resolve())
    else:
        os.environ.pop('EZ_NEST_TLS_CERT', None)
        os.environ.pop('EZ_NEST_TLS_KEY', None)
    running = sys.modules.get('server')
    if running is not None:
        running.HOST = host
        running.PORT = args.port
        running.LAN = lan
        running.configure_tls(os.environ.get('EZ_NEST_TLS_CERT'), os.environ.get('EZ_NEST_TLS_KEY'))
    # Do not expose development-only pages in a distributed executable.
    if getattr(sys, 'frozen', False):
        os.environ.pop('EZ_NEST_TEST_UI', None)
    if not args.update_confirm and not args.shop_test and not args.local_only:
        import installer_update
        if installer_update.handoff_if_pending(installer_update.install_root(), data):
            return 0
    from server import serve
    serve(open_browser=not args.no_browser, page=page)
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except Exception as error:
        message = str(error)
        if sys.stderr:
            print(message, file=sys.stderr)
        if os.name == 'nt' and '--no-browser' not in sys.argv and '--update-confirm' not in sys.argv and '--apply-update' not in sys.argv and '--nest-worker' not in sys.argv and '--document-worker' not in sys.argv:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, message, 'eznest could not start', 0x10)
        raise SystemExit(1)

