"""Command line: sign in to iCloud once (interactive), check session status."""

from __future__ import annotations

import argparse
import getpass
import json
import sys

from .engine.config import load_config, save_apple_id
from .apple_transport import configure_session


def cmd_login(args: argparse.Namespace) -> int:
    from pyicloud import PyiCloudService
    from pyicloud.exceptions import PyiCloudException

    cfg = load_config()
    apple_id = args.apple_id or cfg.apple_id or input("Apple ID: ").strip()
    if not apple_id:
        print("no Apple ID given", file=sys.stderr)
        return 2
    cfg.session_dir.mkdir(parents=True, exist_ok=True)
    try:
        api = PyiCloudService(apple_id, getpass.getpass("Password: "), cookie_directory=str(cfg.session_dir), authenticate=False, verify=True)
        configure_session(api)
        api.authenticate()
        if api.requires_2fa:
            code = input("2FA code (from a trusted Apple device): ").strip()
            if not api.validate_2fa_code(code):
                print("2FA failed", file=sys.stderr)
                return 1
            api.trust_session()
    except PyiCloudException as e:
        print(f"login failed: {e}", file=sys.stderr)
        return 1
    save_apple_id(cfg.session_dir, apple_id)
    print(f"signed in as {apple_id}; trusted session: {api.is_trusted_session}")
    print(f"session saved under {cfg.session_dir}")
    return 0


def cmd_status(_args: argparse.Namespace) -> int:
    from .engine.service import DriveService

    st = DriveService(load_config()).status()
    print(json.dumps(st, indent=2))
    return 0 if st["online"] else 1


def cmd_auth(args):
    import os
    from pathlib import Path
    from .oauth_provider import BridgeAuthProvider
    provider=BridgeAuthProvider(Path(os.environ.get('DATA_DIR','/data'))/'state'/'auth.sqlite','',os.environ.get('PUBLIC_URL','https://localhost'))
    try:
        if args.cmd=='auth-list':print(json.dumps(provider.list_admin(),indent=2))
        elif args.cmd=='auth-approve':provider.approve_client(args.id)
        elif args.cmd=='auth-delete-client':provider.delete_client(args.id)
        elif args.all:provider.revoke_all()
        elif args.id:provider.revoke_grant(args.id)
        else:raise SystemExit('Specify a grant id or --all')
    finally:provider.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="icloud-drive-bridge", description="iCloud Drive bridge utilities")
    sub = p.add_subparsers(dest="cmd", required=True)
    lg = sub.add_parser("login", help="sign in once at a terminal; saves a session, never stores the password")
    lg.add_argument("--apple-id", help="Apple ID email (else ICLOUD_APPLE_ID, the saved one, or a prompt)")
    lg.set_defaults(fn=cmd_login)
    sub.add_parser("status", help="check the saved iCloud session").set_defaults(fn=cmd_status)
    sub.add_parser('auth-list',help='list safe OAuth metadata').set_defaults(fn=cmd_auth)
    for command in ('auth-approve','auth-delete-client'):
        parser=sub.add_parser(command)
        parser.add_argument('id')
        parser.set_defaults(fn=cmd_auth)
    parser=sub.add_parser('auth-revoke',help='revoke one grant or all grants')
    parser.add_argument('id',nargs='?')
    parser.add_argument('--all',action='store_true')
    parser.set_defaults(fn=cmd_auth)
    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
