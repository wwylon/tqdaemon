#!/usr/bin/env pwsh
# Local CI is intentionally kept aligned with GitHub Actions while billing is paused.
# Usage: pwsh scripts/ci.ps1 [-Mode fast|full|nightly] [-NoLint] [-NoTest] [-Serial] [-Workers N] [-Incremental]
# full/nightly also run npm ci + eslint + tsc and the Playwright UI smoke test (fast runs eslint/tsc when node_modules exists).
# fast/full tests run on -Workers xdist workers (default 8; -Serial = 0). Queue tasks pass the cpu_cores they declare.
# -Incremental (scripts/ci_select.py): skip when inputs match the last passing run of this lane, else run only the
# tests importing changed modules plus last failures (a finished failing run counts as a baseline too); other changes
# run the whole lane. Failures always run first.
# full enforces a coverage floor (--cov-fail-under below; measured 65% on 2026-11-04; raise it as coverage improves).
param(
    [ValidateSet("fast", "full", "nightly")]
    [string]$Mode = "fast",
    [switch]$NoLint,
    [switch]$NoTest,
    [switch]$Serial,
    [int]$Workers = 8,
    [switch]$Incremental,
    [int]$MaxFail = 0  # stop after this many failing tests (0 = run all)
)
Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot

Push-Location $root
try {
    $skipped = @()

    $fullish = $Mode -eq "full" -or $Mode -eq "nightly"
    $groups = @("--group", "dev")
    if ($fullish) { $groups += @("--group", "browser") }  # Playwright for the real-browser UI smoke test
    Write-Host "==> uv sync --locked $($groups -join ' ')" -ForegroundColor Cyan
    uv sync --locked @groups
    if ($LASTEXITCODE -ne 0) { throw "uv sync --locked failed" }

    $node = Get-Command node -ErrorAction SilentlyContinue
    if (-not $node) {
        $skipped += "node (JS module tests will skip)"
        Write-Host "==> node: MISSING (JS tests skip via pytest mark)" -ForegroundColor Yellow
        if ($Mode -eq "full" -or $Mode -eq "nightly") {
            throw "node is required for the $Mode CI suite"
        }
    } else {
        Write-Host "==> node: $($node.Source)" -ForegroundColor Cyan
        if ($fullish) {
            Write-Host "==> npm ci (eslint / typescript dev tooling)" -ForegroundColor Cyan
            npm ci --no-audit --no-fund
            if ($LASTEXITCODE -ne 0) { throw "npm ci failed" }
            Write-Host "==> playwright chromium" -ForegroundColor Cyan
            uv run playwright install chromium   # no-op when this playwright's build is cached
            if ($LASTEXITCODE -ne 0) { throw "playwright install chromium failed" }
        }
    }

    Write-Host "==> example YAML smoke" -ForegroundColor Cyan
    uv run python -c @"
from pathlib import Path
from tqdaemon.config import Project
from tqdaemon.taskspec import parse_task_yaml
root = Path('examples/minimal')
qdir = root / 'experiments' / 'operator_queue'
proj = Project(name='minimal', root=root, queue_dir=qdir)
path = qdir / 'hello-progress.yaml'
spec = parse_task_yaml(path, proj)
assert spec.task_id == 'hello-progress', spec
print('ok', spec.task_id)
"@
    if ($LASTEXITCODE -ne 0) { throw "example YAML smoke failed" }

    if (-not $NoLint) {
        Write-Host "==> ruff check" -ForegroundColor Cyan
        uv run ruff check tqdaemon/ tests/ scripts/
        if ($LASTEXITCODE -ne 0) { throw "ruff check failed" }
        Write-Host "==> ruff format check" -ForegroundColor Cyan
        uv run ruff format --check tqdaemon/ tests/ scripts/
        if ($LASTEXITCODE -ne 0) { throw "ruff format check failed" }
        Write-Host "==> mypy (worker core + extracts)" -ForegroundColor Cyan
        uv run mypy
        if ($LASTEXITCODE -ne 0) { throw "mypy failed" }
        if ($node -and (Test-Path (Join-Path $root "node_modules/.bin"))) {
            Write-Host "==> eslint (web UI)" -ForegroundColor Cyan
            npm run -s lint
            if ($LASTEXITCODE -ne 0) { throw "eslint failed" }
            Write-Host "==> tsc --checkJs (// @ts-check files)" -ForegroundColor Cyan
            npm run -s typecheck
            if ($LASTEXITCODE -ne 0) { throw "tsc typecheck failed" }
        } else {
            $skipped += "eslint/tsc (run npm ci)"
        }
        Write-Host "==> progressive annotation hints (advisory)" -ForegroundColor Cyan
        uv run ruff check tqdaemon/ tests/ scripts/ --select ANN --exit-zero --output-format concise
    }

    Write-Host "==> generated docs" -ForegroundColor Cyan
    uv run python scripts/build_docs.py --check
    if ($LASTEXITCODE -ne 0) { throw "help bundle is stale (run scripts/build_docs.py)" }
    uv run python scripts/check_docs.py
    if ($LASTEXITCODE -ne 0) { throw "check_docs failed" }

    if (-not $NoTest) {
        # fast: quick lane; full: also the slow tests (so the coverage floor measures them); nightly: everything
        # else, including the quarantined flaky tests (they run nowhere else).
        $marker = switch ($Mode) {
            "fast" { "not stress and not slow and not nightly and not flaky" }
            "full" { "not stress and not nightly and not flaky" }
            default { "stress or slow or nightly or flaky" }
        }
        $targets = @("tests/")
        $runTests = $true
        if ($Incremental) {
            $sel = uv run python scripts/ci_select.py plan --lane $Mode | ConvertFrom-Json
            if ($LASTEXITCODE -ne 0) { throw "ci_select plan failed" }
            Write-Host "==> incremental: $($sel.mode) ($($sel.reason))" -ForegroundColor Cyan
            if ($sel.mode -eq "skip") { $runTests = $false }
            elseif ($sel.mode -eq "partial") { $targets = @($sel.tests) }
        }
        $partial = $targets[0] -ne "tests/"
        Write-Host "==> pytest (-m `"$marker`")" -ForegroundColor Cyan
        $pytestArgs = @("pytest") + $targets + @("-q", "-m", $marker, "--durations=20", "--ff")
        if (-not $Serial -and $Workers -gt 0 -and $Mode -ne "nightly") {  # stress fixtures stay serial
            $pytestArgs += @("-n", "$Workers")
        }
        if ($Mode -eq "full" -and -not $partial) {  # a partial run cannot meet the coverage floor  # Wave G: nightly runs only the stress/slow/flaky subset - its coverage meant nothing
            $pytestArgs += @("--cov=tqdaemon", "--cov-report=term-missing")
        }
        if ($Mode -eq "full" -and -not $partial) {
            $pytestArgs += @("--cov-fail-under=64")  # nightly runs only stress/slow tests
        }
        if ($MaxFail -gt 0) { $pytestArgs += "--maxfail=$MaxFail" }
        # Timing tests (real processes, sockets, deadlines) run in a second, serial pass: in the parallel pass they
        # competed with the lane's own workers and failed on a busy host (0.15.0 private check).
        $timingPass = $runTests -and ($pytestArgs -contains "-n") -and $Mode -ne "nightly"
        if ($timingPass) { $pytestArgs[$pytestArgs.IndexOf("-m") + 1] = "($marker) and not timing" }
        if ($runTests) {
            uv run @pytestArgs
            $pytestExit = $LASTEXITCODE
            if ($timingPass -and ($pytestExit -eq 0 -or $pytestExit -eq 1 -or $pytestExit -eq 5)) {
                Write-Host "==> pytest timing tests (serial)" -ForegroundColor Cyan
                uv run pytest @targets -q -m "($marker) and timing" --durations=10 -p no:randomly
                $timingExit = $LASTEXITCODE
                # combine: any failure wins; "nothing collected" only when both collected nothing
                if ($timingExit -eq 1 -or $pytestExit -eq 1) { $pytestExit = 1 }
                elseif ($pytestExit -eq 5) { $pytestExit = $timingExit }
                elseif ($timingExit -ne 0 -and $timingExit -ne 5) { $pytestExit = $timingExit }
            }
            # 5 = nothing collected: the selected files hold only tests this lane deselects
            $ok = $pytestExit -eq 0 -or ($partial -and $pytestExit -eq 5)
            # A run that finished (1 = some tests failed, no -MaxFail cut-off) proved the rest pass on these inputs:
            # record them, so the next run is the changed tests plus pytest's last failures, not the whole lane.
            if ($Incremental -and ($ok -or ($pytestExit -eq 1 -and $MaxFail -eq 0))) {
                uv run python scripts/ci_select.py record --lane $Mode
                if ($LASTEXITCODE -ne 0) { throw "ci_select record failed" }
            }
            if (-not $ok) { throw "pytest failed" }
        }
    }

    if ($Mode -eq "full" -or $Mode -eq "nightly") {
        Write-Host "==> package build" -ForegroundColor Cyan
        uv build
        if ($LASTEXITCODE -ne 0) { throw "uv build failed" }
        Write-Host "==> dependency consistency" -ForegroundColor Cyan
        uv pip check
        if ($LASTEXITCODE -ne 0) { throw "uv pip check failed" }
        # Known-vulnerable dependencies (needs network). Advisory in `full`; the nightly lane FAILS on a finding.
        # (npm audit used --omit=dev, but every JS package here is dev tooling, so it used to check nothing.)
        Write-Host "==> pip-audit / npm audit" -ForegroundColor Cyan
        # Native stderr -> ErrorRecord under 2>&1; with $ErrorActionPreference=Stop that aborts
        # the advisory full-lane scan (F-295). Soften only for these install/audit tools.
        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            # Wave G: audit the project's locked dependencies (bare `uvx pip-audit` audited uvx's own throwaway env).
            $reqFile = Join-Path ([IO.Path]::GetTempPath()) "tqdaemon-ci-requirements.txt"
            & uv export --frozen --no-hashes --no-emit-project --all-groups -o $reqFile 2>&1 | Out-Null
            # The export pins every package, so --no-deps loses nothing; --disable-pip refuses to run without it.
            $pipAudit = (& uvx pip-audit -r $reqFile --no-deps --disable-pip 2>&1 | ForEach-Object { "$_" }) -join "`n"
            Write-Host $pipAudit
            if ($Mode -eq "nightly" -and $pipAudit -match "Found \d+ known vulnerabilit") { throw "pip-audit found known vulnerabilities" }
            if ($pipAudit -notmatch "known vulnerabilit") {
                if ($Mode -eq "nightly") { throw "pip-audit did not run" }
                Write-Warning "pip-audit did not run: Python dependencies were not checked"
            }
            if ($node) {
                & npm audit --audit-level=high 2>&1 | ForEach-Object { Write-Host "$_" }
                if ($Mode -eq "nightly" -and $LASTEXITCODE -ne 0) { throw "npm audit found high-severity issues" }
            }
        } finally {
            $ErrorActionPreference = $prevEap
        }
        # F-290: light secret scan (skip if gitleaks missing).
        Write-Host "==> secret scan (advisory)" -ForegroundColor Cyan
        if (Get-Command gitleaks -ErrorAction SilentlyContinue) {
            gitleaks detect --no-git -v 2>&1 | Write-Host
        } else {
            Write-Host "gitleaks not installed; skipped" -ForegroundColor Yellow
        }
        Write-Host "==> tq doctor" -ForegroundColor Cyan
        $doctorHome = Join-Path ([IO.Path]::GetTempPath()) "tqdaemon-ci-doctor"  # $env:TEMP is unset on Linux
        New-Item -ItemType Directory -Force -Path $doctorHome | Out-Null
        $env:TQDAEMON_HOME = $doctorHome
        uv run tq doctor --json
        if ($LASTEXITCODE -ne 0) { throw "tq doctor failed" }
    }

    if ($Mode -eq "nightly") {
        Write-Host "==> scale benchmark (N=20000)" -ForegroundColor Cyan
        uv run python scripts/bench_scale.py 20000
        if ($LASTEXITCODE -ne 0) { throw "scale benchmark failed" }
    }

    if ($skipped.Count -gt 0) {
        Write-Host "==> skipped toolchains: $($skipped -join '; ')" -ForegroundColor Yellow
    }
    Write-Host "==> OK" -ForegroundColor Green
} finally {
    Pop-Location
}
