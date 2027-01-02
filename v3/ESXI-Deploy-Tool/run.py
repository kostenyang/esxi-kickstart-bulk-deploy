#!/usr/bin/env python3
"""One menu for the whole batch: BIOS -> ISO -> install -> check -> eject.

Uses the scripts in the Step folders. Passwords are asked once, kept in memory only
and handed to the scripts as environment variables of the child process.
"""
import argparse
import concurrent.futures as cf
import csv
import getpass
import glob
import io
import ipaddress
import json
import hashlib
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.parse

ROOT = os.path.dirname(os.path.abspath(__file__))
S2, S3, S4, S5, S6 = (os.path.join(ROOT, d) for d in (
    "Step2_BIOS", "Step3_Build_ISO", "Step4_Serve_ISO", "Step5_Install_ESXi", "Step6_Verify"))
HOSTS, SITE = os.path.join(ROOT, "Config", "hosts.csv"), os.path.join(ROOT, "Config", "site.json")
OUT = os.path.join(S3, "out")
ISO_NAME = "esxi-install.iso"
INFO = os.path.join(OUT, "build_info.json")
WINDOWS = os.name == "nt"
POLL = int(os.environ.get("KS_POLL", "30"))             # seconds between two looks while installing
STABLE = int(os.environ.get("KS_STABLE", "240"))        # ESXi must answer this long (it restarts once by itself)
WAIT_MAX = 90 * 60
MIN_RUN = int(os.environ.get("KS_MIN_RUN", "300"))      # a power off earlier than this is not the end of an install
BOOT_MAX = int(os.environ.get("KS_BOOT_MAX", "900"))    # wait for ESXi after the final power on


class T(str):
    """Chinese + English text. T(zh, en) % args fills both; long texts go on two lines."""
    def __new__(cls, zh, en):
        o = super().__new__(cls, cls.join(zh, en))
        o.zh, o.en = zh, en
        return o

    @staticmethod
    def join(zh, en):
        head = zh[:len(zh) - len(zh.lstrip())]
        zh, en = zh.strip(), en.lstrip()
        if len(zh) * 2 + len(en) > 76:
            return head + zh + "\n" + head.replace("\n", "") + en
        return head + zh.rstrip(": ：") + " / " + en

    def __mod__(self, args):
        return self.join(self.zh % args, self.en % args)


sys.dont_write_bytecode = True
sys.path[:0] = [S3, S5]
try:
    import requests
    import urllib3
    from cryptography import x509
    import build_ks_iso as B
    import xcc_redfish as X
except ImportError as e:
    sys.exit(T("缺少组件 %s。请先双击 Step1_Setup\\setup.bat，再用 ESXI部署工具.bat 启动。", "Component %s is missing. Run Step1_Setup\\setup.bat, then start ESXI部署工具.bat.") % e.name)
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)


class Stop(Exception):
    """A step cannot go on; the text says why."""


def ask(text, default="n"):
    a = input("%s [%s] " % (text, "Y/n" if default == "y" else "y/N")).strip().lower() or default
    return a in ("y", "yes")


def title(text):
    print("\n" + "=" * 70 + "\n" + text + "\n" + "=" * 70)


# ---------------------------------------------------------------- accounts
def bmc_cred():
    if not (os.environ.get("BMC_USER") and os.environ.get("BMC_PASSWORD")):
        os.environ["BMC_USER"] = input(T("XCC 账号: ", "XCC user name: ")).strip()
        os.environ["BMC_PASSWORD"] = getpass.getpass(T("XCC 密码（输入时不显示）: ", "XCC password (not shown while typing): "))
    return os.environ["BMC_USER"], os.environ["BMC_PASSWORD"]


def forget_bmc():
    os.environ.pop("BMC_USER", None)
    os.environ.pop("BMC_PASSWORD", None)


def each(rows, fn):
    """fn(row) for every row at the same time -> [(row, result or None, error)], in list order."""
    def one(r):
        try:
            return r, fn(r), ""
        except Exception as e:          # report and go on with the others
            return r, None, str(e)[:200]
    with cf.ThreadPoolExecutor(max_workers=8) as ex:
        return list(ex.map(one, rows))


def read_rows():
    rows = X.targets(argparse.Namespace(hosts=HOSTS, bmc=None))[1]
    if not rows:
        raise Stop(T("hosts.csv 里没有服务器。请先选 C 填写配置。", "There are no servers in hosts.csv. Choose C first."))
    return rows


# ---------------------------------------------------------------- C. fill in
def enter(text, old, test, hint, many=False):
    """Ask until the value is valid. Enter keeps the old value; many = list separated by commas / spaces."""
    shown = ", ".join(old) if many else ("" if old is None else str(old))
    while True:
        v = input("%s%s: " % (text, " [%s]" % shown if shown else "")).strip() or shown
        vals = [x for x in re.split(r"[,，;；\s]+", v) if x] if many else [v]
        if vals and all(test(x) for x in vals) and (not many or len(vals) <= many):
            return vals if many else vals[0]
        print("  填写不对 / Not valid: " + hint)


def is_ip(v):
    try:
        ipaddress.IPv4Address(v)
        return True
    except ValueError:
        return False


def is_mask(v):
    try:
        return is_ip(v) and 1 <= ipaddress.IPv4Network("0.0.0.0/" + v).prefixlen <= 30 and v.startswith("255.")
    except ValueError:
        return False


def save(path, text):
    if os.path.exists(path):
        shutil.copy2(path, path + ".bak")
    try:
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(text)
    except PermissionError:
        raise Stop(T("%s 写不进去，可能正在 Excel 里打开。请关闭后再试。", "%s cannot be written, it may be open in Excel. Close it and try again.") % os.path.basename(path))


def fill_site():
    try:
        site = B.load_site(SITE)
    except (SystemExit, OSError):
        print(T("site.json 读不了，重新填写。", "site.json cannot be read, fill it in again."))
        site = dict(B.DEFAULT_SITE, vlan=None, install="--overwritevmfs", install_disk_size_gb=[400, 500])
    print(T("\n网络参数。直接按回车 = 用方括号里的值。", "Network settings. Press Enter to keep the value in brackets."))
    site["netmask"] = enter(T("ESXi 管理网子网掩码", "ESXi management netmask"), site["netmask"], is_mask, "例如 / e.g. 255.255.255.0")
    site["gateway"] = enter(T("ESXi 管理网网关", "ESXi management gateway"), site["gateway"], is_ip, T("要填 IP 地址", "an IP address is needed"))
    site["vlan"] = int(enter(T("VLAN 号（没有就填 0）", "VLAN ID (0 = none)"), site["vlan"], lambda v: v.isdigit() and int(v) <= 4094, T("要填 0 到 4094 的数字", "a number from 0 to 4094 is needed")))
    site["mgmt_nic"] = enter(T("管理网卡", "Management NIC"), site["mgmt_nic"], lambda v: bool(B.NIC_RE.match(v)), T("例如 vmnic0，要小写", "e.g. vmnic0, lower case"))
    site["dns_servers"] = enter(T("DNS（最多 2 个，用逗号隔开）", "DNS (up to 2, separated by commas)"), site["dns_servers"], is_ip, T("要填 1 到 2 个 IP", "1 or 2 IP addresses are needed"), 2)
    site["ntp_servers"] = enter(T("NTP（用逗号隔开）", "NTP (separated by commas)"), site["ntp_servers"], lambda v: " " not in v and bool(B.SAFE_RE.match(v)), T("要填 IP 或域名", "IP addresses or names are needed"), 8)
    site["dns_search"] = enter(T("域名后缀", "Domain suffix"), site["dns_search"], lambda v: bool(B.FQDN_RE.match("a." + v)), "例如 / e.g. example.com", 4)
    size = enter(T("系统安装盘的大小范围 GB（最小,最大）", "System disk size range in GB (min,max)"), [str(v) for v in site["install_disk_size_gb"] or [400, 500]],
                 str.isdigit, "例如 / e.g. 400,500", 2)
    if len(size) != 2 or int(size[0]) >= int(size[1]):
        raise Stop(T("安装盘大小要填两个数字，小的在前，例如 400,500。没有保存。", "The disk size needs two numbers, the smaller one first, e.g. 400,500. Nothing was saved."))
    site["install_disk_size_gb"] = [int(v) for v in size]
    data = {k: v for k, v in site.items() if v != B.DEFAULT_SITE.get(k) or k in ("netmask", "gateway", "vlan", "mgmt_nic")}
    data["install_disk_local_only"] = site["install_disk_local_only"]
    save(SITE, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    print("已保存 / Saved: site.json")
    return site


def fill_hosts(site):
    print(T("\n服务器清单。每台一行：主机名  ESXi IP  XCC IP", "Server list. One server per line: hostname  ESXi IP  XCC IP"))
    print(T("可以从 Excel 复制这三列直接粘贴。填完后按一次空行结束。序列号会自动读取，不用填。", "You can paste these three columns from Excel. Finish with an empty line. Serial numbers are read automatically."))
    suffix, out, seen = "." + site["dns_search"][0], [], set()
    while True:
        line = input("第 / No. %d 台: " % (len(out) + 1)).strip()
        if not line:
            break
        v = [x for x in re.split(r"[,，;；\s]+", line) if x]
        if len(v) != 3 or not is_ip(v[1]) or not is_ip(v[2]):
            print(T("  这一行没有收下：要有 主机名、ESXi IP、XCC IP 三项", "Line not accepted: hostname, ESXi IP and XCC IP are needed"))
            continue
        v[0] = v[0].lower() if "." in v[0] else v[0].lower() + suffix
        if seen & set(v):
            print(T("  这一行没有收下：主机名或 IP 和前面的重复", "Line not accepted: the hostname or an IP is already in the list"))
            continue
        seen |= set(v)
        out.append(v)
    if not out:
        print(T("没有输入服务器，hosts.csv 没有改。", "No servers entered, hosts.csv was not changed."))
        return
    save(HOSTS, "hostname,ip,serial,mac,netmask,gateway,vlan,mgmt_nic,bmc_ip\r\n"
         + "".join("%s,%s,,,,,,,%s\r\n" % tuple(v) for v in out))
    print(T("已保存 hosts.csv，共 %d 台（原来的备份为 hosts.csv.bak）", "Saved hosts.csv, %d server(s) (the old file is kept as hosts.csv.bak)") % len(out))


def step_fill():
    title("C. 填写配置 / Fill in the configuration")
    site = fill_site()
    if ask(T("\n要重新填写服务器清单吗（会替换现在的 hosts.csv）？", "Enter the server list again (this replaces the present hosts.csv)?"), "y"):
        fill_hosts(site)


# ---------------------------------------------------------------- 1. list
def fill_serials(found):
    """Write serials into the empty serial cells, keep every other character of the file."""
    with open(HOSTS, encoding="utf-8-sig", newline="") as f:
        lines = f.read().splitlines()
    head = None
    for i, line in enumerate(lines):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        cells = next(csv.reader([line]))
        if head is None:
            head = [c.strip().lower() for c in cells]
            continue
        bmc = cells[head.index("bmc_ip")].strip().lower()
        if bmc in found and not cells[head.index("serial")].strip():
            cells[head.index("serial")] = found[bmc]
            b = io.StringIO()
            csv.writer(b, lineterminator="").writerow(cells)
            lines[i] = b.getvalue()
    save(HOSTS, "\r\n".join(lines) + "\r\n")


def step_list():
    title("1. 检查清单 / Check the list")
    site = B.load_site(SITE)
    rows = read_rows()
    bad = [r["hostname"] for r in rows if not r["bmc_ip"]]
    if bad:
        raise Stop("hosts.csv 里这些服务器没有填 bmc_ip（XCC IP） / No bmc_ip (XCC IP) in hosts.csv for: " + ", ".join(bad))
    user, pw = bmc_cred()

    def read(r):
        b = X.Bmc(r["bmc_ip"], user, pw)
        s = b.get(b.system())
        return X.norm_serial(s.get("SerialNumber")), s.get("PowerState", "")
    # one server first: a wrong password must not be tried on all of them
    res = each(rows[:1], read)
    if "HTTP 401" in res[0][2]:
        forget_bmc()
        raise Stop(T("XCC 账号或密码不对，只试了第一台。请重新选择这一步再输入。", "Wrong XCC user name or password; only the first server was tried. Choose this step again."))
    res += each(rows[1:], read)
    found, wrong, fail = {}, [], []
    print("%-28s %-15s %-15s %-12s %s" % ("主机名 Hostname", "ESXi IP", "XCC IP", "序列号 Serial", "状态 Status"))
    for r, got, err in res:
        note = ""
        if err:
            note, sn = "读取失败 / cannot read: " + err, r["serial"]
            fail.append(r["hostname"])
        else:
            sn, note = got[0], "电源 / power " + got[1]
            if not r["serial"]:
                found[r["bmc_ip"]] = sn
                note += "，序列号已自动填入 / serial number filled in"
            elif r["serial"] != sn:
                wrong.append(r["hostname"])
                note += "，和清单不一致！清单里是 / DIFFERS from the list, which has " + r["serial"]
        print("%-28s %-15s %-15s %-12s %s" % (r["hostname"], r["ip"], r["bmc_ip"], sn, note))
    if wrong:
        raise Stop(T("序列号和清单不一致：%s。请核对 hosts.csv 的 bmc_ip 和 serial。", "Serial numbers differ from the list: %s. Check bmc_ip and serial in hosts.csv.") % ", ".join(wrong))
    if found:
        fill_serials(found)
        print(T("hosts.csv 已更新，原文件备份为 hosts.csv.bak", "hosts.csv updated, the old file is kept as hosts.csv.bak"))
    hosts, errors = B.load_hosts(HOSTS, site)
    errors += B.check_site(site)
    if errors:
        raise Stop("配置有错误 / Configuration errors:\n  - " + "\n  - ".join(errors))
    print("\n%-28s %-15s %-15s %-15s %-5s %s" % ("主机名 Hostname", "ESXi IP", "掩码 Netmask", "网关 Gateway", "VLAN", "网卡 NIC"))
    for h in hosts:
        print("%-28s %-15s %-15s %-15s %-5s %s" % (h["hostname"], h["ip"], h["netmask"], h["gateway"], h["vlan"], h["mgmt_nic"]))
    print("DNS %s   NTP %s" % (", ".join(site["dns_servers"]), ", ".join(site["ntp_servers"])))
    print("\n清单检查通过，共 / List check passed: %d 台 / server(s)%s" % (len(hosts), "\n有 %d 台的 XCC 读不到 / XCC not readable: %s" % (len(fail), ", ".join(fail)) if fail else ""))


# ---------------------------------------------------------------- 2. BIOS
def step_bios():
    title("2. 设定 BIOS / BIOS settings")
    done, rows = X.load_done(), read_rows()
    old = [r["hostname"] for r in rows if r["serial"] in done]
    rows = [r for r in rows if r["serial"] not in done]
    if old:
        print("已经装过 ESXi，不再改 BIOS（装好后再关 TPM 可能无法开机） / ESXi is installed, BIOS left alone (turning the TPM off now may stop it from booting): " + ", ".join(old))
    if not rows:
        print(T("没有需要设定的服务器。", "No server needs BIOS settings."))
        return
    todo = os.path.join(S2, "bios_list.csv")
    with open(todo, "w", encoding="utf-8", newline="") as f:
        csv.writer(f).writerows([["Hostname", "XCC_IP"]] + [[r["hostname"], r["bmc_ip"]] for r in rows])
    bmc_cred()
    ps = shutil.which("powershell") or shutil.which("pwsh")
    rc = subprocess.call([ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                          os.path.join(S2, "bios_setting_vsphere.ps1"), "-f", todo, "-p", "5", "-Short"], cwd=S2)
    if rc == 3:
        print(T("\n注意：有服务器的 XCC 连不上，BIOS 没有设定，不要装这几台。其余的已经处理。", "Note: the XCC of some servers cannot be reached and their BIOS was not set. Do not install these. The others are done."))
    elif rc:
        raise Stop({1: T("有服务器没有设定成功，看上面的红色提示。", "Some servers were not set, see the red messages above."), 2: T("已取消，或者参数有问题。", "Cancelled, or a wrong parameter.")}.get(rc, "BIOS 脚本返回 / BIOS script returned %d" % rc))


# ---------------------------------------------------------------- 3. ISO
def checked_hosts():
    site = B.load_site(SITE)
    hosts, errors = B.load_hosts(HOSTS, site)
    errors += B.check_site(site)
    if errors:
        raise Stop("配置有错误 / Configuration errors:\n  - " + "\n  - ".join(errors))
    return hosts, site


def fingerprint(base):
    hosts, site = checked_hosts()
    ks = B.build_ks(hosts, site, "-").split("\n", 1)[1]         # without the date line
    st = os.stat(base)
    return hashlib.sha256(("%s|%d|%d|%s" % (os.path.basename(base), st.st_size, int(st.st_mtime), ks)).encode()).hexdigest()


def base_iso():
    files = sorted(glob.glob(os.path.join(ROOT, "iso", "*.iso")))
    if not files:
        raise Stop(T("请把 ESXi 原版 ISO 放进 %s 文件夹。", "Put the original ESXi ISO into the folder %s.") % os.path.join(ROOT, "iso"))
    if len(files) == 1:
        return files[0]
    for i, f in enumerate(files, 1):
        print("  %d. %s" % (i, os.path.basename(f)))
    n = input(T("用哪个原版 ISO？输入编号: ", "Which original ISO? Enter its number: ")).strip()
    if not n.isdigit() or not 1 <= int(n) <= len(files):
        raise Stop(T("没有选择 ISO。", "No ISO chosen."))
    return files[int(n) - 1]


def iso_current(base):
    try:
        with open(INFO, encoding="utf-8") as f:
            return os.path.isfile(os.path.join(OUT, ISO_NAME)) and json.load(f)["fingerprint"] == fingerprint(base)
    except (OSError, ValueError, KeyError):
        return False


def step_iso(auto=False):
    title("3. 生成安装 ISO / Build the install ISO")
    base = base_iso()
    fp = fingerprint(base)
    if iso_current(base) and (auto or not ask(T("配置没有变，现在的 ISO 可以直接用。要重新生成吗（例如要换 root 密码）？", "The configuration has not changed and the present ISO can be used. Build it again (for example for a new root password)?"))):
        print(T("沿用现在的 ISO。", "Keeping the present ISO."))
        return
    pw = getpass.getpass(T("设置 ESXi root 密码（输入时不显示）: ", "Set the ESXi root password (not shown while typing): "))
    if not pw or pw != getpass.getpass(T("再输入一次: ", "Once more: ")):
        raise Stop(T("两次输入不一致，或者是空的。", "The two entries differ or are empty."))
    os.environ["ESXI_ROOT_PASSWORD"] = pw
    if os.path.exists(INFO):
        os.remove(INFO)
    if subprocess.call([sys.executable, os.path.join(S3, "build_ks_iso.py"), "--iso", base, "--name", ISO_NAME], cwd=S3):
        raise Stop(T("ISO 没有生成。如果提示 PermissionError，说明旧 ISO 正在被读取：等安装完、弹出后再试。", "The ISO was not built. PermissionError means the old ISO is being read: wait until the installs are done and ejected, then try again."))
    with open(INFO, "w", encoding="utf-8") as f:
        json.dump({"fingerprint": fp, "base": os.path.basename(base)}, f)
    print(T("ISO 已生成。", "ISO is ready."))


# ---------------------------------------------------------------- 4. web server
def my_ip(bmc):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect((bmc, 9))                                 # no packet is sent
        return s.getsockname()[0]


def iso_answers(url, path):
    """True when url serves exactly this ISO file."""
    s = requests.Session()
    s.trust_env = False
    try:
        r = s.head(url, verify=False, timeout=5)
        st = os.stat(path)           # same tag as serve_iso.py: another folder's ISO never matches
        return r.status_code == 200 and r.headers.get("ETag") == '"%x-%x"' % (st.st_mtime_ns, st.st_size)
    except (requests.RequestException, OSError):
        return False


def port_free(port):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if WINDOWS:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        s.bind(("0.0.0.0", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def ensure_cert(ip):
    d = os.path.join(S4, "cert")
    crt = os.path.join(d, "web.crt")
    if os.path.isfile(crt) and os.path.isfile(os.path.join(d, "web.key")):
        with open(crt, "rb") as f:
            c = x509.load_pem_x509_certificate(f.read())
        san = c.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(x509.IPAddress)
        if ip in [str(i) for i in san] and c.not_valid_after_utc.timestamp() > time.time() + 86400:
            return d
        os.replace(d, d + "_old_" + time.strftime("%Y%m%d_%H%M%S"))
    if subprocess.call([sys.executable, os.path.join(S4, "make_cert.py"), "--name", ip, "--out", d], cwd=S4):
        raise Stop(T("证书没有生成。", "The certificate was not created."))
    return d


def firewall(port, rows):
    if not WINDOWS:
        return
    nets = ",".join(sorted({r["bmc_ip"].rsplit(".", 1)[0] + ".0/24" for r in rows}))
    name = "ESXi ISO %d" % port
    cmd = ("$n='%s'; $a='%s'.Split(','); if (Get-NetFirewallRule -DisplayName $n -ErrorAction SilentlyContinue) "
           "{ Set-NetFirewallRule -DisplayName $n -RemoteAddress $a -ErrorAction Stop } else "
           "{ New-NetFirewallRule -DisplayName $n -Direction Inbound -Protocol TCP -LocalPort %d -RemoteAddress $a "
           "-Action Allow -ErrorAction Stop | Out-Null }" % (name, nets, port))
    if subprocess.call(["powershell", "-NoProfile", "-Command", cmd]):
        print(T("注意：防火墙规则没有加上。请用管理员身份运行 ESXI部署工具.bat，否则 XCC 可能读不到 ISO。", "Note: the firewall rule was not added. Run ESXI部署工具.bat as administrator, or the XCC may not be able to read the ISO."))
    else:
        print("防火墙规则 / Firewall rule %s：允许 / allow %s" % (name, nets))


def ensure_server(rows, path):
    folder, name = os.path.dirname(path), urllib.parse.quote(os.path.basename(path))
    ip = my_ip(rows[0]["bmc_ip"])
    for port in (443, 8443):
        url = "https://%s%s/%s" % (ip, "" if port == 443 else ":%d" % port, name)
        if iso_answers(url, path):
            print("下载服务已经在运行 / Download service is already running: " + url)
            firewall(port, rows)
            return url
    port = next((p for p in (443, 8443) if port_free(p)), None)
    if not port:
        raise Stop(T("443 和 8443 都被占用。如果旧的 Step4 窗口还开着，确认没有服务器在安装后关掉它，再试一次。", "Ports 443 and 8443 are both in use. If an old Step4 window is still open, make sure no server is installing, close it and try again."))
    if port != 443:
        print(T("443 被其他程序占用，改用 8443。如果 XCC 连不上，请网络同事放行 8443。", "Port 443 is used by another program, using 8443. If the XCC cannot connect, ask the network team to open 8443."))
    d = ensure_cert(ip)
    url = "https://%s%s/%s" % (ip, "" if port == 443 else ":%d" % port, name)
    kw = {"creationflags": subprocess.CREATE_NEW_CONSOLE} if WINDOWS else {}
    subprocess.Popen([sys.executable, os.path.join(S4, "serve_iso.py"), "--cert", os.path.join(d, "web.crt"),
                      "--key", os.path.join(d, "web.key"), "--port", str(port), "--dir", folder, "--allow", ip, "--allow-from", HOSTS], cwd=S4, **kw)
    for _ in range(20):
        time.sleep(0.5)
        if iso_answers(url, path):
            print("下载服务已启动（在另一个窗口里，装完之前不要关） / Download service started (other window, keep it open until all installs are done): " + url)
            firewall(port, rows)
            return url
    raise Stop(T("下载服务没有启动成功，看新打开的窗口里的提示。", "The download service did not start. See the message in the new window."))


# ---------------------------------------------------------------- 5. install
WORDS = ((X.OFF_WARN, "现在是关机状态，无法判断是否已装系统 / powered off, cannot tell whether a system is installed"), (X.SB_WARN, "Secure Boot 开着，装好后 NTP/SSH 等不会自动设定，请先做 BIOS / Secure Boot is on, NTP/SSH will not be set: do the BIOS step first"),
         ("already installed by this tool on", "本工具已经装过，时间 / already installed by this tool on"), ("ESXi already answers at", "已经有 ESXi 在运行 / ESXi already answers at"),
         ("still holds", "还挂着 / still holds"), ("wrong server", "服务器和清单对不上 / wrong server"))


def zh(s):
    for a, b in WORDS:
        s = s.replace(a, b)
    return s


def xcc(cmd, rows, execute, url="", force=False):
    a = argparse.Namespace(execute=execute, iso_url=url, force=force, keep_verify=False, no_reset=False, ca_bundle=None)
    cred = bmc_cred()
    allrows = read_rows()
    return each(rows, lambda r: X.run_one(cmd, r["bmc_ip"], a, cred, allrows))


def q_pressed(seconds):
    """Wait; True at once when Q is pressed. No Ctrl+C: on Windows that can also end ESXI部署工具.bat and close the window."""
    end = time.time() + seconds
    if WINDOWS:
        import msvcrt
        while time.time() < end:
            while msvcrt.kbhit():
                if msvcrt.getwch().lower() == "q":
                    return True
            time.sleep(0.2)
        return False
    import select
    while time.time() < end:
        if select.select([sys.stdin], [], [], 0.2)[0]:
            line = sys.stdin.readline()
            if line.strip().lower() == "q":
                return True
            if not line:
                time.sleep(0.2)
    return False


def esxi_up(r):
    """ESXi answers on 443 and SSH on 22"""
    if not X.in_use(r["ip"]).startswith("ESXi"):
        return False
    try:
        socket.create_connection((r["ip"], 22), timeout=5).close()
        return True
    except OSError:
        return False


def wait_done(rows):
    """Wait until each server is installed -> rows that are done.

    The last line of the install is a power off, which the XCC shows, so no path to the ESXi network
    is needed. Off counts after the server was seen on, MIN_RUN after the start, and twice in a row.
    """
    print(T("\n等待安装完成，一台大约 20~40 分钟。装好后服务器会自动关机，程序看到关机就知道装好了，然后自动弹出 ISO 并开机。",
            "Waiting for the install, about 20-40 minutes per server. A finished server powers itself off; the tool sees this, ejects the ISO and powers it on again."))
    print(T("不用去控制台看，也不要手工关机或开机。想提前结束等待就按 Q 键（不要按 Ctrl+C）。",
            "No need to watch the consoles. Do not switch the servers on or off by hand. Press Q to stop waiting (not Ctrl+C)."))
    since, offs, last, done, t0 = {}, {}, {}, [], time.time()
    cred = bmc_cred()

    def look(r):
        up = esxi_up(r)
        try:
            b = X.Bmc(r["bmc_ip"], *cred)
            s = b.get(b.system())
            return up, s.get("PowerState"), (s.get("BootProgress") or {}).get("LastState")
        except Exception:
            return up, None, None
    try:
        while len(done) < len(rows) and time.time() - t0 < WAIT_MAX:
            if q_pressed(POLL):
                break
            for r, (up, power, boot), _ in each([r for r in rows if r not in done], look):
                h, sn = r["hostname"], r["serial"]
                rec = X.load_done().get(sn, {})
                if power is None:
                    text = "XCC 暂时读不到 / XCC not readable right now"
                elif power == "On":
                    text = "正在安装 / installing（%s）" % boot
                    if not rec.get("seen_on"):
                        X.update_done(sn, seen_on=True)
                else:
                    text = "电源 / power %s" % power
                if up:
                    since.setdefault(h, time.time())
                    text += "，ESXi 可以连接 / ESXi answers"
                else:
                    since.pop(h, None)
                long_enough = time.time() - rec.get("started", t0) >= MIN_RUN
                offs[h] = offs.get(h, 0) + 1 if power == "Off" and rec.get("seen_on") and long_enough else 0
                if offs[h] >= 2 or (up and time.time() - since[h] >= STABLE):
                    done.append(r)
                    text = "安装完成 / finished"
                if last.get(h) != text:
                    last[h] = text
                    print("%s  %-28s %s" % (time.strftime("%H:%M:%S"), h, text))
    except KeyboardInterrupt:
        pass
    print()
    for r in [r for r in rows if r not in done]:
        if ask(T("%s 还没有检测到完成。你在 XCC 控制台确认它已经装好了吗？不确定就直接按回车。", "%s is not detected as finished yet. Did you see in the XCC console that it is installed? If unsure, just press Enter.") % r["hostname"]):
            done.append(r)
    for r in done:
        X.update_done(r["serial"], finished=time.strftime("%Y-%m-%d %H:%M"))
    return done


def check(rows):
    if not os.environ.get("ESXI_ROOT_PASSWORD"):
        os.environ["ESXI_ROOT_PASSWORD"] = getpass.getpass(T("ESXi root 密码（输入时不显示）: ", "ESXi root password (not shown while typing): "))
    print("\n装后检查 / Post-install check:")
    subprocess.call([sys.executable, os.path.join(S6, "verify_hosts.py"), "--expect-ssh", "--only",
                     ",".join(r["ip"] for r in rows)], cwd=S6)


def check_reachable(rows):
    """After the power on: check the hosts this computer can reach, name the others."""
    print(T("\n等 ESXi 启动，最多 %d 分钟，然后做装后检查。按 Q 键跳过。", "Waiting up to %d minutes for ESXi to start, then the post-install check. Press Q to skip.") % (BOOT_MAX // 60))
    up, end = [], time.time() + BOOT_MAX
    while len(up) < len(rows) and time.time() < end:
        up = [r for r, ok, _ in each(rows, esxi_up) if ok]
        if len(up) < len(rows) and q_pressed(POLL):
            break
    if up:
        check(up)
    far = [r["hostname"] for r in rows if r not in up]
    if far:
        print(T("\n已经装好，但这台电脑连不到：%s。没有做装后检查，网络通了以后选第 5 项。",
                "Installed, but this computer cannot reach: %s. Not checked; choose item 5 when the network works.") % ", ".join(far))


def eject(rows):
    for r, got, err in xcc("eject", rows, True):
        print("  %-28s %s" % (r["hostname"], err or zh(got["result"]).replace("ejected", "已弹出 / ejected").replace(
            "nothing inserted", "没有挂载 / nothing inserted").replace("VerifyCertificate back on", "证书验证已恢复 / certificate check is back on")))


def finish(rows):
    """Wait for these servers, then eject, power on, check. -> rows that are not done"""
    done = wait_done(rows)
    if done:
        print("\n弹出 ISO / Ejecting the ISO:")
        eject(done)
        print("\n开机 / Power on:")
        cred = bmc_cred()
        for r, on, err in each(done, lambda r: X.Bmc(r["bmc_ip"], *cred).power_on()):
            print("  %-28s %s" % (r["hostname"], err or ("已开机 / switched on" if on else "本来就开着 / was already on")))
        check_reachable(done)
    return [r for r in rows if r not in done]


def install(rows, url, force=False):
    """Mount + restart these servers, then finish(). -> True when all are done"""
    started = []
    for r, got, err in xcc("mount", rows, True, url, force):
        if got and "result" in got:
            started.append(r)
            X.update_done(r["serial"], started=time.time())
            print("  %-28s 已挂载并重启，开始安装 / mounted and restarted, installing" % r["hostname"])
        else:
            print("  %-28s 没有开始 / not started: %s" % (r["hostname"], err or zh(got.get("skipped", ""))))
    left = [r["hostname"] for r in (finish(started) if started else []) + [r for r in rows if r not in started]]
    if left:
        print(T("\n没有完成：%s。ISO 没有弹出。如果还在安装，稍后选第 8 项继续等；否则在 XCC 远程控制台看停在哪里。",
                "Not finished: %s. The ISO was not ejected. If it is still installing, choose item 8 later; otherwise see in the XCC remote console where it stopped.") % ", ".join(left))
    return not left


def step_resume():
    title("8. 继续等待安装 / Go on waiting")
    st = X.load_done()
    rows = [r for r in read_rows() if "started" in st.get(r["serial"], {}) and "finished" not in st[r["serial"]]]
    if not rows:
        print("没有还在安装的服务器。 / No server is installing.")
        return
    for r in rows:
        print("  %-28s %s" % (r["hostname"], st[r["serial"]]["time"]))
    finish(rows)


def confirm(rows, path):
    print("\n使用的 ISO / ISO in use: %s" % path)
    print(T("将要安装 %d 台，会重启并覆盖安装盘：", "%d server(s) will be restarted and their install disk OVERWRITTEN:") % len(rows))
    for r in rows:
        print("    %-28s %-15s XCC %s" % (r["hostname"], r["ip"], r["bmc_ip"]))
    return input("确认请输入 yes / Type yes to confirm: ").strip().lower() == "yes"


def iso_state(path):
    """(usable, text): is this an install ISO made from the present hosts.csv + site.json?"""
    hosts, site = checked_hosts()

    def body(ks):                       # without the date line and the password hash
        return [x for x in ks.split("\n")[1:] if not x.startswith("rootpw ")]
    try:
        import pycdlib
        iso = pycdlib.PyCdlib()
        iso.open(path)
        try:
            ks = B.iso_read(iso, "/KS.CFG;1").decode("ascii", "replace")
            m = re.search(r"^build=(.+)$", B.iso_read(iso, "/BOOT.CFG;1").decode("ascii", "replace"), re.M)
        finally:
            iso.close()
    except Exception:
        return False, "不能用：不是第 3 步生成的安装 ISO（原版 ISO 不能直接装） / NOT usable: not built by step 3 (the original ISO cannot be used directly)"
    names = re.findall(r"^      echo '([^ ']+)' > /tmp/ksiso-id", ks, re.M)
    text = "ESXi %s，里面有 / contains %d 台 / server(s)" % (m.group(1).strip() if m else "?", len(names))
    if body(ks) == body(B.build_ks(hosts, site, "-")):
        return True, text + "，和现在的配置一致 / matches the present configuration"
    return False, text + "，不能用：和现在的 hosts.csv / site.json 不一致，请重新做第 3 步 / NOT usable: differs from hosts.csv / site.json, do step 3 again"


def pick_iso():
    """Show every ISO in out/ with its full path; go on only after one was chosen by hand."""
    files = sorted(glob.glob(os.path.join(OUT, "*.iso")), key=os.path.getmtime, reverse=True)
    print(T("\n准备安装的 ISO，请手工选择：", "Choose the ISO to install from:"))
    for n, f in enumerate(files, 1):
        print("  %d. %s" % (n, f))
        print("       %d MB，生成时间 / built %s" % (os.path.getsize(f) // 2**20, time.strftime("%Y-%m-%d %H:%M", time.localtime(os.path.getmtime(f)))))
        print("       " + iso_state(f)[1])
    if not files:
        print("  （%s 里没有 ISO，可以先做第 3 步 / no ISO here, do step 3 first）" % OUT)
    v = input(T("输入编号，或者粘贴其他 ISO 的完整路径（直接回车 = 取消）: ", "Enter a number, or paste the full path of another ISO (Enter = cancel): ")).strip().strip('"')
    if not v:
        raise Stop(T("没有选择 ISO，没有改动任何服务器。", "No ISO chosen, nothing was changed on any server."))
    if v.isdigit() and 1 <= int(v) <= len(files):
        path = files[int(v) - 1]
    elif os.path.isfile(v) and v.lower().endswith(".iso"):
        path = os.path.abspath(v)
    else:
        raise Stop("没有这个编号或文件 / No such number or file: %s" % v)
    ok, text = iso_state(path)
    if not ok:
        raise Stop("%s\n%s" % (path, text))
    if not re.fullmatch(r"[A-Za-z0-9._-]+", os.path.basename(path)):
        raise Stop(T("ISO 文件名只能用英文字母、数字和 . _ - ，请改名：%s", "The ISO file name may only have letters, digits and . _ - ; please rename: %s") % os.path.basename(path))
    print("\n已选择 / Chosen: %s\n%s" % (path, text))
    return path


def step_install():
    title("4. 安装 ESXi / Install ESXi")
    path = pick_iso()
    rows = read_rows()
    bmc_cred()
    url = ensure_server(rows, path)
    can, off = [], set()
    print()
    for r, got, err in xcc("mount", rows, False, url):
        if got and "plan" in got:
            can.append(r)
            if X.OFF_WARN in got.get("warning", ""):
                off.add(r["hostname"])
            print("  %2d. 可以安装 / ready    %-28s %s" % (len(can), r["hostname"], zh(got.get("warning", ""))))
        else:
            print("   -  跳过 / skipped      %-28s %s" % (r["hostname"], err or zh(got.get("skipped", ""))))
    if not can:
        print(T("没有需要安装的服务器。要重装某一台，请用第 7 项。", "No server needs to be installed. Use item 7 to reinstall one."))
        return
    print(T("\n注意：如果上面有已经装好的服务器（例如用旧版本装的），不要选它，否则会被重装。", "Note: do not choose a server that is already installed (for example with an older version of this tool); it would be reinstalled."))
    v = input(T("装哪几台？直接回车 = 全部；或者输入编号，例如 2,3,4: ", "Install which servers? Enter = all, or numbers, e.g. 2,3,4: ")).strip()
    if v:
        n = [x for x in re.split(r"[,，\s]+", v) if x]
        if not all(x.isdigit() and 1 <= int(x) <= len(can) for x in n):
            raise Stop(T("编号不对，没有改动任何服务器。", "Wrong number, nothing was changed on any server."))
        can = [can[i - 1] for i in sorted({int(x) for x in n})]
    off = [r["hostname"] for r in can if r["hostname"] in off]
    if off and not ask(T("\n%d 台是关机状态。你确认它们都是新机器，硬盘上没有要保留的数据吗？", "%d server(s) are powered off. Are you sure they are all new, with no data to keep on their disks?") % len(off)):
        raise Stop(T("已取消，没有改动任何服务器。", "Cancelled, nothing was changed on any server."))
    if len(can) > 1 and ask(T("\n先装一台试，没问题再装其余的？", "Install one server first as a test, then the others?"), "y"):
        if not confirm(can[:1], path):
            raise Stop(T("已取消，没有改动任何服务器。", "Cancelled, nothing was changed on any server."))
        if not install(can[:1], url):
            raise Stop(T("第一台没有完成，其余的没有开始。", "The first server did not finish, the others were not started."))
        can = can[1:]
        if not ask(T("\n第一台的检查结果可以接受，继续装其余 %d 台？", "Is the result of the first server acceptable, go on with the other %d?") % len(can)):
            return
    if not confirm(can, path):
        raise Stop(T("已取消。", "Cancelled."))
    install(can, url)


def pick(rows, text):
    for i, r in enumerate(rows, 1):
        print("  %d. %-28s %s" % (i, r["hostname"], r["ip"]))
    n = input(text).strip()
    if not n.isdigit() or not 1 <= int(n) <= len(rows):
        raise Stop(T("没有选择服务器。", "No server chosen."))
    return rows[int(n) - 1]


def step_reinstall():
    title("7. 重装一台 / Reinstall one server")
    path = pick_iso()
    rows = read_rows()
    r = pick(rows, T("重装哪一台？输入编号: ", "Reinstall which server? Enter its number: "))
    print(T("\n%s 上现有的 ESXi 会被覆盖。", "The present ESXi on %s will be overwritten.") % r["hostname"])
    if input("确认请输入主机名 / Type the hostname to confirm %s: " % r["hostname"]).strip().lower() != r["hostname"].lower():
        raise Stop(T("输入不一致，已取消。", "The entry does not match, cancelled."))
    install([r], ensure_server(rows, path), force=True)


def step_check():
    title("5. 装后检查 / Post-install check")
    check(read_rows())


def step_eject():
    title("6. 弹出 ISO / Eject the ISO")
    rows = read_rows()
    print(T("会弹出清单里全部 %d 台的虚拟光驱。正在安装的服务器会因此失败。", "This ejects the virtual media of all %d servers in the list. A server that is installing would fail.") % len(rows))
    if ask(T("确认没有服务器正在安装？", "Are you sure no server is installing right now?")):
        eject(rows)


def step_all():
    step_list()
    if ask(T("\n上面的主机名、IP 和网络参数都正确吗？", "Are the hostnames, IPs and network settings above correct?")):
        step_bios()
        step_iso(auto=True)
        step_install()


MENU = (("C", "填写配置（网络参数和服务器清单） / Configuration (network and server list)", step_fill), ("A", "从头到尾做一批（1 到 4，装完自动检查并弹出） / Whole batch (1 to 4, then check and eject)", step_all), ("1", "检查清单（自动读取序列号） / Check the list (reads serial numbers)", step_list),
        ("2", "设定 BIOS / BIOS settings", step_bios), ("3", "生成安装 ISO / Build the install ISO", step_iso), ("4", "安装 ESXi（自动启动下载服务） / Install ESXi (starts the download service)", step_install),
        ("5", "装后检查 / Post-install check", step_check), ("6", "弹出 ISO / Eject the ISO", step_eject), ("7", "重装一台 / Reinstall one server", step_reinstall),
        ("8", "继续等待安装（窗口关过以后用） / Go on waiting (after the window was closed)", step_resume))


def main():
    sys.stdout.reconfigure(errors="replace")
    if WINDOWS:
        import ctypes
        ctypes.windll.kernel32.SetConsoleTitleW("ESXI部署工具 / ESXi Deployment Tool")
    while True:
        title("ESXI部署工具 / ESXi Deployment Tool")
        for k, text, _ in MENU:
            print("  %s. %s" % (k, text))
        print("  0. 退出 / Exit")
        try:
            c = input("请选择 / Choose: ").strip().upper()
        except KeyboardInterrupt:
            continue
        except EOFError:
            return
        if c == "0":
            return
        fn = next((f for k, _, f in MENU if k == c), None)
        if not fn:
            continue
        try:
            fn()
        except Stop as e:
            print("\n停止 / Stopped: %s" % e)
        except SystemExit as e:
            print("\n停止 / Stopped: %s" % e)
        except KeyboardInterrupt:
            print(T("\n已中断。已经开始安装的服务器会继续安装。", "Interrupted. Servers that already started keep installing."))
        except Exception as e:          # keep the menu (and the passwords in memory) alive
            print("\n出错 / Error: %s: %s" % (type(e).__name__, e))


if __name__ == "__main__":
    main()
