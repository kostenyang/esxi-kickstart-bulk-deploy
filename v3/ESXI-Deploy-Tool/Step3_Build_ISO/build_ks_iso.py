#!/usr/bin/env python3
"""Build ONE custom ESXi installer ISO that installs many hosts unattended.

The ISO carries a kickstart (KS.CFG) whose %pre section reads the server's
serial number (SMBIOS) and NIC MAC addresses, looks them up in a table built
from hosts.csv, and writes that host's network line (IP / hostname / VLAN).
Every server boots the same ISO (BMC virtual media, USB or PXE) and picks its
own identity. A server that is not in the table stops the installer before
any disk is touched.

The same KS.CFG also works for PXE / UEFI HTTP boot (ks=http://.../KS.CFG).

Usage:
  python build_ks_iso.py --iso <base ESXi ISO>      # hosts.csv / site.json from the shared folder, output in out/
  python build_ks_iso.py --ks-only                  # KS.CFG only, for review
  python build_ks_iso.py --iso <base ESXi ISO> --hosts <other.csv> --site <other.json>
  python build_ks_iso.py --hash-password          # print a SHA-512 crypt hash

Requires: Python 3.8+, pycdlib (pip install pycdlib) for ISO output.
"""
import argparse
import csv
import datetime as dt
import getpass
import hashlib
import io
import ipaddress
import json
import os
import re
import secrets
import shlex
import sys

TOOL = "esxi-bulk-install/build_ks_iso.py"
COMMON = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "Config")   # hosts.csv / site.json shared by all steps

# ---------------------------------------------------------------- password hash
_ITOA = "./0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
_SHA512_ORDER = [(0, 21, 42), (22, 43, 1), (44, 2, 23), (3, 24, 45), (25, 46, 4),
                 (47, 5, 26), (6, 27, 48), (28, 49, 7), (50, 8, 29), (9, 30, 51),
                 (31, 52, 10), (53, 11, 32), (12, 33, 54), (34, 55, 13), (56, 14, 35),
                 (15, 36, 57), (37, 58, 16), (59, 17, 38), (18, 39, 60), (40, 61, 19),
                 (62, 20, 41)]


def sha512_crypt(password, salt=None, rounds=5000):
    """SHA-512 crypt ($6$), same output as `openssl passwd -6`. No crypt module needed."""
    if salt is None:
        salt = "".join(secrets.choice(_ITOA) for _ in range(16))
    salt = salt[:16]
    p, s = password.encode("utf-8"), salt.encode("ascii")
    plen = len(p)
    b = hashlib.sha512(p + s + p).digest()
    a = hashlib.sha512(p + s)
    i = plen
    while i > 64:
        a.update(b)
        i -= 64
    a.update(b[:i])
    i = plen
    while i > 0:
        a.update(b if i & 1 else p)
        i >>= 1
    a = a.digest()
    dp = hashlib.sha512(p * plen).digest()
    pbytes = (dp * (plen // 64 + 1))[:plen]
    ds = hashlib.sha512(s * (16 + a[0])).digest()
    sbytes = (ds * (len(s) // 64 + 1))[:len(s)]
    c = a
    for r in range(rounds):
        h = hashlib.sha512()
        h.update(pbytes if r & 1 else c)
        if r % 3:
            h.update(sbytes)
        if r % 7:
            h.update(pbytes)
        h.update(c if r & 1 else pbytes)
        c = h.digest()
    out = []

    def enc(v, n):
        for _ in range(n):
            out.append(_ITOA[v & 0x3F])
            v >>= 6
    for x, y, z in _SHA512_ORDER:
        enc((c[x] << 16) | (c[y] << 8) | c[z], 4)
    enc(c[63], 2)
    head = "$6$" if rounds == 5000 else "$6$rounds=%d$" % rounds
    return head + salt + "$" + "".join(out)


# ---------------------------------------------------------------- input
DEFAULT_SITE = {
    "dns_servers": [],            # up to 2
    "dns_search": [],
    "ntp_servers": [],
    "netmask": "",
    "gateway": "",
    "vlan": 0,
    "mgmt_nic": "vmnic0",         # vmnicN or a MAC address
    "install": "--firstdisk=local --overwritevmfs",
    "install_disk_size_gb": [],   # [min, max]: %pre installs on the ONE local disk in this size range (GB, 10^9)
    "install_disk_local_only": True,   # with install_disk_size_gb: ignore disks ESXi does not report as local (SAN LUNs) and USB
    "root_password_hash": "",     # $6$... ; empty = prompt / ESXI_ROOT_PASSWORD
    "enable_ssh": True,
    "suppress_shell_warning": True,
    "vm_network_vlan_follow_mgmt": True,
    "regenerate_certs": True,
    "firstboot_reboot": True,
    "firstboot_poweroff": True,   # power off instead: the XCC then shows that the install is complete, no ESXi network needed
    "extra_kernelopt": "",
}

FQDN_RE = re.compile(r"^(?=.{4,253}$)([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}$")
MAC_RE = re.compile(r"^([0-9a-f]{2}:){5}[0-9a-f]{2}$")
NIC_RE = re.compile(r"^vmnic\d{1,3}$")
SAFE_RE = re.compile(r"^[A-Za-z0-9 ._:/=,+-]*$")


def norm_serial(s):
    """Serials are compared without whitespace, upper case (VMware VMs report spaces)."""
    return re.sub(r"\s+", "", s or "").upper()


def norm_mac(m):
    m = (m or "").strip().lower().replace("-", ":")
    if re.fullmatch(r"[0-9a-f]{12}", m):
        m = ":".join(m[i:i + 2] for i in range(0, 12, 2))
    return m


def load_site(path):
    site = dict(DEFAULT_SITE)
    if path:
        with open(path, encoding="utf-8-sig") as f:
            try:
                data = json.load(f)
            except json.JSONDecodeError as e:
                sys.exit("%s: line %d is not valid JSON (%s). Check the commas and quotes on this line and the one above."
                         % (path, e.lineno, e.msg))
        unknown = set(data) - set(DEFAULT_SITE) - {"_comment"}
        if unknown:
            sys.exit("site file: unknown keys: %s" % ", ".join(sorted(unknown)))
        site.update({k: v for k, v in data.items() if k != "_comment"})
    return site


def load_hosts(path, site):
    errors, hosts = [], []
    with open(path, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(row for row in f if row.strip() and not row.lstrip().startswith("#")))
    if not rows:
        sys.exit("hosts file has no rows: %s" % path)
    for n, r in enumerate(rows, start=2):
        if None in r:
            errors.append("line %d: too many commas (the file has %d columns)" % (n, len(r) - 1))
            r.pop(None)
        r = {(k or "").strip().lower(): (v or "").strip() for k, v in r.items()}
        h = {
            "line": n,
            "hostname": r.get("hostname", "").lower(),
            "ip": r.get("ip", ""),
            "serial": norm_serial(r.get("serial", "")),
            "mac": norm_mac(r.get("mac", "")),
            "netmask": r.get("netmask") or site["netmask"],
            "gateway": r.get("gateway") or site["gateway"],
            "vlan": r.get("vlan") or str("" if site["vlan"] is None else site["vlan"]),
            "mgmt_nic": (r.get("mgmt_nic") or site["mgmt_nic"]).lower(),
            "bmc_ip": r.get("bmc_ip", "").lower(),
        }
        where = "line %d (%s)" % (n, h["hostname"] or "?")
        if not FQDN_RE.match(h["hostname"]):
            errors.append("%s: hostname must be an FQDN" % where)
        try:
            ip = ipaddress.IPv4Address(h["ip"])
            net = ipaddress.IPv4Network("%s/%s" % (h["ip"], h["netmask"]), strict=False)
            gw = ipaddress.IPv4Address(h["gateway"])
            if gw not in net:
                errors.append("%s: gateway %s not in %s" % (where, gw, net))
            if ip in (net.network_address, net.broadcast_address):
                errors.append("%s: ip %s is the network/broadcast address" % (where, ip))
        except ValueError as e:
            errors.append("%s: bad ip/netmask/gateway: %s" % (where, e))
        if not h["serial"] and not h["mac"]:
            errors.append("%s: need serial or mac to identify the server" % where)
        if h["serial"] and not SAFE_RE.match(h["serial"]):
            errors.append("%s: serial has unsupported characters" % where)
        if h["mac"] and not MAC_RE.match(h["mac"]):
            errors.append("%s: bad mac %r" % (where, h["mac"]))
        if not (NIC_RE.match(h["mgmt_nic"]) or MAC_RE.match(norm_mac(h["mgmt_nic"]))):
            errors.append("%s: mgmt_nic must be vmnicN or a MAC" % where)
        if not h["vlan"]:
            errors.append("%s: vlan is empty here and in site.json (0 = no VLAN tag)" % where)
            h["vlan"] = "0"
        elif not h["vlan"].isdigit() or int(h["vlan"]) > 4094:
            errors.append("%s: vlan must be 0-4094" % where)
        hosts.append(h)
    for key in ("hostname", "ip", "serial", "mac", "bmc_ip"):
        seen = {}
        for h in hosts:
            if h[key]:
                if h[key] in seen:
                    errors.append("duplicate %s %s (lines %d and %d)" % (key, h[key], seen[h[key]], h["line"]))
                seen[h[key]] = h["line"]
    keys = [h["serial"] for h in hosts if h["serial"]]
    macs = set(h["mac"] for h in hosts if h["mac"])
    for k in keys:
        if k.lower() in macs:
            errors.append("serial %s collides with a MAC" % k)
    return hosts, errors


def check_site(site):
    errors = []
    dns = site["dns_servers"]
    if not isinstance(dns, list) or not 1 <= len(dns) <= 2:
        errors.append("site: dns_servers must list 1-2 servers")
    for v in list(dns) + list(site["ntp_servers"]) + list(site["dns_search"]):
        if not SAFE_RE.match(str(v)) or " " in str(v):
            errors.append("site: bad value %r" % v)
    if not site["ntp_servers"]:
        errors.append("site: ntp_servers is empty (VCF needs NTP)")
    for k in ("install", "extra_kernelopt"):
        v = site[k].replace('"', "") if k == "install" else site[k]
        if not SAFE_RE.match(v) or "\n" in v:
            errors.append("site: %s has unsupported characters" % k)
    errors += check_install(site["install"])
    sz = site["install_disk_size_gb"]
    if not isinstance(site["install_disk_local_only"], bool):
        errors.append("site: install_disk_local_only must be true or false")
    if sz:
        if (not isinstance(sz, list) or len(sz) != 2 or not all(isinstance(v, (int, float)) for v in sz)
                or not 0 < sz[0] < sz[1]):
            errors.append("site: install_disk_size_gb must be [min, max] in GB, e.g. [400, 500]")
        if re.search(r"--(first)?disk", site["install"]):
            errors.append("site: with install_disk_size_gb, install must not have --firstdisk/--disk (e.g. \"--overwritevmfs\")")
    h = site["root_password_hash"]
    if h and not h.startswith("$6$"):
        errors.append("site: root_password_hash must be a SHA-512 crypt ($6$...) hash")
    return errors


def check_install(line):
    """The installer splits this line with shlex: a disk model that contains spaces needs double
    quotes. Without them it only warns about the extra word, looks for a disk named after the first
    word, finds none and stops - on every host."""
    try:
        tokens = shlex.split(line)
    except ValueError:
        return ['site: install has an unclosed "']
    prev = "--"
    for t in tokens:
        if not t.startswith("--") and (not prev.startswith("--") or "=" in prev or prev == "--"):
            return ['site: install: %r is not an option. A value with spaces needs double quotes, '
                    'in site.json: "install": "--firstdisk=\\"MODEL NAME\\" --overwritevmfs"' % t]
        prev = t
    return []


# ---------------------------------------------------------------- kickstart
def network_line(h, site):
    nic = h["mgmt_nic"] if NIC_RE.match(h["mgmt_nic"]) else norm_mac(h["mgmt_nic"])
    parts = ["network --bootproto=static", "--device=%s" % nic, "--ip=%s" % h["ip"],
             "--netmask=%s" % h["netmask"], "--gateway=%s" % h["gateway"],
             '--nameserver="%s"' % ",".join(site["dns_servers"]), "--hostname=%s" % h["hostname"]]
    if int(h["vlan"]):
        parts.append("--vlanid=%s" % int(h["vlan"]))
    return " ".join(parts)


def build_ks(hosts, site, root_hash):
    now = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    case_lines = []
    for h in hosts:
        pats = []
        if h["serial"]:
            pats.append('"%s"' % h["serial"])
        if h["mac"]:
            pats.append('"%s"' % h["mac"])
        case_lines.append("    %s)" % "|".join(pats))
        case_lines.append("      echo '%s' > /tmp/ksiso-host.cfg" % network_line(h, site))
        if not site["install_disk_size_gb"]:
            case_lines.append("      echo 'install %s' >> /tmp/ksiso-host.cfg" % site["install"])
        case_lines.append("      echo '%s' > /tmp/ksiso-id; return 0;;" % h["hostname"])
    ks = []
    ks.append("# Generated by %s at %s for %d host(s). Review before use." % (TOOL, now, len(hosts)))
    ks.append("# 'install' is written per host by %pre: a server that is not in the table gets no")
    ks.append("# install command, which is a fatal script error (unknown commands are only warnings).")
    ks.append("vmaccepteula")
    ks.append("rootpw --iscrypted %s" % root_hash)
    ks.append("%include /tmp/ksiso-host.cfg")
    ks.append("reboot")
    ks.append("")
    ks.append("%pre --interpreter=busybox")
    ks.append("# Identify this server by SMBIOS serial, then by any NIC MAC.")
    ks.append("# Diagnostics: /tmp/ksiso-pre.err (Alt+F1, root, no password, while the installer runs).")
    ks.append("cli() {")
    ks.append("  # try a clean environment first, then the installer's own")
    ks.append('  OUT=$(env -i PATH=/bin:/sbin localcli "$@" 2>>/tmp/ksiso-pre.err)')
    ks.append('  if [ -n "$OUT" ]; then echo "cli $*: env-i ok" >> /tmp/ksiso-pre.err; echo "$OUT"; return 0; fi')
    ks.append('  OUT=$(localcli "$@" 2>>/tmp/ksiso-pre.err)')
    ks.append('  if [ -n "$OUT" ]; then echo "cli $*: plain ok" >> /tmp/ksiso-pre.err; echo "$OUT"; return 0; fi')
    ks.append("  return 1")
    ks.append("}")
    ks.append("n=0")
    ks.append('while [ $n -lt 20 ]; do PLAT=$(cli hardware platform get) && break; n=$((n+1)); sleep 3; done')
    ks.append("NICS=$(cli network nic list)")
    ks.append('echo "tries=$n" >> /tmp/ksiso-pre.err')
    ks.append("# no 'tr' in the ESXi 9.x installer: use awk for case and whitespace")
    ks.append("SERIAL=$(echo \"$PLAT\" | awk '/^[[:space:]]*Serial Number:/ {sub(/^[[:space:]]*Serial Number:/, \"\"); gsub(/[[:space:]]/, \"\"); print toupper($0); exit}')")
    ks.append("MACS=$(echo \"$NICS\" | grep -o -E '([0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}' | awk '{print tolower($0)}')")
    ks.append('echo "serial=$SERIAL macs=$MACS" >> /tmp/ksiso-pre.err')
    ks.append("match() {")
    ks.append('  case "$1" in')
    ks.extend(case_lines)
    ks.append("  esac")
    ks.append("  return 1")
    ks.append("}")
    ks.append('FOUND=""')
    ks.append('if [ -n "$SERIAL" ] && match "$SERIAL"; then FOUND="serial $SERIAL"; fi')
    ks.append('if [ -z "$FOUND" ]; then for m in $MACS; do if match "$m"; then FOUND="mac $m"; break; fi; done; fi')
    ks.append('if [ -z "$FOUND" ]; then')
    ks.append("  # Not in the table: no install command -> the installer stops before touching any disk.")
    ks.append("  # The unknown-command warnings show what this server reported, for hosts.csv.")
    ks.append('  echo "KSISO_NOT_IN_TABLE" > /tmp/ksiso-host.cfg')
    ks.append('  echo "KSISO_SERIAL=${SERIAL:-none}" >> /tmp/ksiso-host.cfg')
    ks.append("  for m in $MACS; do echo \"KSISO_MAC=$m\" >> /tmp/ksiso-host.cfg; done")
    ks.append("fi")
    if site["install_disk_size_gb"]:
        lo, hi = site["install_disk_size_gb"]
        local = bool(site["install_disk_local_only"])
        ks.append("# Install disk: the ONE %sdisk of %s-%s GB. 0 or more than 1 -> no install command -> stop."
                  % ("local (Is Local: true, not USB) " if local else "", lo, hi))
        ks.append('if [ -n "$FOUND" ]; then')
        ks.append("  DEVS=$(cli storage core device list)")
        ks.append("  # one line per disk in the size range: OK <device> or NO <device>")
        ks.append("  SCAN=$(echo \"$DEVS\" | awk -v lo=%s -v hi=%s -v only=%d '" % (lo, hi, local))
        ks.append('    function fin() { if (dev != "" && gb >= lo && gb <= hi) print ((!only || (loc == "true" && usb != "true")) ? "OK " : "NO ") dev }')
        ks.append('    /^[^[:space:]]/ { fin(); dev=$1; sub(/:$/, "", dev); gb=0; loc=""; usb=""; next }')
        ks.append("    /^[[:space:]]+Size:/ { gb=$2*1048576/1000000000 }")
        ks.append("    /^[[:space:]]+Is Local:/ { loc=$3 }")
        ks.append("    /^[[:space:]]+Is USB:/ { usb=$3 }")
        ks.append("    END { fin() }')")
        ks.append("  CAND=$(echo \"$SCAN\" | awk '$1==\"OK\" {print $2}')")
        ks.append("  OTHER=$(echo \"$SCAN\" | awk '$1==\"NO\" {print $2}')")
        ks.append('  CNT=$(echo "$CAND" | grep -c .)')
        ks.append('  echo "disk candidates ($CNT): $CAND; same size but not local: $OTHER" >> /tmp/ksiso-pre.err')
        ks.append('  if [ "$CNT" = "1" ]; then')
        ks.append("    echo \"install --disk=$CAND %s\" >> /tmp/ksiso-host.cfg" % site["install"])
        ks.append('    FOUND="$FOUND, disk $CAND"')
        ks.append("  else")
        ks.append('    echo "KSISO_DISK_%s_%sGB_COUNT=$CNT" >> /tmp/ksiso-host.cfg' % (lo, hi))
        ks.append("    for d in $CAND; do echo \"KSISO_DISK=$d\" >> /tmp/ksiso-host.cfg; done")
        ks.append("    for d in $OTHER; do echo \"KSISO_DISK_NOT_LOCAL=$d\" >> /tmp/ksiso-host.cfg; done")
        ks.append("  fi")
        ks.append("fi")
    ks.append('echo "ksiso: $FOUND -> $(cat /tmp/ksiso-id 2>/dev/null)" > /tmp/ksiso-pre.log')
    ks.append("")
    ks.append("%firstboot --interpreter=busybox")
    ks.append("exec >> /var/log/ksiso-firstboot.log 2>&1")
    ks.append('echo "ksiso firstboot start $(date)"')
    ntp = " ".join("--server=%s" % s for s in site["ntp_servers"])
    ks.append("esxcli system ntp set %s --enabled=true" % ntp)
    for d in site["dns_search"]:
        ks.append("esxcli network ip dns search add --domain=%s" % d)
    if site["enable_ssh"]:
        ks.append("vim-cmd hostsvc/enable_ssh")
        ks.append("vim-cmd hostsvc/start_ssh")
    if site["suppress_shell_warning"]:
        ks.append("esxcli system settings advanced set -o /UserVars/SuppressShellWarning -i 1")
    if site["vm_network_vlan_follow_mgmt"]:
        ks.append("# VCF expects 'VM Network' on the management VLAN")
        ks.append("MGMT_VLAN=$(esxcli network vswitch standard portgroup list | awk '/^Management Network /{print $NF}')")
        ks.append('if [ -n "$MGMT_VLAN" ]; then esxcli network vswitch standard portgroup set -p "VM Network" --vlan-id="$MGMT_VLAN"; fi')
    if site["regenerate_certs"]:
        ks.append("# Self-signed cert must carry the FQDN (VCF requirement)")
        ks.append("/sbin/generate-certificates")
    ks.append("/sbin/auto-backup.sh")
    ks.append('echo "ksiso firstboot done $(date)"')
    ks.append("# /var/log is a ramdisk on ESXi 9.x; /scratch/log (OSDATA) survives the reboot")
    ks.append("cp /var/log/ksiso-firstboot.log /scratch/log/ 2>/dev/null")
    if site["firstboot_poweroff"]:
        ks.append("sync")
        ks.append("poweroff || reboot")
    elif site["firstboot_reboot"]:
        ks.append("reboot")
    ks.append("")
    return "\n".join(ks)


# ---------------------------------------------------------------- iso
def patch_boot_cfg(text, extra):
    out, done = [], False
    for line in text.splitlines():
        if line.startswith("kernelopt="):
            opts = [o for o in line[len("kernelopt="):].split() if not o.startswith("ks=")]
            opts.append("ks=cdrom:/KS.CFG")
            if extra:
                opts.extend(extra.split())
            line = "kernelopt=" + " ".join(opts)
            done = True
        out.append(line)
    if not done:
        raise SystemExit("BOOT.CFG has no kernelopt= line; not an ESXi installer ISO?")
    return "\n".join(out) + "\n"


def iso_read(iso, path):
    b = io.BytesIO()
    iso.get_file_from_iso_fp(b, iso_path=path)
    return b.getvalue()


def iso_replace(iso, path, data):
    iso.rm_file(iso_path=path)
    iso.add_fp(io.BytesIO(data), len(data), iso_path=path)


def build_iso(base, out_iso, ks_text, extra_kernelopt):
    try:
        import pycdlib
    except ImportError:
        sys.exit("pycdlib is required for ISO output: python -m pip install pycdlib")
    iso = pycdlib.PyCdlib()
    iso.open(base)
    if iso.has_joliet() or iso.has_rock_ridge() or iso.has_udf():
        print("note: base ISO has Joliet/RR/UDF; only ISO9660 names are updated")
    names = {c.file_identifier().decode() for c in iso.list_children(iso_path="/")}
    if "BOOT.CFG;1" not in names:
        sys.exit("base ISO has no /BOOT.CFG; not an ESXi installer ISO")
    targets = ["/BOOT.CFG;1"]
    try:
        iso.get_record(iso_path="/EFI/BOOT/BOOT.CFG;1")
        targets.append("/EFI/BOOT/BOOT.CFG;1")
    except Exception:
        print("warning: /EFI/BOOT/BOOT.CFG not found; UEFI boot will not use the kickstart")
    build = ""
    for t in targets:
        text = iso_read(iso, t).decode("ascii", "replace")
        m = re.search(r"^build=(.+)$", text, re.M)
        build = build or (m.group(1).strip() if m else "")
        iso_replace(iso, t, patch_boot_cfg(text, extra_kernelopt).encode("ascii"))
    if "KS.CFG;1" in names:
        iso.rm_file(iso_path="/KS.CFG;1")
    data = ks_text.encode("ascii")
    iso.add_fp(io.BytesIO(data), len(data), iso_path="/KS.CFG;1")
    tmp = out_iso + ".part"
    iso.write(tmp)
    iso.close()
    os.replace(tmp, out_iso)
    return build


def verify_iso(path):
    """Re-open the ISO and confirm both boot configs point at KS.CFG."""
    import pycdlib
    iso = pycdlib.PyCdlib()
    iso.open(path)
    res = {}
    for t in ("/BOOT.CFG;1", "/EFI/BOOT/BOOT.CFG;1"):
        try:
            text = iso_read(iso, t).decode("ascii", "replace")
            res[t] = "ks=cdrom:/KS.CFG" in text
        except Exception:
            res[t] = None
    res["/KS.CFG;1"] = len(iso_read(iso, "/KS.CFG;1")) > 0
    iso.close()
    return res


# ---------------------------------------------------------------- main
def get_root_hash(site):
    if site["root_password_hash"]:
        return site["root_password_hash"]
    pw = os.environ.get("ESXI_ROOT_PASSWORD")
    if not pw:
        pw = getpass.getpass("ESXi root password: ")
        if pw != getpass.getpass("again: "):
            sys.exit("passwords differ")
    return sha512_crypt(pw)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--iso", help="base ESXi installer ISO (VMware or OEM custom image)")
    ap.add_argument("--hosts", default=os.path.join(COMMON, "hosts.csv"), help="default: hosts.csv in the shared folder")
    ap.add_argument("--site", default=os.path.join(COMMON, "site.json"), help="default: site.json in the shared folder")
    ap.add_argument("--out", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "out"),
                    help="output folder (default: out next to this script)")
    ap.add_argument("--name", help="output ISO file name (default: <base>-ks-<timestamp>.iso)")
    ap.add_argument("--ks-only", action="store_true", help="write KS.CFG only (PXE / review)")
    ap.add_argument("--hash-password", action="store_true", help="print a SHA-512 crypt hash and exit")
    a = ap.parse_args()
    sys.stdout.reconfigure(errors="replace")    # never stop on a character the output cannot show

    if a.hash_password:
        pw = getpass.getpass("password: ")
        if pw != getpass.getpass("again: "):
            sys.exit("passwords differ")
        print(sha512_crypt(pw))
        return
    if not a.hosts or not a.site:
        ap.error("--hosts and --site are required")
    if not a.ks_only and not a.iso:
        ap.error("--iso is required unless --ks-only")

    site = load_site(a.site)
    hosts, errors = load_hosts(a.hosts, site)
    errors += check_site(site)
    if errors:
        print("Input errors:")
        for e in errors:
            print("  - " + e)
        sys.exit(2)

    print("%-32s %-15s %-15s %-15s %-5s %-8s %s" % ("hostname", "ip", "netmask", "gateway", "vlan", "nic", "id"))
    for h in hosts:
        ident = " / ".join(x for x in (h["serial"] and "serial " + h["serial"], h["mac"] and "mac " + h["mac"]) if x)
        print("%-32s %-15s %-15s %-15s %-5s %-8s %s" % (h["hostname"], h["ip"], h["netmask"], h["gateway"],
                                                       h["vlan"], h["mgmt_nic"], ident))
    if site["install_disk_size_gb"]:
        print("install: the one %sdisk of %s-%s GB, %s" % ("local " if site["install_disk_local_only"] else "",
              site["install_disk_size_gb"][0], site["install_disk_size_gb"][1], site["install"]))
        if not site["install_disk_local_only"]:
            print("WARNING: install_disk_local_only is false: a SAN LUN of that size can be chosen and overwritten.")
    else:
        print("install: %s" % site["install"])
    fd = re.search(r"--firstdisk(?:=(\S+))?", site["install"])
    if fd and not site["install_disk_size_gb"] and (fd.group(1) or "local").strip('"') == "local":
        print("WARNING: --firstdisk=local takes the FIRST local disk. On servers with M.2 boot + NVMe/SAS data")
        print("         disks, set 'install' to the boot device (e.g. --firstdisk=<model>) or a data disk may be wiped.")

    ks = build_ks(hosts, site, get_root_hash(site))
    os.makedirs(a.out, exist_ok=True)
    ks_path = os.path.join(a.out, "KS.CFG")
    with open(ks_path, "w", encoding="ascii", newline="\n") as f:
        f.write(ks)
    print("kickstart: %s" % ks_path)
    if a.ks_only:
        return

    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M")
    name = a.name or "%s-ks-%s.iso" % (os.path.splitext(os.path.basename(a.iso))[0], stamp)
    out_iso = os.path.join(a.out, name)
    print("building ISO from %s ..." % a.iso)
    build = build_iso(a.iso, out_iso, ks, site["extra_kernelopt"])
    check = verify_iso(out_iso)
    print("ISO: %s  (%d MB, ESXi build %s)" % (out_iso, os.path.getsize(out_iso) // 2**20, build or "?"))
    for k, v in check.items():
        print("  %-22s %s" % (k, {True: "ok", False: "NOT PATCHED", None: "absent"}[v]))
    if not all(v for k, v in check.items() if v is not None):
        sys.exit(1)


if __name__ == "__main__":
    main()
