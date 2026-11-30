# =============================================================================
#  FABRICA DE VIDEOS - DIAGNOSTICO
#
#  Nao rode direto: clique 2x em  DIAGNOSTICO.bat
#
#  Ele NAO conserta nada e NAO muda nada. So olha tudo e escreve um relatorio
#  (DIAGNOSTICO.txt) pra voce mandar pro dono do projeto.
# =============================================================================

$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$parent = Split-Path -Parent $root
$rel = Join-Path $root "DIAGNOSTICO.txt"
$saida = New-Object System.Collections.ArrayList

function Add-L($t) { [void]$saida.Add($t); Write-Host $t }
function Titulo($t) { Add-L ""; Add-L "== $t" }

Add-L "RELATORIO DA FABRICA DE VIDEOS"
Add-L ("Data: " + (Get-Date).ToString("yyyy-MM-dd HH:mm"))
Add-L "Pasta: $root"
Add-L "PC: $env:COMPUTERNAME  |  Windows: $([System.Environment]::OSVersion.Version)"

# ------------------------------------------------------------------- Python
Titulo "PYTHON"
$python = $null
$bcfg = Join-Path $root "bridge\bridge-config.json"
if (Test-Path $bcfg) {
    try {
        $cfg = Get-Content $bcfg -Raw | ConvertFrom-Json
        $python = $cfg.python
        Add-L "bridge-config.json: OK (porta $($cfg.port))"
        Add-L "python configurado: $python"
        if ($python -and -not (Test-Path $python)) { Add-L "  >>> PROBLEMA: esse python NAO EXISTE nesta maquina" }
    } catch { Add-L ">>> PROBLEMA: bridge-config.json ilegivel" }
} else {
    Add-L ">>> PROBLEMA: bridge/bridge-config.json NAO EXISTE (rode o INSTALAR.bat)"
}
if (-not $python -or -not (Test-Path $python)) {
    $c = Get-Command python -ErrorAction SilentlyContinue
    if ($c) { $python = $c.Source; Add-L "usando o python do PATH: $python" }
}

if ($python -and (Test-Path $python)) {
    $v = & $python -c "import sys;print(sys.version.split()[0])" 2>&1
    Add-L "versao: $v"
    # o worker roda como  python -m auto_channel.worker  A PARTIR DA PASTA DE CIMA
    Push-Location $parent
    $imp = & $python -c "import auto_channel, requests, json_repair; print('IMPORTS OK')" 2>&1
    Pop-Location
    Add-L "imports: $imp"
    if ("$imp" -notmatch "IMPORTS OK") { Add-L "  >>> PROBLEMA: faltam bibliotecas -> rode o INSTALAR.bat" }
}

# ---------------------------------------------------------------- programas
Titulo "PROGRAMAS"
$ff = Get-Command ffmpeg -ErrorAction SilentlyContinue
if ($ff) { Add-L "FFmpeg: OK ($($ff.Source))" }
elseif (Test-Path "C:\ffmpeg\bin\ffmpeg.exe") { Add-L "FFmpeg: OK (C:\ffmpeg\bin)" }
else { Add-L ">>> PROBLEMA: FFmpeg nao encontrado" }

if (Get-Command node -ErrorAction SilentlyContinue) { Add-L "Node: OK" } else { Add-L ">>> PROBLEMA: Node nao encontrado" }
if (Test-Path (Join-Path $root "remotion\node_modules")) { Add-L "Remotion: OK" } else { Add-L ">>> PROBLEMA: Remotion sem node_modules -> rode o INSTALAR.bat" }

# ------------------------------------------------------------------- portas
Titulo "CONEXOES"
function PortaAberta($porta) {
    try {
        $t = New-Object System.Net.Sockets.TcpClient
        $t.Connect("127.0.0.1", $porta); $ok = $t.Connected; $t.Close(); return $ok
    } catch { return $false }
}
if (PortaAberta 5582) { Add-L "Fabrica (5582): LIGADA" } else { Add-L ">>> PROBLEMA: a Fabrica (5582) NAO esta ligada. O Syntax esta aberto?" }
if (PortaAberta 5580) { Add-L "BBB (5580): ligada" } else { Add-L "BBB (5580): desligada (normal se nao usa shorts)" }

if (PortaAberta 7812) {
    Add-L "DP Desktop (7812): ABERTO"
    $chave = ""
    $envFile = Join-Path $root ".env"
    if (Test-Path $envFile) {
        $l = Select-String -Path $envFile -Pattern '^DARKPLANNER_DESKTOP_API_KEY=(.+)$' | Select-Object -First 1
        if ($l) { $chave = $l.Matches[0].Groups[1].Value.Trim() }
    }
    if (-not $chave) { Add-L ">>> PROBLEMA: DARKPLANNER_DESKTOP_API_KEY vazia no .env" }
    else {
        try {
            $r = Invoke-WebRequest -Uri "http://127.0.0.1:7812/api/projects" -Headers @{ "X-API-Key" = $chave } -TimeoutSec 8 -UseBasicParsing -ErrorAction Stop
            Add-L "chave do DP: OK (HTTP $($r.StatusCode))"
        } catch {
            $cod = "?"
            if ($_.Exception.Response) { $cod = [int]$_.Exception.Response.StatusCode }
            Add-L ">>> PROBLEMA: a chave do DP nao foi aceita (HTTP $cod). Rode o INSTALAR.bat com o DP aberto."
        }
    }
} else {
    Add-L ">>> PROBLEMA: o DP DESKTOP NAO ESTA ABERTO (porta 7812). E ele que gera as imagens."
}

# -------------------------------------------------------------------- chaves
Titulo "CHAVES (.env)"
$envFile = Join-Path $root ".env"
if (-not (Test-Path $envFile)) { Add-L ">>> PROBLEMA: nao existe .env" }
else {
    foreach ($k in @("SUPABASE_URL", "SUPABASE_ANON_KEY", "CLAUDE_API_KEY", "DARKPLANNER_API_KEY", "DARKPLANNER_DESKTOP_API_KEY")) {
        $l = Select-String -Path $envFile -Pattern "^$k=(.+)$" | Select-Object -First 1
        if ($l) {
            $val = $l.Matches[0].Groups[1].Value.Trim()
            $ini = $val.Substring(0, [Math]::Min(8, $val.Length))
            Add-L ("{0,-28} preenchida ({1}...)" -f $k, $ini)
        } else { Add-L ">>> PROBLEMA: $k esta VAZIA" }
    }
}

# ------------------------------------------------------------ Syntax cadastro
Titulo "CADASTRO NO SYNTAX"
$sPath = Join-Path $env:APPDATA "Syntax Desktop\settings.json"
if (-not (Test-Path $sPath)) { Add-L ">>> PROBLEMA: o Syntax nunca foi aberto nesta maquina" }
else {
    try {
        $s = Get-Content $sPath -Raw | ConvertFrom-Json
        $achou = $false
        foreach ($a in @($s.automations)) {
            Add-L ("automacao: {0} | porta {1} | {2}" -f $a.name, $a.port, $a.folder)
            if ($a.port -eq 5582) {
                $achou = $true
                if ($a.folder -ne $root) { Add-L "  >>> PROBLEMA: a pasta cadastrada NAO e esta aqui. Rode o INSTALAR.bat." }
            }
        }
        if (-not $achou) { Add-L ">>> PROBLEMA: a Fabrica (porta 5582) NAO esta cadastrada no Syntax. Rode o INSTALAR.bat." }
    } catch { Add-L ">>> PROBLEMA: settings.json do Syntax ilegivel" }
}

# --------------------------------------------------------------------- fila
Titulo "FILA DE VIDEOS"
$jobs = Join-Path $root "jobs"
if (-not (Test-Path $jobs)) {
    Add-L "a pasta jobs/ ainda nao existe = NENHUM video chegou aqui."
    Add-L ">>> Isso quer dizer que o Syntax nao conseguiu mandar o roteiro pra Fabrica."
} else {
    foreach ($e in @("pending", "running", "done", "failed")) {
        $d = Join-Path $jobs $e
        $n = 0
        if (Test-Path $d) { $n = @(Get-ChildItem $d -File -ErrorAction SilentlyContinue).Count }
        Add-L ("{0,-9} {1}" -f $e, $n)
    }
    $fdir = Join-Path $jobs "failed"
    if (Test-Path $fdir) {
        $ult = Get-ChildItem $fdir -File -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 2
        foreach ($f in $ult) {
            Add-L ""
            Add-L "--- ULTIMO ERRO ($($f.Name)):"
            Get-Content $f.FullName -ErrorAction SilentlyContinue | Select-Object -First 40 | ForEach-Object { Add-L "    $_" }
        }
    }
    $ldir = Join-Path $jobs "logs"
    if (Test-Path $ldir) {
        $ult = Get-ChildItem $ldir -File -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 1
        if ($ult) {
            Add-L ""
            Add-L "--- FIM DO ULTIMO LOG ($($ult.Name)):"
            Get-Content $ult.FullName -Tail 40 -ErrorAction SilentlyContinue | ForEach-Object { Add-L "    $_" }
        }
    }
}

# ------------------------------------------------------------------ resultado
$problemas = @($saida | Where-Object { $_ -match ">>>" })
Add-L ""
Add-L "============================================================"
if ($problemas.Count -eq 0) {
    Add-L "NENHUM PROBLEMA OBVIO ENCONTRADO."
    Add-L "Mande este arquivo pro dono mesmo assim."
} else {
    Add-L "ENCONTREI $($problemas.Count) PROBLEMA(S):"
    foreach ($p in $problemas) { Add-L ("  " + $p.Replace(">>> PROBLEMA:", "-").Replace(">>>", "-").Trim()) }
}
Add-L "============================================================"

[System.IO.File]::WriteAllLines($rel, [string[]]$saida, (New-Object System.Text.UTF8Encoding($false)))
Write-Host ""
Write-Host "Relatorio salvo em: $rel" -ForegroundColor Green
Write-Host "MANDE ESSE ARQUIVO PRO DONO DO PROJETO." -ForegroundColor Yellow
Start-Process notepad.exe $rel
Read-Host "Pressione ENTER para fechar"
