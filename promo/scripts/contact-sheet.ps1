$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing
$output = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '../../output'))
function Save-Sheet($frames, $columns, $cellWidth, $name) {
  $cellHeight = [int]($cellWidth * 9 / 16)
  $rows = [int][Math]::Ceiling($frames.Count / $columns)
  $bitmap = New-Object Drawing.Bitmap ($columns * $cellWidth), ($rows * $cellHeight)
  $graphics = [Drawing.Graphics]::FromImage($bitmap)
  $graphics.Clear([Drawing.Color]::Black)
  try {
    for ($i = 0; $i -lt $frames.Count; $i++) {
      $image = [Drawing.Image]::FromFile((Join-Path $output ('qa/mp4-' + $frames[$i] + '.png')))
      try { $graphics.DrawImage($image, [int](($i % $columns) * $cellWidth), [int]([Math]::Floor($i / $columns) * $cellHeight), $cellWidth, $cellHeight) }
      finally { $image.Dispose() }
    }
    $bitmap.Save((Join-Path $output $name),[Drawing.Imaging.ImageFormat]::Png)
  } finally { $graphics.Dispose(); $bitmap.Dispose() }
}
Save-Sheet @(120,570,940,1330,1620,1750) 2 960 'storyboard-final.png'
Save-Sheet @(270,290,300,310,330,630,650,660,670,690,990,1010,1020,1030,1050,1350,1370,1380,1390,1410,1650,1670,1680,1690,1710) 5 384 'qa/transitions.png'
