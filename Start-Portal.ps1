param([switch]$SkipBuild)
$ErrorActionPreference = 'Stop'
$workspace = $PSScriptRoot
$portal = Join-Path $workspace 'barkr-qa-portal'
$frontend = Join-Path $portal 'frontend'
$backend = Join-Path $portal 'backend'

# Java and all Python stages share the workspace-root .env. Never print its values.
$sharedEnvironment = Join-Path $workspace '.env'
if (-not $env:JAVA_HOME -and (Test-Path -LiteralPath $sharedEnvironment)) {
    foreach ($environmentLine in [IO.File]::ReadAllLines($sharedEnvironment)) {
        if ($environmentLine -match '^\s*JAVA_HOME\s*=\s*(.*?)\s*$') {
            $env:JAVA_HOME = $matches[1].Trim().Trim('"').Trim("'")
        }
    }
}

if (-not $env:JAVA_HOME) {
    $javaCommand = Get-Command java -ErrorAction SilentlyContinue
    if ($javaCommand) { $env:JAVA_HOME = Split-Path (Split-Path $javaCommand.Source) }
    elseif (Test-Path 'C:\Program Files\Android\Android Studio\jbr\bin\javac.exe') { $env:JAVA_HOME = 'C:\Program Files\Android\Android Studio\jbr' }
    else { throw 'Install JDK 17 or later, then set JAVA_HOME to the JDK folder.' }
}
$java = Join-Path $env:JAVA_HOME 'bin\java.exe'
if (-not (Test-Path -LiteralPath $java)) { throw 'JAVA_HOME does not contain bin\java.exe.' }
$env:BARKR_PROJECT_DIR = Join-Path $workspace 'barkr-database-qa'
$env:PORTAL_RUNTIME_DIR = Join-Path $portal 'runtime'
$env:PORTAL_BRIDGE = Join-Path $portal 'bridge\qa_bridge.py'
if (-not $env:PORTAL_PYTHON) {
    $virtualPython = Join-Path $portal '.venv\Scripts\python.exe'
    if (Test-Path -LiteralPath $virtualPython) { $env:PORTAL_PYTHON = $virtualPython }
    else { $env:PORTAL_PYTHON = 'python' }
}
& $env:PORTAL_PYTHON -c 'import psycopg2, dotenv, docx'
if ($LASTEXITCODE -ne 0) {
    $virtualDir = Join-Path $portal '.venv'
    & python -m venv $virtualDir
    if ($LASTEXITCODE -ne 0) { throw 'Unable to create the QA Python environment.' }
    $env:PORTAL_PYTHON = Join-Path $virtualDir 'Scripts\python.exe'
    & $env:PORTAL_PYTHON -m pip install -r (Join-Path $workspace 'barkr-database-qa\requirements.txt')
    if ($LASTEXITCODE -ne 0) { throw 'QA dependency installation failed.' }
}

if (-not $SkipBuild) {
    if (-not (Get-Command npm.cmd -ErrorAction SilentlyContinue)) { throw 'Install Node.js 22.12+ or 24+ to build the Angular frontend.' }
    Push-Location $frontend
    try {
        if (-not (Test-Path -LiteralPath 'node_modules\@angular\cli')) {
            & npm.cmd ci --no-fund --no-audit
            if ($LASTEXITCODE -ne 0) { throw 'Angular dependency installation failed.' }
        }
        & npm.cmd run build
        if ($LASTEXITCODE -ne 0) { throw 'Angular build failed.' }
    } finally { Pop-Location }

    $mavenCommand = Get-Command mvn.cmd -ErrorAction SilentlyContinue
    if ($mavenCommand) { $maven = $mavenCommand.Source }
    else {
        $toolsDir = Join-Path $workspace '.tools'
        $maven = Join-Path $toolsDir 'apache-maven-3.9.11\bin\mvn.cmd'
        if (-not (Test-Path -LiteralPath $maven)) {
            New-Item -ItemType Directory -Force -Path $toolsDir | Out-Null
            [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
            $mavenArchive = Join-Path $toolsDir 'maven.zip'
            Invoke-WebRequest -UseBasicParsing 'https://repo.maven.apache.org/maven2/org/apache/maven/apache-maven/3.9.11/apache-maven-3.9.11-bin.zip' -OutFile $mavenArchive
            Expand-Archive -LiteralPath $mavenArchive -DestinationPath $toolsDir -Force
        }
    }
    Push-Location $backend
    try {
        $repositoryOption = '-Dmaven.repo.local=' + (Join-Path $workspace '.cache\maven')
        & $maven $repositoryOption package -q
        if ($LASTEXITCODE -ne 0) { throw 'Spring Boot build or tests failed.' }
    } finally { Pop-Location }
}
$jar = Join-Path $backend 'target\qa-portal-1.0.0.jar'
if (-not (Test-Path -LiteralPath $jar)) { throw 'The application has not been built. Run .\Start-Portal.ps1 without -SkipBuild.' }
Write-Host 'Barkr QA Portal: http://127.0.0.1:8080' -ForegroundColor Yellow
Write-Host 'Keep this terminal open. Press Ctrl+C to stop the portal.'
& $java -jar $jar --debug=false
