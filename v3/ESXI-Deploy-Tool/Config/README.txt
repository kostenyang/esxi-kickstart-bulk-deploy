Config  先填这两个文件

hosts.csv  每台一行，以 # 开头的行会跳过
  hostname   主机名（完整域名）
  ip         ESXi 管理 IP（OS IP）
  serial     序列号，必填。可以用 Step5 的 inventory 命令读出来
  bmc_ip     XCC IP
  mac        可以留空
  netmask、gateway、vlan   留空就用 site.json 的值
  mgmt_nic   留空就用 site.json 的 vmnic0

site.json  用记事本打开
  netmask    子网掩码，写在引号里，必填
  gateway    网关，写在引号里，必填
  vlan       把 null 换成 VLAN 号，只写数字，不加引号；不用 VLAN 就写 0
  dns_servers、ntp_servers   核对一下

没填完整时，Step3 会列出缺什么，不会生成 ISO。
用 Excel 编辑 hosts.csv 后，保存时选 CSV 格式。
下次做新的服务器时，换掉 hosts.csv 的内容，再核对 site.json。

----------------------------------------------------------------------
English
----------------------------------------------------------------------

Config  fill in these two files first (or choose C in the menu)

hosts.csv  one server per line; lines starting with # are skipped
  hostname   full host name (FQDN)
  ip         ESXi management IP (OS IP)
  serial     serial number, required. The inventory command in Step5 reads it
  bmc_ip     XCC IP
  mac        may be empty
  netmask, gateway, vlan   empty = value from site.json
  mgmt_nic   empty = value from site.json (vmnic0)

site.json  open with Notepad
  netmask    netmask in quotes, required
  gateway    gateway in quotes, required
  vlan       replace null with the VLAN ID, digits only, no quotes; 0 = no VLAN
  dns_servers, ntp_servers   please check

If something is missing, Step3 lists it and does not build the ISO.
After editing hosts.csv in Excel, save it as CSV.
For a new batch, replace the content of hosts.csv and check site.json again.
