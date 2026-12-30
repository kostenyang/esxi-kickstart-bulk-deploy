#!/usr/bin/env python3
"""Offline test of the 'xcc_redfish.py mount' guard, against mock BMCs and mock hosts on loopback.

  python lab-test/test_mount_guard.py

No real BMC or ESXi is contacted. Mock management IPs: 127.0.0.11 = ESXi, 127.0.0.12 = nothing,
127.0.0.13 = some other web server.
"""
import contextlib
import datetime as dt
import http.server
import io
import json
import os
import ssl
import sys
import tempfile
import threading

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import build_ks_iso as k  # noqa: E402
import xcc_redfish as x  # noqa: E402

TMP = tempfile.mkdtemp(prefix="ksiso-guard-")
PEM = os.path.join(TMP, "mock.pem")
OLD, NEW = "nfs://web/old.iso", "nfs://web/new.iso"      # nfs: no URL pre-check


def make_cert():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "mock")])
    now = dt.datetime.now(dt.timezone.utc)
    crt = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(1)
           .not_valid_before(now - dt.timedelta(days=1)).not_valid_after(now + dt.timedelta(days=1))
           .sign(key, hashes.SHA256()))
    with open(PEM, "wb") as f:
        f.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
                                  serialization.NoEncryption()) + crt.public_bytes(serialization.Encoding.PEM))


def serve(handler, ip="127.0.0.1", port=0):
    srv = http.server.ThreadingHTTPServer((ip, port), handler)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(PEM)
    srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv.server_address[1]


class Base(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def out(self, body, code=200):
        body = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def bmc(serial="", mac="", sb=False):
    """One mock BMC of a server with this serial / NIC MAC and Secure Boot setting (None = not reported);
    returns (address, slots dict, write log)."""
    slots, log = dict.fromkeys(("RDOC1", "EXT1", "EXT2")), []

    class H(Base):
        def do_GET(self):
            p = self.path
            fixed = {
                "/redfish/v1/Systems": {"Members": [{"@odata.id": "/sys"}]},
                "/redfish/v1/Managers": {"Members": [{"@odata.id": "/mgr"}]},
                "/redfish/v1/Chassis": {"Members": []},
                "/eth": {"Members": [{"@odata.id": "/eth/1"}]},
                "/eth/1": {"Id": "NIC1", "PermanentMACAddress": mac},
                "/sys/sb": {"SecureBootEnable": sb},
                "/sys": {"SerialNumber": serial, "EthernetInterfaces": {"@odata.id": "/eth"},
                         **({} if sb is None else {"SecureBoot": {"@odata.id": "/sys/sb"}}),
                         "PowerState": "On", "Actions": {"#ComputerSystem.Reset": {"target": "/reset"}}},
                "/mgr": {"VirtualMedia": {"@odata.id": "/vm"}},
                "/vm": {"Members": [{"@odata.id": "/vm/" + s} for s in slots]}}
            if p in fixed:
                return self.out(fixed[p])
            s = p.split("/")[-1]
            self.out({"@odata.id": p, "Id": s, "MediaTypes": ["CD", "DVD"], "Inserted": bool(slots[s]),
                      "Image": slots[s], "Actions": {"#VirtualMedia.InsertMedia": {"target": p + "/ins"},
                                                     "#VirtualMedia.EjectMedia": {"target": p + "/ej"}}})

        def write(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            part = self.path.split("/")
            if part[-1] == "ins":
                slots[part[2]] = body["Image"]
            elif part[-1] == "ej":
                slots[part[2]] = None
            log.append(" ".join(part[2:]) or part[1])
            self.out({})
        do_POST = do_PATCH = write

    return "127.0.0.1:%d" % serve(H), slots, log


def run(*argv):
    out, code = io.StringIO(), 0
    sys.argv = ["xcc_redfish.py"] + list(argv)
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        try:
            x.main()
        except SystemExit as e:
            code = e.code
    return code, out.getvalue()


def check(name, ok, text=""):
    print("%s %s" % ("PASS" if ok else "FAIL", name))
    if not ok:
        print(text)
        check.bad += 1


check.bad = 0


def main():
    make_cert()
    os.environ.update(BMC_USER="mock", BMC_PASSWORD="mock")

    class Esxi(Base):
        def do_GET(self):
            self.out(b"<namespaces><namespace><name>urn:vim25</name></namespace></namespaces>")

    class Other(Base):
        def do_GET(self):
            self.out(b"hello", 404)

    x.MGMT_PORT = serve(Esxi, "127.0.0.11")
    serve(Other, "127.0.0.13", x.MGMT_PORT)
    done, fresh, other, noip = bmc("S1"), bmc("s 2"), bmc("S3"), bmc("S4")
    csv = os.path.join(TMP, "hosts.csv")
    with open(csv, "w", encoding="utf-8") as f:
        f.write("hostname,IP,serial,bmc_ip\na.x.lab,127.0.0.11,S1,%s\nb.x.lab,127.0.0.12,S2,%s\n"
                "c.x.lab,127.0.0.13,S3,%s\nd.x.lab,,S4,%s\n" % (done[0], fresh[0], other[0], noip[0]))
    go = ("mount", "--hosts", csv, "--iso-url")

    code, t = run(*go, OLD)
    check("dry run changes nothing", not any(b[2] for b in (done, fresh, other, noip)) and code == 0, t)
    check("dry run shows 3 skipped", "3 of 4 server(s) skipped" in t, t)

    code, t = run(*go, OLD, "--execute")
    check("installed host is skipped", not done[2] and "ESXi already answers at 127.0.0.11" in t, t)
    check("IP used by something else is skipped", not other[2] and "127.0.0.13 is in use" in t, t)
    check("row without ip is skipped", not noip[2] and "cannot check" in t, t)
    check("new host is mounted and restarted", fresh[1]["EXT1"] == OLD and fresh[2][-1] == "reset", t)

    n = len(fresh[2])
    code, t = run(*go, NEW, "--execute")
    check("host with an ISO still inserted is skipped", len(fresh[2]) == n and "EXT1 still holds " + OLD in t, t)

    run("eject", "--bmc", fresh[0], "--execute")
    code, t = run(*go, NEW, "--bmc", fresh[0], "--execute")
    check("eject, then mount --bmc works", fresh[1] == {"RDOC1": None, "EXT1": NEW, "EXT2": None}, t)
    check("--bmc touches only that server", not done[2] and not other[2] and done[0] not in t, t)

    code, t = run(*go, OLD, "--bmc", fresh[0], "--force")
    check("--force dry run shows the plan only", "FORCED" in t and "eject EXT1" in t and fresh[1]["EXT1"] == NEW, t)
    code, t = run(*go, OLD, "--bmc", fresh[0], "--force", "--execute")
    check("--force leaves one ISO inserted", fresh[1] == {"RDOC1": None, "EXT1": OLD, "EXT2": None}, t)
    code, t = run(*go, NEW, "--bmc", done[0], "--force", "--execute")
    check("--force reinstalls an installed host", done[1]["EXT1"] == NEW and done[2][-1] == "reset", t)

    code, t = run(*go, NEW, "--force", "--execute")
    check("--force without --bmc is refused", code == 2 and "needs --bmc" in t, t)
    code, t = run("mount", "--bmc", fresh[0], "--iso-url", NEW, "--execute")
    check("mount without --hosts is refused", code == 2 and "needs --hosts" in t, t)
    code, t = run(*go, NEW, "--bmc", "127.0.0.1:1", "--execute")
    check("unknown BMC ends with an error", code == 1 and "error" in t, t)

    # ---- is the server behind bmc_ip the one the row means?
    ma, mb, mc = ("AA-BB-CC-00-00-0%d" % i for i in (1, 2, 3))
    a, b, c, d = bmc("S1", ma), bmc("S2", mb), bmc("S3", mc), bmc()
    quiet = lambda *bs: not any(s[2] for s in bs)       # noqa: E731

    def rows(*lines):
        with open(csv, "w", encoding="utf-8") as f:
            f.write("hostname,ip,serial,mac,bmc_ip\n" + "".join("%s.x.lab,%s,%s,%s,%s\n" % r for r in lines))

    rows(("a", "127.0.0.11", "S1", "", b[0]), ("b", "127.0.0.12", "S2", "", a[0]))
    code, t = run(*go, OLD, "--execute")
    check("swapped bmc_ip: both skipped", quiet(a, b) and "serial S1 = a.x.lab in hosts.csv, but bmc_ip is on the row of "
          "b.x.lab" in t and "2 of 2" in t, t)
    code, t = run(*go, OLD, "--bmc", a[0], "--force", "--execute")
    check("swapped bmc_ip: --force does not override", quiet(a, b) and "wrong server" in t, t)
    rows(("a", "127.0.0.12", "S1", "", a[0]), ("b", "127.0.0.12", "S2", "", c[0]))
    code, t = run(*go, OLD, "--bmc", c[0], "--execute")
    check("server that is not in the list is skipped", quiet(c) and "reports serial S3, hosts.csv has S2 for b.x.lab" in t, t)
    rows(("a", "127.0.0.12", "S1", "", a[0]), ("b", "127.0.0.12", "S2", "", a[0]))
    code, t = run(*go, OLD, "--execute")
    check("bmc_ip on two rows is skipped", quiet(a) and "several rows of hosts.csv: a.x.lab b.x.lab" in t, t)
    code, t = run(*go, OLD, "--bmc", b[0], "--force", "--execute")
    check("--bmc without a row is skipped, also with --force", quiet(b) and "no row with bmc_ip" in t, t)
    rows(("a", "127.0.0.12", "", ma, b[0]), ("b", "127.0.0.12", "", mb, a[0]), ("d", "127.0.0.12", "S4", "", d[0]))
    code, t = run(*go, OLD, "--execute")
    check("MAC only, swapped: both skipped", quiet(a, b) and "= a.x.lab in hosts.csv" in t, t)
    check("BMC that reports no serial and no MAC is skipped", quiet(d) and "serial (none), MACs (none)" in t, t)
    rows(("a", "127.0.0.12", "S2", "", ""), ("b", "127.0.0.12", "", mb, b[0]))
    code, t = run(*go, OLD, "--execute")
    check("serial wins over MAC, as in %pre", quiet(b) and "serial S2 = a.x.lab" in t, t)
    rows(("a", "127.0.0.12", "", ma.lower().replace("-", ":"), a[0]), ("b", "127.0.0.12", "typo", mb, b[0]))
    code, t = run(*go, OLD, "--execute")
    check("MAC match installs (other MAC format; serial typo)", a[1]["EXT1"] == b[1]["EXT1"] == OLD and "skipped" not in
          t.replace("skipped (--no", ""), t)

    # ---- Secure Boot warning, eject details, env vars
    on, off, quiet_sb = bmc("S7", sb=True), bmc("S8"), bmc("S9", sb=None)
    rows(("g", "127.0.0.12", "S7", "", on[0]), ("h", "127.0.0.12", "S8", "", off[0]), ("i", "127.0.0.12", "S9", "", quiet_sb[0]))
    code, t = run(*go, OLD)
    line = {b[0]: next(l for l in t.splitlines() if l.startswith(b[0] + " ")) for b in (on, off, quiet_sb)}
    check("dry run warns when Secure Boot is on, only there", x.SB_WARN in line[on[0]] and x.SB_WARN not in
          line[off[0]] + line[quiet_sb[0]] and "1 server(s) have Secure Boot on" in t and quiet(on), t)
    code, t = run(*go, OLD, "--bmc", on[0], "--execute")
    check("Secure Boot on still mounts, with the warning", on[1]["EXT1"] == OLD and x.SB_WARN in t, t)
    code, t = run("eject", "--bmc", on[0])
    check("eject dry run names the slot and the image", "eject EXT1 " + OLD in t and on[1]["EXT1"] == OLD, t)
    code, t = run("eject", "--bmc", "%s,%s" % (on[0], off[0]), "--execute")
    check("eject result names what it removed", "ejected 1: EXT1 " + OLD in t and "nothing inserted" in t
          and on[1]["EXT1"] is None, t)
    import requests.certs
    os.environ.update(REQUESTS_CA_BUNDLE=requests.certs.where(), CURL_CA_BUNDLE=requests.certs.where())
    try:
        code, t = run("status", "--bmc", off[0])
    finally:
        os.environ.pop("REQUESTS_CA_BUNDLE"); os.environ.pop("CURL_CA_BUNDLE")
    check("REQUESTS_CA_BUNDLE does not turn verification on", code == 0 and "error" not in t, t)

    site = dict(k.DEFAULT_SITE, netmask="255.0.0.0", gateway="127.0.0.1")
    rows(("a", "127.0.0.11", "S1", "", "BMC1.x.lab"), ("b", "127.0.0.12", "S2", "", "bmc1.x.lab"),
         ("c", "127.0.0.13", "S3", "", ""), ("d", "127.0.0.14", "S4", "", ""))
    err = k.load_hosts(csv, site)[1]
    check("builder refuses a duplicate bmc_ip, not blank ones", err == ["duplicate bmc_ip bmc1.x.lab (lines 2 and 3)"], err)

    print("%d FAIL" % check.bad)
    sys.exit(1 if check.bad else 0)


if __name__ == "__main__":
    main()
