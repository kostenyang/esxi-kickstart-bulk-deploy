#!/usr/bin/env python3
"""Offline test of the v2 HTTPS path: make_cert.py -> serve_iso.py over TLS -> what XCC and mount do.

  python lab-test/test_https_serve.py [--server-python <python for serve_iso.py>] [--port 443]

Runs on loopback only (127.0.0.1); no BMC, ESXi or other host is contacted.
Checks: certificate files and .pfx (with and without PFX_PASSWORD), Range 206 / full 200 with the
right bytes, 416, parallel Range readers, plain HTTP on the TLS port (handshake fails, server keeps
serving), --allow (403), the xcc_redfish.py URL check and the InsertMedia body for an https URL.
"""
import argparse
import concurrent.futures as cf
import contextlib
import hashlib
import io
import os
import socket
import subprocess
import sys
import tempfile
import time

import requests
import urllib3
from cryptography import x509
from cryptography.hazmat.primitives.serialization import pkcs12

HERE = os.path.dirname(os.path.abspath(__file__))
V2 = os.path.dirname(HERE)
sys.path.insert(0, V2)
import xcc_redfish as x  # noqa: E402

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
FAILS = []


def check(cond, what):
    print("  %s %s" % ("PASS" if cond else "FAIL", what))
    if not cond:
        FAILS.append(what)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def make_cert(out, password=None):
    env = dict(os.environ)
    env.pop("PFX_PASSWORD", None)
    if password:
        env["PFX_PASSWORD"] = password
    r = subprocess.run([sys.executable, os.path.join(V2, "make_cert.py"), "--name", "127.0.0.1",
                        "--name", "web01.example.com", "--out", out], env=env, capture_output=True, text=True)
    return r


def start_server(py, root, cert, key, port, allow="127.0.0.1"):
    log = open(os.path.join(root, "..", "serve-%d.log" % (port or 443)), "w+")
    p = subprocess.Popen([py, os.path.join(V2, "serve_iso.py"), "--dir", root, "--cert", cert, "--key", key,
                          "--bind", "127.0.0.1", "--allow", allow] + (["--port", str(port)] if port else []),
                         stdout=log, stderr=subprocess.STDOUT)
    for _ in range(50):
        try:
            with socket.create_connection(("127.0.0.1", port or 443), timeout=0.2):
                return p, log
        except OSError:
            time.sleep(0.1)
    p.kill()
    log.seek(0)
    sys.exit("serve_iso.py did not start:\n" + log.read())


def get(url, rng=None):
    s = requests.Session()
    s.trust_env = False
    return s.get(url, headers={"Range": rng} if rng else {}, verify=False, timeout=30)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--server-python", default=sys.executable, help="interpreter for serve_iso.py")
    ap.add_argument("--port", type=int, default=0, help="TLS port (default: a free one; 443 = default port)")
    a = ap.parse_args()
    tmp = tempfile.mkdtemp(prefix="ksiso-https-")
    root = os.path.join(tmp, "iso")
    os.makedirs(root)
    iso = os.path.join(root, "esxi-ks-test.iso")
    data = os.urandom(8 * 1024 * 1024 + 123)            # 8 MiB + a bit, random bytes
    with open(iso, "wb") as f:
        f.write(data)
    sha = hashlib.sha256(data).hexdigest()

    print("make_cert.py")
    r = make_cert(os.path.join(tmp, "cert"))
    check(r.returncode == 0, "runs without PFX_PASSWORD (%s)" % (r.stderr.strip()[-120:] or "ok"))
    crt = x509.load_pem_x509_certificate(open(os.path.join(tmp, "cert", "web.crt"), "rb").read())
    san = crt.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    check([str(i) for i in san.get_values_for_type(x509.IPAddress)] == ["127.0.0.1"]
          and san.get_values_for_type(x509.DNSName) == ["web01.example.com"], "SAN = IP 127.0.0.1 + DNS name")
    check(crt.public_key().key_size == 2048 and crt.signature_hash_algorithm.name == "sha256", "RSA 2048, SHA-256")
    key, c2, _ = pkcs12.load_key_and_certificates(open(os.path.join(tmp, "cert", "web.pfx"), "rb").read(), None)
    check(c2 == crt and key is not None, "web.pfx (no password) holds the key and the same certificate")
    r = make_cert(os.path.join(tmp, "cert"))
    check(r.returncode != 0 and "already exists" in (r.stderr + r.stdout), "refuses to overwrite existing files")
    r = make_cert(os.path.join(tmp, "cert-pw"), password="Test-only-pfx-1")
    key, c3, _ = pkcs12.load_key_and_certificates(open(os.path.join(tmp, "cert-pw", "web.pfx"), "rb").read(),
                                                   b"Test-only-pfx-1")
    check(r.returncode == 0 and key is not None, "web.pfx with PFX_PASSWORD opens with that password")
    try:
        pkcs12.load_key_and_certificates(open(os.path.join(tmp, "cert-pw", "web.pfx"), "rb").read(), None)
        check(False, "password-protected .pfx refuses an empty password")
    except ValueError:
        check(True, "password-protected .pfx refuses an empty password")

    port = a.port or free_port()
    ver = subprocess.run([a.server_python, "-c", "import sys;print(sys.version.split()[0])"],
                         capture_output=True, text=True).stdout.strip()
    print("serve_iso.py over TLS (Python %s, port %d)" % (ver, port))
    cert, keyf = os.path.join(tmp, "cert", "web.crt"), os.path.join(tmp, "cert", "web.key")
    p, log = start_server(a.server_python, root, cert, keyf, None if port == 443 else port)
    base = "https://127.0.0.1" + ("" if port == 443 else ":%d" % port)
    url = base + "/esxi-ks-test.iso"
    try:
        r = get(url, "bytes=0-1023")
        check(r.status_code == 206 and r.content == data[:1024]
              and r.headers.get("Content-Range") == "bytes 0-1023/%d" % len(data), "Range 0-1023 -> 206, right bytes")
        r = get(url, "bytes=5000000-5999999")
        check(r.status_code == 206 and r.content == data[5000000:6000000], "Range in the middle -> 206, right bytes")
        r = get(url, "bytes=-100")
        check(r.status_code == 206 and r.content == data[-100:], "suffix Range -> 206, right bytes")
        r = get(url, "bytes=%d-" % (len(data) + 10))
        check(r.status_code == 416, "Range past the end -> 416")
        r = get(url)
        check(r.status_code == 200 and hashlib.sha256(r.content).hexdigest() == sha, "full GET -> 200, SHA-256 matches")

        def piece(i):
            s, e = i * 1048576, min((i + 1) * 1048576, len(data)) - 1
            r = get(url, "bytes=%d-%d" % (s, e))
            return r.status_code == 206 and r.content == data[s:e + 1]
        with cf.ThreadPoolExecutor(8) as ex:
            ok = list(ex.map(piece, range(9)))
        check(all(ok), "8 parallel Range readers, 9 pieces, all right")

        try:
            requests.get(url.replace("https://", "http://"), timeout=5)
        except requests.RequestException:
            pass
        r = get(url, "bytes=0-9")
        check(r.status_code == 206, "plain HTTP on the TLS port fails, server keeps serving")
        r = get(base + "/../serve-%d.log" % port)
        check(r.status_code == 404, "path outside --dir -> 404")

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            x.check_iso_url(url)
        out = buf.getvalue()
        check("TLS handshake OK (TLSv1." in out and "206 Partial Content" in out,
              "xcc_redfish check_iso_url: %s" % " / ".join(l.replace("ISO URL check: ", "") for l in out.splitlines()))
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            x.check_iso_url("https://127.0.0.1:%d/esxi-ks-test.iso" % free_port())
        check("TLS handshake with" in buf.getvalue(), "check_iso_url warns when nothing listens on the port")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            x.check_iso_url("http://127.0.0.1:%d/esxi-ks-test.iso" % free_port())
        check("NOTE plain HTTP" in buf.getvalue(), "check_iso_url notes a plain-HTTP URL")
    finally:
        p.terminate()
        p.wait(10)

    print("serve_iso.py --allow")
    port2 = free_port()
    p2, _ = start_server(a.server_python, root, cert, keyf, port2, allow="192.0.2.0/24")
    try:
        r = get("https://127.0.0.1:%d/esxi-ks-test.iso" % port2, "bytes=0-9")
        check(r.status_code == 403, "client outside --allow -> 403")
    finally:
        p2.terminate()
        p2.wait(10)

    log.seek(0)
    text = log.read()
    check("serving" in text and "over HTTPS" in text, "start-up line says HTTPS")
    check(("check (expect 206): curl -k" in text) and (base in text), "start-up prints the https URL and curl -k check")
    check("TLS handshake failed" in text, "plain HTTP attempt is logged as a TLS handshake failure")
    check("started reading /esxi-ks-test.iso by Range" in text, "Range progress is logged")

    print("InsertMedia body for an https URL")
    sent = []

    class R:
        status_code = 204
    b = x.Bmc("127.0.0.1", "u", "p")
    b.post = lambda path, body: (sent.append((path, dict(body))), R())[1]
    b.insert({"@odata.id": "/redfish/v1/Managers/1/VirtualMedia/EXT1", "Id": "EXT1",
              "Actions": {"#VirtualMedia.InsertMedia": {"target": "/redfish/v1/Managers/1/VirtualMedia/EXT1/"
                                                                  "Actions/VirtualMedia.InsertMedia"}}}, url)
    check(sent and sent[0][1].get("TransferProtocolType") == "HTTPS" and sent[0][1].get("Image") == url,
          "TransferProtocolType HTTPS, Image = the https URL")

    print("\n%d FAIL" % len(FAILS))
    print("server log: %s" % log.name)
    sys.exit(1 if FAILS else 0)


if __name__ == "__main__":
    main()
