# Start PiFinder on Windows. PiFinder runs in WSL2 with the Nix dev shell, so
# this script only starts run-dev.sh there. Keep the checkout in your WSL home
# folder (for example \\wsl.localhost\Ubuntu\home\you\PiFinder), not under C:.
# Usage: .\run-dev.ps1 [PiFinder.main options]
$ErrorActionPreference = "Stop"

if (-not (Get-Command wsl.exe -ErrorAction SilentlyContinue)) {
    Write-Error "WSL2 is not installed. See 'Set up a development environment' in docs/source/dev_guide.rst."
    exit 1
}

if ($PSScriptRoot -notmatch '^\\\\wsl(\.localhost|\$)\\') {
    Write-Error "This checkout is not in WSL. Clone PiFinder into your WSL home folder and run this script from there."
    exit 1
}

# \\wsl.localhost\<distro>\home\you\PiFinder -> /home/you/PiFinder
$parts = $PSScriptRoot -split '\\' | Where-Object { $_ -ne '' }
$distro = $parts[1]
$linuxPath = '/' + (($parts | Select-Object -Skip 2) -join '/')

wsl.exe -d $distro --cd $linuxPath -- ./run-dev.sh @args
exit $LASTEXITCODE
