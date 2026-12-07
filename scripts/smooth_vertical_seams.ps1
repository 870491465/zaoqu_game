param(
    [Parameter(Mandatory = $true)][string]$SourcePath,
    [Parameter(Mandatory = $true)][string]$OutputPath,
    [Parameter(Mandatory = $true)][int[]]$Seams,
    [int]$Radius = 4
)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing

$source = [System.Drawing.Bitmap]::FromFile($SourcePath)
try {
    $canvas = [System.Drawing.Bitmap]::new($source)
    try {
        foreach ($seam in $Seams) {
            $left = $seam - $Radius
            $right = $seam + $Radius
            if ($left -lt 0 -or $right -ge $canvas.Width) {
                throw "Seam $seam with radius $Radius is outside the image."
            }
            for ($y = 0; $y -lt $canvas.Height; $y++) {
                $leftColor = $canvas.GetPixel($left, $y)
                $rightColor = $canvas.GetPixel($right, $y)
                for ($x = $left + 1; $x -lt $right; $x++) {
                    $amount = ($x - $left) / ($right - $left)
                    $a = [Math]::Round($leftColor.A + (($rightColor.A - $leftColor.A) * $amount))
                    $r = [Math]::Round($leftColor.R + (($rightColor.R - $leftColor.R) * $amount))
                    $g = [Math]::Round($leftColor.G + (($rightColor.G - $leftColor.G) * $amount))
                    $b = [Math]::Round($leftColor.B + (($rightColor.B - $leftColor.B) * $amount))
                    $canvas.SetPixel($x, $y, [System.Drawing.Color]::FromArgb($a, $r, $g, $b))
                }
            }
        }
        $parent = Split-Path -Parent $OutputPath
        if ($parent) { New-Item -ItemType Directory -Path $parent -Force | Out-Null }
        $canvas.Save($OutputPath, [System.Drawing.Imaging.ImageFormat]::Png)
    }
    finally {
        $canvas.Dispose()
    }
}
finally {
    $source.Dispose()
}
