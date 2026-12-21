$ErrorActionPreference = 'Stop'

function Read-PrivateValue([string] $Prompt) {
    $secureValue = Read-Host $Prompt -AsSecureString
    $buffer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secureValue)
    try {
        return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($buffer)
    } finally {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($buffer)
        $secureValue.Dispose()
    }
}

$envPath = Join-Path $PSScriptRoot '.env'
if (Test-Path -LiteralPath $envPath) {
    Write-Host '.env already exists. Leaving it unchanged.'
    exit 0
}
$apiIdValue = Read-PrivateValue 'Telegram API ID (hidden)'
$apiHashValue = Read-PrivateValue 'Telegram API Hash (hidden)'
if ($apiIdValue -notmatch '^[1-9][0-9]*$' -or $apiHashValue -notmatch '^[a-fA-F0-9]{32}$') {
    throw 'Invalid API credential format. Nothing was saved.'
}
try {
    $content = "TELEGRAM_API_ID=$apiIdValue`nTELEGRAM_API_HASH=$apiHashValue`n"
    [IO.File]::WriteAllText($envPath, $content, [Text.UTF8Encoding]::new($false))
} finally {
    $apiIdValue = $null
    $apiHashValue = $null
    $content = $null
}
Write-Host 'Saved credentials locally to .env. Do not share that file or the .sessions folder.'
