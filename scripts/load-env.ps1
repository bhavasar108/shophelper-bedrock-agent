<#
.SYNOPSIS
  Loads the repo-root .env into the current PowerShell session.
.DESCRIPTION
  Dot-source it so the variables stay in your session:
      . .\scripts\load-env.ps1
  Lines are KEY=VALUE. Blank lines and lines starting with # are skipped.
  ${OTHER_KEY} inside a value is replaced with a key defined earlier in the file.
  Empty values are skipped, so an unset key never overwrites something you set yourself.
  Only the key names are printed, never the values.
#>
param([string]$Path = (Join-Path $PSScriptRoot '..\.env'))

if (-not (Test-Path $Path)) {
    Write-Warning ".env not found at $Path. Create it with: Copy-Item .env.example .env"
    return
}

$loaded = @{}
foreach ($line in Get-Content $Path) {
    $t = $line.Trim()
    if ($t -eq '' -or $t.StartsWith('#')) { continue }
    $i = $t.IndexOf('=')
    if ($i -lt 1) { continue }
    $key = $t.Substring(0, $i).Trim()
    $val = $t.Substring($i + 1).Trim()
    if ($val.Length -ge 2 -and (($val.StartsWith('"') -and $val.EndsWith('"')) -or ($val.StartsWith("'") -and $val.EndsWith("'")))) {
        $val = $val.Substring(1, $val.Length - 2)
    }
    $val = [regex]::Replace($val, '\$\{([A-Za-z_][A-Za-z0-9_]*)\}', {
        param($m)
        if ($loaded.ContainsKey($m.Groups[1].Value)) { $loaded[$m.Groups[1].Value] } else { '' }
    })
    # skip empty values, and values that still contain an empty reference like [""]
    if ($val -eq '' -or $val -eq '[""]') { continue }
    $loaded[$key] = $val
    Set-Item -Path "env:$key" -Value $val
}

Write-Host ("Loaded {0} settings from .env: {1}" -f $loaded.Count, (($loaded.Keys | Sort-Object) -join ', '))
