#!/usr/bin/env python3
"""Serve the kickstart ISO over HTTPS or HTTP with Range support, for BMC virtual media (Lenovo XCC).

Why not `python3 -m http.server`: it ignores the Range header and always sends the whole
file. XCC mounts an HTTP URL through an HTTP FUSE file system and reads the ISO in pieces,
so the web server has to answer Range requests with 206 Partial Content.

Standard library only. Python 3.6+ (RHEL 8 platform python and newer), Linux or Windows.

  python serve_iso.py --cert cert/web.crt --key cert/web.key --allow 10.1.1.0/24    HTTPS, port 443
  python serve_iso.py --allow 10.1.1.0/24                                           HTTP, port 8080

The certificate comes from make_cert.py. Default --dir is the out folder of step 3.

Serves regular files under --dir (sub-directories too, for PXE / UEFI HTTP boot trees).
No directory listing, no hidden files, GET and HEAD only. --allow limits clients
(for example the BMC subnet); everyone else gets 403. Ports below 1024 need root on Linux.
Stop with Ctrl+C. The ISO holds the root password hash and the IP plan: stop the server
and remove the file once the hosts are installed.
"""
import argparse
import csv
import email.utils
import ipaddress
import os
import socket
import socketserver
import ssl
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer

UNSATISFIABLE = "unsatisfiable"
ISO_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "Step3_Build_ISO", "out")
PROGRESS_STEP = 64 * 1024 * 1024        # log Range progress every 64 MiB per client and file


def parse_range(header, size):
    """Single byte range -> (start, end) inclusive; None = send the whole file;
    UNSATISFIABLE = 416. Multiple ranges and unknown units are ignored (whole file),
    which RFC 7233 allows."""
    if not header:
        return None
    unit, _, spec = header.partition("=")
    if unit.strip().lower() != "bytes" or "," in spec:
        return None
    first, sep, last = spec.strip().partition("-")
    first, last = first.strip(), last.strip()
    if not sep or not (first + last).isdigit():
        return None
    if first == "":                         # bytes=-N : last N bytes
        n = int(last)
        if n == 0 or size == 0:
            return UNSATISFIABLE
        return max(0, size - n), size - 1
    start = int(first)
    if last and int(last) < start:
        return None                         # invalid range: ignore it
    if start >= size:
        return UNSATISFIABLE
    return start, min(int(last), size - 1) if last else size - 1


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"           # keep-alive; every response carries Content-Length
    server_version = "serve_iso/1.0"
    sys_version = ""

    def do_GET(self):
        self.serve(head=False)

    def do_HEAD(self):
        self.serve(head=True)

    def log_request(self, code="-", size="-"):
        pass                                # logged in serve() instead

    def log_message(self, fmt, *args):
        sys.stderr.write("%s %s %s\n" % (time.strftime("%H:%M:%S"), self.client_address[0], fmt % args))
        sys.stderr.flush()                  # Python < 3.9 block-buffers stderr when redirected to a file

    def fail(self, code, head, extra=None):
        body = ("%d %s\n" % (code, self.responses.get(code, ("",))[0])).encode()
        self.send_response(code)
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if not head:
            self.wfile.write(body)
        self.log_message('"%s" %d', self.requestline, code)

    def resolve(self):
        raw = urllib.parse.unquote(urllib.parse.urlsplit(self.path).path)
        parts = [p for p in raw.replace("\\", "/").split("/") if p]
        if not parts or any(p.startswith(".") or ":" in p for p in parts):
            return None                     # no '..', no hidden files, no drive letters
        root = self.server.root
        full = os.path.abspath(os.path.join(root, *parts))
        if os.path.commonpath([root, full]) != root or not os.path.isfile(full):
            return None
        return full

    def serve(self, head):
        if not self.server.allowed(self.client_address[0]):
            return self.fail(403, head)
        path = self.resolve()
        if path is None:
            return self.fail(404, head)
        try:
            f = open(path, "rb")
        except OSError:
            return self.fail(404, head)
        with f:
            st = os.fstat(f.fileno())
            size = st.st_size
            etag = '"%x-%x"' % (st.st_mtime_ns, size)
            modified = email.utils.formatdate(st.st_mtime, usegmt=True)
            rng = parse_range(self.headers.get("Range"), size)
            if_range = self.headers.get("If-Range")
            if rng is not None and if_range and if_range.strip() not in (etag, modified):
                rng = None                  # file changed since the client cached it
            if rng == UNSATISFIABLE:
                return self.fail(416, head, {"Content-Range": "bytes */%d" % size})
            start, end = rng if rng else (0, size - 1)
            length = end - start + 1 if size else 0
            self.send_response(206 if rng else 200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(length))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Last-Modified", modified)
            self.send_header("ETag", etag)
            if rng:
                self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
            self.end_headers()
            sent = 0
            if not head and length:
                try:
                    sent = self.connection.sendfile(f, start, length)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    self.close_connection = True
                    self.log_message('"%s" client closed the connection', self.requestline)
                    return
        rel = os.path.relpath(path, self.server.root).replace(os.sep, "/")
        if rng and not head and not self.server.verbose:
            self.server.progress(self, rel, sent, size)
        else:
            self.log_message('"%s" %d %d bytes%s', self.requestline, 206 if rng else 200, sent,
                             " (range %d-%d)" % (start, end) if rng else "")


class Server(socketserver.ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 64

    def __init__(self, addr, root, allow, verbose, tls=None, allow_from=None):
        self.tls = tls
        self.allow_from, self.from_mtime, self.from_ips = allow_from, None, set()
        if ":" in addr[0]:
            self.address_family = socket.AF_INET6
        HTTPServer.__init__(self, addr, Handler)
        self.root = root
        self.allow = allow
        self.verbose = verbose
        self.lock = threading.Lock()
        self.read = {}                      # (client, file) -> bytes served by Range

    def finish_request(self, request, client_address):
        # TLS handshake here, in the client's own thread: a slow client cannot block the others
        if not self.tls:
            return HTTPServer.finish_request(self, request, client_address)
        request.settimeout(15)
        with self.tls.wrap_socket(request, server_side=True) as s:
            s.settimeout(300)
            HTTPServer.finish_request(self, s, client_address)

    def handle_error(self, request, client_address):
        err = sys.exc_info()[1]
        if isinstance(err, (ssl.SSLEOFError, ssl.SSLZeroReturnError, socket.timeout)):
            return
        if isinstance(err, ssl.SSLError):
            hint = ""
            if "ALERT" in str(err).upper():
                hint = " -> the client refused our certificate: turn VerifyCertificate off (vm_verify.py --off)"
            sys.stderr.write("%s %s TLS error: %s%s\n" % (time.strftime("%H:%M:%S"), client_address[0], err.reason or err, hint))
            sys.stderr.flush()
            return
        if isinstance(err, (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)):
            return                          # client hung up (normal for virtual media readers)
        sys.stderr.write("%s %s error: %r\n" % (time.strftime("%H:%M:%S"), client_address[0], err))
        sys.stderr.flush()

    def listed(self):
        """bmc_ip values of --allow-from; read again when the file changes, so a new batch needs no restart."""
        try:
            mtime = os.stat(self.allow_from).st_mtime_ns
            if mtime != self.from_mtime:
                with open(self.allow_from, encoding="utf-8-sig", newline="") as f:
                    rows = csv.DictReader(r for r in f if r.strip() and not r.lstrip().startswith("#"))
                    self.from_ips = {(r.get("bmc_ip") or "").strip() for r in rows} - {""}
                self.from_mtime = mtime
        except (OSError, ValueError, csv.Error):
            pass                            # being saved right now: keep the last good list
        return self.from_ips

    def allowed(self, client):
        if self.allow_from and client in self.listed():
            return True
        if not self.allow:
            return not self.allow_from
        ip = ipaddress.ip_address(client.split("%")[0])
        if ip.version == 6 and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        return any(ip in net for net in self.allow)

    def progress(self, handler, rel, sent, size):
        key = (handler.client_address[0], rel)
        with self.lock:
            before = self.read.get(key, 0)
            self.read[key] = after = before + sent
        if before == 0:
            handler.log_message("started reading /%s by Range (file %d MiB)", rel, size // 1048576)
        elif after // PROGRESS_STEP != before // PROGRESS_STEP:
            handler.log_message("/%s: %d MiB served by Range", rel, after // 1048576)


def local_ip(allow):
    """Address this host would use towards the BMCs (UDP connect sends no packet)."""
    targets = ["192.0.2.1"]
    if allow:
        net = next(iter(allow))
        # first host, not the network address: Linux refuses to connect() to a subnet's
        # network/broadcast address (EACCES)
        targets.insert(0, str(net.network_address + 1 if net.num_addresses > 2 else net.network_address))
    for target in targets:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect((target, 9))
            return s.getsockname()[0]
        except OSError:
            pass
        finally:
            s.close()
    return socket.gethostname()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dir", default=ISO_DIR, help="directory to serve (default: out folder of step 3)")
    ap.add_argument("--port", type=int, help="TCP port (default 443 with --cert, else 8080)")
    ap.add_argument("--cert", help="certificate (PEM): serve HTTPS")
    ap.add_argument("--key", help="private key (PEM) of --cert")
    ap.add_argument("--bind", default="0.0.0.0", help="listen address (default 0.0.0.0; '::' for IPv6)")
    ap.add_argument("--allow", default="", help="comma separated client IPs / subnets, e.g. 10.1.1.0/24 (default: anyone)")
    ap.add_argument("--allow-from", help="hosts.csv: also allow every bmc_ip listed in it (read again when it changes)")
    ap.add_argument("-v", "--verbose", action="store_true", help="log every Range request")
    a = ap.parse_args()
    sys.stdout.reconfigure(errors="replace")    # never stop on a character the output cannot show
    if bool(a.cert) != bool(a.key):
        ap.error("--cert and --key go together")
    tls = None
    if a.cert:
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.minimum_version = ssl.TLSVersion.TLSv1_2
        try:
            tls.load_cert_chain(a.cert, a.key)
        except (OSError, ssl.SSLError) as e:
            sys.exit("cannot load --cert / --key: %s" % e)
    scheme = "https" if tls else "http"
    a.port = a.port or (443 if tls else 8080)

    root = os.path.abspath(a.dir)
    if not os.path.isdir(root):
        sys.exit("not a directory: %s" % root)
    try:
        allow = [ipaddress.ip_network(x.strip(), strict=False) for x in a.allow.split(",") if x.strip()]
    except ValueError as e:
        sys.exit("--allow: %s" % e)
    try:
        httpd = Server((a.bind, a.port), root, allow, a.verbose, tls, a.allow_from)
    except OSError as e:
        sys.exit("cannot listen on %s:%d: %s%s" % (a.bind, a.port, e,
                 " (ports below 1024 need root)" if a.port < 1024 else ""))

    host = local_ip([n for n in allow if n.version == 4])
    print("serving %s on %s:%d, clients: %s" % (root, a.bind, a.port, ", ".join(x for x in (a.allow, a.allow_from and "bmc_ip in " + a.allow_from) if x) or "anyone"))
    files = sorted(n for n in os.listdir(root) if not n.startswith(".") and os.path.isfile(os.path.join(root, n)))
    for n in files:
        print("  %s://%s:%d/%s  (%d MiB)" % (scheme, host, a.port, urllib.parse.quote(n),
                                              os.path.getsize(os.path.join(root, n)) // 1048576))
    if files:
        print("check (expect 206): curl -sk -o /dev/null -w '%%{http_code}\\n' -r 0-1023 %s://%s:%d/%s"
              % (scheme, host, a.port, urllib.parse.quote(files[0])))
    print("Ctrl+C to stop")
    sys.stdout.flush()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("stopped")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
