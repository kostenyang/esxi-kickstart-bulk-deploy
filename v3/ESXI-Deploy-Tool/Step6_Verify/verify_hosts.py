#!/usr/bin/env python3
"""Check freshly installed ESXi hosts against what VCF bring-up / commission expects.

For every row in hosts.csv:
  dns-fwd   FQDN resolves to the IP            dns-rev  IP resolves back to the FQDN
  cert      443 certificate CN/SAN = FQDN       name     host's own hostname.domain = FQDN
  build     ESXi build (= --expect-build)       ntp      NTP servers set, ntpd running
  time      host clock vs this machine          ssh      TSM-SSH running (if --expect-ssh)
  vlan      Management Network VLAN = csv vlan, VM Network on the same VLAN

Root password: ESXI_ROOT_PASSWORD env var or prompt. Exit code 1 if any FAIL.
DNS checks use this machine's resolver; run it from a box that uses the customer DNS.
"""
import argparse
import csv
import datetime as dt
import getpass
import json
import os
import socket
import ssl
import sys

from cryptography import x509
from cryptography.x509.oid import NameOID
from pyVim.connect import Disconnect, SmartConnect
from pyVmomi import vim


COMMON = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "Config")   # hosts.csv / site.json shared by all steps


def read_hosts(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        rows = csv.DictReader(r for r in f if r.strip() and not r.lstrip().startswith("#"))
        return [{(k or "").strip().lower(): (v or "").strip() for k, v in r.items() if k} for r in rows]


def cert_names(ip):
    pem = ssl.get_server_certificate((ip, 443), timeout=10)
    c = x509.load_pem_x509_certificate(pem.encode())
    cn = [a.value for a in c.subject.get_attributes_for_oid(NameOID.COMMON_NAME)]
    try:
        san = c.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(x509.DNSName)
    except x509.ExtensionNotFound:
        san = []
    return [n.lower() for n in cn + san]


def check_host(h, pw, a):
    fqdn, ip = h["hostname"].lower(), h["ip"]
    res = {}

    def put(k, ok, detail):
        res[k] = ("PASS" if ok is True else "WARN" if ok is None else "FAIL", detail)

    try:
        addrs = {i[4][0] for i in socket.getaddrinfo(fqdn, None, socket.AF_INET)}
        put("dns-fwd", ip in addrs, ",".join(sorted(addrs)))
    except socket.gaierror as e:
        put("dns-fwd", False, "no record (%s)" % e.strerror)
    except OSError as e:
        put("dns-fwd", False, "lookup failed (%s)" % e)
    try:
        name = socket.gethostbyaddr(ip)[0].lower().rstrip(".")
        put("dns-rev", name == fqdn, name)
    except (socket.herror, socket.gaierror) as e:
        put("dns-rev", False, "no PTR (%s)" % e.strerror if hasattr(e, "strerror") else "no PTR")
    except OSError as e:
        put("dns-rev", False, "lookup failed (%s)" % e)
    try:
        names = cert_names(ip)
        put("cert", fqdn in names, " ".join(sorted(set(names))))
    except Exception as e:
        put("cert", False, "443 unreachable: %s" % e)
        return res

    si = None
    try:
        si = SmartConnect(host=ip, user="root", pwd=pw, sslContext=ssl._create_unverified_context())
        host = si.content.rootFolder.childEntity[0].hostFolder.childEntity[0].host[0]
        cfg = host.config
        dns = cfg.network.dnsConfig
        own = ("%s.%s" % (dns.hostName, dns.domainName)).lower().strip(".")
        put("name", own == fqdn, own)
        prod = cfg.product
        build_ok = True if not a.expect_build else (prod.build == a.expect_build)
        put("build", build_ok, "%s build %s" % (prod.version, prod.build))
        svc = {s.key: s for s in cfg.service.service}
        ntp_srv = list(cfg.dateTimeInfo.ntpConfig.server or [])
        ntpd = svc.get("ntpd")
        put("ntp", bool(ntp_srv) and bool(ntpd and ntpd.running),
            "%s running=%s policy=%s" % (",".join(ntp_srv) or "-", ntpd and ntpd.running, ntpd and ntpd.policy))
        htime = host.configManager.dateTimeSystem.QueryDateTime()
        skew = (htime - dt.datetime.now(dt.timezone.utc)).total_seconds()
        put("time", True if abs(skew) <= a.max_skew else None, "%+.1fs vs this machine" % skew)
        ssh = svc.get("TSM-SSH")
        if a.expect_ssh:
            put("ssh", bool(ssh and ssh.running), "running=%s policy=%s" % (ssh and ssh.running, ssh and ssh.policy))
        pgs = {p.spec.name: p.spec.vlanId for p in cfg.network.portgroup}
        mgmt = pgs.get("Management Network")
        want = int(h.get("vlan") or a.vlan or 0)
        vmn = pgs.get("VM Network")
        ok = mgmt == want and (vmn is None or vmn == mgmt)
        put("vlan", ok, "mgmt=%s vmnet=%s want=%s" % (mgmt, vmn, want))
    except vim.fault.InvalidLogin:
        put("login", False, "root login failed")
    except Exception as e:
        put("login", False, str(e)[:200])
    finally:
        if si:
            Disconnect(si)
    return res


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--hosts", default=os.path.join(COMMON, "hosts.csv"), help="default: hosts.csv in the shared folder")
    ap.add_argument("--expect-build", help="ESXi build number that matches the VCF BOM, e.g. 25714478")
    ap.add_argument("--only", help="check only these ESXi IPs (comma separated)")
    ap.add_argument("--expect-ssh", action="store_true", help="require SSH running")
    ap.add_argument("--vlan", type=int, help="mgmt VLAN when the csv column is empty (default: vlan in Config/site.json)")
    ap.add_argument("--max-skew", type=float, default=5.0, help="seconds of clock skew before WARN")
    a = ap.parse_args()
    if a.vlan is None:
        with open(os.path.join(COMMON, "site.json"), encoding="utf-8-sig") as f:
            a.vlan = json.load(f).get("vlan") or 0
    pw = os.environ.get("ESXI_ROOT_PASSWORD") or getpass.getpass("ESXi root password: ")
    hosts = read_hosts(a.hosts)
    if a.only:
        hosts = [h for h in hosts if h["ip"] in a.only.split(",")]
    order = ["dns-fwd", "dns-rev", "cert", "name", "build", "ntp", "time", "ssh", "vlan", "login"]
    bad = 0
    for h in hosts:
        try:
            r = check_host(h, pw, a)
        except KeyboardInterrupt:
            sys.exit("\nstopped (Ctrl+C)")
        except Exception as e:                  # one host must not stop the whole run
            r = {"login": ("FAIL", "check failed: %s: %s" % (type(e).__name__, str(e)[:200]))}
        print("\n%s (%s)" % (h["hostname"], h["ip"]))
        for k in order:
            if k in r:
                st, detail = r[k]
                bad += st == "FAIL"
                print("  %-4s %-8s %s" % (st, k, detail))
    print("\n%d host(s), %d FAIL" % (len(hosts), bad))
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
