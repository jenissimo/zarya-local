# Свой Git Bash для Зари: полный PortableGit 2.98, который умеет работать в песочнице Windows.
# Установленный Git не трогает: всё лежит в одной папке, её можно просто удалить.
#
#   powershell -ExecutionPolicy Bypass -File core\get-git.ps1
param([string]$To = (Join-Path $HOME '.zarya\git'))
$ErrorActionPreference = 'Stop'
$To = [IO.Path]::GetFullPath($To)
[Console]::OutputEncoding = [Text.Encoding]::UTF8

$url = 'https://github.com/git-for-windows/git/releases/download/v2.98.0-rc1.windows.1/PortableGit-2.98.0-rc1-64-bit.7z.exe'
$sum = 'A9E693EC8461528E56E20E0B54512510E3F1D6EC8A8AD776FEEB3E8380742001' # с той же страницы GitHub

if (Test-Path "$To\bin\bash.exe") { Write-Host "Уже на месте: $To"; exit 0 }
if ((Test-Path $To) -and (Get-ChildItem $To -Force | Select-Object -First 1)) { throw "Папка $To не пуста, но bash в ней нет. Посмотри, что там, и укажи другую: -To ПАПКА" }

$file = "$To.$([guid]::NewGuid().ToString('N')).7z.exe"
New-Item -ItemType Directory -Force (Split-Path $To) | Out-Null
function Right { (Test-Path $file) -and ((Get-FileHash $file -Algorithm SHA256).Hash -eq $sum) }
if (-not (Right)) {
    Write-Host 'Качаю 66 МБ с GitHub...'
    & curl.exe -q --proto '=https' --proto-redir '=https' -L --fail --retry 3 --progress-bar -o $file $url
    if ($LASTEXITCODE -ne 0) { throw "Не скачалось, код curl $LASTEXITCODE. Запусти ещё раз." }
    if (-not (Right)) { throw "Контрольная сумма не совпала, распаковывать не буду. Удали $file и запусти ещё раз." }
}
Write-Host 'Сумма совпала, распаковываю...'
# The archive unpacks itself and does not wait for the window it was started from.
$unpack = Start-Process $file -ArgumentList "-o`"$To`"", '-y' -WindowStyle Hidden -PassThru -Wait
if (-not (Test-Path "$To\bin\bash.exe")) { throw "Распаковка не удалась, код $($unpack.ExitCode)" }
Remove-Item -LiteralPath $file
Write-Host "Готово: $To"
& "$To\bin\bash.exe" -c 'echo bash $BASH_VERSION; git --version'
