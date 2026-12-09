# Called before installing OptimizeVDB, and by the Windows packaging CI.
# No runtime binary is stored in the OptimizeVDB installer or release.
param(
    [Parameter(Mandatory=$true)][string]$Manifest,
    [switch]$Quiet
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$url = 'https://aka.ms/vc14/vc_redist.x64.exe'
$log = Join-Path $env:LOCALAPPDATA 'OptimizeVDB-vc-runtime.log'
function Log([string]$message) {
    Write-Host $message
    Add-Content -LiteralPath $log -Value $message -Encoding UTF8
}
function Test-Runtime($requirements) {
    $registry = Get-ItemProperty -LiteralPath 'HKLM:\SOFTWARE\Microsoft\VisualStudio\14.0\VC\Runtimes\x64' -ErrorAction SilentlyContinue
    if ($null -eq $registry -or $registry.Installed -ne 1) { return $false }
    foreach ($entry in $requirements.PSObject.Properties) {
        $path = Join-Path ([Environment]::SystemDirectory) $entry.Name
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { return $false }
        $file = (Get-Item -LiteralPath $path).VersionInfo
        $actual = [version]::new($file.FileMajorPart, $file.FileMinorPart, $file.FileBuildPart, $file.FilePrivatePart)
        if ($actual -lt [version]$entry.Value) { return $false }
    }
    return $true
}
$work = $null
try {
    if (-not [Environment]::Is64BitProcess) { throw 'The prerequisite check must run in 64-bit PowerShell.' }
    $spec = Get-Content -LiteralPath $Manifest -Raw | ConvertFrom-Json
    if ($spec.provider -ne 'microsoft-system' -or $spec.url -ne $url) { throw 'Invalid runtime provider.' }
    $entries = @($spec.required.PSObject.Properties)
    if ($entries.Count -lt 3) { throw 'Missing VC runtime requirements.' }
    foreach ($entry in $entries) {
        if ($entry.Name -notmatch '^(msvcp140(_1|_2|_atomic_wait|_codecvt_ids)?|vcruntime140(_1|_threads)?|concrt140|vccorlib140|vcomp140)\.dll$' -or
            $entry.Value -notmatch '^14\.\d+\.\d+\.\d+$') { throw "Invalid runtime requirement: $($entry.Name)" }
    }
    if (Test-Runtime $spec.required) {
        Log 'Compatible x64 Microsoft VC++ runtime already installed; no download.'
        exit 0
    }
    Log 'Compatible x64 Microsoft VC++ runtime missing. Downloading official Microsoft installer.'
    $work = Join-Path ([IO.Path]::GetTempPath()) ('ovdb-vc-' + [guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $work | Out-Null
    $exe = Join-Path $work 'vc_redist.x64.exe'
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    Invoke-WebRequest -Uri $url -UseBasicParsing -OutFile $exe -TimeoutSec 180 -MaximumRedirection 5
    $signature = Get-AuthenticodeSignature -LiteralPath $exe
    if ($signature.Status -ne 'Valid' -or $null -eq $signature.SignerCertificate -or
        $signature.SignerCertificate.GetNameInfo([System.Security.Cryptography.X509Certificates.X509NameType]::SimpleName, $false) -ne 'Microsoft Corporation') {
        throw 'The downloaded installer does not have a valid Microsoft Authenticode signature.'
    }
    Log ('Verified Microsoft installer SHA-256: ' + (Get-FileHash -LiteralPath $exe -Algorithm SHA256).Hash)
    $mode = if ($Quiet) { '/quiet' } else { '/passive' }
    $process = Start-Process -FilePath $exe -Verb RunAs -ArgumentList @('/install', $mode, '/norestart') -Wait -PassThru
    Log ("Microsoft installer exit code: " + $process.ExitCode)
    if ($process.ExitCode -in @(1641, 3010)) {
        Log 'A restart is required. Restart Windows and run OptimizeVDB Setup again.'
        exit 3010
    }
    if ($process.ExitCode -notin @(0, 1638)) { throw "Microsoft installer failed: $($process.ExitCode)" }
    if (-not (Test-Runtime $spec.required)) { throw 'The installed runtime is still missing or older than required.' }
    Log 'Compatible Microsoft VC++ runtime verified.'
    exit 0
} catch {
    Log ('VC runtime prerequisite failed: ' + $_.Exception.Message)
    exit 1
} finally {
    if ($null -ne $work -and (Test-Path -LiteralPath $work)) {
        Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
    }
}
