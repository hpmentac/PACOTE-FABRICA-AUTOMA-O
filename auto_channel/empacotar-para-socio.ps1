# =============================================================================
#  Gera o PACOTE-FABRICA-auto_channel.zip pro socio.
#
#  Rode NA MAQUINA DO DONO (ela tem o .env com as chaves):
#      powershell -ExecutionPolicy Bypass -File empacotar-para-socio.ps1
#
#  O pacote leva o codigo versionado + o .env preenchido. NAO leva os cookies do
#  Google (storage*.json), o bridge-config (e por maquina) nem os backups do DP.
#
#  ATENCAO: o zip CONTEM AS CHAVES. So mande pro socio, nunca publique.
# =============================================================================

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$out = "D:\Canais\PACOTE-FABRICA-auto_channel.zip"
$stage = Join-Path $env:TEMP "pacote-fabrica"

# 1. so o que esta versionado (git archive nao leva .env, cookies, runs/, node_modules)
if (Test-Path $stage) { Remove-Item $stage -Recurse -Force }
New-Item -ItemType Directory -Force -Path $stage | Out-Null
$tar = Join-Path $env:TEMP "pacote-fabrica.tar"
Push-Location $root
# via ARQUIVO, nunca pipe: o PowerShell trata o pipe como texto e corrompe o tar
git archive --format=tar --prefix=auto_channel/ -o $tar HEAD
Pop-Location
if (-not (Test-Path $tar)) { throw "git archive falhou (o repo esta em $root?)" }
tar -xf $tar -C $stage
Remove-Item $tar -Force
$pasta = Join-Path $stage "auto_channel"
if (-not (Test-Path $pasta)) { throw "extracao do git archive falhou" }

# 2. poda o que esta versionado mas nao serve pro socio (45 MB de backup do DP)
foreach ($lixo in @("_dp_backup", "_diagnostico", "_e2e_logs", ".gitignore")) {
    $p = Join-Path $pasta $lixo
    if (Test-Path $p) { Remove-Item $p -Recurse -Force }
}
Get-ChildItem $pasta -Recurse -File -Include "*.bak", "_smoke_*" -Force |
    ForEach-Object { Remove-Item $_.FullName -Force }

# 3. as chaves (o que faz o pacote ser "extrair e usar")
$envOrigem = Join-Path $root ".env"
if (-not (Test-Path $envOrigem)) { throw "Nao achei o .env em $root. O pacote ficaria sem as chaves." }
Copy-Item $envOrigem (Join-Path $pasta ".env") -Force

# 4. zip com barra NORMAL nas entradas (o Compress-Archive do Windows grava barra
#    invertida, que nao e ZIP padrao e quebra em alguns extratores)
Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem
if (Test-Path $out) { Remove-Item $out -Force }
New-Item -ItemType Directory -Force -Path (Split-Path $out) | Out-Null
$zip = [System.IO.Compression.ZipFile]::Open($out, 'Create')
$base = (Resolve-Path $pasta).Path
$n = 0
foreach ($f in Get-ChildItem -Path $pasta -Recurse -File -Force) {
    $rel = $f.FullName.Substring($base.Length).TrimStart('\')
    $entrada = "auto_channel/" + ($rel -replace '\\', '/')
    [System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile(
        $zip, $f.FullName, $entrada, [System.IO.Compression.CompressionLevel]::Optimal) | Out-Null
    $n++
}
$zip.Dispose()
Remove-Item $stage -Recurse -Force

Write-Host ""
Write-Host "PACOTE PRONTO: $out" -ForegroundColor Green
Write-Host ("  $n arquivos, {0:N1} MB" -f ((Get-Item $out).Length / 1MB))
Write-Host "  CONTEM AS CHAVES - mande so pro socio." -ForegroundColor Yellow
