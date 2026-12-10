# Sign one file in place with SSL.com eSigner (CodeSignTool, cloud HSM; the OV certificate's key never leaves SSL.com),
# then check it with check-signature.ps1: valid, timestamped and in signing-policy.json's signer's name.
# windows-sign.yml runs it on Setup.exe and, as NSIS's !uninstfinalize hook, on the uninstaller.
# Needs ES_USERNAME, ES_PASSWORD, ES_CREDENTIAL_ID, ES_TOTP_SECRET, CODESIGNTOOL_DIR and CODESIGNTOOL_JAVA.
# CodeSignTool takes the credentials only as arguments; they stay on this one-use runner. Its output never reaches the
# log, not even on failure (it can echo account details in forms GitHub's masking misses): this prints fixed lines only.
# CodeSignTool can exit 0 after an error, so success also needs its success line, and the signature is always checked.
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 3
if ($args.Count -ne 1 -or -not $args[0]) { Write-Error 'usage: esigner-sign.ps1 <file>'; exit 2 }
$path = [IO.Path]::GetFullPath($args[0])
$leaf = Split-Path $path -Leaf
if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { Write-Error "$leaf is missing"; exit 1 }
foreach ($name in 'ES_USERNAME', 'ES_PASSWORD', 'ES_CREDENTIAL_ID', 'ES_TOTP_SECRET', 'CODESIGNTOOL_DIR', 'CODESIGNTOOL_JAVA') {
    if (-not [Environment]::GetEnvironmentVariable($name)) { Write-Error "missing $name"; exit 1 }
}
# CodeSignTool picks the file type by extension, and NSIS hands the hook an nst*.tmp: sign a .exe copy, then put it back.
$target = $path
if ([IO.Path]::GetExtension($path) -ne '.exe') {
    $target = Join-Path ([IO.Path]::GetTempPath()) "$([guid]::NewGuid()).exe"
    Copy-Item -LiteralPath $path -Destination $target
}
$jar = Join-Path $env:CODESIGNTOOL_DIR 'jar/code_sign_tool-1.3.2.jar'
Push-Location $env:CODESIGNTOOL_DIR  # CodeSignTool reads conf/code_sign_tool.properties from the working folder
try {
    $output = @(& $env:CODESIGNTOOL_JAVA -jar $jar sign "-credential_id=$env:ES_CREDENTIAL_ID" "-username=$env:ES_USERNAME" `
        "-password=$env:ES_PASSWORD" "-totp_secret=$env:ES_TOTP_SECRET" "-input_file_path=$target" -override 2>&1 |
        ForEach-Object { "$_" })
    $code = $LASTEXITCODE
} finally {
    Pop-Location
}
$succeeded = $output | Where-Object { $_ -match '^\s*Code signed successfully' }
$errored = $output | Where-Object { $_ -match '(?i)\berror\b|exception' }
if ($code -ne 0 -or -not $succeeded -or $errored) {
    Write-Error ("eSigner did not sign {0} (exit {1}, {2} output lines withheld from the log)" -f $leaf, $code, $output.Count)
    exit 1
}
Write-Host "eSigner signed $leaf"
& (Join-Path $PSScriptRoot 'check-signature.ps1') $target
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
if ($target -ne $path) { Move-Item -LiteralPath $target -Destination $path -Force }
exit 0
