**English** | [中文](README.md)

# esxi-kickstart-bulk-deploy: install many ESXi hosts from one ISO (kickstart + BMC virtual media)

Turns the customer's host list (hosts.csv) into **one shared ESXi installer ISO**. Every server boots from the same ISO.
The kickstart `%pre` section reads the server's serial number (SMBIOS Serial Number) and NIC MAC addresses, finds the
matching row in the list, applies that host's hostname / IP / VLAN, and runs an unattended install. `%firstboot` also
completes the host prerequisites for VCF 9.1.

No PXE, no DHCP, and no switch VLAN changes are needed; the BMC only has to reach a location that holds the ISO.
The same `KS.CFG` can also be used as-is for PXE / UEFI HTTP boot.

> Built for Lenovo ThinkSystem (XCC). The tool calls standard Redfish, so Dell iDRAC / HPE iLO usually work too, but
> they have not been tested on real hardware.

## Files

| File | Purpose |
|---|---|
| `build_ks_iso.py` | Reads hosts.csv + site.json and creates `KS.CFG` and the custom ISO |
| `xcc_redfish.py` | Batch BMC operations: read inventory (serial / MAC), mount the ISO, set a one-time CD boot, restart, eject |
| `verify_hosts.py` | After the install, checks each host: forward / reverse DNS, certificate CN, hostname, build, NTP, SSH, VLAN |
| `serve_iso.py` | Simple web server for the ISO (supports Range, uses only the Python standard library), for machines that cannot install nginx |
| `hosts.example.csv` / `site.example.json` | Templates |
| `deck/` | Slides in Chinese and English (`.pptx` + `.pdf`, 19 slides): approach comparison, flow, web server, commands, go-live checklist, lab test results |
| `manual/` | Step-by-step guide with screenshots in Chinese and English (`.docx` + `.pdf`, 22 figures): XCC bulk install from inventory, ISO build, web server and mount, through the installer screens to verification and cleanup |
| `lab-test/test_mount_guard.py` | Offline test of the `mount` safety checks (simulated BMC; never touches a real server) |

## Prerequisites

- Python 3.8 or later: `python -m pip install pycdlib requests pyVmomi cryptography`
- **The ESXi ISO build must match the VCF 9.1.x BOM.** For Lenovo servers use the Lenovo custom image (same build); it has more drivers.
- **XCC license**: mounting a remote ISO over HTTP needs a higher feature tier, and the name differs by generation:
  Enterprise for XCC, Platinum for XCC2, Premier for XCC3 (Standard never works, and Advanced is not enough on XCC;
  see the feature tiers in the Lenovo XCC user guide for each generation).
  Without it, `xcc_redfish.py` reports that no CD slot (EXT*) was found.
- The ISO must sit on an HTTP / HTTPS / NFS / CIFS location that the **BMC network** can reach, and the web server must
  support Range requests. See "Web server" below.
- Prepare forward / reverse DNS and NTP first (VCF bring-up / commission always checks them).
- **Turn off UEFI Secure Boot for the install**: when it is on, `%firstboot` does not run (vSphere 8.0 installation
  documentation), so NTP, SSH, the certificate and the VM Network VLAN are not configured. Turn it back on after the
  install; before that, run `/usr/lib/vmware/secureboot/bin/secureBoot.py -c` on the host to confirm it can be enabled.
  When `mount` can read this setting, hosts with Secure Boot on get a note in the `warning` column (a warning only; it does not block).
- Put the local disk before the CD in the boot order (in the hardware test the ISO was **not ejected automatically**
  after the install; see "Hardware test on Lenovo" below).

## Steps

```powershell
# 1. Read serial numbers and MACs from the BMCs (to fill in hosts.csv)
python xcc_redfish.py inventory --bmc 10.1.1.11,10.1.1.12 --csv inventory.csv

# 2. Copy the templates and fill in hosts.csv / site.json (copy bmc_ip and serial from inventory.csv as a pair
#    on the same row; mount checks them)
#    root password: put a SHA-512 hash in site.json (create it with python build_ks_iso.py --hash-password),
#    or leave it empty and supply it at run time through the ESXI_ROOT_PASSWORD environment variable or the prompt

# 3. Build the ISO (KS.CFG is written too, for review)
python build_ks_iso.py --iso <ESXi ISO> --hosts hosts.csv --site site.json --out out

# 4. Put out\*.iso on the web server (see "Web server" below) and check that it returns 206
#    Then check that the BMCs can fetch from it: on one server per BMC subnet, mount the vendor ISO and eject it.
#    --no-reset does not restart the host, and the vendor ISO does not install by itself, so nothing is reinstalled
#    even if the host happens to restart. The web server log must show the IPs of these BMCs
python xcc_redfish.py mount --hosts hosts.csv --bmc <one per subnet> --iso-url http://<web>/<vendor ISO> --execute --no-reset
python xcc_redfish.py eject --hosts hosts.csv --bmc <one per subnet> --execute

# 5. Mount and boot: install one host first. Read the plan (dry run) first, then add --execute
#    !! --execute force-restarts the host and reinstalls it from the ISO; installed hosts are skipped,
#       see "mount safety checks" below
#    mount first reads the first 1 KiB of --iso-url from this machine and reports whether Range works; hosts with
#    Secure Boot on get a note in the warning column (both are warnings only and do not block)
python xcc_redfish.py mount --hosts hosts.csv --bmc <BMC of the first host> --iso-url http://<web>/<iso>
python xcc_redfish.py mount --hosts hosts.csv --bmc <BMC of the first host> --iso-url http://<web>/<iso> --execute
#    After the first host passes verification (step 7), install the rest: read the plan, check that every installed
#    host is listed as skipped, then add --execute
#    (hosts with an empty bmc_ip are left out without an error)
python xcc_redfish.py mount --hosts hosts.csv --iso-url http://<web>/<iso>
python xcc_redfish.py mount --hosts hosts.csv --iso-url http://<web>/<iso> --execute

# 6. Wait for the install and firstboot to finish (the host restarts twice: after the install, and at
#    the end of firstboot). Verify after the second restart; too early shows 443 unreachable, or FAIL for ntp / ssh.
#    A nested VM takes about 3 minutes from boot to finish, and physical servers add their POST time

# 7. Verify (set the build to the ESXi build in the VCF BOM). It checks every host in the file,
#    so for the trial host save a CSV with only that row (for example trial.csv) and run it on that
#    If the VLAN is only in site.json and the vlan column in hosts.csv is empty, add --vlan <ID>
#    (this script does not read site.json)
python verify_hosts.py --hosts hosts.csv --expect-build <build> --expect-ssh

# 8. Eject: this ejects every mounted medium on each XCC (not just this ISO). Check the slots and URLs in the plan
#    before running it
python xcc_redfish.py eject --hosts hosts.csv
python xcc_redfish.py eject --hosts hosts.csv --execute
```

BMC credentials come from the `BMC_USER` / `BMC_PASSWORD` environment variables, or are entered at run time (one set for all BMCs).

### Many hosts: work in batches

One ISO is enough (build it from the full hosts.csv). Install with smaller CSV files, for example one file per rack, with
the same header row as hosts.csv. Finish these 5 steps and pass verification before you start the next batch:

| Step | Command | Expected |
|---|---|---|
| 1. Check that the IPs are free | ping the management IPs of this batch | no replies |
| 2. Read the plan | `mount --hosts rack01.csv --iso-url <URL>` | every host shows `insert ...`, no `skipped` / `error` / `warning` |
| 3. Install (restarts and reinstalls the hosts) | the same line with `--execute` | every host shows `mounted on ...`; the hosts restart twice |
| 4. Verify | `verify_hosts.py --hosts rack01.csv ...` | `0 FAIL` |
| 5. Eject | `eject --hosts rack01.csv`, then with `--execute` | every host shows `ejected ...` |

- In the first batch install only 1 host first. Do the same when you move to another site or BMC subnet.
- Before you start, run `mount` without `--execute` on the full hosts.csv. It finds wrong serials, unreachable BMCs and hosts with Secure Boot on.
- An existing ISO does not know hosts added to hosts.csv later. Build a new ISO with a different file name for them.

### mount safety checks

`mount` restarts and reinstalls hosts, so the hosts below are listed as `skipped` and left alone (the dry run shows this too):

| Case | How it is detected |
|---|---|
| `bmc_ip` is wrong, swapped or duplicated | Reads the serial number reported by the BMC, then the NIC MACs if the serial does not match (the same order as the installer's `%pre`). If it is not the server on that row of hosts.csv, the host is skipped |
| Already installed, or the IP is in use | The `ip` in hosts.csv answers on 443; if `/sdk/vimServiceVersions.xml` can be read, it is marked as ESXi |
| Installing now, or installed but not yet ejected | The BMC's remote CD slot (EXT*) still has an ISO mounted |
| Cannot be checked | This BMC has no `ip` in hosts.csv |

- `mount` always needs `--hosts` (the management IP is needed for the checks); add `--bmc` to pick only some hosts.
- To retry a failed install: run `eject --bmc <BMC> --execute`, then `mount`. To reinstall on purpose: `--bmc <BMC> --force`,
  which first ejects the mounted ISO. `--force` must be used with `--bmc`; it cannot be used on the whole list.
- `--force` does not override a serial / MAC mismatch: compare with the `inventory` output, fix hosts.csv and run again.
  On some vendors' BMCs the reported serial differs from the SMBIOS serial, or is missing; for those servers fill in `mac` instead.
- **Limitation**: when the host is powered off, or this machine cannot reach the management network, "already installed"
  cannot be detected; only the serial check and "ISO still mounted" remain. Read the dry run before adding `--execute`.
- BMC calls ignore the proxy and CA bundle environment variables (`REQUESTS_CA_BUNDLE` and `CURL_CA_BUNDLE` make BMCs
  with self-signed certificates fail with `CERTIFICATE_VERIFY_FAILED`); to verify BMC certificates, add `--ca-bundle`.
- Test: `python lab-test/test_mount_guard.py` (simulated BMC; never touches a real server).

`inventory` reads the serial number and NIC MACs of **the server itself** from Redfish:
- Serial: `SerialNumber` in `Systems/1`.
- MAC: `Systems/1/EthernetInterfaces` plus `Ethernet.PermanentMACAddress` in
  `Chassis/1/NetworkAdapters/*/NetworkDeviceFunctions/*`, with duplicates removed.
- XCC's `ToManager` (the Ethernet over USB link between the server and XCC) is excluded; XCC's own management port is
  under `Managers/` and is not read.
- When the BMC refuses a request, the reason is printed, for example a license that is too low (`...License...`) or wrong credentials (HTTP 401).

Sample output of `verify_hosts.py` (lab test; DNS records were left out on purpose):

```
esx01.example.com (192.0.2.11)
  FAIL dns-fwd  no record (getaddrinfo failed)
  FAIL dns-rev  no PTR (host not found)
  PASS cert     esx01.example.com
  PASS name     esx01.example.com
  PASS build    9.1.1 build 25714478
  PASS ntp      192.0.2.123 running=True policy=on
  WARN time     -167.7s vs this machine
  PASS ssh      running=True policy=on
  PASS vlan     mgmt=0 vmnet=0 want=0
```

The DNS checks use the resolver of **the machine that runs the script**, and `time` is compared with that machine's clock.
Run it on a jump host that uses the customer's DNS and has its time in sync. The `time` WARN above is because the lab
jump host's own clock was fast.

## Web server

The ISO is **fetched by XCC itself**, not by the jump host and not by the server's OS. Connections:

| Connection | Purpose |
|---|---|
| Jump host → XCC, HTTPS 443 (Redfish) | Commands: which URL to mount, one-time CD boot, restart |
| **XCC → web server** (for example TCP 8080) | XCC reads the ISO; the firewall must allow **BMC network → web server** |
| XCC → server (internal USB) | The server sees a virtual CD drive |
| Jump host → ESXi management IP, HTTPS 443 | `mount` checks whether the host is already installed; `verify_hosts.py` verifies it |

The hosts' management network does not need to reach the web server, and no DHCP / PXE is needed.

**Requirements**
- Static files only; **HTTP Range must be supported** (XCC reads the ISO in pieces through an HTTP FUSE file system and
  needs `206 Partial Content`). nginx / IIS / Apache support it by default; **IIS also needs a MIME type for `.iso`**,
  otherwise it returns 404.
- **Do not use `python -m http.server`**: it ignores Range and always sends the whole file (Python 3.14 too).
- HTTP is the simplest. Lenovo documentation warns that HTTPS with a certificate created by IIS may fail to mount.
- The XCC account needs the Remote Console and Remote Disk Access privileges.
- Use letters and digits in file names, no spaces. Linux is case-sensitive, so the URL must match the file name exactly.
- The ISO contains the root password hash and the IP plan: open it only to the BMC network, and stop the service and
  delete the file after the install.

**Options (pick one)**

```bash
# A. Linux with nginx (RHEL / Rocky)
sudo dnf install -y nginx
sudo cp esxi-ks.iso /usr/share/nginx/html/
sudo restorecon -Rv /usr/share/nginx/html        # SELinux: files moved in with mv get 403
sudo systemctl enable --now nginx
sudo firewall-cmd --permanent --add-rich-rule='rule family=ipv4 source address=<BMC network/prefix> service name=http accept'
sudo firewall-cmd --reload
#    Ubuntu: sudo apt install -y nginx; put the file in /var/www/html/

# B. With Docker
docker run -d --name ksiso -p 8080:80 -v /srv/iso:/usr/share/nginx/html:ro nginx

# C. No packages can be installed (isolated network): serve_iso.py, needs only python3 (3.6 or later)
python3 serve_iso.py --dir /srv/iso --port 8080 --allow <BMC network/prefix>,<jump host IP>
#    On Linux also open 8080/tcp in the firewall; it runs on a Windows jump host too
#    (New-NetFirewallRule to open 8080 to the BMC network)
```

```powershell
# D. IIS on Windows Server (tested on Lenovo hardware; the jump host is also the web server)
Install-WindowsFeature -Name Web-Server -IncludeManagementTools
New-Item -ItemType Directory C:\inetpub\wwwroot\iso
C:\Windows\System32\inetsrv\appcmd.exe set config /section:staticContent "/+[fileExtension='.iso',mimeType='application/octet-stream']"
copy out\<iso> C:\inetpub\wwwroot\iso\
#    The URL is http://<jump host IP>/iso/<iso> (port 80)
```

`serve_iso.py` serves only files under `--dir` (subfolders too, so a PXE / UEFI HTTP boot tree can go there as-is).
It does not list folders or serve hidden files, and accepts only GET / HEAD. Sources outside `--allow` get 403 (list the
jump host too, otherwise the URL check in `xcc_redfish.py mount` gets 403).
At start-up it prints the URL of every file and the check command below. When a file is read with Range, it logs one
progress line every 64 MiB (`-v` logs every request). Ports below 1024 need root on Linux.

**Check that Range works** (`206` is correct; `200` means Range is not supported):

```bash
curl -s -o /dev/null -w '%{http_code}\n' -r 0-1023 http://<web server>:8080/esxi-ks.iso
```

Test (2026-12-14): `serve_iso.py` on Windows (Python 3.14) and Ubuntu 20.04 (Python 3.8), with 8 keep-alive connections
doing 800-1200 random Range reads at the same time; a byte-by-byte comparison found 0 errors. Python 3.6 was only
syntax-checked. With real XCC hardware only IIS has been tested (2026-12-16, see "Hardware test on Lenovo" below); `serve_iso.py`
has not been tested with XCC yet, so the first time you use it, check its log for `started reading ... by Range`.

## hosts.csv

| Column | Description |
|---|---|
| `hostname` | FQDN (required) |
| `ip` | Management IP (required) |
| `serial` / `mac` | Fill in at least one. The serial is not case-sensitive and spaces are ignored. The MAC is the MAC of any NIC of **the server itself**, not the XCC MAC |
| `netmask` / `gateway` / `vlan` / `mgmt_nic` | Empty means the default from site.json; `mgmt_nic` takes `vmnicN` or a MAC |
| `bmc_ip` | Used by `xcc_redfish.py`; must be unique (`build_ks_iso.py` reports duplicates as an error). It must be the BMC of the server on this row; `mount` checks the serial / MAC |

## What is done automatically

- `%pre`: reads the serial → looks it up; if there is no match, looks up the MAC of each NIC → writes that host's
  `network` and `install` commands
- Install: `rootpw --iscrypted`, `install` (from `install` in site.json), `network` (static, VLAN, DNS, FQDN)
- `%firstboot`: NTP, DNS search domain, SSH enabled, shell warning turned off, `VM Network` set to the management VLAN,
  `/sbin/generate-certificates` (certificate CN = FQDN), `auto-backup.sh`, then a restart.
  The log is `/var/log/ksiso-firstboot.log` on the host.

## Servers that are not in the list

When `%pre` finds no match, **no `install` command is written**, so the installer stops before it touches any disk, and
the screen shows the `KSISO_SERIAL=…` and `KSISO_MAC=…` values it read. Add them to hosts.csv and rebuild the ISO.

The new ISO's file name includes its build time, so its URL changes. For this server, **eject first, then mount the new URL**:

```powershell
python xcc_redfish.py eject --bmc <BMC of this server> --execute
python xcc_redfish.py mount --hosts hosts.csv --bmc <BMC of this server> --iso-url http://<web>/<new ISO> --execute
```

Without the eject, `mount` skips this server because the old ISO is still mounted.
Do not delete the old ISO from the web server yet: other hosts that are still installing use the old URL.

(The ESXi 9.1 installer only warns about an unknown command and continues with DHCP, so writing an invalid command
cannot stop it; it has to be an error that aborts, such as a missing install command.)

## ⚠ Install disk

The default `--firstdisk=local --overwritevmfs` picks the **first local disk**. ThinkSystem servers often have an M.2 boot
disk plus NVMe / SAS data disks, and the first disk is not always the M.2, so **the data disks meant for vSAN may be wiped**.
Before going live, check the disk order on one server and set `install` to the boot disk:

| Case | `install` |
|---|---|
| Only the M.2 is NVMe; all other disks are behind the RAID controller | `--firstdisk=nvme_pcie --overwritevmfs` (tested on hardware: M.2 NVMe 2-Bay RAID Kit) |
| The data disks are NVMe too (for example vSAN) | `nvme_pcie` cannot be used; use `--firstdisk=<M.2 model string> --overwritevmfs` or `--disk=<device name>` |

- The **whole** model string must match (not case-sensitive). With only part of it no disk is found, and the install stops without touching a disk.
- Put a model that contains spaces in double quotes, in `site.json`: `"install": "--firstdisk=\"MODEL NAME\" --overwritevmfs"`.
  Without the quotes `build_ks_iso.py` stops with an error. (The matching rule comes from the 9.1.1 installer source; selecting a disk by model has not been tried on hardware yet.)
- To find the model: boot the server from the vendor ISO, press Alt+F1, log in as root (empty password) and run `localcli storage core device list`. Do not continue to the disk selection.
- If two M.2 disks should be RAID1, create the array before you look up the model. Without it ESXi is installed on one of them, with no redundancy.

Do not add `,local` after the condition: if the named disk is not found, the installer would fall back to another local disk.

## Using PXE instead

`build_ks_iso.py --ks-only` writes only `KS.CFG`. Put it on an HTTP server and change the PXE `boot.cfg` to
`kernelopt=runweasel ks=http://<server>/KS.CFG`. All hosts share one file, and `%pre` still decides which host is which.

## ESXi 9.x kickstart test findings (2026-12-10, 9.1.1 build 25714478)

- The installer's `%pre` environment has **no `tr`** (`tr: not found`), and `sed` does not support `\U`; use `awk`
  (`toupper` / `gsub`) for case and whitespace. `localcli`, `grep -o -E` and `awk` all work.
- `%pre` reads the serial with `localcli hardware platform get` and the MACs with `localcli network nic list`; both work in `%pre`.
- **An unknown command is only a warning**: the screen shows the warning for about 30 seconds, then the install continues with DHCP.
- Without an `install` command the installer shows the error "Install method not set" and stops; pressing Enter only
  shows "The system was not installed correctly" and does not start an install.
- `reboot` (without `--noeject`) sends an eject command after the install finishes; a nested VM then boots straight from disk.
  **On real XCC hardware the ISO was not ejected** (see "Hardware test on Lenovo" below): if the CD is before the local disk in the
  boot order, the server may boot from the ISO again after the install and keep reinstalling.
  Put the local disk before the CD first (`mount` sets a one-time CD boot, so it is not affected), and watch the restart
  after the install of the first trial host.
- The `%pre` diagnostic log during the install is `/tmp/ksiso-pre.err` (press Alt+F1 and log in as root with an empty password).
- On the installed system `/var/log` is a ramdisk and is cleared at restart; the firstboot log is also copied to
  `/scratch/log/ksiso-firstboot.log` (on OSDATA).
- Flows verified on nested VMs: not in the list → install stops; serial matched → install → firstboot → restart → `verify_hosts.py`.
  Results on Lenovo hardware with XCC are in the next section.

## Hardware test on Lenovo (2026-12-16, one server)

ThinkSystem SR665 V3, XCC2 6.20 (Platinum), ESX 9.1.2 Lenovo custom image (build 25946735), M.2 NVMe 2-Bay RAID Kit as
the boot disk (plus 7 SAS / SATA disks behind the RAID controller); the jump host, also used as the web server, ran
Windows Server + IIS. The host's NICs were not cabled.

- `inventory`, `mount` and `eject` all worked against the real XCC; the ISO was mounted on EXT1, and XCC reading the ISO from IIS over HTTP worked.
- From `mount --execute` to the end of `%firstboot` took about **12 minutes**, with no manual steps.
- After the install the FQDN, certificate CN and NTP settings were correct, and the bootbank was on the M.2 (`--firstdisk=nvme_pcie`).
- **The ISO was not ejected automatically**: about 20 minutes after firstboot finished, eject removed 2 media (what each
  one was was not checked). The host did not boot from the ISO again.
- Not tested yet: `verify_hosts.py` (no cabling), several hosts at once, Secure Boot on, first-generation XCC and XCC3,
  `serve_iso.py` with XCC. The `warning` column, the slot list in eject and ignoring the environment variables were added
  after the test based on feedback, and have been tested only with the simulated BMC.

## Slides (deck/)

- `ESXi-Bulk-Install-XCC_zh.pptx` / `_en.pptx`: the same content in Chinese and English, each with a `.pdf`.
- To rebuild: `python deck/build_deck.py zh|en|all` (needs `python-pptx`); output goes to `deck/`.
- The base template is Tech Tuesday (vSAN in VCF 9.1) and is **not in the repo**; its path is `BASE` at the top of
  `build_deck.py`, so change it on another machine.
- When the tool's behaviour changes (options, flow, limits), update the slides too so that both say the same thing.

## Step-by-step guide (manual/)

- `ESXi-Bulk-Install-XCC-Step-by-Step_zh.docx` / `_en.docx`: step-by-step guide with screenshots, each with a `.pdf`
  (Chinese 18 pages, English 16 pages).
- The installer screens and command output come from a rerun on nested ESXi on 2026-12-14: one host in the list
  (matched by serial, installed in 3 min 36 s) and one host not in the list (stopped at `Install method not set`).
- The XCC step has commands and explanations but no screenshots (the lab has no XCC; the test mounted the ISO through
  vCenter instead). The ISO was the Dell 9.1.1 custom image; customers should use the Lenovo custom image of the same build.
- The program that builds the guide and the original screenshots are not in the repo. When the tool's behaviour changes, update the guide too.

## Security notes

- The ISO / KS.CFG contain the root password hash and the whole IP plan. Remove them from the web server after the
  install, and do not put them anywhere outside the customer's environment.
- `xcc_redfish.py` does not verify BMC certificates by default (XCC certificates are usually self-signed); add `--ca-bundle` to verify them.
- `mount` / `eject` without `--execute` only print the plan; `mount` skips hosts whose serial does not match or that
  are already installed (see "mount safety checks").
