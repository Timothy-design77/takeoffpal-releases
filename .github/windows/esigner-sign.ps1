# Sign one file in place with SSL.com eSigner (CodeSignTool, cloud HSM; the OV certificate's key never leaves SSL.com),
# then verify it: valid, timestamped, in EXPECTED_PUBLISHER's name and, when pinned, the approved certificate.
# Used for Setup.exe and as the uninstaller hook, only in steps that receive the four ES_* secrets.
# Needs ES_USERNAME, ES_PASSWORD, ES_CREDENTIAL_ID, ES_TOTP_SECRET, CODESIGNTOOL_DIR and CODESIGNTOOL_JAVA.
# CodeSignTool's only interface takes the credentials as arguments; they stay on this one-use runner. Its output is
# never written to the log, not even on failure (it can echo account details in forms GitHub's masking misses): this
# prints fixed lines only. CodeSignTool can exit 0 after an error, so success also needs its success line, and the
# signature is always verified afterwards.
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 3
if ($args.Count -ne 1 -or -not $args[0]) {
    Write-Error "usage: esigner-sign.ps1 <file>"
    exit 2
}
$path = [IO.Path]::GetFullPath($args[0])
$leaf = Split-Path $path -Leaf
if (-not (Test-Path -LiteralPath $path)) {
    Write-Error "file to sign is missing"
    exit 1
}
foreach ($name in 'ES_USERNAME', 'ES_PASSWORD', 'ES_CREDENTIAL_ID', 'ES_TOTP_SECRET', 'CODESIGNTOOL_DIR', 'CODESIGNTOOL_JAVA') {
    if (-not [Environment]::GetEnvironmentVariable($name)) {
        Write-Error "missing $name"
        exit 1
    }
}
$jar = Join-Path $env:CODESIGNTOOL_DIR 'jar\code_sign_tool-1.3.2.jar'
Push-Location $env:CODESIGNTOOL_DIR  # CodeSignTool reads conf\code_sign_tool.properties from the working folder
try {
    $output = @(& $env:CODESIGNTOOL_JAVA -jar $jar sign "-credential_id=$env:ES_CREDENTIAL_ID" "-username=$env:ES_USERNAME" `
        "-password=$env:ES_PASSWORD" "-totp_secret=$env:ES_TOTP_SECRET" "-input_file_path=$path" -override 2>&1 |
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
$verify = Join-Path $PSScriptRoot '..\sign-windows.ps1'
& $verify verify $path
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
