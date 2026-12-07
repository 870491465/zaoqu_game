param(
    [Parameter(Mandatory = $true)][string]$PrimarySource,
    [Parameter(Mandatory = $true)][string]$SecondarySource,
    [Parameter(Mandatory = $true)][string]$OutputDirectory
)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing

function Get-AlphaBounds {
    param([System.Drawing.Bitmap]$Bitmap)
    $minX = $Bitmap.Width
    $minY = $Bitmap.Height
    $maxX = -1
    $maxY = -1
    for ($y = 0; $y -lt $Bitmap.Height; $y++) {
        for ($x = 0; $x -lt $Bitmap.Width; $x++) {
            if ($Bitmap.GetPixel($x, $y).A -gt 8) {
                if ($x -lt $minX) { $minX = $x }
                if ($y -lt $minY) { $minY = $y }
                if ($x -gt $maxX) { $maxX = $x }
                if ($y -gt $maxY) { $maxY = $y }
            }
        }
    }
    if ($maxX -lt $minX -or $maxY -lt $minY) {
        throw 'Source image has no visible pixels.'
    }
    return [System.Drawing.Rectangle]::new(
        $minX, $minY, $maxX - $minX + 1, $maxY - $minY + 1
    )
}

function Export-CompactButton {
    param(
        [string]$SourcePath,
        [string]$OutputPath,
        [int]$Width,
        [int]$Height
    )
    $source = [System.Drawing.Bitmap]::FromFile($SourcePath)
    try {
        $bounds = Get-AlphaBounds $source
        $canvas = [System.Drawing.Bitmap]::new(
            $Width, $Height, [System.Drawing.Imaging.PixelFormat]::Format32bppArgb
        )
        try {
            $graphics = [System.Drawing.Graphics]::FromImage($canvas)
            try {
                $graphics.Clear([System.Drawing.Color]::Transparent)
                $graphics.CompositingMode = [System.Drawing.Drawing2D.CompositingMode]::SourceCopy
                $graphics.CompositingQuality = [System.Drawing.Drawing2D.CompositingQuality]::HighQuality
                $graphics.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
                $graphics.PixelOffsetMode = [System.Drawing.Drawing2D.PixelOffsetMode]::HighQuality
                $graphics.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::HighQuality

                $marginX = 2
                $marginY = 2
                $visibleWidth = $Width - (2 * $marginX)
                $visibleHeight = $Height - (2 * $marginY)
                $capDestinationWidth = [Math]::Min(
                    [Math]::Floor($visibleHeight * 0.53),
                    [Math]::Floor(($visibleWidth - 4) / 2)
                )
                $centerDestinationWidth = $visibleWidth - (2 * $capDestinationWidth)
                $capSourceWidth = [Math]::Min(
                    [Math]::Floor($bounds.Height * 0.48),
                    [Math]::Floor(($bounds.Width - 16) / 2)
                )
                # Compress the complete original center band. Its first and
                # last pixels remain adjacent to the cap sources, avoiding an
                # artificial color/alpha jump at either nine-slice boundary.
                $centerSourceWidth = $bounds.Width - (2 * $capSourceWidth)
                $centerSourceX = $bounds.X + $capSourceWidth

                $leftSource = [System.Drawing.Rectangle]::new(
                    $bounds.X, $bounds.Y, $capSourceWidth, $bounds.Height
                )
                $centerSource = [System.Drawing.Rectangle]::new(
                    $centerSourceX, $bounds.Y, $centerSourceWidth, $bounds.Height
                )
                $rightSource = [System.Drawing.Rectangle]::new(
                    $bounds.Right - $capSourceWidth, $bounds.Y, $capSourceWidth, $bounds.Height
                )
                $leftDestination = [System.Drawing.Rectangle]::new(
                    $marginX, $marginY, $capDestinationWidth + 1, $visibleHeight
                )
                $centerDestination = [System.Drawing.Rectangle]::new(
                    $marginX + $capDestinationWidth,
                    $marginY,
                    $centerDestinationWidth,
                    $visibleHeight
                )
                $rightDestination = [System.Drawing.Rectangle]::new(
                    $marginX + $capDestinationWidth + $centerDestinationWidth - 1,
                    $marginY,
                    $capDestinationWidth + 1,
                    $visibleHeight
                )

                $unit = [System.Drawing.GraphicsUnit]::Pixel
                $graphics.DrawImage($source, $leftDestination, $leftSource, $unit)
                $graphics.DrawImage($source, $centerDestination, $centerSource, $unit)
                $graphics.DrawImage($source, $rightDestination, $rightSource, $unit)
            }
            finally {
                $graphics.Dispose()
            }
            $canvas.Save($OutputPath, [System.Drawing.Imaging.ImageFormat]::Png)
        }
        finally {
            $canvas.Dispose()
        }
    }
    finally {
        $source.Dispose()
    }
}

New-Item -ItemType Directory -Path $OutputDirectory -Force | Out-Null
Export-CompactButton -SourcePath $PrimarySource `
    -OutputPath (Join-Path $OutputDirectory 'ui_button_primary.png') -Width 100 -Height 73
Export-CompactButton -SourcePath $SecondarySource `
    -OutputPath (Join-Path $OutputDirectory 'ui_button_secondary.png') -Width 92 -Height 54
