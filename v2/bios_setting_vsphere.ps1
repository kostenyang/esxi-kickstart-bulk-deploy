#Requires -Version 5.1
<#
===============================================================================
 bios_setting_vsphere.ps1 v1.0 - BIOS settings for vSphere (ESXi) on
 Lenovo ThinkSystem V4 (XCC3), by Redfish, for every host in a host list:
 Secure Boot off, TPM off, Workload Profile = Virtualization - Max Performance.
 Run it before the ESXi install (kickstart or manual).

 Target values:
   Secure Boot       Disabled        Systems/1/SecureBoot   SecureBootEnable = false
   TPM               Disabled        BIOS attribute (TPM Device), Systems/1/Bios/Pending
   Workload Profile  Virtualization - Max Performance   BIOS attribute, Systems/1/Bios/Pending
   UEFI menu (checked on SR650 V4): System Settings > Workload Profile;
   Security > Trusted Platform Module > TPM 2.0 > TPM Device; Security > Secure Boot Configuration.
   TPM2 Operation is not touched (the TPM is not cleared).
   The BIOS attribute names and the exact value names are read from the server
   (BIOS attributes + attribute registry); nothing is guessed. If a name or value
   cannot be found, the script stops before any write.

 Flow:
   1. user name / password (memory only)
   2. every host is read (GET only, up to -p hosts at a time): model, power, Secure Boot,
      BIOS current + pending; the first host is read alone to find the BIOS attribute names
   3. table per host: current / pending / target / action ("need change" or "OK")
   4. confirmation 1: write?  -> the first host alone, read back
   5. confirmation 2: continue? -> the other hosts, up to -p at a time, each read back
      (no new host is started after 3 failed hosts in a row)
   6. optional: restart the written hosts (ForceRestart) so the settings take effect
      run the script again after the restart: every item should then show OK

 Usage (PowerShell 5.1):
   powershell -ExecutionPolicy Bypass -File .\bios_setting_vsphere.ps1 -f <host list csv> [-p 1-10] [-OutDir <dir>]
     -f   host list with columns Hostname, XCC_IP (OS_IP optional, not used)
     -p   hosts handled at the same time, 1-10 (default 1)
   Overrides (only if the automatic lookup cannot find them):
     -TpmAttr <name> -TpmValue <value> -WlAttr <name> -WlValue <value>
 Output (OutDir, default .\vsphere_bios_<YYYYMMDD_HHMMSS>):
   vsphere_bios_result_<time>.csv (one row per host and item), raw\<host>_<phase>_<time>.log
 Exit code: 0 = all OK / nothing to change; 1 = a write failed; 3 = host(s) not read / not run;
            2 = invalid argument / cancelled / names not found.
 The file is pure ASCII (Chinese text is \uXXXX, decoded at run time).
===============================================================================
#>
param(
    [string]$f = '',
    [int]$p = 1,
    [string]$OutDir = '',
    [string]$TpmAttr = '',
    [string]$TpmValue = '',
    [string]$WlAttr = '',
    [string]$WlValue = ''
)

function U([string]$s) { [regex]::Unescape($s) }
$ScriptVersion = '1.0'
$ScriptName = Split-Path -Leaf $PSCommandPath
$RF_TIMEOUT = 30
$FAIL_STOP = 3
$P_MAX = 10
$HOST_LIMIT = 10
$ITEMS = @('SB', 'TPM', 'WL')
$LABEL = @{ SB = 'Secure Boot'; TPM = 'TPM'; WL = 'Workload Profile' }
$TARGET_TEXT = @{ SB = 'Disabled'; TPM = 'Disabled'; WL = 'Virtualization - Max Performance' }

#------------------------------------------------------------------------------
# Redfish
#------------------------------------------------------------------------------
$RF_SCHEME = 'ht' + 'tps'
function Initialize-RF {
    try {
        if (-not ('XvsbTrustAll' -as [type])) {
            Add-Type -ErrorAction Stop -TypeDefinition 'using System.Net; using System.Security.Cryptography.X509Certificates; public class XvsbTrustAll : ICertificatePolicy { public bool CheckValidationResult(ServicePoint s, X509Certificate c, WebRequest r, int p) { return true; } }'
        }
        [System.Net.ServicePointManager]::CertificatePolicy = New-Object XvsbTrustAll
    } catch { }
    try { [System.Net.ServicePointManager]::SecurityProtocol = [System.Net.SecurityProtocolType]::Tls12 } catch { }
}
function Add-Raw { param($Raw, [string]$Cmd, [string]$Out) if ($null -ne $Raw) { if ($script:PlainPass) { $Out = $Out.Replace($script:PlainPass, '****') }; if ($Out.Length -gt 8000) { $Out = $Out.Substring(0, 8000) + ' ...(cut)' }; [void]$Raw.Add(@($Cmd, $Out)) } }
function Get-RfError {
    param($Err)
    $code = ''; try { $code = [int]$Err.Exception.Response.StatusCode } catch { }
    $msg = ''
    try {
        $j = [string]$Err.ErrorDetails.Message
        if ($j) { $o = $j | ConvertFrom-Json; $m = @($o.error.'@Message.ExtendedInfo') | Select-Object -First 1; $msg = $(if ($m.Message) { [string]$m.Message } else { [string]$o.error.message }) }
    } catch { }
    if (-not $msg) { $msg = [string]$Err.Exception.Message }
    $msg = ($msg -replace '\s+', ' ').Trim()
    $(if ($code) { 'status {0}: {1}' -f $code, $msg } else { $msg })
}
function Get-RfCode { param($Err) $c = 0; try { $c = [int]$Err.Exception.Response.StatusCode } catch { }; $c }
function Invoke-XGet {
    param([string]$Path, $Raw)
    if ($Path -notmatch '^/redfish') { $Path = '/redfish/v1' + $Path }
    $uri = '{0}://{1}{2}' -f $RF_SCHEME, $script:CurIp, $Path
    $res = [pscustomobject]@{ Ok = $false; Data = $null; ETag = ''; Err = '' }
    try {
        $w = Invoke-WebRequest -Uri $uri -Method Get -Headers @{ Authorization = $script:Auth } -TimeoutSec $RF_TIMEOUT -UseBasicParsing -ErrorAction Stop
        $res.Data = ([string]$w.Content) | ConvertFrom-Json
        $res.ETag = [string]$res.Data.'@odata.etag'
        if (-not $res.ETag) { try { $res.ETag = [string]$w.Headers['ETag'] } catch { } }
        $res.Ok = $true
        Add-Raw $Raw ('GET ' + $Path) ([string]$w.Content)
    } catch { $res.Err = Get-RfError $_; Add-Raw $Raw ('GET ' + $Path) ('(error) ' + $res.Err) }
    $res
}
function Invoke-XSend {
    # PATCH / POST; PATCH retries once with If-Match * when the ETag is refused (412 / 428)
    param([string]$Method, [string]$Path, [string]$Body, [string]$ETag, $Raw)
    if ($Path -notmatch '^/redfish') { $Path = '/redfish/v1' + $Path }
    $uri = '{0}://{1}{2}' -f $RF_SCHEME, $script:CurIp, $Path
    $res = [pscustomobject]@{ Ok = $false; Err = ''; Text = '' }
    $tags = @($ETag); if ($Method -eq 'Patch' -and $ETag -ne '*') { $tags += '*' }
    foreach ($tg in $tags) {
        $hd = @{ Authorization = $script:Auth }; if ($Method -eq 'Patch' -and $tg) { $hd['If-Match'] = $tg }
        try {
            $w = Invoke-WebRequest -Uri $uri -Method $Method -Headers $hd -Body $Body -ContentType 'application/json' -TimeoutSec $RF_TIMEOUT -UseBasicParsing -ErrorAction Stop
            $res.Ok = $true; $res.Err = ''; $res.Text = [string]$w.Content
            Add-Raw $Raw ('{0} {1}  {2}' -f $Method.ToUpper(), $Path, $Body) ('status ' + [string]$w.StatusCode + ' ' + [string]$w.Content)
            break
        } catch {
            $res.Err = Get-RfError $_; $c = Get-RfCode $_
            Add-Raw $Raw ('{0} {1}  {2}  If-Match {3}' -f $Method.ToUpper(), $Path, $Body, $tg) ('(error) ' + $res.Err)
            if ($c -ne 412 -and $c -ne 428) { break }
        }
    }
    $res
}

#------------------------------------------------------------------------------
# BIOS attribute names / values
#------------------------------------------------------------------------------
function Get-Registry {
    # BIOS attribute registry: Registries collection -> Location, else the XCC3 schemas path
    param($Raw, [string]$RegName)
    $c = Invoke-XGet '/Registries' $Raw
    if ($c.Ok) {
        foreach ($m in @($c.Data.Members)) {
            $id = [string]$m.'@odata.id'
            if ($id -notmatch '(?i)BiosAttributeRegistry') { continue }
            $r = Invoke-XGet $id $Raw
            if (-not $r.Ok) { continue }
            if ($r.Data.RegistryEntries) { return $r.Data }
            foreach ($loc in @($r.Data.Location)) {
                $u = [string]$loc.Uri; if (-not $u) { continue }
                $x = Invoke-XGet $u $Raw
                if ($x.Ok -and $x.Data.RegistryEntries) { return $x.Data }
            }
        }
    }
    if (-not $RegName) { $RegName = 'BiosAttributeRegistry.1.0.0' }
    $x = Invoke-XGet ('/schemas/registries/{0}.json' -f $RegName) $Raw
    if ($x.Ok -and $x.Data.RegistryEntries) { return $x.Data }
    $null
}
function Get-Values { param($Reg, [string]$Name) $e = @($Reg.RegistryEntries.Attributes | Where-Object { $_.AttributeName -eq $Name }) | Select-Object -First 1; if (-not $e) { return @() }; @($e.Value) }
function Find-Value {
    # value name of an enumeration whose name or display name matches the pattern
    param($Vals, [string]$Pattern)
    $hit = @($Vals | Where-Object { ([string]$_.ValueName -match $Pattern) -or ([string]$_.ValueDisplayName -match $Pattern) })
    if ($hit.Count -eq 1) { return [string]$hit[0].ValueName }
    ''
}
function Resolve-Names {
    # -> @{ Ok; Err; TpmAttr; TpmValue; WlAttr; WlValue; Note }
    param($Attrs, $Reg)
    $o = [ordered]@{ Ok = $false; Err = ''; TpmAttr = $TpmAttr; TpmValue = $TpmValue; WlAttr = $WlAttr; WlValue = $WlValue; Note = '' }
    $names = @($Attrs.PSObject.Properties.Name)
    if (-not $o.WlAttr) {
        $c = @($names | Where-Object { $_ -match '(?i)WorkloadProfile' })
        $e = @($c | Where-Object { $_ -match '(?i)WorkloadProfile$' })
        if ($e.Count -eq 1) { $o.WlAttr = $e[0] } elseif ($c.Count -eq 1) { $o.WlAttr = $c[0] }
        else { $o.Err = 'Workload Profile attribute not found: ' + ($c -join ', '); return [pscustomobject]$o }
    }
    if (-not $o.TpmAttr) {
        $c = @($names | Where-Object { $_ -match '(?i)TPM_?Device$' })
        if ($c.Count -eq 1) { $o.TpmAttr = $c[0] }
        else {
            $h = @($names | Where-Object { $_ -match '(?i)HideTPMfromOS$' })
            if ($h.Count -eq 1) { $o.TpmAttr = $h[0]; $o.Note = 'TPM uses ' + $h[0] + ' (hide TPM from OS)' }
            else { $o.Err = 'TPM attribute not found: ' + ((@($names | Where-Object { $_ -match '(?i)TPM|Trusted' })) -join ', '); return [pscustomobject]$o }
        }
    }
    if ((-not $o.WlValue -or -not $o.TpmValue) -and -not $Reg) { $o.Err = 'BIOS attribute registry not readable; give -WlValue / -TpmValue'; return [pscustomobject]$o }
    if (-not $o.WlValue) {
        $v = Get-Values $Reg $o.WlAttr
        $o.WlValue = Find-Value $v '(?i)virtuali[sz]ation.*max'
        if (-not $o.WlValue) { $o.Err = ('{0}: value for Virtualization - Max Performance not found. Values: {1}' -f $o.WlAttr, ((@($v | ForEach-Object { $_.ValueName })) -join ' / ')); return [pscustomobject]$o }
    }
    if (-not $o.TpmValue) {
        $v = Get-Values $Reg $o.TpmAttr
        $pat = $(if ($o.TpmAttr -match '(?i)Hide') { '(?i)^yes' } else { '(?i)^disable' })
        $o.TpmValue = Find-Value $v $pat
        if (-not $o.TpmValue) { $o.Err = ('{0}: value for Disabled not found. Values: {1}' -f $o.TpmAttr, ((@($v | ForEach-Object { $_.ValueName })) -join ' / ')); return [pscustomobject]$o }
    }
    $o.Ok = $true
    [pscustomobject]$o
}

#------------------------------------------------------------------------------
# Read one host
#------------------------------------------------------------------------------
function Get-HostState {
    # -> @{ Ok; Err; Model; Power; SB; TPM; WL } items = @{ Now; Pend; Need; Pending }
    param($Raw)
    $st = [ordered]@{ Ok = $true; Err = ''; Model = ''; Power = ''; PendPath = '/Systems/1/Bios/Pending'; PendTag = ''; Names = $null }
    $sy = Invoke-XGet '/Systems/1' $Raw
    if (-not $sy.Ok) { $st.Ok = $false; $st.Err = $sy.Err; return [pscustomobject]$st }
    $st.Model = [string]$sy.Data.Model; $st.Power = [string]$sy.Data.PowerState
    $sb = Invoke-XGet '/Systems/1/SecureBoot' $Raw
    if (-not $sb.Ok) { $st.Ok = $false; $st.Err = 'SecureBoot: ' + $sb.Err; return [pscustomobject]$st }
    $en = [string]$sb.Data.SecureBootEnable -match '(?i)^true$'
    $cur = [string]$sb.Data.SecureBootCurrentBoot
    $st.SB = [pscustomobject]@{ Now = $(if ($en) { 'Enabled' } else { 'Disabled' }); Pend = ('current boot: ' + $cur); Need = $en; Pending = (-not $en -and $cur -match '(?i)^enabled$'); ETag = $sb.ETag }
    $bi = Invoke-XGet '/Systems/1/Bios' $Raw
    if (-not $bi.Ok) { $st.Ok = $false; $st.Err = 'Bios: ' + $bi.Err; return [pscustomobject]$st }
    $so = [string]$bi.Data.'@Redfish.Settings'.SettingsObject.'@odata.id'; if ($so) { $st.PendPath = $so }
    if (-not $script:Names) {
        $reg = $null
        if (-not ($TpmValue -and $WlValue)) { $reg = Get-Registry $Raw ([string]$bi.Data.AttributeRegistry) }
        $script:Names = Resolve-Names $bi.Data.Attributes $reg
    }
    $nm = $script:Names
    if (-not $nm.Ok) { $st.Ok = $false; $st.Err = $nm.Err; return [pscustomobject]$st }
    $pe = Invoke-XGet $st.PendPath $Raw
    $pa = $null; if ($pe.Ok) { $pa = $pe.Data.Attributes; $st.PendTag = $pe.ETag }
    foreach ($k in @('TPM', 'WL')) {
        $an = $(if ($k -eq 'TPM') { $nm.TpmAttr } else { $nm.WlAttr }); $tv = $(if ($k -eq 'TPM') { $nm.TpmValue } else { $nm.WlValue })
        $now = [string]$bi.Data.Attributes.$an
        $pv = ''; if ($pa -and $null -ne $pa.PSObject.Properties[$an]) { $pv = [string]$pa.$an }
        $pending = ($pv -and $pv -eq $tv -and $now -ne $tv)
        $st[$k] = [pscustomobject]@{ Now = $now; Pend = $pv; Need = ($now -ne $tv -and -not $pending); Pending = $pending; Attr = $an; Target = $tv }
    }
    [pscustomobject]$st
}
function Save-RawLog {
    param($Raw, $H, [string]$Phase)
    $ts = Get-Date -Format 'yyyyMMdd_HHmmss'
    $safe = [regex]::Replace($H.Hostname, '[^A-Za-z0-9_.\-]', '_'); if (-not $safe) { $safe = $H.Ip }
    $path = Join-Path (Join-Path $OutDir 'raw') ('{0}_{1}_{2}.log' -f $safe, $Phase, $ts)
    $sb = New-Object System.Text.StringBuilder
    [void]$sb.AppendLine(('# {0} v{1}  host {2}  XCC {3}  {4}' -f $ScriptName, $ScriptVersion, $H.Hostname, $H.Ip, $Phase))
    for ($i = 0; $i -lt $Raw.Count; $i++) { [void]$sb.AppendLine(('#{0}  {1}' -f ($i + 1), $Raw[$i][0])); [void]$sb.AppendLine($Raw[$i][1]); [void]$sb.AppendLine('') }
    try { [IO.File]::WriteAllText($path, $sb.ToString(), (New-Object Text.UTF8Encoding($false))) } catch { }
}
function Read-Host1 {
    param($H)
    $Raw = New-Object System.Collections.ArrayList
    $script:CurIp = $H.Ip
    $s = $null
    try { Initialize-RF; $s = Get-HostState $Raw } catch { $s = [pscustomobject]@{ Ok = $false; Err = $_.Exception.Message } }
    Save-RawLog $Raw $H 'read'
    $s
}
function Write-Host1 {
    # write what is needed, read back -> per item @{ Res; After; Err }
    param($H, $S)
    $Raw = New-Object System.Collections.ArrayList
    $script:CurIp = $H.Ip
    $out = @{}
    try {
        Initialize-RF
        if ($S.SB.Need) {
            $w = Invoke-XSend 'Patch' '/Systems/1/SecureBoot' '{"SecureBootEnable": false}' $S.SB.ETag $Raw
            if ($w.Ok) {
                $r = Invoke-XGet '/Systems/1/SecureBoot' $Raw
                $ok = $r.Ok -and ([string]$r.Data.SecureBootEnable -match '(?i)^false$')
                $out.SB = [pscustomobject]@{ Res = $(if ($ok) { 'OK' } else { 'FAIL' }); After = $(if ($ok) { 'Disabled (reboot)' } else { [string]$r.Data.SecureBootEnable }); Err = $(if ($ok) { '' } else { 'read back does not match ' + $r.Err }) }
            } else { $out.SB = [pscustomobject]@{ Res = 'FAIL'; After = ''; Err = $w.Err } }
        }
        $attrs = [ordered]@{}
        foreach ($k in @('TPM', 'WL')) { if ($S.$k.Need) { $attrs[$S.$k.Attr] = $S.$k.Target } }
        if ($attrs.Count -gt 0) {
            $body = @{ Attributes = $attrs } | ConvertTo-Json -Compress
            $w = Invoke-XSend 'Patch' $S.PendPath $body $S.PendTag $Raw
            $pe = $null; if ($w.Ok) { $pe = Invoke-XGet $S.PendPath $Raw }
            foreach ($k in @('TPM', 'WL')) {
                if (-not $S.$k.Need) { continue }
                if (-not $w.Ok) { $out[$k] = [pscustomobject]@{ Res = 'FAIL'; After = ''; Err = $w.Err }; continue }
                $pv = ''; if ($pe -and $pe.Ok) { $pv = [string]$pe.Data.Attributes.($S.$k.Attr) }
                $ok = ($pv -eq $S.$k.Target)
                $out[$k] = [pscustomobject]@{ Res = $(if ($ok) { 'OK' } else { 'FAIL' }); After = $(if ($ok) { $pv + ' (pending, reboot)' } else { $pv }); Err = $(if ($ok) { '' } else { 'pending value does not match' }) }
            }
        }
    } catch { foreach ($k in $ITEMS) { if ($S.$k.Need -and -not $out.ContainsKey($k)) { $out[$k] = [pscustomobject]@{ Res = 'FAIL'; After = ''; Err = $_.Exception.Message } } } }
    Save-RawLog $Raw $H 'write'
    [pscustomobject]$out
}
function Restart-Host1 {
    param($H, [string]$Power)
    $Raw = New-Object System.Collections.ArrayList
    $script:CurIp = $H.Ip
    Initialize-RF
    $rt = $(if ($Power -match '(?i)^on$') { 'ForceRestart' } else { 'On' })
    $w = Invoke-XSend 'Post' '/Systems/1/Actions/ComputerSystem.Reset' ('{"ResetType": "' + $rt + '"}') '' $Raw
    Save-RawLog $Raw $H 'restart'
    [pscustomobject]@{ Ok = $w.Ok; Type = $rt; Err = $w.Err }
}

# a parallel worker loads only the definitions above
if ($XBS_WORKER) { return }
$ScriptPath = $PSCommandPath

#------------------------------------------------------------------------------
# Setup
#------------------------------------------------------------------------------
Write-Host '======================================================================'
Write-Host ((U 'vSphere \u5B89\u88DD\u524D BIOS \u8A2D\u5B9A  ({0} v{1})') -f $ScriptName, $ScriptVersion)
Write-Host (U '\u76EE\u6A19\uFF1ASecure Boot \u95DC\u9589\u3001TPM \u95DC\u9589\u3001Workload Profile = Virtualization - Max Performance')
Write-Host (U '\u5148\u8B80\u53D6\u4E26\u5217\u51FA\u5DEE\u7570\uFF0C\u78BA\u8A8D\u5F8C\u624D\u5BEB\u5165')
Write-Host (U '\u26A0 \u8ACB\u5728\u5B89\u88DD ESXi \u4E4B\u524D\u57F7\u884C\uFF1AESXi \u5728 TPM \u958B\u555F\u6642\u5B89\u88DD\u5F8C\uFF0C\u518D\u95DC\u9589 TPM \u53EF\u80FD\u7121\u6CD5\u958B\u6A5F\uFF0C\u53EA\u80FD\u91CD\u88DD') -ForegroundColor Yellow
Write-Host '======================================================================'
if (-not $f) { Write-Host (U 'ERROR: \u8ACB\u7528 -f \u6307\u5B9A\u4E3B\u6A5F\u6E05\u55AE / use -f <host list csv>') -ForegroundColor Red; exit 2 }
if (-not (Test-Path -LiteralPath $f -PathType Leaf)) { Write-Host ((U 'ERROR: \u627E\u4E0D\u5230\u4E3B\u6A5F\u6E05\u55AE / host list not found: {0}') -f $f) -ForegroundColor Red; exit 2 }
if ($p -lt 1 -or $p -gt $P_MAX) { Write-Host ((U 'ERROR: -p \u9700\u70BA 1-{0} / -p must be 1-{0}') -f $P_MAX) -ForegroundColor Red; exit 2 }
function Test-Ip { param([string]$V) $ip = $null; ($V -match '^\d{1,3}(\.\d{1,3}){3}$') -and [System.Net.IPAddress]::TryParse($V, [ref]$ip) }

$rows = @(); $cn = @()
try {
    $bytes = [IO.File]::ReadAllBytes((Resolve-Path -LiteralPath $f).Path)
    if ($bytes.Length -ge 2 -and $bytes[0] -eq 0xFF -and $bytes[1] -eq 0xFE) { $txt = [Text.Encoding]::Unicode.GetString($bytes) }
    elseif ($bytes.Length -ge 2 -and $bytes[0] -eq 0xFE -and $bytes[1] -eq 0xFF) { $txt = [Text.Encoding]::BigEndianUnicode.GetString($bytes) }
    else { try { $txt = (New-Object Text.UTF8Encoding($false, $true)).GetString($bytes) } catch { $txt = [Text.Encoding]::Default.GetString($bytes) } }
    $txt = $txt.TrimStart([char]0xFEFF)
    $lines = @($txt -split "`r?`n" | Where-Object { $_.Trim() -and $_ -notmatch '^[,;\t\s]*$' })
    if ($lines.Count -gt 0) {
        $h0 = $lines[0]; $dl = ','
        if ($h0 -notmatch ',' -and $h0 -match "`t") { $dl = "`t" } elseif ($h0 -notmatch ',' -and $h0 -match ';') { $dl = ';' }
        $rows = @($lines | ConvertFrom-Csv -Delimiter $dl | ForEach-Object {
            $o = [ordered]@{}; foreach ($pp in $_.PSObject.Properties) { $k = ([string]$pp.Name).Trim().Trim('"'); if ($k) { $o[$k] = ([string]$pp.Value).Trim() } }
            [pscustomobject]$o })
    }
} catch { }
if ($rows.Count -gt 0) { $cn = @($rows[0].PSObject.Properties.Name) }
$ipCol = $(if ($cn -contains 'XCC_IP') { 'XCC_IP' } elseif ($cn -contains 'MGMT_IP') { 'MGMT_IP' } else { '' })
if ($rows.Count -eq 0 -or $cn -notcontains 'Hostname' -or -not $ipCol) {
    Write-Host ((U 'ERROR: \u4E3B\u6A5F\u6E05\u55AE\u9700\u6709 Hostname, XCC_IP \u6B04\u4F4D / host list needs columns Hostname, XCC_IP: {0}') -f $f) -ForegroundColor Red
    Write-Host ('  columns found: ' + ($cn -join ' | ')) -ForegroundColor Red; exit 2
}
$hosts = @(); $ix = 0
foreach ($r in $rows) {
    $hn = ([string]$r.Hostname).Trim(); $ip = ([string]$r.$ipCol).Trim()
    if (-not $hn -and -not $ip) { continue }
    $ix++; $hosts += [pscustomobject]@{ Idx = $ix; Hostname = $hn; Ip = $ip }
}
$vh = @($hosts | Where-Object { Test-Ip $_.Ip })
$RunId = Get-Date -Format 'yyyyMMdd_HHmmss'
if (-not $OutDir) { $OutDir = Join-Path (Get-Location).Path ('vsphere_bios_' + $RunId) }
try { foreach ($d in @($OutDir, (Join-Path $OutDir 'raw'))) { if (-not (Test-Path $d)) { New-Item -ItemType Directory -Path $d -Force -ErrorAction Stop | Out-Null } } }
catch { Write-Host ((U 'ERROR: \u7121\u6CD5\u5EFA\u7ACB\u8F38\u51FA\u76EE\u9304 / cannot create output directory {0}') -f $OutDir) -ForegroundColor Red; exit 2 }
$OutDir = (Resolve-Path -LiteralPath $OutDir).Path
$ResCsv = Join-Path $OutDir ('vsphere_bios_result_{0}.csv' -f $RunId)
Write-Host ((U '  \u4E3B\u6A5F\u6E05\u55AE Host list : {0}') -f $f)
Write-Host ((U '  \u4E3B\u6A5F\u6578 Hosts       : {0}\uFF08\u6709\u6548 XCC IP {1}\uFF09') -f $hosts.Count, $vh.Count)
Write-Host ((U '  \u540C\u6642\u8655\u7406 Parallel  : {0} \u53F0') -f $p)
Write-Host ((U '  \u8F38\u51FA\u76EE\u9304 Output    : {0}') -f $OutDir)

Write-Host ''
$BmcUser = ([string](Read-Host (U 'XCC \u5E33\u865F / user name'))).Trim()
$sec = Read-Host (U 'XCC \u5BC6\u78BC / password') -AsSecureString
$bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)
try { $PlainPass = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr) } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
if (-not $BmcUser -or -not $PlainPass) { Write-Host (U 'ERROR: \u5E33\u865F\u6216\u5BC6\u78BC\u7A7A\u767D / empty user name or password') -ForegroundColor Red; exit 2 }
$Auth = 'Basic ' + [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes(('{0}:{1}' -f $BmcUser, $PlainPass)))
$Names = $null

$Result = New-Object System.Collections.ArrayList
function Add-Res { param($H, [string]$K, [string]$Before, [string]$Pend, [string]$Action, [string]$Res, [string]$After, [string]$Note)
    [void]$script:Result.Add([pscustomobject]@{ Hostname = $H.Hostname; XCC_IP = $H.Ip; Item = $(if ($K) { $LABEL[$K] } else { '' }); Attribute = $(if ($K -eq 'TPM') { $script:Names.TpmAttr } elseif ($K -eq 'WL') { $script:Names.WlAttr } else { '' }); Before = $Before; Pending = $Pend; Target = $(if ($K) { $TARGET_TEXT[$K] } else { '' }); Action = $Action; Result = $Res; After = $After; Note = $Note; Time = (Get-Date -Format 'yyyy-MM-dd HH:mm:ss') }) }
function Write-ResCsv { try { $script:Result | Export-Csv -LiteralPath $ResCsv -NoTypeInformation -Encoding UTF8 } catch { Write-Host ('ERROR: cannot write {0}' -f $ResCsv) -ForegroundColor Red } }
function Show-End {
    param([int]$Code)
    $script:PlainPass = $null; $script:Auth = $null
    Write-ResCsv
    Write-Host ''
    Write-Host ((U '\u7D50\u679C\u6A94 Result : {0}') -f $ResCsv)
    Write-Host ((U 'raw log       : {0}') -f (Join-Path $OutDir 'raw'))
    Write-Host '======================================================================'
    exit $Code
}

function Invoke-RestartPrompt {
    param($List)
    if (@($List).Count -eq 0) { return }
    Write-Host (U '\u8A2D\u5B9A\u8981\u91CD\u958B\u6A5F\u624D\u6703\u751F\u6548\u3002\u4EE5\u4E0B\u4E3B\u6A5F\u53EF\u4EE5\u91CD\u958B\uFF08\u958B\u6A5F\u4E2D = ForceRestart \u5F37\u5236\u91CD\u958B\uFF0C\u95DC\u6A5F\u4E2D = \u958B\u6A5F\uFF09\uFF1A')
    foreach ($h in $List) { Write-Host ('    {0,-20} {1,-15} {2}' -f $h.Hostname, $h.Ip, $script:State[$h.Idx].Power) }
    Write-Host (U '  \u26A0 \u5F37\u5236\u91CD\u958B\u4E0D\u6703\u7B49\u4F5C\u696D\u7CFB\u7D71\u95DC\u6A5F\uFF0C\u8ACB\u78BA\u8A8D\u9019\u4E9B\u4E3B\u6A5F\u4E0A\u6C92\u6709\u5728\u57F7\u884C\u7684\u7CFB\u7D71') -ForegroundColor Yellow
    $ans = Read-Host ((U '\u73FE\u5728\u91CD\u958B\u9019 {0} \u53F0\uFF1F[y/N]') -f @($List).Count)
    if ($ans -match '^[Yy]') {
        foreach ($h in $List) {
            $r = Restart-Host1 $h $script:State[$h.Idx].Power
            if ($r.Ok) { Write-Host ('    {0,-20} {1}' -f $h.Hostname, $r.Type) -ForegroundColor Green }
            else { Write-Host ('    {0,-20} {1} FAIL: {2}' -f $h.Hostname, $r.Type, $r.Err) -ForegroundColor Red }
            Add-Res $h '' '' '' 'Restart' $(if ($r.Ok) { 'OK' } else { 'FAIL' }) $r.Type $r.Err
        }
        Write-Host (U '\u958B\u6A5F\u5B8C\u6210\u5F8C\uFF08\u7D04 5\uFF5E10 \u5206\u9418\uFF09\uFF0C\u518D\u57F7\u884C\u4E00\u6B21\u672C\u7A0B\u5F0F\u78BA\u8A8D\u4E09\u9805\u90FD\u662F\u300C\u4E0D\u9700\u4FEE\u6539\u300D')
    } else { Write-Host (U '\u672A\u91CD\u958B\u3002\u4E4B\u5F8C\u53EF\u4EE5\u5F9E XCC \u91CD\u958B\uFF0C\u6216\u91CD\u65B0\u57F7\u884C\u672C\u7A0B\u5F0F') }
}

#------------------------------------------------------------------------------
# Runner: sequential with -p 1, otherwise a runspace pool
#------------------------------------------------------------------------------
$Worker = {
    param($XsPath, $XsVars, $XsMode, $XsHost, $XsState)
    $XBS_WORKER = $true
    . $XsPath
    foreach ($nm in @($XsVars.Keys)) { Set-Variable -Name $nm -Value $XsVars[$nm] -Scope Script }
    try { if ($XsMode -eq 'read') { Read-Host1 $XsHost } else { Write-Host1 $XsHost $XsState } }
    finally { $script:PlainPass = $null; $script:Auth = $null }
}
function Invoke-Many {
    # run Mode for each item (@{ H; S }) up to $p at a time; OnDone($t, $res) runs in the main runspace
    # and returns $true to stop starting new hosts; returns the items that were not started
    param([string]$Mode, $List, [scriptblock]$OnDone)
    $q = New-Object System.Collections.Queue; foreach ($x in @($List)) { $q.Enqueue($x) }
    $stop = $false
    if ($p -le 1) {
        while ($q.Count -gt 0 -and -not $stop) {
            $t = $q.Dequeue()
            $res = $(if ($Mode -eq 'read') { Read-Host1 $t.H } else { Write-Host1 $t.H $t.S })
            $stop = [bool](& $OnDone $t $res)
        }
        return @($q.ToArray())
    }
    $vars = @{ OutDir = $OutDir; PlainPass = $PlainPass; Auth = $Auth; Names = $script:Names; TpmAttr = $TpmAttr; TpmValue = $TpmValue; WlAttr = $WlAttr; WlValue = $WlValue }
    $pool = [RunspaceFactory]::CreateRunspacePool(1, $p); $pool.Open()
    $jobs = New-Object System.Collections.ArrayList
    try {
        while ($jobs.Count -gt 0 -or ($q.Count -gt 0 -and -not $stop)) {
            while (-not $stop -and $q.Count -gt 0 -and $jobs.Count -lt $p) {
                $t = $q.Dequeue()
                $ps = [PowerShell]::Create(); $ps.RunspacePool = $pool
                [void]$ps.AddScript($Worker).AddArgument($ScriptPath).AddArgument($vars).AddArgument($Mode).AddArgument($t.H).AddArgument($t.S)
                [void]$jobs.Add(@{ PS = $ps; AR = $ps.BeginInvoke(); T = $t; Start = (Get-Date) })
            }
            $late = @($jobs | Where-Object { -not $_.AR.IsCompleted -and ((Get-Date) - $_.Start).TotalMinutes -gt $HOST_LIMIT })
            foreach ($j in $late) {
                try { [void]$j.PS.BeginStop($null, $null) } catch { }
                [void]$jobs.Remove($j)
                $err = $(if ($Mode -eq 'read') { [pscustomobject]@{ Ok = $false; Err = 'no result; stopped' } } else { [pscustomobject]@{ } })
                if (& $OnDone $j.T $err) { $stop = $true }
            }
            $fin = @($jobs | Where-Object { $_.AR.IsCompleted })
            if ($fin.Count -eq 0) { Start-Sleep -Milliseconds 300; continue }
            foreach ($j in $fin) {
                $res = $null
                try { $res = @($j.PS.EndInvoke($j.AR)) | Select-Object -Last 1 } catch { }
                if (-not $res) {
                    $em = (@($j.PS.Streams.Error | ForEach-Object { $_.ToString() }) | Select-Object -First 1)
                    $res = $(if ($Mode -eq 'read') { [pscustomobject]@{ Ok = $false; Err = 'worker error: ' + $em } } else { [pscustomobject]@{ } })
                }
                $j.PS.Dispose(); [void]$jobs.Remove($j)
                if (& $OnDone $j.T $res) { $stop = $true }
            }
        }
    } finally { try { $pool.Close(); $pool.Dispose() } catch { }; $vars = $null }
    @($q.ToArray())
}

#------------------------------------------------------------------------------
# 1. Read
#------------------------------------------------------------------------------
Write-Host ''
Write-Host (U '\u8B80\u53D6\u76EE\u524D\u8A2D\u5B9A\uFF08\u53EA\u8B80\uFF09...')
$State = @{}; $n = 0
foreach ($h in @($hosts | Where-Object { -not (Test-Ip $_.Ip) })) { Write-Host ((U '  \u7565\u904E\uFF08\u6C92\u6709\u6709\u6548\u7684 XCC IP\uFF09\uFF1A{0}') -f $h.Hostname) -ForegroundColor DarkGray; Add-Res $h '' '' '' (U '\u7565\u904E') 'SKIP' '' 'no valid XCC IP' }
$OnRead = {
    param($t, $res)
    $script:n++
    $script:State[$t.H.Idx] = $res
    $tag = '[{0}/{1}] {2,-20} {3,-15}' -f $script:n, $vh.Count, $t.H.Hostname, $t.H.Ip
    if ($res.Ok) { Write-Host ($tag + ' ' + $res.Model + '  ' + $res.Power) }
    else { Write-Host ($tag + ((U ' \u8B80\u53D6\u5931\u6557\uFF1A{0}') -f $res.Err)) -ForegroundColor Red }
    $false
}
# the first host alone: it finds the BIOS attribute names that the other hosts reuse
$readList = @($vh | ForEach-Object { [pscustomobject]@{ H = $_; S = $null } })
$i0 = 0
while ($i0 -lt $readList.Count -and -not ($script:Names -and $script:Names.Ok)) {
    $t = $readList[$i0]; $i0++
    [void](& $OnRead $t (Read-Host1 $t.H))
    if ($script:Names -and -not $script:Names.Ok) {
        Write-Host (U '\u5C6C\u6027\u540D\u7A31\u6216\u503C\u627E\u4E0D\u5230\uFF0C\u505C\u6B62\uFF08\u672A\u5BEB\u5165\u4EFB\u4F55\u4E3B\u6A5F\uFF09\u3002\u8ACB\u628A\u4E0A\u9762\u7684\u8A0A\u606F\u548C raw log \u63D0\u4F9B\u78BA\u8A8D\uFF0C\u6216\u7528 -TpmAttr / -TpmValue / -WlAttr / -WlValue \u6307\u5B9A\u3002') -ForegroundColor Red
        Show-End 2
    }
}
if ($i0 -lt $readList.Count) { [void](Invoke-Many 'read' @($readList | Select-Object -Skip $i0) $OnRead) }
if ($Names -and $Names.Ok) {
    Write-Host ''
    Write-Host (U '\u4F7F\u7528\u7684 BIOS \u5C6C\u6027\uFF1A')
    Write-Host ('  TPM              : {0} = {1}' -f $Names.TpmAttr, $Names.TpmValue)
    Write-Host ('  Workload Profile : {0} = {1}' -f $Names.WlAttr, $Names.WlValue)
    if ($Names.Note) { Write-Host ('  ' + $Names.Note) -ForegroundColor Yellow }
}

#------------------------------------------------------------------------------
# 2. Compare
#------------------------------------------------------------------------------
$todo = @(); $okHosts = @(); $readFail = @()
Write-Host ''
Write-Host '======================================================================'
Write-Host (U '\u6BD4\u5C0D\u7D50\u679C\uFF08\u76EE\u524D\u503C \u2192 \u76EE\u6A19\u503C\uFF09')
Write-Host '======================================================================'
$i = 0
foreach ($h in $vh) {
    $s = $State[$h.Idx]
    if (-not $s -or -not $s.Ok) { $readFail += $h; Add-Res $h '' '' '' (U '\u8B80\u53D6\u5931\u6557') 'SKIP' '' $(if ($s) { $s.Err } else { 'not read' }); continue }
    $i++
    Write-Host ('[{0}] {1}  {2}  {3}' -f $i, $h.Hostname, $h.Ip, $s.Model)
    $need = $false
    foreach ($k in $ITEMS) {
        $it = $s.$k
        $lb = '{0,-17}' -f $LABEL[$k]
        Write-Host ('    {0}: {1,-34} -> {2,-32}' -f $lb, $it.Now, $TARGET_TEXT[$k]) -NoNewline
        if ($it.Need) { Write-Host (U ' \u9700\u4FEE\u6539') -ForegroundColor Yellow; $need = $true }
        elseif ($it.Pending) { Write-Host (U ' \u5DF2\u6392\u5B9A\uFF0C\u91CD\u958B\u5F8C\u751F\u6548') -ForegroundColor Cyan }
        else { Write-Host (U ' \u4E0D\u9700\u4FEE\u6539') -ForegroundColor Green }
    }
    if ($need) { $todo += [pscustomobject]@{ H = $h; S = $s } }
    else { $okHosts += $h; foreach ($k in $ITEMS) { Add-Res $h $k $s.$k.Now $s.$k.Pend $(if ($s.$k.Pending) { (U '\u5DF2\u6392\u5B9A') } else { (U '\u4E0D\u9700\u4FEE\u6539') }) 'OK' $s.$k.Now '' } }
}
Write-Host '----------------------------------------------------------------------'
Write-Host ((U '\u9700\u4FEE\u6539 {0} \u53F0  \u4E0D\u9700\u4FEE\u6539 {1} \u53F0  \u8B80\u53D6\u5931\u6557 {2} \u53F0') -f $todo.Count, $okHosts.Count, $readFail.Count)
if ($readFail.Count) { Write-Host ((U '\u8B80\u53D6\u5931\u6557\uFF08\u4E0D\u6703\u5BEB\u5165\uFF09\uFF1A{0}') -f ((@($readFail | ForEach-Object { $_.Hostname })) -join ', ')) -ForegroundColor Red }
$pendHosts = @($vh | Where-Object { $State[$_.Idx].Ok -and ($State[$_.Idx].SB.Pending -or $State[$_.Idx].TPM.Pending -or $State[$_.Idx].WL.Pending) })
if ($todo.Count -eq 0) {
    Write-Host (U '\u6C92\u6709\u9700\u8981\u4FEE\u6539\u7684\u4E3B\u6A5F\u3002')
    if ($pendHosts.Count) { Write-Host ((U '\u6709 {0} \u53F0\u7684\u8A2D\u5B9A\u5DF2\u6392\u5B9A\uFF0C\u91CD\u958B\u6A5F\u5F8C\u624D\u751F\u6548\uFF1A{1}') -f $pendHosts.Count, ((@($pendHosts | ForEach-Object { $_.Hostname })) -join ', ')) -ForegroundColor Cyan; Write-Host ''; Invoke-RestartPrompt $pendHosts }
    Show-End $(if ($readFail.Count) { 3 } else { 0 })
}
$ans = Read-Host ((U '\u78BA\u5B9A\u5BEB\u5165 {0} \u53F0\uFF1F\uFF08\u5BEB\u5165\u4E0D\u6703\u91CD\u958B\u6A5F\uFF09[y/N]') -f $todo.Count)
if ($ans -notmatch '^[Yy]') {
    foreach ($t in $todo) { foreach ($k in $ITEMS) { if ($t.S.$k.Need) { Add-Res $t.H $k $t.S.$k.Now $t.S.$k.Pend (U '\u9700\u4FEE\u6539') 'NOT RUN' '' 'cancelled' } } }
    Write-Host (U '\u5DF2\u53D6\u6D88\uFF0C\u672A\u5BEB\u5165\u4EFB\u4F55\u4E3B\u6A5F Cancelled.'); Show-End 2
}

#------------------------------------------------------------------------------
# 3. Write: the first host alone, then the others
#------------------------------------------------------------------------------
$Done = New-Object System.Collections.ArrayList; $failRow = 0; $nW = 0
function Invoke-Write1 {
    param($t, $res)
    $script:nW++
    if ($null -eq $res) { $res = Write-Host1 $t.H $t.S }
    $line = '[{0}/{1}] {2,-20}' -f $script:nW, $todo.Count, $t.H.Hostname
    $bad = 0; $msgs = @()
    foreach ($k in $ITEMS) {
        $it = $t.S.$k
        if (-not $it.Need) { Add-Res $t.H $k $it.Now $it.Pend $(if ($it.Pending) { (U '\u5DF2\u6392\u5B9A') } else { (U '\u4E0D\u9700\u4FEE\u6539') }) 'OK' $it.Now ''; continue }
        $r = $res.$k; if (-not $r) { $r = [pscustomobject]@{ Res = 'FAIL'; After = ''; Err = 'no result' } }
        Add-Res $t.H $k $it.Now $it.Pend (U '\u4FEE\u6539') $r.Res $r.After $r.Err
        $line += ('  {0} {1}' -f $LABEL[$k], $r.Res)
        if ($r.Res -ne 'OK') { $bad++; $msgs += ('{0}: {1}' -f $LABEL[$k], $r.Err) }
    }
    $ok = ($bad -eq 0)
    [void]$script:Done.Add([pscustomobject]@{ H = $t.H; S = $t.S; Ok = $ok })
    Write-Host $line -ForegroundColor $(if ($ok) { 'Green' } else { 'Red' })
    foreach ($m in $msgs) { Write-Host ('      ' + $m) -ForegroundColor Red }
    if ($ok) { $script:failRow = 0 } else { $script:failRow++ }
    $ok
}
Write-Host ''
$first = $todo[0]
if (-not (Invoke-Write1 $first $null)) {
    foreach ($t in @($todo | Select-Object -Skip 1)) { foreach ($k in $ITEMS) { if ($t.S.$k.Need) { Add-Res $t.H $k $t.S.$k.Now $t.S.$k.Pend (U '\u9700\u4FEE\u6539') 'NOT RUN' '' 'stopped: first host failed' } } }
    Write-Host (U '\u7B2C\u4E00\u53F0\u672A\u6210\u529F\uFF0C\u5DF2\u505C\u6B62\uFF0C\u5176\u9918\u4E3B\u6A5F\u672A\u5BEB\u5165') -ForegroundColor Red; Show-End 1
}
$rest = @($todo | Select-Object -Skip 1)
if ($rest.Count -gt 0) {
    $ans = Read-Host ((U '\u7B2C\u4E00\u53F0\u6210\u529F\uFF0C\u7E7C\u7E8C\u5176\u9918 {0} \u53F0\uFF1F[y/N]') -f $rest.Count)
    if ($ans -notmatch '^[Yy]') {
        foreach ($t in $rest) { foreach ($k in $ITEMS) { if ($t.S.$k.Need) { Add-Res $t.H $k $t.S.$k.Now $t.S.$k.Pend (U '\u9700\u4FEE\u6539') 'NOT RUN' '' 'cancelled after the first host' } } }
        Write-Host (U '\u5DF2\u505C\u6B62\uFF0C\u5176\u9918\u4E3B\u6A5F\u672A\u5BEB\u5165') -ForegroundColor Yellow
    } else {
        $left = Invoke-Many 'write' $rest {
            param($t, $res)
            [void](Invoke-Write1 $t $res)
            if ($script:failRow -ge $FAIL_STOP) { Write-Host ((U '\u9023\u7E8C {0} \u53F0\u5931\u6557\uFF0C\u505C\u6B62\u6D3E\u9001\u65B0\u7684\u4E3B\u6A5F\uFF08\u9032\u884C\u4E2D\u7684\u4E3B\u6A5F\u5B8C\u6210\u5F8C\u7D50\u675F\uFF09') -f $FAIL_STOP) -ForegroundColor Red; return $true }
            $false
        }
        foreach ($t in @($left)) { foreach ($k in $ITEMS) { if ($t.S.$k.Need) { Add-Res $t.H $k $t.S.$k.Now $t.S.$k.Pend (U '\u9700\u4FEE\u6539') 'NOT RUN' '' ('stopped: {0} failed hosts in a row' -f $FAIL_STOP) } } }
    }
}

$okW = @($Done | Where-Object { $_.Ok })
$badW = @($Done | Where-Object { -not $_.Ok })
Write-Host ''
Write-Host ((U '\u5BEB\u5165\u5B8C\u6210\uFF1A\u6210\u529F {0} \u53F0  \u5931\u6557 {1} \u53F0') -f $okW.Count, $badW.Count)
Invoke-RestartPrompt @(@(@($okW | ForEach-Object { $_.H }) + $pendHosts) | Sort-Object Idx -Unique)
$code = 0
if ($badW.Count) { $code = 1 } elseif ($readFail.Count) { $code = 3 }
Show-End $code
# ===== END OF bios_setting_vsphere.ps1 =====
