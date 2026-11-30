# =============================================================================
#  FABRICA DE VIDEOS (auto_channel) - INSTALADOR AUTOMATICO
#
#  Nao rode este arquivo direto: clique 2x em  INSTALAR.bat
#
#  Ele faz TUDO sozinho:
#    1. instala o Python (se faltar)          5. configura a ponte com o Syntax
#    2. instala as bibliotecas                6. cadastra a automacao NO SYNTAX
#    3. instala o Node + Remotion             7. confere o DP Desktop
#    4. instala o FFmpeg
#
#  As chaves ja vem preenchidas no .env do pacote. Nao precisa digitar nada.
# =============================================================================

$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$falta = @()

function Passo($n, $t) { Write-Host ""; Write-Host "[$n/7] $t" -ForegroundColor Cyan }
function OK($m)        { Write-Host "      OK   $m" -ForegroundColor Green }
function Aviso($m)     { Write-Host "      !    $m" -ForegroundColor Yellow }

Clear-Host
Write-Host "==================================================" -ForegroundColor White
Write-Host "   FABRICA DE VIDEOS - INSTALADOR" -ForegroundColor White
Write-Host "==================================================" -ForegroundColor White
Write-Host "   Pasta: $root"
Write-Host "   Pode levar de 5 a 15 minutos. Pode deixar rodando."

# ---------------------------------------------------------------- utilitarios
function AtualizarPath {
    $m = [System.Environment]::GetEnvironmentVariable("Path", "Machine")
    $u = [System.Environment]::GetEnvironmentVariable("Path", "User")
    $env:Path = "$m;$u"
}

function TemWinget { return [bool](Get-Command winget -ErrorAction SilentlyContinue) }

function InstalarComWinget($id, $nome) {
    if (-not (TemWinget)) { return $false }
    Write-Host "      instalando $nome ... (pode demorar alguns minutos)"
    winget install -e --id $id --silent --accept-package-agreements --accept-source-agreements 2>$null | Out-Null
    AtualizarPath
    return $true
}

function AcharPython {
    # 1) lancadores/PATH  2) instalacoes tipicas do winget/python.org
    foreach ($c in @(@("py", "-3.11"), @("py", "-3.10"), @("py", "-3"), @("python", ""))) {
        $exe = $c[0]; $arg = $c[1]
        if (-not (Get-Command $exe -ErrorAction SilentlyContinue)) { continue }
        try {
            if ($arg) { $v = & $exe $arg -c "import sys;print('%d.%d'%sys.version_info[:2])" 2>$null }
            else      { $v = & $exe      -c "import sys;print('%d.%d'%sys.version_info[:2])" 2>$null }
            if (-not $v) { continue }
            $maj, $min = "$v".Trim().Split(".")
            if ([int]$maj -ne 3 -or [int]$min -lt 10) { continue }
            if ($arg) { $full = & $exe $arg -c "import sys;print(sys.executable)" 2>$null }
            else      { $full = & $exe      -c "import sys;print(sys.executable)" 2>$null }
            if ($full) { return "$full".Trim() }
        } catch { }
    }
    foreach ($p in @("$env:LOCALAPPDATA\Programs\Python\Python313\python.exe",
                     "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe",
                     "$env:LOCALAPPDATA\Programs\Python\Python311\python.exe",
                     "$env:LOCALAPPDATA\Programs\Python\Python310\python.exe")) {
        if (Test-Path $p) { return $p }
    }
    return $null
}

# ------------------------------------------------------- 0. Syntax fechado?
$syntax = Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.ProcessName -like "*Syntax*" }
if ($syntax) {
    Write-Host ""
    Aviso "O Syntax Desktop esta ABERTO. Feche ele agora (ele precisa estar fechado"
    Aviso "para eu cadastrar a automacao)."
    Read-Host "      Depois de fechar, pressione ENTER"
}

# ---------------------------------------------------------------- 1. Python
Passo 1 "Python"
$python = AcharPython
if (-not $python) {
    if (InstalarComWinget "Python.Python.3.11" "Python 3.11") { $python = AcharPython }
}
if ($python) { OK "Python: $python" }
else {
    Aviso "nao consegui instalar o Python sozinho"
    $falta += "Instale o Python 3.11 (https://www.python.org/downloads/) MARCANDO a caixinha 'Add python.exe to PATH' na primeira tela, e rode o INSTALAR.bat de novo."
}

# ------------------------------------------------------- 2. bibliotecas Python
Passo 2 "Bibliotecas do Python"
if ($python) {
    & $python -m pip install --upgrade pip --disable-pip-version-check -q 2>$null | Out-Null
    & $python -m pip install --disable-pip-version-check -q -r (Join-Path $root "requirements.txt")
    & $python -c "import requests, json_repair" 2>$null
    if ($LASTEXITCODE -eq 0) { OK "instaladas" }
    else {
        Aviso "falhou"
        $falta += "Abrir o Prompt de Comando e rodar:  `"$python`" -m pip install -r `"$root\requirements.txt`""
    }
} else { Aviso "pulado (sem Python)" }

# ------------------------------------------------------------ 3. Node/Remotion
Passo 3 "Node.js + Remotion (as animacoes)"
if (-not (Get-Command node -ErrorAction SilentlyContinue)) {
    InstalarComWinget "OpenJS.NodeJS.LTS" "Node.js" | Out-Null
}
$remotion = Join-Path $root "remotion"
if (-not (Get-Command node -ErrorAction SilentlyContinue)) {
    Aviso "Node.js nao instalado"
    $falta += "Instale o Node.js LTS (https://nodejs.org) e rode o INSTALAR.bat de novo."
} elseif (Test-Path (Join-Path $remotion "node_modules")) {
    OK "ja instalado"
} else {
    Write-Host "      instalando o Remotion ... (demora alguns minutos)"
    Push-Location $remotion
    & npm install --silent --no-audit --no-fund 2>$null | Out-Null
    Pop-Location
    if (Test-Path (Join-Path $remotion "node_modules")) { OK "Remotion instalado" }
    else {
        Aviso "npm install falhou"
        $falta += "Abrir o Prompt de Comando e rodar:  cd /d `"$remotion`"  e depois  npm install"
    }
}

# ---------------------------------------------------------------- 4. FFmpeg
Passo 4 "FFmpeg (monta o video)"
$ff = Get-Command ffmpeg -ErrorAction SilentlyContinue
if (-not $ff -and -not (Test-Path "C:\ffmpeg\bin\ffmpeg.exe")) {
    InstalarComWinget "Gyan.FFmpeg" "FFmpeg" | Out-Null
    $ff = Get-Command ffmpeg -ErrorAction SilentlyContinue
}
if ($ff)                                        { OK "FFmpeg: $($ff.Source)" }
elseif (Test-Path "C:\ffmpeg\bin\ffmpeg.exe")   { OK "FFmpeg: C:\ffmpeg\bin" }
else {
    Aviso "FFmpeg nao encontrado"
    $falta += "Baixe o FFmpeg em https://www.gyan.dev/ffmpeg/builds/ (o 'release full'), extraia em C:\ffmpeg (tem que existir C:\ffmpeg\bin\ffmpeg.exe) e rode o INSTALAR.bat de novo."
}

# ------------------------------------------------------- 5. ponte com o Syntax
Passo 5 "Ponte com o Syntax"
if ($python) {
    $pyJson = $python -replace '\\', '/'
    $conteudo = @"
{
  "host": "127.0.0.1",
  "port": 5582,
  "python": "$pyJson",
  "manageWorker": true,
  "workerId": "w1",
  "_channelMap_note": "VAZIO de proposito: a bridge auto-descobre os canais lendo channels/*.json (casa pelo NOME ou slug). Canal sem config = erro claro.",
  "channelMap": {},
  "_extraArgs_note": "NUNCA coloque --title aqui: no fluxo Syntax a bridge manda --script-file (roteiro pronto). Um --title faria o run.py RE-GERAR o roteiro e ignorar o texto do Syntax.",
  "extraArgs": []
}
"@
    $bcfg = Join-Path $root "bridge\bridge-config.json"
    [System.IO.File]::WriteAllText($bcfg, $conteudo, (New-Object System.Text.UTF8Encoding($false)))
    OK "configurada (porta 5582)"
} else { Aviso "pulada (sem Python)" }

# --------------------------------------------- 6. cadastrar a automacao no Syntax
Passo 6 "Cadastrar a automacao no Syntax"
$cfgPath = Join-Path $env:APPDATA "Syntax Desktop\settings.json"
try {
    if (Test-Path $cfgPath) {
        $cfg = Get-Content $cfgPath -Raw | ConvertFrom-Json
    } else {
        New-Item -ItemType Directory -Force -Path (Split-Path $cfgPath) | Out-Null
        $cfg = [pscustomobject]@{
            realityPath = ""; automations = @(); activeAutomationId = $null
            autoStartAutomation = $true; notifyOnCriticalError = $true; startWithWindows = $false
        }
    }
    if (-not ($cfg.PSObject.Properties.Name -contains "automations") -or $null -eq $cfg.automations) {
        $cfg | Add-Member -NotePropertyName automations -NotePropertyValue @() -Force
    }
    $lista = @($cfg.automations)
    $jaTem = $lista | Where-Object { $_.port -eq 5582 -or $_.folder -eq $root } | Select-Object -First 1
    if ($jaTem) {
        $jaTem.folder = $root
        $jaTem.port = 5582
        $jaTem.entry = "src/webhook-server.js"
        OK "automacao ja existia - caminho atualizado"
    } else {
        $nova = [pscustomobject]@{
            id        = "auto-fabrica-" + ([guid]::NewGuid().ToString('N').Substring(0, 8))
            name      = "Historias"
            folder    = $root
            entry     = "src/webhook-server.js"
            port      = 5582
            envExtras = [pscustomobject]@{}
            createdAt = (Get-Date).ToUniversalTime().ToString("o")
        }
        $cfg.automations = @($lista + $nova)
        OK "automacao 'Historias' cadastrada (porta 5582)"
    }
    $json = $cfg | ConvertTo-Json -Depth 8
    # SEM BOM: o Syntax le este arquivo com JSON.parse, e o BOM quebraria a leitura
    [System.IO.File]::WriteAllText($cfgPath, $json, (New-Object System.Text.UTF8Encoding($false)))
} catch {
    Aviso "nao consegui cadastrar sozinho"
    $falta += "No Syntax: Configuracoes -> Automacoes -> Nova.  Pasta: $root   Porta: 5582   Script: src/webhook-server.js"
}

# ------------------------------------------------------------- 7. DP Desktop
Passo 7 "DP Desktop (gera as imagens)"
$envFile = Join-Path $root ".env"
if (-not (Test-Path $envFile)) {
    Copy-Item (Join-Path $root ".env.example") $envFile -ErrorAction SilentlyContinue
    $falta += "O pacote veio SEM o arquivo de chaves (.env). Peca o pacote completo de novo."
}

function LerChaveDP {
    if (-not (Test-Path $envFile)) { return "" }
    $l = Select-String -Path $envFile -Pattern '^DARKPLANNER_DESKTOP_API_KEY=(.+)$' | Select-Object -First 1
    if ($l) { return $l.Matches[0].Groups[1].Value.Trim() }
    return ""
}

function GravarChaveDP($chave) {
    $linhas = Get-Content $envFile
    $achou = $false
    $novas = foreach ($l in $linhas) {
        if ($l -match '^DARKPLANNER_DESKTOP_API_KEY=') { $achou = $true; "DARKPLANNER_DESKTOP_API_KEY=$chave" }
        else { $l }
    }
    if (-not $achou) { $novas = $novas + "DARKPLANNER_DESKTOP_API_KEY=$chave" }
    [System.IO.File]::WriteAllLines($envFile, [string[]]$novas, (New-Object System.Text.UTF8Encoding($false)))
}

function ChaveDPServe($chave) {
    # /api/projects e rota "publica" do DP: aceita X-API-Key. 200 = chave boa.
    if (-not $chave) { return $false }
    try {
        $r = Invoke-WebRequest -Uri "http://127.0.0.1:7812/api/projects" -Headers @{ "X-API-Key" = $chave } `
                               -TimeoutSec 8 -UseBasicParsing -ErrorAction Stop
        return ($r.StatusCode -eq 200)
    } catch {
        return $false
    }
}

$dpAberto = $false
try {
    $tcp = New-Object System.Net.Sockets.TcpClient
    $tcp.Connect("127.0.0.1", 7812)
    $dpAberto = $tcp.Connected
    $tcp.Close()
} catch { $dpAberto = $false }

if (-not $dpAberto) {
    Aviso "o DP Desktop nao esta aberto"
    $falta += "ABRIR o DP Desktop e DEIXAR ELE ABERTO sempre que for produzir video (e ele que gera as imagens). Depois de abrir, rode o INSTALAR.bat de novo - ele confere a chave do DP pra voce."
} elseif (ChaveDPServe (LerChaveDP)) {
    OK "aberto e a chave funciona"
} else {
    Write-Host ""
    Aviso "o DP Desktop abriu, mas a chave do pacote nao serve NESTA instalacao."
    Write-Host "      Faca assim (leva 20 segundos):" -ForegroundColor White
    Write-Host "         1. va no DP Desktop"
    Write-Host "         2. clique em Configuracoes  ->  API"
    Write-Host "         3. copie a chave que aparece la"
    Write-Host ""
    $nova = Read-Host "      Cole a chave aqui e aperte ENTER (ou so ENTER pra pular)"
    $nova = "$nova".Trim()
    if ($nova) {
        GravarChaveDP $nova
        if (ChaveDPServe $nova) { OK "chave gravada e testada - funcionando" }
        else {
            Aviso "essa chave tambem nao funcionou"
            $falta += "Conferir a chave do DP Desktop (Configuracoes -> API) e rodar o INSTALAR.bat de novo."
        }
    } else {
        $falta += "Pegar a chave no DP Desktop (Configuracoes -> API) e rodar o INSTALAR.bat de novo pra colar."
    }
}

# ---------------------------------------------------------------- resultado
Write-Host ""
Write-Host "==================================================" -ForegroundColor White
if ($falta.Count -eq 0) {
    Write-Host "   PRONTO! ESTA TUDO INSTALADO." -ForegroundColor Green
    Write-Host ""
    Write-Host "   Agora e so:"
    Write-Host "     1. abrir o DP Desktop e deixar aberto"
    Write-Host "     2. abrir o Syntax Desktop"
    Write-Host "     3. usar normal (Enviar ao editor)"
} else {
    Write-Host "   QUASE! FALTA $($falta.Count) COISA(S):" -ForegroundColor Yellow
    $i = 1
    foreach ($f in $falta) { Write-Host ""; Write-Host "   $i) $f"; $i++ }
    Write-Host ""
    Write-Host "   Resolva e clique no INSTALAR.bat de novo."
}
Write-Host "==================================================" -ForegroundColor White
Write-Host ""
Read-Host "Pressione ENTER para fechar"
