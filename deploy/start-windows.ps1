# One-command start on Windows (PowerShell), without Docker.
#   Right-click > "Run with PowerShell", or in a terminal:
#   powershell -ExecutionPolicy Bypass -File deploy\start-windows.ps1 [-Tunnel]
# -Tunnel also opens a public https://...trycloudflare.com URL for your phone
# (install once: winget install Cloudflare.cloudflared).
param([switch]$Tunnel)
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

$py = Get-Command py -ErrorAction SilentlyContinue
if ($py) { $python = "py"; $pyArgs = @("-3") } else { $python = "python"; $pyArgs = @() }
# pandas 3 needs Python 3.11 or newer
$ok = $false
try { & $python @pyArgs -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)"; $ok = ($LASTEXITCODE -eq 0) } catch {}
if (-not $ok) {
  Write-Host "Python 3.11+ is needed: winget install Python.Python.3.13  (then reopen PowerShell)"; exit 1
}
if (-not (Test-Path ".venv")) { & $python @pyArgs -m venv .venv }
$venvPy = Join-Path (Get-Location) ".venv\Scripts\python.exe"
& $venvPy -m pip install -q --upgrade pip
& $venvPy -m pip install -q -r requirements.txt

if (-not (Test-Path ".env")) {
  Copy-Item ".env.example" ".env"
  $pw = & $venvPy -c "import secrets; print(secrets.token_urlsafe(12))"
  (Get-Content ".env") -replace '^APP_PASSWORD=.*', "APP_PASSWORD=$pw" | Set-Content ".env"
  Write-Host "Created .env with login admin / $pw  (change it in .env)"
}

# Keep the PC awake while this window is open (market hours need it running)
try {
  Add-Type -Namespace Win32 -Name Power -MemberDefinition '[DllImport("kernel32.dll")] public static extern uint SetThreadExecutionState(uint esFlags);'
  [Win32.Power]::SetThreadExecutionState([uint32]2147483649) | Out-Null  # ES_CONTINUOUS | ES_SYSTEM_REQUIRED
} catch { Write-Host "Could not block sleep; set Power options to never sleep while plugged in." }

if ($Tunnel) {
  if (-not (Get-Command cloudflared -ErrorAction SilentlyContinue)) {
    Write-Host "Install cloudflared first: winget install Cloudflare.cloudflared"; exit 1
  }
  $app = Start-Process -FilePath $venvPy -ArgumentList "-m", "quantscreener", "serve" -PassThru -NoNewWindow
  try {
    Write-Host "Starting tunnel; your public URL is the https://...trycloudflare.com line below."
    cloudflared tunnel --no-autoupdate --url http://localhost:8000
  } finally { Stop-Process -Id $app.Id -ErrorAction SilentlyContinue }
} else {
  Write-Host "Dashboard: http://localhost:8000"
  & $venvPy -m quantscreener serve
}
