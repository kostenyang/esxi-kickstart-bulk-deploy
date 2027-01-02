#!/usr/bin/env python3
"""Turn XCC virtual media certificate verification off or back on (one slot, one or more BMCs).

  python vm_verify.py --bmc 192.168.20.11 --off      show current value, set VerifyCertificate=false, read back
  python vm_verify.py --bmc 192.168.20.11 --on       set it back to true after the installation
  python vm_verify.py --bmc 192.168.20.11            show only, change nothing

--bmc can be given several times, or use --hosts <csv> to take every bmc_ip in the file
(with neither: every bmc_ip in Config/hosts.csv). The slot defaults to EXT1 (the one xcc_redfish.py uses).
User comes from BMC_USER (default USERID); the password is asked at run time and never stored.
"""
import argparse
import csv
import getpass
import os
import sys

import requests
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
SCHEME = "https"
COMMON = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "Config")   # hosts.csv / site.json shared by all steps


def url(bmc, slot):
    return "%s://%s/redfish/v1/Systems/1/VirtualMedia/%s" % (SCHEME, bmc, slot)


def show(s, bmc, slot):
    r = s.get(url(bmc, slot), timeout=30)
    r.raise_for_status()
    d = r.json()
    return d.get("VerifyCertificate"), r.headers.get("ETag") or d.get("@odata.etag")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bmc", action="append", default=[], help="XCC IP (can repeat)")
    ap.add_argument("--hosts", help="hosts.csv; every bmc_ip in it (default when no --bmc: Config/hosts.csv)")
    ap.add_argument("--slot", default="EXT1")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--off", action="store_true", help="set VerifyCertificate=false")
    g.add_argument("--on", action="store_true", help="set VerifyCertificate=true")
    a = ap.parse_args()
    if a.hosts or not a.bmc:
        path = a.hosts or os.path.join(COMMON, "hosts.csv")
        with open(path, newline="", encoding="utf-8-sig") as f:
            rows = csv.DictReader(r for r in f if r.strip() and not r.lstrip().startswith("#"))
            a.bmc += [(r.get("bmc_ip") or "").strip() for r in rows if (r.get("bmc_ip") or "").strip()]
    if not a.bmc:
        ap.error("no bmc_ip found: give --bmc or --hosts")

    user = os.environ.get("BMC_USER", "USERID")
    pw = os.environ.get("BMC_PASSWORD") or getpass.getpass("BMC password: ")
    target = False if a.off else True if a.on else None
    bad = 0
    print("bmc_ip | slot | before | after")
    for bmc in a.bmc:
        s = requests.Session()
        s.auth = (user, pw)
        s.verify = False
        s.trust_env = False                 # ignore proxy / CA bundle env vars, like xcc_redfish.py
        try:
            before, etag = show(s, bmc, a.slot)
            after = before
            if target is not None and before != target:
                h = {"Content-Type": "application/json"}
                if etag:
                    h["If-Match"] = etag
                r = s.patch(url(bmc, a.slot), json={"VerifyCertificate": target}, headers=h, timeout=30)
                if r.status_code == 412:
                    _, etag = show(s, bmc, a.slot)
                    h["If-Match"] = etag or "*"
                    r = s.patch(url(bmc, a.slot), json={"VerifyCertificate": target}, headers=h, timeout=30)
                if r.status_code >= 400:
                    raise RuntimeError("PATCH HTTP %s %s" % (r.status_code, r.text[:200]))
                after, _ = show(s, bmc, a.slot)
            print("%s | %s | %s | %s" % (bmc, a.slot, before, after))
            if target is not None and after != target:
                bad += 1
        except Exception as e:
            bad += 1
            print("%s | %s | error | %s" % (bmc, a.slot, str(e)[:200]))
    if target is None:
        print("(show only - add --off or --on to change)")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
