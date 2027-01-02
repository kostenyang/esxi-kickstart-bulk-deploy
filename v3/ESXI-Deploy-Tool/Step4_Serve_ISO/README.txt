Step4  提供 ISO 下载（窗口要一直开着，直到全部装完）

例子里 192.168.10.5 是操作电脑的 IP，192.168.20.0/24 是 XCC 网段，按实际修改。

1. 生成证书（只做一次）：
  C:\esxi-env\Scripts\python.exe make_cert.py --name 192.168.10.5 --out cert
2. 启动下载服务：
  C:\esxi-env\Scripts\python.exe serve_iso.py --cert cert\web.crt --key cert\web.key --allow 192.168.20.0/24,192.168.10.5
3. 记下窗口里显示的 https://.../esxi-install.iso 网址，Step5 要用。

- 提示 cannot listen：443 端口被占用（例如 IIS），停掉占用的程序，或加 --port 8443。
- XCC 要能访问这台电脑的这个端口，Windows 防火墙要放行（管理员 PowerShell，只做一次）：
  New-NetFirewallRule -DisplayName "ESXi ISO 443" -Direction Inbound -Protocol TCP -LocalPort 443 -RemoteAddress 192.168.20.0/24 -Action Allow
- 装完后按 Ctrl+C 停止，并删除 cert 文件夹。

----------------------------------------------------------------------
English
----------------------------------------------------------------------

Step4  Serve the ISO (keep the window open until all installs are done)

In the examples 192.168.10.5 is the IP of this computer and 192.168.20.0/24 the XCC network. Use your own values.

1. Create the certificate (once):
  C:\esxi-env\Scripts\python.exe make_cert.py --name 192.168.10.5 --out cert
2. Start the download service:
  C:\esxi-env\Scripts\python.exe serve_iso.py --cert cert\web.crt --key cert\web.key --allow 192.168.20.0/24,192.168.10.5
3. Note the https://.../esxi-install.iso address in the window; Step5 needs it.

- "cannot listen": port 443 is in use (for example by IIS). Stop that program or add --port 8443.
- The XCC must be able to reach this port. Allow it in the Windows firewall (PowerShell as administrator, once):
  New-NetFirewallRule -DisplayName "ESXi ISO 443" -Direction Inbound -Protocol TCP -LocalPort 443 -RemoteAddress 192.168.20.0/24 -Action Allow
- After all installs press Ctrl+C to stop, and delete the cert folder.
