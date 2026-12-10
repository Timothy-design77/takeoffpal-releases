# Each file given must carry a valid Authenticode signature (Get-AuthenticodeSignature Valid and signtool verify /pa),
# with a timestamp, from a certificate whose CN is exactly signing-policy.json's signer (TakeoffPal LLC), so a personal
# or anyone else's valid certificate is refused. Used by windows-sign.yml after each signature and by Ship's Windows gate.
# It reads no secret.
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 3
if ($args.Count -lt 1) { Write-Error 'usage: check-signature.ps1 <file>...'; exit 2 }
$signer = (Get-Content -Raw -LiteralPath "$PSScriptRoot/../signing-policy.json" | ConvertFrom-Json).signer
if (-not $signer -or $signer -ne $signer.Trim()) { Write-Error 'signing-policy.json has no usable signer'; exit 1 }
$signtool = Get-Command signtool -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty Source
if (-not $signtool) {
    $signtool = Get-ChildItem "${env:ProgramFiles(x86)}\Windows Kits\10\bin\*\x64\signtool.exe" -ErrorAction SilentlyContinue |
        Sort-Object FullName -Descending | Select-Object -First 1 -ExpandProperty FullName
}
if (-not $signtool) { Write-Error 'signtool.exe not found'; exit 1 }

foreach ($path in $args) {
    $leaf = Split-Path $path -Leaf
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { Write-Error "$leaf is missing"; exit 1 }
    $sig = Get-AuthenticodeSignature -LiteralPath $path
    if ($sig.Status -ne 'Valid') { Write-Error "$leaf Authenticode status is $($sig.Status), not Valid"; exit 1 }
    if (-not $sig.TimeStamperCertificate) { Write-Error "$leaf is signed but not timestamped"; exit 1 }
    # The decoded CN attribute (OID 2.5.4.3), exactly one, never text matched in the rendered subject.
    $subject = $sig.SignerCertificate.Subject
    $rdns = @($sig.SignerCertificate.SubjectName.EnumerateRelativeDistinguishedNames())
    if ($rdns | Where-Object HasMultipleElements) { Write-Error "$leaf has a multi-valued subject name"; exit 1 }
    $cn = @($rdns | Where-Object { $_.GetSingleElementType().Value -eq '2.5.4.3' } | ForEach-Object { $_.GetSingleElementValue() })
    if ($cn.Count -ne 1 -or $cn[0] -cne $signer) { Write-Error "$leaf is signed by CN '$($cn -join "', '")', not '$signer'"; exit 1 }
    & $signtool verify /pa /tw /v $path
    if ($LASTEXITCODE -ne 0) { Write-Error "signtool verify /pa /tw failed for $leaf"; exit 1 }
    Write-Host "OK $leaf, signed by $subject, issued by $($sig.SignerCertificate.Issuer), timestamped"
}
exit 0
