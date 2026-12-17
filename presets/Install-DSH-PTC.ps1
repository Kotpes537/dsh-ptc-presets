#requires -Version 5.1
[CmdletBinding(SupportsShouldProcess)]
param([string]$ProfileDir)

$ErrorActionPreference = 'Stop'
if (-not $ProfileDir) {
    $dshRoot = if ($env:DSH_HOME) { $env:DSH_HOME } else { Join-Path $env:USERPROFILE '.dsh' }
    $ProfileDir = Join-Path $dshRoot 'profiles/desktop'
}
$ProfileDir = (Resolve-Path -LiteralPath $ProfileDir).ProviderPath
if (-not (Test-Path -LiteralPath $ProfileDir -PathType Container)) {
    throw 'The target DSH profile directory must already exist.'
}

$manifest = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'manifest.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$installerName = 'Install-DSH-PTC.ps1'
$templateName = 'ptc.patch.yml.in'
$aliases = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'legacy-ids.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$legacyPlugins = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'legacy-plugins.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$aliasPattern = '(?<![a-zA-Z0-9_/-])(?<prefix>preset-)?(?<old>' + ((@($aliases.PSObject.Properties.Name) | Sort-Object Length -Descending | ForEach-Object { [regex]::Escape($_) }) -join '|') + ')(?![a-zA-Z0-9_/.:-])'
function Convert-LegacyIds([string]$Text) {
    [regex]::Replace($Text, $aliasPattern, {
        param($match)
        $match.Groups['prefix'].Value + $aliases.PSObject.Properties[$match.Groups['old'].Value].Value
    })
}
$pluginFiles = @()
foreach ($entry in $manifest.files) {
    $relative = [string]$entry.path
    if ($relative -ne $installerName -and $relative -ne $templateName -and $relative -ne 'legacy-ids.json' -and $relative -ne 'legacy-plugins.json' -and
        $relative -notmatch '^local-plugins/ptc-(?:astra|workflow)/(?:[a-zA-Z0-9_-]+/)*[a-zA-Z0-9_-]+(?:\.[a-zA-Z0-9_-]+)*\.(?:md|mjs)$') {
        throw "Unexpected archive member: $relative"
    }
    $source = Join-Path $PSScriptRoot $relative
    if ((Get-FileHash -LiteralPath $source -Algorithm SHA256).Hash -ne $entry.sha256) {
        throw "Hash mismatch: $relative"
    }
    if ($relative.StartsWith('local-plugins/')) {
        $destination = Join-Path $ProfileDir $relative
        if (Test-Path -LiteralPath $destination) {
            if (-not (Test-Path -LiteralPath $destination -PathType Leaf)) {
                throw "Existing plugin path is not a file: $destination"
            }
            if ((Get-FileHash -LiteralPath $destination -Algorithm SHA256).Hash -ne $entry.sha256) {
                $converted = Convert-LegacyIds ([IO.File]::ReadAllText($destination))
                if ((Get-FileHash -LiteralPath $destination).Hash -notin @($legacyPlugins.PSObject.Properties[$relative].Value) -and $converted.Replace("`r`n", "`n") -cne ([IO.File]::ReadAllText($source)).Replace("`r`n", "`n")) {
                    throw "Existing plugin file differs. Review it before migrating: $destination"
                }
            }
        }
        $pluginFiles += [pscustomobject]@{ Source = $source; Destination = $destination }
    }
}

$start = '# BEGIN PORTABLE DSH PTC'
$end = '# END PORTABLE DSH PTC'
$patch = Join-Path $ProfileDir 'cordis.patch.yml'
$beforeMigration = if (Test-Path -LiteralPath $patch) { [IO.File]::ReadAllText($patch) } else { '' }
$original = Convert-LegacyIds $beforeMigration
$profilePath = $ProfileDir.Replace('\', '/').TrimEnd('/')
$profileUri = ([Uri]($ProfileDir.TrimEnd([IO.Path]::DirectorySeparatorChar) + [IO.Path]::DirectorySeparatorChar)).AbsoluteUri.TrimEnd('/')
$template = Get-Content -LiteralPath (Join-Path $PSScriptRoot $templateName) -Raw -Encoding UTF8
$payload = $template.Replace('__DSH_PROFILE_URI__', $profileUri).Replace('__DSH_PROFILE_PATH__', $profilePath)
$newline = [Environment]::NewLine
$existingBlock = [regex]::Match($original, '(?ms)^# BEGIN PORTABLE DSH PTC\r?\n.*?^# END PORTABLE DSH PTC[ \t]*(?=\r?$)')
$knownIds = (@($manifest.presets.id) | ForEach-Object { [regex]::Escape($_) }) -join '|'
$existingPtc = '(?m)^\s*-\s+id:\s*(?:preset-(?:' + $knownIds + ')|ptc-model-delegation-budget)\s*(?:#.*)?$'
$declaration = '(?ms)^    - id: preset-(?<id>[a-z][a-z0-9-]+)\r?\n.*?(?=^    - id: |^\S|\z)'
$teamLine = '(?m)^ {18}allowedAgentPresets: \[ (?<ids>review(?:, [a-z][a-z0-9-]+)*) \](?=\r?$)'

function Select-PresetDeclarations([string]$Text, [string[]]$Ids) {
    $filtered = [regex]::Replace($Text, $declaration, {
        param($match)
        if ($match.Groups['id'].Value -cin $Ids) { $match.Value }
        else { '' }
    })
    [regex]::Replace($filtered, '(?m)^- insert:\r?\n(?!    - id: )', '')
}

function New-PortableBlock([string]$Text) {
    $start + $newline + $Text.TrimEnd() + $newline + $end
}

$selected = $manifest.selectedPresets
$block = New-PortableBlock $payload
if ($selected) { $block = New-PortableBlock (Select-PresetDeclarations $payload $selected) }

if ($existingBlock.Success) {
    $base = $original.Remove($existingBlock.Index, $existingBlock.Length)
    if ($base -match $existingPtc -or $base.Contains($start) -or $base.Contains($end)) {
        throw 'The profile also contains a separate PTC declaration.'
    }
    $next = $original
    $oldBlock = $existingBlock.Value.Replace([string][char]13, '')
    $oldIds = @([regex]::Matches($oldBlock, $declaration) | ForEach-Object { $_.Groups['id'].Value })
    $canonicalOld = New-PortableBlock (Select-PresetDeclarations $payload $oldIds)
    if (!$oldIds.Count -or [regex]::Replace($oldBlock, $teamLine, '') -cne
        [regex]::Replace($canonicalOld.Replace([string][char]13, ''), $teamLine, '')) {
        throw 'The existing portable PTC block differs from the published declarations. Review it before migrating.'
    }
    if ($selected -or $base -match '(?m)^# BEGIN DSH RESEARCH MANAGER\r?$') {
        $allowed = @('review')
        foreach ($text in @($oldBlock, $payload)) {
            foreach ($line in [regex]::Matches($text, $teamLine)) {
                $allowed += $line.Groups['ids'].Value -split ', '
            }
        }
        $allowed = @($allowed | Select-Object -Unique)
        $merged = [regex]::Replace($payload, $teamLine, (' ' * 18 + 'allowedAgentPresets: [ ' + ($allowed -join ', ') + ' ]'))
        if ($selected) { $merged = Select-PresetDeclarations $merged ($oldIds + $selected) }
        $block = New-PortableBlock $merged
    }
    if ($oldBlock -cne $block.Replace([string][char]13, '')) {
        $next = $original.Remove($existingBlock.Index, $existingBlock.Length).Insert($existingBlock.Index, $block)
    }
} else {
    if ($original -match $existingPtc -or $original.Contains($start) -or $original.Contains($end)) {
        throw 'PTC is already declared in the target profile. Review the existing block before merging.'
    }
    $base = $original
    $body = $base -replace '(?m)^#[^\r\n]*\r?\n', ''
    # DSH 0.3 ships a commented empty sequence as its default user layer.
    if ($body.Trim() -eq '[]') {
        $base = ''
        $body = ''
    }
    if ($body.Trim() -and ($body.TrimStart() -notmatch '^-\s' -or $body -match '(?m)^(?:---|\.\.\.)\s*$')) {
        throw 'The target patch is not a single YAML block sequence. Merge the PTC patch manually.'
    }
    $separator = if ($base.Length -eq 0) { '' } elseif ($base.EndsWith([string][char]10)) { $newline } else { $newline + $newline }
    $next = $base + $separator + $block + $newline
}

if (-not $PSCmdlet.ShouldProcess($ProfileDir, 'Install PTC plugin files and append the preset patch')) { return }
foreach ($file in $pluginFiles) {
    if (-not (Test-Path -LiteralPath $file.Destination)) {
        [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($file.Destination))
        [IO.File]::Copy($file.Source, $file.Destination)
    } elseif ((Get-FileHash -LiteralPath $file.Source).Hash -ne (Get-FileHash -LiteralPath $file.Destination).Hash) {
        $backup = $file.Destination + '.pre-ptc-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff')
        Copy-Item -LiteralPath $file.Destination -Destination $backup -ErrorAction Stop
        Copy-Item -LiteralPath $file.Source -Destination $file.Destination -ErrorAction Stop
    }
}
if ($next -cne $beforeMigration) {
    $temp = Join-Path $ProfileDir ('.ptc-' + [guid]::NewGuid().ToString('n') + '.tmp')
    try {
        [IO.File]::WriteAllText($temp, $next, [Text.UTF8Encoding]::new($false))
        if (Test-Path -LiteralPath $patch) {
            if ([IO.File]::ReadAllText($patch) -cne $beforeMigration) {
                throw "The target patch changed during installation: $patch"
            }
            $backup = $patch + '.pre-ptc-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff')
            [IO.File]::Replace($temp, $patch, $backup)
            Write-Output "Backup: $backup"
        } else {
            [IO.File]::Move($temp, $patch)
        }
    } finally {
        if (Test-Path -LiteralPath $temp) { [IO.File]::Delete($temp) }
    }
}
Write-Output "PTC installed in $ProfileDir. Open a new session after restarting DSH."
