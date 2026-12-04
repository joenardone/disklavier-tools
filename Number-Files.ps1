# Sequentially number files in a directory (01, 02, 03, etc.)
# Run this in the directory containing files to number

Write-Host "=== PREVIEW MODE ===" -ForegroundColor Cyan
Write-Host "Working directory: $(Get-Location)" -ForegroundColor Gray
Write-Host ""

# Get all MIDI files, sorted by name
$files = Get-ChildItem -File -Filter "*.mid" | Sort-Object Name

if ($files.Count -eq 0) {
    Write-Host "No MIDI files found in directory." -ForegroundColor Yellow
    Write-Host ""
    Write-Host "Press any key to exit..."
    $null = $Host.UI.RawUI.ReadKey("NoEcho,IncludeKeyDown")
    exit
}

Write-Host "Found $($files.Count) file(s)." -ForegroundColor Cyan
Write-Host ""

# Determine padding based on file count
$padding = if ($files.Count -gt 99) { 3 } else { 2 }
$paddingFormat = "D$padding"

Write-Host "Using $padding-digit numbering." -ForegroundColor Gray
Write-Host ""

$filesToRename = @()
$trackNum = 1

foreach ($file in $files) {
    $extension = $file.Extension.ToLower()
    $newName = "{0:$paddingFormat} - {1}{2}" -f $trackNum, $file.BaseName, $extension
    
    if ($newName -ne $file.Name) {
        Write-Host "$($file.Name)" -ForegroundColor Yellow
        Write-Host "  -> $newName" -ForegroundColor Green
        Write-Host ""
        
        $filesToRename += @{
            OldPath = $file.FullName
            NewName = $newName
        }
    }
    
    $trackNum++
}

if ($filesToRename.Count -eq 0) {
    Write-Host "No files need renaming." -ForegroundColor Green
    Write-Host ""
    Write-Host "Press any key to exit..."
    $null = $Host.UI.RawUI.ReadKey("NoEcho,IncludeKeyDown")
    exit
}

Write-Host ""
Write-Host "Will rename $($filesToRename.Count) file(s)." -ForegroundColor Cyan
Write-Host ""
Write-Host "Do you want to rename these files? (Y/N): " -NoNewline -ForegroundColor Yellow
$response = Read-Host

if ($response -eq 'Y' -or $response -eq 'y') {
    Write-Host ""
    Write-Host "Renaming files..." -ForegroundColor Cyan
    
    $successCount = 0
    $errorCount = 0
    
    foreach ($file in $filesToRename) {
        try {
            Rename-Item -LiteralPath $file.OldPath -NewName $file.NewName -ErrorAction Stop
            $successCount++
        } catch {
            Write-Host "ERROR: Failed to rename $(Split-Path $file.OldPath -Leaf)" -ForegroundColor Red
            Write-Host "  Reason: $($_.Exception.Message)" -ForegroundColor Red
            $errorCount++
        }
    }
    
    Write-Host ""
    Write-Host "Complete! Renamed $successCount file(s)." -ForegroundColor Green
    if ($errorCount -gt 0) {
        Write-Host "Failed: $errorCount file(s)." -ForegroundColor Red
    }
} else {
    Write-Host ""
    Write-Host "Cancelled. No files were renamed." -ForegroundColor Yellow
}

Write-Host ""
Write-Host "Press any key to exit..."
$null = $Host.UI.RawUI.ReadKey("NoEcho,IncludeKeyDown")
