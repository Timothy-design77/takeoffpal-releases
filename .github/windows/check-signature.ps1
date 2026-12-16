# Each file given must carry a valid Authenticode signature (Get-AuthenticodeSignature Valid), with a timestamp, from a
# certificate whose CN is exactly one of signing-policy.json's signers (Timothy Dunkin JR now, TakeoffPal LLC when that
# certificate exists). Any other CN is refused, including one that only starts with an allowed name. When signers is
# absent, the single signer string is the allow-list (Mac keeps using signer on its own). It reads no secret.
# Used by windows-sign.yml after each signature and by Ship's Windows gate.
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 3
if ($args.Count -lt 1) { Write-Error 'usage: check-signature.ps1 <file>...'; exit 2 }

# ConvertFrom-Json unwraps a one-element array, which would turn a single allowed name into a string and then into
# characters if it were enumerated the wrong way. System.Text.Json keeps one name as a one-element array.
$json = Get-Content -Raw -LiteralPath "$PSScriptRoot/../signing-policy.json"
$doc = [Text.Json.JsonDocument]::Parse($json)
try {
    $signers = [Collections.Generic.List[string]]::new()
    $sawSigners = $false
    foreach ($property in $doc.RootElement.EnumerateObject()) {
        if ($property.Name -cne 'signers') { continue }
        $sawSigners = $true
        if ($property.Value.ValueKind -ne [Text.Json.JsonValueKind]::Array) {
            Write-Error 'signing-policy.json signers must be an array of names'
            exit 1
        }
        foreach ($item in $property.Value.EnumerateArray()) {
            if ($item.ValueKind -ne [Text.Json.JsonValueKind]::String) {
                Write-Error 'signing-policy.json signers must be strings'
                exit 1
            }
            $signers.Add($item.GetString())
        }
    }
    if (-not $sawSigners) {
        $fallback = $false
        foreach ($property in $doc.RootElement.EnumerateObject()) {
            if ($property.Name -cne 'signer') { continue }
            if ($property.Value.ValueKind -ne [Text.Json.JsonValueKind]::String) {
                Write-Error 'signing-policy.json signer must be one name'
                exit 1
            }
            $signers.Add($property.Value.GetString())
            $fallback = $true
        }
        if (-not $fallback) { Write-Error 'signing-policy.json has no usable signer'; exit 1 }
    }
} finally {
    $doc.Dispose()
}
if ($signers.Count -lt 1) { Write-Error 'signing-policy.json has no usable signer'; exit 1 }
foreach ($name in $signers) {
    if ([string]::IsNullOrEmpty($name) -or $name -cne $name.Trim()) {
        Write-Error 'signing-policy.json has an empty or padded signer name'
        exit 1
    }
}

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
    $allowed = $false
    if ($cn.Count -eq 1) {
        foreach ($name in $signers) { if ($cn[0] -ceq $name) { $allowed = $true } }
    }
    if (-not $allowed) {
        Write-Error "$leaf is signed by CN '$($cn -join "', '")', not one of: '$($signers -join "', '")'"
        exit 1
    }
    Write-Host "OK $leaf, signed by $subject, issued by $($sig.SignerCertificate.Issuer), timestamped"
}
exit 0
