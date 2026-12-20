# Simulador de incidentes de SmartCampus (Windows PowerShell).
#
#   .\scripts\incidente.ps1 iniciar [-Servicio notificaciones] [-ErrorRate 0.6] [-LatencyMs 1200]
#   .\scripts\incidente.ps1 estado
#   .\scripts\incidente.ps1 parar
param(
    [ValidateSet("iniciar", "parar", "estado")] [string] $Accion = "estado",
    [ValidateSet("notificaciones", "backend")] [string] $Servicio = "notificaciones",
    [double] $ErrorRate = 0.6,
    [int] $LatencyMs = 1200
)
$ErrorActionPreference = "Stop"
$raiz = Split-Path -Parent $PSScriptRoot
$puerto = if ($Servicio -eq "backend") { 8000 } else { 8001 }
$token = "dev-admin-token"
$envFile = Join-Path $raiz ".env"
if (Test-Path $envFile) {
    $linea = Select-String -Path $envFile -Pattern '^ADMIN_TOKEN=(.+)$' | Select-Object -First 1
    if ($linea) { $token = $linea.Matches[0].Groups[1].Value.Trim() }
}
$url = "http://localhost:$puerto/admin/fault"
$headers = @{ "X-Admin-Token" = $token }

switch ($Accion) {
    "iniciar" {
        $body = @{ error_rate = $ErrorRate; latency_ms = $LatencyMs } | ConvertTo-Json
        Invoke-RestMethod -Method Post -Uri $url -Headers $headers -ContentType "application/json" -Body $body
        Write-Host "Incidente iniciado en $Servicio a las $(Get-Date -Format HH:mm:ss)"
    }
    "parar" {
        $body = @{ error_rate = 0; latency_ms = 0 } | ConvertTo-Json
        Invoke-RestMethod -Method Post -Uri $url -Headers $headers -ContentType "application/json" -Body $body
        Write-Host "Incidente parado en $Servicio a las $(Get-Date -Format HH:mm:ss)"
    }
    "estado" { Invoke-RestMethod -Uri $url -Headers $headers }
}
