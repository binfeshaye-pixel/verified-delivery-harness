# Start the harness front door.
#   .\start.ps1 -Builder template                     # registering: no secret yet; every order gets the gated
#                                                     # Halden template (no model, seconds), whatever the client
#   .\start.ps1 -Builder auto -Secret "<secret>"      # Friday: Halden Trail -> template, any other client ->
#                                                     # coding harness
# -Builder has no default on purpose: forgetting it on Friday would give an unknown client a Halden refund desk.
# Optional: $env:ANTHROPIC_API_KEY or $env:OPENAI_API_KEY to let a model read tickets
#           (otherwise deterministic rules do; an order's model_gateway is used only if HARNESS_ORDER_GATEWAY=on).
param(
    [string]$Secret = "",
    # dollars or cents on the world's payments tools. Default: 1 (cents) with -Builder template, because the live
    # factory-contract page says Halden Trail 2.0.0 amounts are US cents; auto (read the tool descriptions and
    # integer types) otherwise. 0 forces dollars.
    [ValidateSet("", "auto", "1", "0")][string]$MoneyCents = "",
    [int]$Port = 48731,
    # where releases are pushed: one repository per product under this GitHub account, created on first push with
    # the bot token in -GitHubTokenFile (a file, so the token is never typed on a command line)
    [string]$GitRemoteBase = "",
    [string]$GitHubTokenFile = "",
    [Parameter(Mandatory = $true)][ValidateSet("template", "auto", "agent")][string]$Builder
)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$env:PORT = "$Port"
if ($Builder -eq "auto") { Remove-Item Env:HARNESS_BUILDER -ErrorAction SilentlyContinue } else { $env:HARNESS_BUILDER = $Builder }
if (-not $MoneyCents) { if ($Builder -eq "template") { $MoneyCents = "1" } else { $MoneyCents = "auto" } }
if ($MoneyCents -eq "auto") { Remove-Item Env:HARNESS_MONEY_CENTS -ErrorAction SilentlyContinue } else { $env:HARNESS_MONEY_CENTS = $MoneyCents }
if ($Secret) { $env:SIMHOURS_SECRET = $Secret } else { Remove-Item Env:SIMHOURS_SECRET -ErrorAction SilentlyContinue }
if ($GitRemoteBase) {
    $env:PRODUCT_GIT_REMOTE_BASE = $GitRemoteBase.TrimEnd("/")
    Write-Host "Releases push to $($env:PRODUCT_GIT_REMOTE_BASE)/<product>.git"
}
if ($GitHubTokenFile) {
    if (-not (Test-Path $GitHubTokenFile)) { throw "GitHub token file not found: $GitHubTokenFile" }
    $env:HARNESS_GITHUB_TOKEN_FILE = (Resolve-Path $GitHubTokenFile).Path
}
Write-Host "Front door on http://127.0.0.1:$Port/mcp  (secret set: $([bool]$Secret), builder: $Builder, money cents: $MoneyCents)"
if ($Builder -eq "template") { Write-Host "TEMPLATE MODE: every client gets a Halden refund desk. For Friday restart with -Builder auto." -ForegroundColor Yellow }
Write-Host "In a second window run:  cloudflared tunnel --url http://127.0.0.1:$Port"
Write-Host "and register https://<your-name>.trycloudflare.com/mcp in Sim Hours."
# The server's request log goes to stderr. Windows PowerShell turns redirected stderr lines into error records, and
# with "Stop" the first request ("GET /health 200") would end the server (seen in the 2026-12-16 dry run with
# output sent to a log file). Only the setup above needs "Stop".
$ErrorActionPreference = "Continue"
python -m harness.server
