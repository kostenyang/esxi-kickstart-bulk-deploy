#!/usr/bin/env python3
"""Drive BMC virtual media over Redfish for many servers (written for Lenovo XCC,
standard Redfish calls so iDRAC / iLO usually work too).

Commands (BMC list = hosts.csv bmc_ip column, or --bmc 10.1.1.11,10.1.1.12):
  inventory  read serial / model / power / NIC MACs  -> CSV (fill hosts.csv from it)
  status     power state + what virtual media is inserted
  mount      insert the ISO URL, set one-time boot from CD, power on / restart
  eject      eject the virtual media

mount / eject only print what they would do unless --execute is given.

mount restarts the server and the ISO reinstalls it, so it skips a server when
  - the serial / MACs its BMC reports are not those of the hosts.csv row with that bmc_ip
    (bmc_ip typed wrong or swapped), or
  - something answers on 443 at its management IP (hosts.csv ip column): ESXi is installed, or
  - a remote CD is still inserted on the BMC: it is installing, or was not ejected yet.
mount therefore needs --hosts; add --bmc to pick servers from that list. --force (only
together with --bmc) ejects what is inserted and reinstalls anyway, but never a server that fails
the serial / MAC check: correct hosts.csv instead. The port 443 check needs this machine to reach
the management network; a host that is powered off does not answer.

mount also reads the server's Secure Boot setting and warns when it is on: the installer then
skips %firstboot, so NTP, SSH, the certificate and the VM Network VLAN are not set. Turn it off
for the install and back on afterwards. eject removes every medium inserted on that BMC, not only
this ISO, and lists what it removed.

Credentials: BMC_USER / BMC_PASSWORD env vars, or prompted once (same for all BMCs).

Lenovo XCC needs a higher feature level to mount a remote ISO: Enterprise (XCC),
Platinum (XCC2) or Premier (XCC3); without it the CD slot (EXT*) is not offered. The ISO URL must be
reachable from the BMC network. v2 serves it over HTTPS 443 (https://<web>/<iso>); XCC does not verify
the web server certificate, so a self-signed one from make_cert.py works. http/nfs/cifs are still accepted.

BMC calls ignore HTTP(S)_PROXY, REQUESTS_CA_BUNDLE and CURL_CA_BUNDLE from the environment:
a CA bundle there would turn certificate checks back on for self-signed BMCs (use --ca-bundle).
"""
import argparse
import concurrent.futures as cf
import csv
import getpass
import ipaddress
import os
import socket
import ssl
import sys
import urllib.parse

import requests
import urllib3

from build_ks_iso import norm_mac, norm_serial

MGMT_PORT = 443                 # ESXi management port used to spot installed hosts
SB_WARN = "Secure Boot is on: %firstboot will not run"


class RedfishError(requests.HTTPError):
    pass


def why(r):
    """Short reason for a failed Redfish call: HTTP status + MessageId + Message (+ a hint)."""
    try:
        err = r.json().get("error", {})
        info = (err.get("@Message.ExtendedInfo") or [{}])[0]
        mid = (info.get("MessageId") or err.get("code") or "").split(".")[-1]
        text = info.get("Message") or err.get("message") or err.get("Message") or ""
        msg = ("%s: %s" % (mid, text)).strip(": ")
    except (ValueError, AttributeError):
        msg = r.text[:200].strip()
    hint = ""
    if r.status_code == 401:
        hint = " -> check BMC_USER / BMC_PASSWORD (or account lockout)"
    elif "licen" in msg.lower():
        hint = " -> BMC licence too low (remote ISO needs XCC Enterprise / XCC2 Platinum / XCC3 Premier)"
    return ("HTTP %s %s%s" % (r.status_code, msg, hint)).strip()


class Bmc:
    def __init__(self, host, user, pw, verify=False, timeout=30):
        self.host = host
        self.base = "https://%s" % host
        self.s = requests.Session()
        self.s.trust_env = False        # no proxy / CA bundle from env vars: they override verify=False
        self.s.auth = (user, pw)
        self.s.verify = verify
        self.s.headers.update({"Accept": "application/json", "OData-Version": "4.0"})
        self.timeout = timeout
        self._system = self._manager = None

    # -- http
    def get(self, path):
        r = self.s.get(self.base + path, timeout=self.timeout)
        if r.status_code >= 400:
            raise RedfishError("GET %s: %s" % (path, why(r)), response=r)
        return r.json()

    def _etag(self, path):
        r = self.s.get(self.base + path, timeout=self.timeout)
        if r.status_code >= 400:
            raise RedfishError("GET %s: %s" % (path, why(r)), response=r)
        return r.headers.get("ETag") or r.json().get("@odata.etag")

    def patch(self, path, body):
        hdr = {}
        etag = self._etag(path)
        if etag:
            hdr["If-Match"] = etag
        r = self.s.patch(self.base + path, json=body, headers=hdr, timeout=self.timeout)
        if r.status_code == 412 and etag:      # some firmware wants a wildcard
            r = self.s.patch(self.base + path, json=body, headers={"If-Match": "*"}, timeout=self.timeout)
        return r

    def post(self, path, body):
        return self.s.post(self.base + path, json=body, timeout=self.timeout)

    # -- discovery
    def system(self):
        if not self._system:
            m = self.get("/redfish/v1/Systems")["Members"]
            self._system = m[0]["@odata.id"]
        return self._system

    def manager(self):
        if not self._manager:
            m = self.get("/redfish/v1/Managers")["Members"]
            self._manager = m[0]["@odata.id"]
        return self._manager

    def media_slots(self):
        """All virtual media members (Manager first, then System - newer firmware)."""
        out = []
        for owner in (self.manager(), self.system()):
            try:
                coll = self.get(owner).get("VirtualMedia", {}).get("@odata.id")
                if not coll:
                    continue
                for m in self.get(coll).get("Members", []):
                    out.append(self.get(m["@odata.id"]))
            except requests.HTTPError:
                continue
        return out

    def cd_slots(self):
        """Remote CD/DVD slots. XCC: EXT1..EXT4 are remote mounts, RDOC* are upload-to-BMC."""
        return [s for s in self.media_slots()
                if any(t in ("CD", "DVD") for t in s.get("MediaTypes", []))
                and not str(s.get("Id", "")).upper().startswith("RDOC")]

    def cd_slot(self):
        """Pick a remote CD/DVD slot, a free one first."""
        slots = self.cd_slots()
        if not slots:
            raise RuntimeError("no remote CD/DVD virtual media slot (license level? firmware?)")
        slots.sort(key=lambda s: (bool(s.get("Inserted")), not str(s.get("Id", "")).upper().startswith("EXT")))
        return slots[0]

    # -- reads
    def host_macs(self, sysd):
        """MACs of the server's own NIC ports, as 'label=mac', de-duplicated.

        Not the XCC's own port (that lives under Managers/) and not XCC's 'ToManager'
        interface (the Ethernet-over-USB link between the host and the XCC).
        Sources: Systems/<id>/EthernetInterfaces, then Chassis/*/NetworkAdapters/*/
        NetworkDeviceFunctions/* (Ethernet.PermanentMACAddress), where XCC2/XCC3
        document the physical-port MACs.
        """
        macs, seen = [], set()

        def add(label, mac):
            mac = (mac or "").strip().lower()
            if mac and mac != "00:00:00:00:00:00" and mac not in seen:
                seen.add(mac)
                macs.append("%s=%s" % (label, mac))

        eth = sysd.get("EthernetInterfaces", {}).get("@odata.id")
        if eth:
            for m in self.get(eth).get("Members", []):
                e = self.get(m["@odata.id"])
                if "tomanager" in str(e.get("Id", "")).lower():
                    continue
                add(e.get("Id", "?"), e.get("PermanentMACAddress") or e.get("MACAddress"))
        try:
            for ch in self.get("/redfish/v1/Chassis").get("Members", []):
                na = self.get(ch["@odata.id"]).get("NetworkAdapters", {}).get("@odata.id")
                if not na:
                    continue
                for a in self.get(na).get("Members", []):
                    ad = self.get(a["@odata.id"])
                    ndf = ad.get("NetworkDeviceFunctions", {}).get("@odata.id")
                    if not ndf:
                        continue
                    for f in self.get(ndf).get("Members", []):
                        fd = self.get(f["@odata.id"])
                        et = fd.get("Ethernet") or {}
                        add("%s/%s" % (ad.get("Id", "?"), fd.get("Id", "?")),
                            et.get("PermanentMACAddress") or et.get("MACAddress"))
        except requests.HTTPError:
            pass                                # optional source; EthernetInterfaces is enough
        return macs

    def inventory(self):
        sysd = self.get(self.system())
        macs = self.host_macs(sysd)
        return {"bmc_ip": self.host, "serial": sysd.get("SerialNumber", ""),
                "manufacturer": sysd.get("Manufacturer", ""), "model": sysd.get("Model", ""),
                "power": sysd.get("PowerState", ""), "bios": sysd.get("BiosVersion", ""),
                "macs": " ".join(macs)}

    def status(self):
        sysd = self.get(self.system())
        media = ["%s:%s" % (s.get("Id"), s.get("Image") or "-") for s in self.media_slots()
                 if s.get("Inserted")]
        boot = sysd.get("Boot", {})
        return {"bmc_ip": self.host, "serial": sysd.get("SerialNumber", ""), "power": sysd.get("PowerState", ""),
                "boot_override": "%s/%s" % (boot.get("BootSourceOverrideTarget"), boot.get("BootSourceOverrideEnabled")),
                "inserted": " ".join(media) or "-"}

    def secure_boot(self):
        """True / False from Systems/<id>/SecureBoot (SecureBootEnable), None when not reported."""
        link = (self.get(self.system()).get("SecureBoot") or {}).get("@odata.id")
        if not link:
            return None
        try:
            return self.get(link).get("SecureBootEnable")
        except requests.HTTPError:
            return None

    # -- writes
    def insert(self, slot, url):
        sid = slot["@odata.id"]
        proto = {"http": "HTTP", "https": "HTTPS", "nfs": "NFS", "smb": "CIFS", "cifs": "CIFS"}.get(
            urllib.parse.urlparse(url).scheme.lower())
        act = slot.get("Actions", {}).get("#VirtualMedia.InsertMedia", {}).get("target")
        if act:
            body = {"Image": url, "Inserted": True, "WriteProtected": True}
            if proto:
                body["TransferProtocolType"] = proto
            r = self.post(act, body)
            if r.status_code == 400 and "TransferProtocolType" in body:
                body.pop("TransferProtocolType")
                r = self.post(act, body)
        else:
            r = self.patch(sid, {"Image": url, "Inserted": True, "WriteProtected": True})
        if r.status_code >= 300:
            raise RuntimeError("insert media %s: %s" % (slot.get("Id"), why(r)))

    def eject(self, slot):
        act = slot.get("Actions", {}).get("#VirtualMedia.EjectMedia", {}).get("target")
        r = self.post(act, {}) if act else self.patch(slot["@odata.id"], {"Image": None, "Inserted": False})
        if r.status_code >= 300:
            raise RuntimeError("eject %s: %s" % (slot.get("Id"), why(r)))

    def boot_once_cd(self):
        r = self.patch(self.system(), {"Boot": {"BootSourceOverrideEnabled": "Once",
                                                "BootSourceOverrideTarget": "Cd"}})
        if r.status_code >= 300:
            raise RuntimeError("set boot override: %s" % why(r))

    def power_cycle(self):
        sysd = self.get(self.system())
        on = sysd.get("PowerState") == "On"
        act = sysd["Actions"]["#ComputerSystem.Reset"]
        allowed = act.get("ResetType@Redfish.AllowableValues") or []
        rtype = "On"
        if on:
            rtype = next((t for t in ("ForceRestart", "PowerCycle", "GracefulRestart") if not allowed or t in allowed),
                         "ForceRestart")
        r = self.post(act["target"], {"ResetType": rtype})
        if r.status_code >= 300:
            raise RuntimeError("reset %s: %s" % (rtype, why(r)))
        return rtype


# ---------------------------------------------------------------- cli
def targets(a):
    """BMC list plus the hosts.csv rows (all of them, also those without a bmc_ip)."""
    rows = []
    if a.hosts:
        with open(a.hosts, encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(r for r in f if r.strip() and not r.lstrip().startswith("#")):
                r = {(k or "").strip().lower(): v for k, v in r.items()}
                row = {k: (r.get(k) or "").strip() for k in ("hostname", "ip", "bmc_ip")}
                row["bmc_ip"] = row["bmc_ip"].lower()
                row.update(serial=norm_serial(r.get("serial")), mac=norm_mac(r.get("mac")))
                rows.append(row)
    if a.bmc:
        return list(dict.fromkeys(b.strip().lower() for b in a.bmc.split(",") if b.strip())), rows
    if not a.hosts:
        sys.exit("give --hosts hosts.csv (bmc_ip column) or --bmc ip,ip")
    bmcs = list(dict.fromkeys(r["bmc_ip"] for r in rows if r["bmc_ip"]))
    if not bmcs:
        sys.exit("no bmc_ip values in %s" % a.hosts)
    return bmcs, rows


def wrong_server(b, rows):
    """Why the server behind this BMC is not the one hosts.csv means, or "" when it is.

    Matched the way the installer's %pre does it: serial first, then any NIC MAC."""
    mine = [r for r in rows if r["bmc_ip"] == b.host]
    if not mine:
        return "no row with bmc_ip %s in hosts.csv" % b.host
    if len(mine) > 1:
        return "bmc_ip %s is on several rows of hosts.csv: %s" % (b.host, " ".join(r["hostname"] for r in mine))
    want = mine[0]
    sysd = b.get(b.system())
    serial = norm_serial(sysd.get("SerialNumber"))
    found = "serial %s" % (serial or "(none)")
    hits = [r for r in rows if serial and r["serial"] == serial]
    if not hits and any(r["mac"] for r in rows):
        macs = [norm_mac(m.rpartition("=")[2]) for m in b.host_macs(sysd)]
        found += ", MACs %s" % (" ".join(macs) or "(none)")
        hits = [r for r in rows if r["mac"] in macs]
    other = [r["hostname"] for r in hits if r is not want]
    if other:
        return "wrong server: the BMC reports %s = %s in hosts.csv, but bmc_ip is on the row of %s" % (
            found, " ".join(other), want["hostname"])
    if not hits:
        return "wrong server: the BMC reports %s, hosts.csv has %s for %s" % (
            found, " / ".join(x for x in (want["serial"], want["mac"]) if x) or "no serial or mac", want["hostname"])
    return ""


def in_use(ip):
    """Why a server with this management IP must not be reinstalled, or "" when nothing answers."""
    try:
        ipaddress.ip_address(ip)
    except ValueError:
        return "cannot check for an installed ESXi: bad ip %r in hosts.csv" % ip
    try:
        socket.create_connection((ip, MGMT_PORT), timeout=5).close()
    except OSError:
        return ""
    s = requests.Session()
    s.trust_env = False                 # ask the host itself, never a proxy
    try:
        r = s.get("https://%s:%d/sdk/vimServiceVersions.xml" % (ip, MGMT_PORT), verify=False, timeout=10)
        if r.status_code == 200 and "urn:vim25" in r.text:
            return "ESXi already answers at %s" % ip
    except requests.RequestException:
        pass
    return "%s is in use (%d answers, but not as ESXi)" % (ip, MGMT_PORT)


def blockers(b, ip):
    """Reasons not to mount + restart this server (empty = looks like a server to install)."""
    why_not = in_use(ip) if ip else "cannot check for an installed ESXi: this BMC has no ip in --hosts"
    out = [why_not] if why_not else []
    out += ["%s still holds %s" % (s.get("Id"), s.get("Image") or "an image") for s in b.cd_slots() if s.get("Inserted")]
    return out


def check_tls(host, port):
    """TLS handshake with the web server, without verifying its certificate (XCC does not either)."""
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    try:
        with socket.create_connection((host, port), timeout=10) as raw:
            with ctx.wrap_socket(raw, server_hostname=host) as s:
                print("ISO URL check: TLS handshake OK (%s, port %d)" % (s.version(), port))
                return True
    except (OSError, ssl.SSLError) as e:
        print("ISO URL check: WARNING TLS handshake with %s:%d failed (%s)" % (host, port, str(e)[:150]))
        return False


def check_iso_url(url):
    """Ask the web server for the first 1 KiB, the way BMC virtual media reads the ISO.
    Only a warning: this machine may not see the web server the way the BMCs do."""
    u = urllib.parse.urlparse(url)
    scheme = u.scheme.lower()
    if scheme not in ("http", "https"):
        return
    if scheme == "http":
        print("ISO URL check: NOTE plain HTTP; v2 expects https://<web>/<iso> on port 443")
    elif not check_tls(u.hostname, u.port or 443):
        return
    try:
        s = requests.Session()
        s.trust_env = False             # ask the web server itself, as the BMC does
        r = s.get(url, headers={"Range": "bytes=0-1023"}, stream=True, timeout=15, verify=False)
        r.close()
    except requests.RequestException as e:
        print("ISO URL check: cannot reach %s from this machine (%s)" % (url, str(e)[:150]))
        return
    if r.status_code == 206:
        total = r.headers.get("Content-Range", "").rpartition("/")[2]
        print("ISO URL check: 206 Partial Content, %s MiB - Range supported"
              % (int(total) // 1048576 if total.isdigit() else "?"))
    elif r.status_code == 200:
        print("ISO URL check: WARNING server ignored Range (HTTP 200); BMC virtual media reads the ISO "
              "in pieces, so the mount will likely fail. Use nginx / IIS / Apache or serve_iso.py, "
              "not 'python -m http.server'.")
    else:
        print("ISO URL check: WARNING HTTP %s for %s" % (r.status_code, url))


def run_one(cmd, host, a, cred, rows):
    b = Bmc(host, cred[0], cred[1], verify=a.ca_bundle or False)
    if cmd == "inventory":
        return b.inventory()
    if cmd == "status":
        return b.status()
    slot = b.cd_slot()
    if cmd == "eject":
        ins = [s for s in b.media_slots() if s.get("Inserted")]
        what = "; ".join("%s %s" % (s.get("Id", "?"), s.get("Image") or "(no image name)") for s in ins)
        if not a.execute:
            return {"bmc_ip": host, "plan": "eject " + (what or "(nothing inserted)")}
        for s in ins:
            b.eject(s)
        return {"bmc_ip": host, "result": "ejected %d: %s" % (len(ins), what) if ins else "nothing inserted"}
    # mount
    wrong = wrong_server(b, rows)
    if wrong:                           # not even with --force: the ISO would install another row, or none
        return {"bmc_ip": host, "skipped": wrong}
    stop = blockers(b, next(r["ip"] for r in rows if r["bmc_ip"] == host))
    if stop and not a.force:
        return {"bmc_ip": host, "skipped": "; ".join(stop)}
    power = b.get(b.system()).get("PowerState")
    sb = {"warning": SB_WARN} if b.secure_boot() else {}
    old = [s for s in b.cd_slots() if s.get("Inserted")]
    if old:                             # they are ejected first, so every slot is free again
        slot = min(b.cd_slots(), key=lambda s: not str(s.get("Id", "")).upper().startswith("EXT"))
    if not a.execute:
        return dict({"bmc_ip": host, "plan": "%s%sinsert %s into %s; boot once Cd; %s" % (
            "FORCED (%s); " % "; ".join(stop) if stop else "",
            "eject %s; " % " ".join(s.get("Id", "?") for s in old) if old else "",
            a.iso_url, slot.get("Id"), "restart" if power == "On" else "power on")}, **sb)
    for s in old:                       # only with --force: never leave an older ISO next to the new one
        b.eject(s)
    b.insert(slot, a.iso_url)
    b.boot_once_cd()
    rtype = "skipped (--no-reset)" if a.no_reset else b.power_cycle()
    return dict({"bmc_ip": host, "result": "mounted on %s, boot once Cd, reset %s" % (slot.get("Id"), rtype)}, **sb)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["inventory", "status", "mount", "eject"])
    ap.add_argument("--hosts", help="hosts.csv with a bmc_ip column")
    ap.add_argument("--bmc", help="comma separated BMC addresses; with --hosts: only these servers of the list")
    ap.add_argument("--iso-url", help="ISO URL reachable from the BMCs (mount)")
    ap.add_argument("--execute", action="store_true", help="really do mount / eject (default: show plan)")
    ap.add_argument("--force", action="store_true",
                    help="mount: reinstall installed servers (needs --bmc; not for a wrong server)")
    ap.add_argument("--no-reset", action="store_true", help="mount + boot override only, do not reset")
    ap.add_argument("--parallel", type=int, default=8)
    ap.add_argument("--ca-bundle", help="CA bundle to verify BMC certificates (default: no verification)")
    ap.add_argument("--csv", help="write results to this CSV file")
    a = ap.parse_args()
    if a.command == "mount" and not a.iso_url:
        ap.error("mount needs --iso-url")
    if a.command == "mount" and not a.hosts:
        ap.error("mount needs --hosts hosts.csv to check for installed servers (add --bmc to pick some of them)")
    if a.force and not (a.command == "mount" and a.bmc):
        ap.error("--force is for mount and needs --bmc: name the servers to reinstall")
    if not a.ca_bundle:
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

    hosts, rows = targets(a)
    if a.command == "mount":
        check_iso_url(a.iso_url)
    user = os.environ.get("BMC_USER") or input("BMC user: ")
    pw = os.environ.get("BMC_PASSWORD") or getpass.getpass("BMC password: ")
    results = []
    with cf.ThreadPoolExecutor(max_workers=max(1, a.parallel)) as ex:
        futs = {ex.submit(run_one, a.command, h, a, (user, pw), rows): h for h in hosts}
        for f in cf.as_completed(futs):
            h = futs[f]
            try:
                results.append(f.result())
            except Exception as e:      # report and continue with the others
                results.append({"bmc_ip": h, "error": str(e)[:300]})
    results.sort(key=lambda r: [int(x) if x.isdigit() else x for x in r["bmc_ip"].replace(":", ".").split(".")])
    cols = []
    for r in results:
        cols += [k for k in r if k not in cols]
    print(" | ".join(cols))
    for r in results:
        print(" | ".join(str(r.get(c, "")) for c in cols))
    if a.csv:
        with open(a.csv, "w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=cols)
            w.writeheader()
            w.writerows(results)
        print("written: %s" % a.csv)
    skipped = sum("skipped" in r for r in results)
    if skipped:
        print("\n%d of %d server(s) skipped, nothing was changed on them. To retry a server that did not install, "
              "eject it first;\nto reinstall one on purpose, use --bmc <BMC> --force. If the reason is the serial, the MAC "
              "or the bmc_ip,\ncorrect hosts.csv (compare it with the inventory output); --force does not override that."
              % (skipped, len(results)))
    sb_on = sum("warning" in r for r in results)
    if sb_on:
        print("\n%d server(s) have Secure Boot on. The install works, but %%firstboot does not run: no NTP, SSH,\n"
              "certificate or VM Network VLAN. Turn Secure Boot off before --execute, back on after the install." % sb_on)
    if a.command in ("mount", "eject") and not a.execute:
        print("\n(dry run - add --execute to do it)")
    sys.exit(1 if any("error" in r for r in results) else 0)


if __name__ == "__main__":
    main()
