param(
    [string]$Image = "trace-cobol-runner:1.0"
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Write-Host "Building pinned GnuCOBOL runtime image '$Image'..."
docker build -t $Image -f "$root\docker\Dockerfile" $root
Write-Host ""
Write-Host "Image ready. The verifier will detect it automatically." -ForegroundColor Green
docker image inspect $Image --format "{{.Id}} {{.Created}}"
