param(
    [Parameter(Mandatory = $true)][string[]]$Paths,
    [Parameter(Mandatory = $true)][string]$AssetId,
    [Parameter(Mandatory = $true)][int]$Left,
    [Parameter(Mandatory = $true)][int]$Right,
    [Parameter(Mandatory = $true)][int]$Top,
    [Parameter(Mandatory = $true)][int]$Bottom
)

$ErrorActionPreference = 'Stop'
$encoding = [System.Text.UTF8Encoding]::new($false)

foreach ($path in $Paths) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
        throw "Contract file does not exist: $path"
    }
    $document = Get-Content -LiteralPath $path -Raw -Encoding UTF8 | ConvertFrom-Json
    $entries = @()
    if ($document.assets) { $entries += @($document.assets) }
    if ($document.decisions) { $entries += @($document.decisions) }
    $matches = @($entries | Where-Object {
        $_.id -eq $AssetId -or $_.assetId -eq $AssetId
    })
    if ($matches.Count -ne 1) {
        throw "Expected exactly one $AssetId entry in $path; found $($matches.Count)."
    }
    $entry = $matches[0]
    if (-not $entry.nineSlice) {
        throw "$AssetId is not a nine-slice entry in $path."
    }
    $entry.nineSlice.left = $Left
    $entry.nineSlice.right = $Right
    $entry.nineSlice.top = $Top
    $entry.nineSlice.bottom = $Bottom
    $json = $document | ConvertTo-Json -Depth 100
    [System.IO.File]::WriteAllText((Resolve-Path -LiteralPath $path), $json + "`n", $encoding)
}
