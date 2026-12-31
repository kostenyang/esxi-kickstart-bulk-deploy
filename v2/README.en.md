**English** | [中文](README.md)

# esxi-bulk-install v2: the ISO over HTTPS 443

Same tool as v1 in the parent folder: turn the host list (hosts.csv) into **one shared ESXi install ISO**. Every server
boots the same ISO through XCC; kickstart `%pre` reads the server's serial number and NIC MACs, finds the server in
the list, applies its hostname / IP / VLAN and installs unattended.

**v2 differs from v1 only in how XCC reads the ISO:**

| | v1 (parent folder) | v2 (this folder) |
|---|---|---|
| ISO URL | `http://<web>/<iso>` (80 or 8080) | `https://<web>/<iso>` (**443**) |
| Firewall: BMC network → web server | TCP 80 / 8080 | **TCP 443** |
| Certificate | none | self-signed is fine, made with `make_cert.py`; **XCC3 verifies it by default**: turn that off with `vm_verify.py --off` before mounting, `--on` afterwards |
| `serve_iso.py` | HTTP only | HTTPS with `--cert` / `--key`, port 443 by default |
| `xcc_redfish.py mount` | URL check: Range | URL check also does a TLS handshake; notes an `http://` URL |

`build_ks_iso.py`, `verify_hosts.py`, the hosts.csv / site.json format and the mount guard are the same as in v1.
The slides (`deck/`) and the screenshot manual (`manual/`) describe the v1 HTTP flow and stay in the parent folder;
for v2 only the URL, the certificate and the firewall port change.

> Written for Lenovo ThinkSystem (XCC). It uses standard Redfish calls, so Dell iDRAC / HPE iLO usually work too,
> but they have not been tested on real hardware.

## Files

| File | Purpose |
|---|---|
| `build_ks_iso.py` | Reads hosts.csv + site.json, writes `KS.CFG` and the custom ISO; `install_disk_size_gb` picks the install disk by size (see "Install disk") |
| `xcc_redfish.py` | Batch BMC inventory (serial / MAC), mount the ISO, one-time CD boot, restart, eject |
| `verify_hosts.py` | After install, checks DNS forward / reverse, certificate CN, hostname, build, NTP, SSH, VLAN (same as v1) |
| `vm_verify.py` | **New in v2**: shows, turns off (`--off`) or back on (`--on`) XCC virtual media `VerifyCertificate`; `--bmc` or `--hosts hosts.csv` |
| `make_cert.py` | **New in v2**: self-signed certificate for the web server: `web.crt` / `web.key` (nginx, `serve_iso.py`) and `web.pfx` (IIS) |
| `serve_iso.py` | Simple web server for the ISO (HTTPS, Range support, Python standard library only), for machines that cannot install nginx |
| `hosts.example.csv` / `site.example.json` | Templates |
| `site.disk-size.example.json` | site.json template that picks the install disk by size |
| `bios_setting_vsphere.ps1` | Optional: on Lenovo V4 (XCC3), sets Secure Boot off, TPM off and Workload Profile = Virtualization - Max Performance over Redfish before the install; reads and compares first, writes only after confirmation, one host first. `powershell -ExecutionPolicy Bypass -File .\bios_setting_vsphere.ps1 -f batch\<batch>\bios_hosts.csv -p 10` |
| `batch/example/` | Example lists for one batch (`bios_hosts.csv`, `hosts.csv`, `site.json` with disk by size); copy to `batch/<batch>/` per batch. Real batch folders are not in git |
| `lab-test/test_https_serve.py` | Offline test of the HTTPS part: certificate, Range, parallel reads, URL check, InsertMedia body (127.0.0.1 only) |
| `lab-test/test_mount_guard.py` | Offline test of the `mount` guard (mock BMCs, no real hardware) |
| `docs/ESXi-Kickstart-大量安裝-SOP.docx` / `.pdf` | Bulk install SOP v1.5 (Chinese): jump host, HTTPS 443, disk by size, XCC3 certificate check, steps, troubleshooting |
| `docs/ESXi-安裝-SOP-M2-RAID1-開機碟.docx` / `.pdf` | M.2 RAID1 boot disk SOP v1.1 (Chinese): RAID1, boot disk check, manual or kickstart install, verification |

## Prerequisites

- Python 3.8 or later: `python -m pip install pycdlib requests pyVmomi cryptography`
- **The ESXi ISO build must match the VCF 9.1.x BOM.** On Lenovo servers use the Lenovo custom image of the same build.
- **XCC licence**: mounting a remote ISO needs a higher feature level: Enterprise (XCC), Platinum (XCC2),
  Premier (XCC3). Without it `xcc_redfish.py` reports that no CD slot (EXT*) was found.
- The ISO must be on HTTPS 443 reachable from the **BMC network**, on a web server with Range support; see "Web server".
- DNS forward / reverse records and NTP ready (VCF bring-up / commissioning checks them).
- **UEFI Secure Boot off during the install**: with it on, `%firstboot` does not run, so NTP, SSH, the certificate and
  the VM Network VLAN are not set. Turn it back on afterwards; first run
  `/usr/lib/vmware/secureboot/bin/secureBoot.py -c` on the host to confirm it can be enabled.
- Boot order: local disk before CD (on real hardware the ISO was **not ejected automatically** after the install).

## Steps

```powershell
# 1. Read serial numbers and MACs from the BMCs (to fill in hosts.csv)
python xcc_redfish.py inventory --bmc 10.1.1.11,10.1.1.12 --csv inventory.csv

# 2. Copy the templates, fill in hosts.csv / site.json (copy bmc_ip and serial from inventory.csv in pairs; mount checks them)
#    Root password: a SHA-512 hash in site.json (python build_ks_iso.py --hash-password),
#    or leave it empty and use the ESXI_ROOT_PASSWORD environment variable or the prompt

# 3. Build the ISO (KS.CFG is written too, for review)
python build_ks_iso.py --iso <ESXi ISO> --hosts hosts.csv --site site.json --out out

# 4. Start HTTPS 443 on the web server (see "Web server"), put out\*.iso on it and check for 206
python make_cert.py --name <web server IP> --out cert
curl -k -s -o /dev/null -w '%{http_code}\n' -r 0-1023 https://<web>/<iso>
#    Then check that the BMCs can read it: one host per BMC network, mount the *vendor* ISO and eject it. --no-reset
#    does not restart the host; the vendor ISO does not install by itself. The web server log should show these BMC IPs
#    XCC3 verifies the web server certificate and rejects a self-signed one (mount: insert media HTTP 500): turn it off first
python vm_verify.py --hosts hosts.csv --off
python xcc_redfish.py mount --hosts hosts.csv --bmc <one per network> --iso-url https://<web>/<vendor ISO> --execute --no-reset
python xcc_redfish.py eject --hosts hosts.csv --bmc <one per network> --execute

# 5. Mount and boot: pilot one host first, read the plan (dry run), then add --execute
#    !! --execute restarts the host and reinstalls it from the ISO; installed hosts are skipped (see v1 "mount guard")
#    mount first does a TLS handshake with --iso-url from this machine and reads 1 KiB to check Range (warnings only)
python xcc_redfish.py mount --hosts hosts.csv --bmc <BMC of the first host> --iso-url https://<web>/<iso>
python xcc_redfish.py mount --hosts hosts.csv --bmc <BMC of the first host> --iso-url https://<web>/<iso> --execute
#    After the first host passes step 7, do the rest: read the plan, check installed hosts are under skipped, then --execute
python xcc_redfish.py mount --hosts hosts.csv --iso-url https://<web>/<iso>
python xcc_redfish.py mount --hosts hosts.csv --iso-url https://<web>/<iso> --execute

# 6. Wait for the install and firstboot (two restarts: after the install and at the end of firstboot; verify after the second)

# 7. Verify (build = the ESXi build in the VCF BOM); for the pilot host use a CSV with only that row
#    When the VLAN is only in site.json (hosts.csv vlan empty), add --vlan <ID>
python verify_hosts.py --hosts hosts.csv --expect-build <build> --expect-ssh

# 8. Eject: removes every mounted medium on each XCC; read the planned slots and URLs first
python xcc_redfish.py eject --hosts hosts.csv
python xcc_redfish.py eject --hosts hosts.csv --execute

# 9. Turn virtual media certificate verification back on
python vm_verify.py --hosts hosts.csv --on
```

What `mount` prints for a good URL:

```
ISO URL check: TLS handshake OK (TLSv1.3, port 443)
ISO URL check: 206 Partial Content, 702 MiB - Range supported
```

BMC credentials: `BMC_USER` / `BMC_PASSWORD` environment variables, or prompted (one set for all BMCs).
Batches, the mount guard, the hosts.csv columns and servers missing from the list work as in v1;
see the README in the parent folder and replace `http://` with `https://` in its commands.

## Web server

**XCC itself** fetches the ISO, not the jump host and not the server OS. Connections:

| Connection | Purpose |
|---|---|
| Jump host → XCC, HTTPS 443 (Redfish) | Commands: which URL to mount, one-time CD boot, restart |
| **XCC → web server, HTTPS 443** | XCC reads the ISO; the firewall must allow **BMC network → web server TCP 443** |
| Jump host → web server, HTTPS 443 | `mount` URL check, `curl` check for 206 |
| XCC → server (internal USB) | The server sees a virtual CD drive |
| Jump host → ESXi management IP, HTTPS 443 | `mount` checks whether the host is installed; `verify_hosts.py` verifies it |

The hosts' management network does not need to reach the web server; no DHCP / PXE is needed.

**Requirements**
- Static files only; **HTTP Range must be supported** (XCC reads the ISO in pieces and needs `206 Partial Content`).
  nginx / IIS / Apache support it by default; **IIS also needs a MIME type for `.iso`**, otherwise it answers 404.
- **A self-signed certificate is fine, but XCC3 verifies it by default**: on SR650 V4 (XCC3 firmware 2.03) virtual media
  `VerifyCertificate` is `true` and there is no place to import a trusted certificate. XCC rejects the self-signed
  certificate during the TLS handshake, `mount` reports `insert media EXT1: HTTP 500 InternalError`, and the web server
  log shows no request from the XCC. Run `vm_verify.py --off` before mounting and `--on` after the installation.
  Give `make_cert.py --name` the IP or FQDN used in `--iso-url`.
- **On IIS, do not use a certificate generated by IIS**: Lenovo notes that such certificates can make the mount fail and
  suggests an openssl-generated certificate imported into IIS as a `.pfx`. `make_cert.py` makes that kind of certificate
  (RSA 2048, SHA-256) without needing openssl.
- `curl` needs `-k` (without it a self-signed certificate fails with exit 60).
- The XCC account needs Remote Console and Remote Disk Access privileges.
- File names: letters and digits, no spaces; Linux is case-sensitive, so the URL must match the file name.
- The ISO holds the root password hash and the IP plan, and `web.key` / `web.pfx` hold the private key: open the server
  to the BMC network only, stop it and delete the files once the hosts are installed.

**Options (pick one)**

```bash
# A. Linux with nginx (RHEL / Rocky)
python3 make_cert.py --name <web server IP> --out cert      # or make it on the jump host and copy it over
#    With an old system cryptography (< 3.0, e.g. Ubuntu 20.04 / RHEL 8) only web.crt / web.key are written, enough for nginx;
#    or use openssl directly (OpenSSL 1.1.1+):
#    openssl req -x509 -newkey rsa:2048 -sha256 -days 365 -nodes -keyout cert/web.key -out cert/web.crt \
#      -subj "/CN=<web server IP>" -addext "subjectAltName=IP:<web server IP>"
sudo dnf install -y nginx
sudo mkdir -p /etc/nginx/ksiso && sudo cp cert/web.crt cert/web.key /etc/nginx/ksiso/
sudo chmod 600 /etc/nginx/ksiso/web.key
sudo tee /etc/nginx/conf.d/ksiso.conf >/dev/null <<'EOF'
server {
    listen 443 ssl;
    ssl_certificate     /etc/nginx/ksiso/web.crt;
    ssl_certificate_key /etc/nginx/ksiso/web.key;
    ssl_protocols       TLSv1.2 TLSv1.3;
    root /usr/share/nginx/html;
}
EOF
sudo cp esxi-ks.iso /usr/share/nginx/html/
sudo restorecon -Rv /etc/nginx/ksiso /usr/share/nginx/html   # SELinux
sudo nginx -t && sudo systemctl enable nginx && sudo systemctl restart nginx   # Ubuntu starts nginx at install; restart loads 443
sudo firewall-cmd --permanent --add-rich-rule='rule family=ipv4 source address=<BMC network/prefix> service name=https accept'
sudo firewall-cmd --reload
#    Ubuntu: sudo apt install -y nginx; config in /etc/nginx/conf.d/, files in /var/www/html/ (change the root line);
#    no SELinux / firewalld; ufw is off by default, if on: sudo ufw allow from <BMC network/prefix> to any port 443 proto tcp

# B. With Docker (same ksiso.conf, paths under /etc/nginx/ksiso/...)
docker run -d --name ksiso -p 443:443 -v /srv/iso:/usr/share/nginx/html:ro \
  -v /srv/cert:/etc/nginx/ksiso:ro -v /srv/ksiso.conf:/etc/nginx/conf.d/ksiso.conf:ro nginx

# C. No packages can be installed (isolated network): serve_iso.py, python3 (3.6+) only
python3 serve_iso.py --dir /srv/iso --cert cert/web.crt --key cert/web.key --allow <BMC network/prefix>,<jump host IP>
#    Port 443 by default; on Linux it needs root and an open 443/tcp. Also runs on a Windows jump host
#    (New-NetFirewallRule to open 443 to the BMC network)
```

```powershell
# D. IIS on Windows Server (jump host doubles as the web server)
Install-WindowsFeature -Name Web-Server -IncludeManagementTools
New-Item -ItemType Directory C:\inetpub\wwwroot\iso
C:\Windows\System32\inetsrv\appcmd.exe set config /section:staticContent "/+[fileExtension='.iso',mimeType='application/octet-stream']"
copy out\<iso> C:\inetpub\wwwroot\iso\
#    Certificate: use web.pfx from make_cert.py, not a self-signed certificate created in IIS Manager
python make_cert.py --name <jump host IP> --out cert
$c = Import-PfxCertificate -FilePath cert\web.pfx -CertStoreLocation Cert:\LocalMachine\My
New-WebBinding -Name "Default Web Site" -Protocol https -Port 443
(Get-WebBinding -Name "Default Web Site" -Protocol https).AddSslCertificate($c.Thumbprint, "my")
New-NetFirewallRule -DisplayName "ksiso https" -Direction Inbound -Protocol TCP -LocalPort 443 -RemoteAddress <BMC network/prefix> -Action Allow
#    The URL is https://<jump host IP>/iso/<iso>
#    IIS also opens port 80 by default (firewall rule "World Wide Web Services (HTTP Traffic-In)"); for 443 only,
#    remove the http binding: Remove-WebBinding -Name "Default Web Site" -Protocol http -Port 80
#    Afterwards: Remove-WebBinding -Name "Default Web Site" -Protocol https -Port 443, then delete the certificate
#    (Cert:\LocalMachine\My) and the cert folder
```

With the `PFX_PASSWORD` environment variable set, `make_cert.py` protects `web.pfx` with it (add
`-Password (Read-Host -AsSecureString)` to `Import-PfxCertificate`); otherwise the `.pfx` has no password.
It does not overwrite existing `web.*` files.

`serve_iso.py`: with `--cert` / `--key` it serves HTTPS, port 443 by default (without them, plain HTTP on 8080 as in v1);
TLS 1.2 or later. It serves files under `--dir` only, no directory listing, no hidden files, GET / HEAD only; clients
outside `--allow` get 403 (list the jump host too, or the `mount` URL check gets 403). At start-up it prints the https URL
of every file and the check command. An `http://` request on port 443 is logged as `TLS handshake failed` and does not
affect other connections.

**Check Range support** (`206` is correct; `200` means no Range support):

```bash
curl -k -s -o /dev/null -w '%{http_code}\n' -r 0-1023 https://<web server>/esxi-ks.iso
```

## Install disk: pick by size

On servers with an M.2 boot disk plus NVMe / SAS data disks, `--firstdisk=local`, `nvme_pcie` or `lsi_mr3` can pick a
data disk, and a model name only matches when it is the whole string. Pick by size instead: add `install_disk_size_gb`
to site.json and leave only the other options in `install` (template `site.disk-size.example.json`):

```json
"install": "--overwritevmfs",
"install_disk_size_gb": [400, 500]
```

- `%pre` reads `storage core device list` and writes `install --disk=<that disk>` only when **exactly one** local disk
  is between min and max GB (10^9). With 0 or 2+ matches there is no install line: the installer stops and touches no disk.
- With `install_disk_size_gb` set, `install` must not contain `--firstdisk` / `--disk`; `build_ks_iso.py` refuses it.
- SR650 V4 (M.2 480 GB x 2 in RAID 1, VD about 446 GiB) uses `[400, 500]`: only the M.2 is picked, the 3.84 TB NVMe
  and 3.2 TB SAS disks are not.

## Test status

- 2026-12-30 lab (offline, 127.0.0.1 only): `python lab-test/test_https_serve.py` 0 FAIL, with `serve_iso.py` on
  Python 3.14 and on Python 3.8 (on port 443). Covered: Range 206 / 416, full download hash, 8 parallel readers,
  the server keeps serving after an `http://` request on 443, `--allow` 403, the `mount` URL check, and InsertMedia
  sending `TransferProtocolType: HTTPS`.
- Same day with curl: `-k` returns 206, TLS 1.2 only also returns 206; the real Lenovo ESX 9.1.1 ISO (702 MiB)
  downloaded over HTTPS with a matching hash.
- Both `.pfx` variants from `make_cert.py` (with and without a password) are read by Windows `certutil -dump`.
- 2026-12-30 on lab VMs (checked from a Windows jump host standing in for the BMC network):
  - **IIS** (Windows Server 2022), option D: IIS installed in 46 s, no restart; `web.pfx` with and without a password
    imported; `curl -k` 206, TLS 1.2 also 206, `application/octet-stream`, the full 702 MiB file with a matching hash;
    `mount` URL check `TLS handshake OK`.
  - **nginx 1.18** (Ubuntu 20.04), option A: 206, TLS 1.2 / 1.3, full-file hash matches. Two findings are fixed in this
    README: nginx already runs after install, so it needs `restart` to open 443; the system cryptography 2.8 is too old,
    so `make_cert.py` now writes only crt / key there.
  - **serve_iso.py** (Ubuntu 20.04, Python 3.8, root on 443), option C: 206, full-file hash matches, 403 outside `--allow`.
- 2026-12-30 on Lenovo hardware: SR650 V4, XCC3 Premier firmware 2.03, Lenovo ESXi 9.1.2 (25946735), IIS 443 on the jump
  host, `web.pfx`: the mount worked after `vm_verify.py --off`; `install_disk_size_gb: [400, 500]` picked only the M.2 RAID 1,
  the installation succeeded and the NVMe and SAS disks were not touched.
- **Not tested yet**: the RHEL
  dnf / SELinux / firewalld lines, Docker, Python 3.6. On the pilot host, check the web server log for the BMC IP
  reading the file (IIS: `C:\inetpub\logs\LogFiles\W3SVC1\`; nginx: `/var/log/nginx/access.log`;
  `serve_iso.py` logs `started reading ... by Range`).

## Security

- The ISO / KS.CFG hold the root password hash and the whole IP plan; `web.key` and `web.pfx` in `cert/` hold the
  private key. Remove them from the web server once the hosts are installed.
- `xcc_redfish.py` does not verify BMC certificates by default (XCC is usually self-signed); add `--ca-bundle` to verify.
- Without `--execute`, `mount` / `eject` only print the plan; `mount` skips hosts whose serial does not match or that
  are already installed.
