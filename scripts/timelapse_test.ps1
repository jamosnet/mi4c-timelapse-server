$ErrorActionPreference = 'Stop'

$inputDir = 'F:\capt'
$listFile = Join-Path $inputDir '_ffmpeg_concat.txt'

# 按文件名排序，收集 JPG/JPEG 图片。
$files = @(Get-ChildItem -LiteralPath $inputDir -File |
    Where-Object { $_.Extension -match '^\.(jpg|jpeg)$' } |
    Sort-Object Name)

if ($files.Count -eq 0) {
    throw "目录 $inputDir 中没有 JPG/JPEG 图片。"
}

# 生成 FFmpeg concat 清单，使用 UTF-8 无 BOM。
$lines = foreach ($file in $files) {
    $path = $file.FullName.Replace('\', '/').Replace("'", "'\''")
    "file '$path'"
}
[System.IO.File]::WriteAllLines(
    $listFile,
    [string[]]$lines,
    [System.Text.UTF8Encoding]::new($false)
)

Write-Host "找到 $($files.Count) 张照片。" -ForegroundColor Green
Write-Host "开始生成普通版本……" -ForegroundColor Cyan

# 方案 1：每张照片都保留，统一按 30 FPS 播放。
& ffmpeg -y -f concat -safe 0 -i $listFile `
    -vf 'setpts=N/(30*TB)' -fps_mode cfr -r 30 `
    -c:v libx264 -pix_fmt yuv420p -crf 18 `
    'F:\timelapse_1_normal.mp4'

if ($LASTEXITCODE -ne 0) {
    throw "普通版本合成失败，FFmpeg 退出代码：$LASTEXITCODE"
}

Write-Host "开始生成 mpdecimate 版本……" -ForegroundColor Cyan

# 方案 2：先删除相似帧，再把保留的帧连续按 30 FPS 播放。
& ffmpeg -y -f concat -safe 0 -i $listFile `
    -vf 'mpdecimate,setpts=N/(30*TB)' -fps_mode cfr -r 30 `
    -c:v libx264 -pix_fmt yuv420p -crf 18 `
    'F:\timelapse_2_mpdecimate.mp4'

if ($LASTEXITCODE -ne 0) {
    throw "mpdecimate 版本合成失败，FFmpeg 退出代码：$LASTEXITCODE"
}

Write-Host ''
Write-Host '两个版本均已完成：' -ForegroundColor Green
Write-Host 'F:\timelapse_1_normal.mp4'
Write-Host 'F:\timelapse_2_mpdecimate.mp4'
