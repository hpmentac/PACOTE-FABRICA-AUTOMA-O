# =============================================================================
#  FABRICA - LISTAR MODELOS DE IMAGEM DO DP DESKTOP
#
#  Nao rode direto: clique 2x em  LISTAR-MODELOS.bat  (com o DP Desktop ABERTO).
#
#  Pergunta ao DP quais SLUGS de modelo de imagem ele aceita AGORA e imprime a
#  lista. O slug e o que vai no channels/<canal>.json, campo  image_model_dp.
#
#  Como funciona: manda 1 job com um modelo PROPOSITALMENTE invalido; o DP
#  responde com a lista dos validos SEM gerar nada (custo zero, nao gasta credito).
#  Ele NAO muda nada.
# =============================================================================

$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path

# 1. DP aberto?
$aberto = $false
try { $t = New-Object System.Net.Sockets.TcpClient; $t.Connect("127.0.0.1", 7812); $aberto = $t.Connected; $t.Close() } catch { $aberto = $false }
if (-not $aberto) {
    Write-Host "O DP Desktop NAO esta aberto (porta 7812). Abra ele e rode de novo." -ForegroundColor Yellow
    Read-Host "ENTER para fechar"; exit
}

# 2. chave do .env
$chave = ""
$envFile = Join-Path $root ".env"
if (Test-Path $envFile) {
    $l = Select-String -Path $envFile -Pattern '^DARKPLANNER_DESKTOP_API_KEY=(.+)$' | Select-Object -First 1
    if ($l) { $chave = $l.Matches[0].Groups[1].Value.Trim() }
}
if (-not $chave) { Write-Host "DARKPLANNER_DESKTOP_API_KEY vazia no .env." -ForegroundColor Yellow; Read-Host "ENTER"; exit }
$H = @{ "X-API-Key" = $chave }

# 3. acha um projeto ativo (pra ter onde submeter o job-sonda)
try {
    $projs = Invoke-RestMethod -Uri "http://127.0.0.1:7812/api/projects" -Headers $H -TimeoutSec 10 -ErrorAction Stop
} catch {
    Write-Host "Nao consegui falar com o DP (a chave foi aceita?). Rode o INSTALAR.bat com o DP aberto." -ForegroundColor Yellow
    Read-Host "ENTER"; exit
}
$proj = $projs | Where-Object { $_.status -eq "active" } | Select-Object -First 1
if (-not $proj) { $proj = $projs | Select-Object -First 1 }
if (-not $proj) {
    Write-Host "O DP nao tem nenhum projeto ainda. Rode UM video pela Fabrica primeiro, depois volte aqui." -ForegroundColor Yellow
    Read-Host "ENTER"; exit
}

# 4. job-sonda com modelo invalido -> o DP responde com a lista dos validos
$body = @{
    type       = "image"
    params     = @{ prompt = "probe"; model = "__sonda_invalida__"; aspect_ratio = "16:9"; outputs = 1 }
    account_id = $proj.account_id
} | ConvertTo-Json -Depth 5

$lista = $null
try {
    Invoke-RestMethod -Uri "http://127.0.0.1:7812/api/projects/$($proj.id)/jobs" -Method Post -Headers $H `
        -ContentType "application/json" -Body $body -TimeoutSec 10 -ErrorAction Stop | Out-Null
    Write-Host "O DP aceitou um modelo invalido (?!). Nao consegui extrair a lista." -ForegroundColor Yellow
} catch {
    # PS 5.1 descarta o corpo do erro no Invoke-RestMethod, mas guarda em ErrorDetails.Message
    $msg = $_.ErrorDetails.Message
    if (-not $msg) { try { $msg = (New-Object System.IO.StreamReader($_.Exception.Response.GetResponseStream())).ReadToEnd() } catch { $msg = "$_" } }
    $m = [regex]::Match("$msg", "[Vv].lidos?:\s*([^""'}\]]+)")
    if ($m.Success) { $lista = $m.Groups[1].Value.Trim() }
    elseif ($msg) { $lista = $null; $raw = $msg }
}

Write-Host ""
Write-Host "== MODELOS DE IMAGEM QUE O DP ACEITA AGORA" -ForegroundColor Cyan
if ($lista) {
    foreach ($s in ($lista -split '\s*\|\s*')) { Write-Host "   $($s.Trim())" -ForegroundColor Green }
    Write-Host ""
    Write-Host "Use um desses no channels/<canal>.json, campo:  image_model_dp"
} else {
    Write-Host "   Nao consegui separar a lista. Resposta crua do DP:"
    Write-Host "   $raw"
}
Write-Host ""
Read-Host "ENTER para fechar"
