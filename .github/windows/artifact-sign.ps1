# Sign one file in place with Microsoft Artifact Signing, then check it with check-signature.ps1: valid, timestamped and
# a CN listed in signing-policy.json signers.
# windows-sign.yml runs this as NSIS's !uninstfinalize hook. A GitHub action step cannot run in the middle of makensis,
# so the hook calls Invoke-ArtifactSigning from ArtifactSigning 0.1.8, the module azure/artifact-signing-action v2.0.0
# (c7ab2a863ab5f9a846ddb8265964877ef296ee82) installs. Setup.exe itself is signed by that action, not by this script.
# Authentication is the Azure CLI login from azure/login (OIDC). This script has no client secret. The cmdlet's output
# never reaches the log (a failure can echo token details): this prints fixed lines only.
# Needs AZURE_ARTIFACT_SIGNING_ENDPOINT, AZURE_ARTIFACT_SIGNING_ACCOUNT and AZURE_ARTIFACT_SIGNING_CERTIFICATE_PROFILE.
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 3
if ($args.Count -ne 1 -or -not $args[0]) { Write-Error 'usage: artifact-sign.ps1 <file>'; exit 2 }
$path = [IO.Path]::GetFullPath($args[0])
$leaf = Split-Path $path -Leaf
if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { Write-Error "$leaf is missing"; exit 1 }
foreach ($name in 'AZURE_ARTIFACT_SIGNING_ENDPOINT', 'AZURE_ARTIFACT_SIGNING_ACCOUNT', 'AZURE_ARTIFACT_SIGNING_CERTIFICATE_PROFILE') {
    if (-not [Environment]::GetEnvironmentVariable($name)) { Write-Error "missing $name"; exit 1 }
}
# The signing cmdlet picks the file type by extension, and NSIS hands the hook an nst*.tmp: sign a .exe copy, then put it back.
$target = $path
if ([IO.Path]::GetExtension($path) -ne '.exe') {
    $target = Join-Path ([IO.Path]::GetTempPath()) "$([guid]::NewGuid()).exe"
    Copy-Item -LiteralPath $path -Destination $target
}
# A fixture defines Invoke-ArtifactSigning already. Otherwise load the module version the pinned action uses.
if (-not (Get-Command Invoke-ArtifactSigning -ErrorAction SilentlyContinue)) {
    Import-Module ArtifactSigning -RequiredVersion 0.1.8 -ErrorAction Stop
}
$params = @{
    Endpoint                              = $env:AZURE_ARTIFACT_SIGNING_ENDPOINT
    CodeSigningAccountName                = $env:AZURE_ARTIFACT_SIGNING_ACCOUNT
    CertificateProfileName                = $env:AZURE_ARTIFACT_SIGNING_CERTIFICATE_PROFILE
    Files                                 = $target
    FileDigest                            = 'SHA256'
    TimestampRfc3161                      = 'http://timestamp.acs.microsoft.com'
    TimestampDigest                       = 'SHA256'
    ExcludeEnvironmentCredential          = $true
    ExcludeWorkloadIdentityCredential     = $true
    ExcludeManagedIdentityCredential      = $true
    ExcludeSharedTokenCacheCredential     = $true
    ExcludeVisualStudioCredential         = $true
    ExcludeVisualStudioCodeCredential     = $true
    ExcludeAzureCliCredential             = $false
    ExcludeAzurePowerShellCredential      = $true
    ExcludeAzureDeveloperCliCredential    = $true
    ExcludeInteractiveBrowserCredential   = $true
}
$output = @()
try {
    $output = @(Invoke-ArtifactSigning @params *>&1 | ForEach-Object { "$_" })
} catch {
    Write-Error ("Artifact Signing did not sign {0} ({1} output lines withheld from the log)" -f $leaf, $output.Count)
    exit 1
}
Write-Host "Artifact Signing signed $leaf"
& (Join-Path $PSScriptRoot 'check-signature.ps1') $target
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
if ($target -ne $path) { Move-Item -LiteralPath $target -Destination $path -Force }
exit 0
