"""
Control the microscope over HTTP: browser UI + JSON API

Examples:
./app/webserver.py
./app/webserver.py --microscope mock-grbl --imager mock --port 8081
./app/webserver.py --network
./app/webserver.py --api-only

Then browse to http://localhost:8080/ or use the API, ex:
curl 'http://localhost:8080/api/v1/state'; echo
See http://localhost:8080/docs for the full API (uscope/web/api.py)
"""

from uscope.session import HeadlessSession
from uscope.web import server
from uscope import util
from uscope import app_log
from uscope.config import get_bc

import argparse
import secrets
import sys
import traceback


def parse_args():
    parser = argparse.ArgumentParser(
        description="Control the microscope over HTTP (browser UI + JSON API)")
    parser.add_argument("--microscope", help="Which microscope config to use")
    parser.add_argument("--port",
                        type=int,
                        default=server.DEFAULT_PORT,
                        help="Port to listen on (default: %(default)s)")
    parser.add_argument(
        "--network",
        action="store_true",
        help="Accept connections from other computers (default: localhost only)"
    )
    parser.add_argument("--api-only",
                        action="store_true",
                        help="Serve the JSON API without the browser UI")
    parser.add_argument(
        "--imager",
        choices=("config", "mock"),
        default="config",
        help=
        "config: camera from the microscope config. mock: no camera (blank images)"
    )
    parser.add_argument(
        "--no-argus-state",
        action="store_true",
        help=
        "Don't start with the objective / global scalar last saved by Argus")
    parser.add_argument(
        "--token",
        help="Shared token clients must send (?token=, Bearer header). "
        "Default: none on localhost, random with --network")
    parser.add_argument("--no-token",
                        action="store_true",
                        help="Allow --network without a token")
    parser.add_argument("--verbose",
                        action="store_true",
                        help="Log every HTTP request")
    return parser.parse_args()


def get_token(args):
    if args.token:
        server.check_token(args.token)
        return args.token
    if args.network and not args.no_token:
        return secrets.token_urlsafe(16)
    return None


def run(args):
    token = get_token(args)
    session = HeadlessSession(microscope_name=args.microscope,
                              imager="mock" if args.imager == "mock" else None,
                              argus_state=not args.no_argus_state)
    util.register_emergency_stop(session.motion.emergency_stop)
    try:
        host = "0.0.0.0" if args.network else "127.0.0.1"
        where = "<this computer>" if args.network else "localhost"
        url = f"http://{where}:{args.port}/"
        if token:
            url += f"?token={token}"
        print(f"pyuscope web server: {url}" +
              (" (API only)" if args.api_only else ""))
        if token:
            print(f"Token: {token}")
        print("Press Ctrl+C to stop")
        try:
            started = server.serve(
                session,
                host=host,
                port=args.port,
                token=token,
                api_only=args.api_only,
                log_level="info" if args.verbose else "warning")
        except SystemExit:
            # uvicorn exits on startup errors (ex: port already in use)
            started = False
        except KeyboardInterrupt:
            # uvicorn handled Ctrl+C (clean shutdown) then re-raises it
            print("")
            print("Web server stopped")
            started = True
        if not started:
            print("Web server failed to start")
            return 1
        return 0
    finally:
        session.shutdown()


def main():
    args = parse_args()
    # Tagged as Argus may be launched in the same second
    app_log.install(get_bc().get_data_dir(), tag="webserver")
    try:
        sys.exit(run(args))
    except KeyboardInterrupt:
        print("Forced exit")
        util.run_emergency_stops()
        sys.exit(130)
    except Exception:
        traceback.print_exc()
        util.run_emergency_stops()
        sys.exit(1)


if __name__ == "__main__":
    main()
