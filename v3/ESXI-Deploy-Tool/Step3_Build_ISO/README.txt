Step3  生成安装 ISO

1. 先填好 ..\Config 里的 hosts.csv 和 site.json。
2. 在本文件夹打开 PowerShell（ISO 路径换成你的）：
  C:\esxi-env\Scripts\python.exe build_ks_iso.py --iso D:\iso\ESXi.iso --name esxi-install.iso
3. 核对屏幕上列出的主机名、IP、掩码、网关、VLAN 和序列号。
4. 按提示输入两次 ESXi root 密码。ISO 生成在 out 文件夹。

选盘规则：只装到 400～500 GB 的本地盘。找到 0 块或多块时，安装会停止，不动任何磁盘。
停止时屏幕会显示 KSISO_DISK... 之类的信息，拍照保留，用来判断原因。
site.json 里的 install_disk_local_only 不要改成 false，否则可能选中 SAN 磁盘并覆盖数据。

out 里的 ISO 和 KS.CFG 含 root 密码哈希，装完后删除。

----------------------------------------------------------------------
English
----------------------------------------------------------------------

Step3  Build the install ISO

1. Fill in hosts.csv and site.json in ..\Config first.
2. Open PowerShell in this folder (use the path of your ISO):
  C:\esxi-env\Scripts\python.exe build_ks_iso.py --iso D:\iso\ESXi.iso --name esxi-install.iso
3. Check the listed hostnames, IPs, netmask, gateway, VLAN and serial numbers.
4. Enter the ESXi root password twice. The ISO is written to the out folder.

Install disk: only one local disk of 400-500 GB. With 0 or more than 1 such disk the install stops and touches no disk.
The screen then shows KSISO_DISK... lines; take a photo of them to find the cause.
Do not set install_disk_local_only in site.json to false: a SAN disk could be chosen and overwritten.

The ISO and KS.CFG in out contain the root password hash. Delete them after the install.
