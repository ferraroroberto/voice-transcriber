# Pre-ship verification gate.
#
# Runs the full validation pipeline locally before a change is declared
# "done": byte-compile, the static ratchet (no new duplicate block, unused
# import/variable, ruff B or S finding beyond .static-ratchet-baseline.json; exit 3 = a detector could
# not run = NOT CONFIRMED, which fails), the docs ratchet (README within 40 KiB and no
# new history marker in README/docs beyond .docs-ratchet-baseline.json; same exit-3
# rule), the structure ratchet (no file, function or directory past its limit, no
# src/ -> app/ import and no root folder outside the declared shape, beyond
# .structure-ratchet-baseline.json; exit 3 fails too), the conventions ratchet (no
# rule's hit count -- no-window, logging-not-print, no-drive-path -- above
# .conventions-ratchet-baseline.json; exit 3 fails too), the comment ratchet (no file's
# count of issue references in comments above .comment-ratchet-baseline.json; exit 3
# fails too), the instruction ratchet (no instruction-file rule above
# .instruction-ratchet-baseline.json and no file past its size cap; exit 3 fails too),
# the doc references ratchet (every repo path, module and port README.md, CLAUDE.md and
# docs/ name resolves, beyond .doc-refs-ratchet-baseline.json; exit 3 fails too), the
# dead code ratchet (no function, class or method nothing references, beyond
# .dead-code-ratchet-baseline.json; exit 3 fails too), the runtime write ratchet (no
# file's count of write targets resolving under a code folder above
# .runtime-write-ratchet-baseline.json; exit 3 fails too), the usage track ratchet (no
# control, sheet or built id above .usage-track-ratchet-baseline.json, the usage log
# wired; exit 3 fails too), the UX surface ratchet (every surface root carries a
# data-surface id with an entry in docs/ux-surfaces.yaml, the map renders and its
# generated page is not committed, beyond .ratchets/ux-surface.json; exit 3
# fails too), the request budget ratchet (no file's count of fixed-rate polls, short polls,
# unwatched loops, default-pool work or a missing timing middleware above
# .request-budget-ratchet-baseline.json; exit 3 fails too), the windows-only ratchet (no
# test that needs Windows lacks the windows_only marker or a platform guard, beyond
# .windows-only-ratchet-baseline.json; exit 3 fails too), the probe fake ratchet (no
# process or port probe without a fake per platform beyond .ratchets/probe-fake.json, and
# no probe changed without its test; exit 3 fails too), the install standard ratchet (no
# installer module, migration table or playbook section missing beyond
# .ratchets/install-standard.json; exit 3 fails too), the personal data ratchet (no
# tracked file's personal-data count above .ratchets/personal-data.json; exit 3, which
# includes a missing term list, fails too), the port host ratchet (no script or code
# file's count of port, host or hub-address literals above .ratchets/port-host.json;
# exit 3 fails too), the clean tree ratchet (a disposable webapp start writes no path
# into the work tree beyond .ratchets/clean-tree.json; exit 3 fails too), the non-e2e pytest suite
# (recorded in the run ledger), the test value ratchet (no new test module without shown value,
# the `new-test-value` rule alone, beyond .ratchets/test-value.json; exit 3 fails too), then
# the Playwright e2e suite (Chromium + WebKit/iPhone projections) on two workers,
# each against its own disposable webapp on a free port. The e2e stage is routed by the diff
# (scripts/e2e_route.py over the .fleet.toml [e2e] rules): nothing for a
# docs/backend-only diff, a smoke target or one surface's slice for a narrow one,
# and the whole suite for anything the router cannot read.
#
# Usage:
#   C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe -File scripts/verify-before-ship.ps1
#   (never bare pwsh -- it's a 0-byte WindowsApps reparse stub on this machine that fails non-interactively)
#
# A tray on :8443 may be running or not — autoboot picks a free port for
# each disposable webapp and tears it down on exit, so the running tray
# is never touched. Exits non-zero on the first failure with the offending
# output left visible.
#
# Verdict line: the last stdout line is `GATE-RESULT: PASS` or `GATE-RESULT: FAIL`
# on every path that can still run code. Never pipe the gate when its exit code
# matters (a pipeline reports its last command's status, so `... | tail -40` turns
# a red run green); a caller that cannot avoid a pipe asserts on that line. A run
# with no such line is not a pass.

$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
$python = Join-Path $repoRoot ".venv\Scripts\python.exe"
$sw = [System.Diagnostics.Stopwatch]::StartNew()

# gate-verdict:begin
# The verdict is the last stdout line of every path that can still run code. A
# terminating error under the "Stop" preference above would otherwise print to
# stderr only and exit 1, leaving a piped caller an empty, apparently clean run,
# so the trap reports it on stdout first. Exit codes stay 0 (pass) and 1 (fail).
function Write-GateResult($verdict) {
    Write-Host "GATE-RESULT: $verdict"
}

function Complete-Gate([int]$Code) {
    Write-GateResult $(if ($Code -eq 0) { "PASS" } else { "FAIL" })
    exit $Code
}

trap {
    Write-Host ""
    Write-Host "[FAIL] the gate aborted on an unhandled error:" -ForegroundColor Red
    Write-Host ("       {0}" -f $_.Exception.Message) -ForegroundColor Red
    Complete-Gate 1
}

function Fail($message) {
    Write-Host ""
    Write-Host "[X] $message" -ForegroundColor Red
    Write-Host ("Failed after {0:n1}s." -f $sw.Elapsed.TotalSeconds) -ForegroundColor Red
    Complete-Gate 1
}
# gate-verdict:end

if (-not (Test-Path $python)) {
    Fail ".venv missing -- run setup.bat first."
}

Push-Location $repoRoot

. (Join-Path $PSScriptRoot "box_lock_gate.ps1"); Enter-BoxLockGate
try {
    Write-Host "==> py_compile (app, src, tests)..." -ForegroundColor Cyan
    & $python -m compileall -q app src tests
    if ($LASTEXITCODE -ne 0) { Fail "byte-compile failed." }

    # Call the wrapper, never fleet_ratchets.static_ratchet: the wrapper maps exit 3 to a
    # failure (tests/unit/gate/test_static_ratchet_gate.py pins it). Whole tree, never routed.
    Write-Host "==> static ratchet (duplicates, unused imports/variables, ruff B/S findings)..." -ForegroundColor Cyan
    & $python -m scripts.gates.static_ratchet_gate
    if ($LASTEXITCODE -ne 0) { Fail "static ratchet failed (new finding, or a detector could not run)." }

    # Same rule for the docs ratchet: the wrapper maps exit 3 (docs unreadable) to a
    # failure (tests/unit/gate/test_docs_ratchet_gate.py pins it). Whole tree, never routed.
    Write-Host "==> docs ratchet (README size, history markers in docs)..." -ForegroundColor Cyan
    & $python -m scripts.gates.docs_ratchet_gate
    if ($LASTEXITCODE -ne 0) { Fail "docs ratchet failed (README grew, a doc gained a history marker, or the docs could not be read)." }

    # Structure ratchet: fails on a file, function or directory over its limit, a
    # src/ module importing app/, or a root folder outside the declared shape, beyond
    # .structure-ratchet-baseline.json. Exit 3 (a file could not be measured, or an
    # unknown shape) is its own failure, never a pass or a skip. It reads the whole
    # tree, so it is not path-routed.
    Write-Host "==> structure ratchet (file size, function length, flat dirs, layers, root layout)..." -ForegroundColor Cyan
    & $python -m fleet_ratchets.structure_ratchet
    $structureExit = $LASTEXITCODE
    if ($structureExit -eq 3) { Fail "structure ratchet NOT CONFIRMED (a file could not be measured, or the shape is unknown)." }
    if ($structureExit -ne 0) { Fail "structure ratchet failed (a new or grown offender, a root folder outside the shape, or a bad table or baseline)." }

    # Conventions ratchet: fleet conventions held as baselined `ast` rules. Call the
    # wrapper, never fleet_ratchets.conventions_ratchet: the wrapper maps exit 3 (a file
    # could not be parsed) to a failure (tests/unit/gate/test_static_ratchet_gate.py pins
    # it). Whole tree, never routed.
    Write-Host "==> conventions ratchet (no-window, logging-not-print, no-drive-path)..." -ForegroundColor Cyan
    & $python -m scripts.gates.conventions_ratchet_gate
    if ($LASTEXITCODE -ne 0) { Fail "conventions ratchet failed (a rule's hits rose, or a file could not be parsed)." }

    # Comment ratchet: issue references in product-code comments. Call the wrapper,
    # never fleet_ratchets.comment_ratchet: the wrapper maps exit 3 (a file could not be
    # scanned) to a failure (tests/unit/ratchets/test_ratchet_stages.py pins it). Whole
    # tree, never routed.
    Write-Host "==> comment ratchet (issue references in comments)..." -ForegroundColor Cyan
    & $python -m scripts.gates.comment_ratchet_gate
    if ($LASTEXITCODE -ne 0) { Fail "comment ratchet failed (a file gained an issue reference in a comment, or a file could not be scanned)." }

    # Instruction ratchet: the prompt audit's deterministic rules over CLAUDE.md and
    # AGENTS.md. Call the wrapper, never fleet_ratchets.instruction_ratchet: the wrapper maps
    # exit 3 (a file could not be read) to a failure (tests/unit/ratchets/test_ratchet_stages.py
    # pins it). Whole tree, never routed.
    Write-Host "==> instruction ratchet (rules and size caps over CLAUDE.md / AGENTS.md)..." -ForegroundColor Cyan
    & $python -m scripts.gates.instruction_ratchet_gate
    if ($LASTEXITCODE -ne 0) { Fail "instruction ratchet failed (a rule's count rose, a file passed its size cap, or a file could not be read)." }

    # Doc references ratchet: a path, module or port the docs name that no longer exists.
    # Call the wrapper, never fleet_ratchets.doc_refs_ratchet: the wrapper maps exit 3 (a doc
    # could not be read) to a failure (tests/unit/ratchets/test_ratchet_stages.py pins it).
    # Whole tree, never routed: a code change can strand a reference without touching the doc.
    Write-Host "==> doc references ratchet (paths, modules and ports named in the docs)..." -ForegroundColor Cyan
    & $python -m scripts.gates.doc_refs_ratchet_gate
    if ($LASTEXITCODE -ne 0) { Fail "doc references ratchet failed (a doc names something that does not exist, or a doc could not be read)." }

    # Dead code ratchet: a definition no tracked Python file reads. Call the wrapper, never
    # fleet_ratchets.dead_code_ratchet: the wrapper maps exit 3 (a .py file could not be parsed)
    # to a failure (tests/unit/ratchets/test_ratchet_stages.py pins it). Whole tree, never
    # routed: deleting the last caller in one file strands a definition in another.
    Write-Host "==> dead code ratchet (definitions nothing references)..." -ForegroundColor Cyan
    & $python -m scripts.gates.dead_code_ratchet_gate
    if ($LASTEXITCODE -ne 0) { Fail "dead code ratchet failed (an unreferenced definition, or a Python file could not be parsed)." }

    # Runtime write ratchet: a write target resolving under a code folder. Call the wrapper:
    # it maps exit 3 (a new target it cannot resolve) to a failure
    # (tests/unit/ratchets/test_ratchet_stages.py pins it). Whole tree, never routed.
    Write-Host "==> runtime write ratchet (writes resolving under a code folder)..." -ForegroundColor Cyan
    & $python -m scripts.gates.runtime_write_ratchet_gate
    if ($LASTEXITCODE -ne 0) { Fail "runtime write ratchet failed (a file gained a write under a code folder, or a target could not be resolved)." }

    # Usage track ratchet: a control with no constant tracking id, a <dialog> with no
    # data-track-view, a built id, or an app that does not reach its usage log. Call the
    # wrapper: it maps exit 3 (a file could not be read or closed) to a failure
    # (tests/unit/ratchets/test_ratchet_stages.py pins it). Whole tree, never routed.
    Write-Host "==> usage track ratchet (tracked controls, sheets and ids, usage log wired)..." -ForegroundColor Cyan
    & $python -m scripts.gates.usage_track_ratchet_gate
    if ($LASTEXITCODE -ne 0) { Fail "usage track ratchet failed (an untracked control or sheet, a built id, the usage log not wired, or a file could not be read)." }

    # UX surface ratchet: a surface root with no data-surface id, an id with no entry in
    # docs/ux-surfaces.yaml, an entry no element carries, one id on two surfaces, a link to
    # no entry, a map that cannot be rendered, or a committed docs/ux-surface-map.md page
    # (generated on demand, never committed). Call the
    # wrapper: it maps exit 3 (a file could not be read or closed) to a failure
    # (tests/unit/ratchets/test_ratchet_stages.py pins it). Whole tree, never routed.
    Write-Host "==> ux surface ratchet (surface ids and the map)..." -ForegroundColor Cyan
    & $python -m scripts.gates.ux_surface_ratchet_gate
    if ($LASTEXITCODE -ne 0) { Fail "ux surface ratchet failed (an unmarked, unmapped, stale or duplicate surface, a map that cannot be rendered, a committed generated page, or a file could not be read)." }

    # Design lint: a new design-system contract finding, or a vendored UI file edited here, fails the ship; exit 3 (not confirmed) fails too.
    Write-Host "==> design lint ratchet (design contracts, vendored bytes)..." -ForegroundColor Cyan
    & $python -m fleet_ratchets.design_lint_ratchet
    if ($LASTEXITCODE -ne 0) { Fail "design lint ratchet failed or was NOT CONFIRMED." }

    # Request budget ratchet: a fixed-rate browser poll, a poll under 2 s, an unwatched
    # server loop, a directory scan in a handler, default-pool work, a missing timing
    # middleware. Call the wrapper: it maps exit 3 (a file could not be read or parsed) to a
    # failure (tests/unit/ratchets/test_ratchet_stages.py pins it). Whole tree, never routed.
    Write-Host "==> request budget ratchet (polls, loops, pools, timing middleware)..." -ForegroundColor Cyan
    & $python -m scripts.gates.request_budget_ratchet_gate
    if ($LASTEXITCODE -ne 0) { Fail "request budget ratchet failed (a rule's hits rose, or a file could not be read or parsed)." }

    # Windows-only ratchet: a test that needs Windows with no `windows_only` marker or
    # platform guard turns the Mac nightly red. Call the wrapper, never
    # fleet_ratchets.windows_only_ratchet: the wrapper maps exit 3 (a test module could not be
    # read or parsed) to a failure (tests/unit/ratchets/test_ratchet_stages.py pins it). Whole
    # tree, never routed.
    Write-Host "==> windows only ratchet (Windows-only tests carry the marker or a guard)..." -ForegroundColor Cyan
    & $python -m scripts.gates.windows_only_ratchet_gate
    if ($LASTEXITCODE -ne 0) { Fail "windows only ratchet failed (an unmarked Windows-only test, or a test module could not be read or parsed)." }

    # Probe fake ratchet: a process, port or listener probe with no per-platform fake, or
    # changed with no change to a test reaching it. Call the wrapper, never
    # fleet_ratchets.probe_fake_ratchet: the wrapper maps exit 3 (git or a file could not be
    # read) to a failure (tests/unit/ratchets/test_ratchet_stages.py pins it). It diffs against
    # origin/main, so a shallow checkout cannot run it. Whole tree, never routed.
    Write-Host "==> probe fake ratchet (process and port probes faked per platform)..." -ForegroundColor Cyan
    & $python -m scripts.gates.probe_fake_ratchet_gate
    if ($LASTEXITCODE -ne 0) { Fail "probe fake ratchet failed (a probe lacks a platform fake, or git or a file could not be read)." }

    # Install standard ratchet: an installer module missing or behind the scaffold's, an
    # [install.migrate] that does not parse, or a docs/install.md without its Install,
    # Update and Migrate sections. Exit 3 (a piece could not be checked) is its own
    # failure, never a pass or a skip. Whole tree, never routed.
    Write-Host "==> install standard ratchet (installer modules, migration table, playbook sections)..." -ForegroundColor Cyan
    & $python -m fleet_ratchets.install_standard_ratchet
    $installExit = $LASTEXITCODE
    if ($installExit -eq 3) { Fail "install standard ratchet NOT CONFIRMED (a piece of the install standard could not be checked)." }
    if ($installExit -ne 0) { Fail "install standard ratchet failed (a piece of the install standard is missing, or a bad table or baseline)." }

    # Personal data ratchet: a local path, personal email, handle default or term-list word
    # in a tracked file. The output names file, line and rule, never the matched text. Exit 3
    # (no term list, or a file could not be read) is its own failure, never a pass or a skip.
    # Whole tree, never routed.
    Write-Host "==> personal data ratchet (no personal data in tracked files)..." -ForegroundColor Cyan
    & $python -m fleet_ratchets.personal_data_ratchet
    $personalExit = $LASTEXITCODE
    if ($personalExit -eq 3) { Fail "personal data ratchet NOT CONFIRMED (a term rule had no term list, or a file could not be read)." }
    if ($personalExit -ne 0) { Fail "personal data ratchet failed (a file gained personal data, or a bad table, term list or baseline)." }

    # Opt-in via .fleet.toml [security_ratchet]. Maintained scanners (ruff bandit codes, Semgrep,
    # pip-audit, gitleaks) keyed into one baseline: exit 1 is a new High finding, or a new finding in a touched
    # file; exit 3 is "not confirmed" (a listed scanner missing or silent). Both fail.
    Write-Host "==> security ratchet..." -ForegroundColor Cyan
    & $python -m fleet_ratchets.security_ratchet
    if ($LASTEXITCODE -eq 3) { Fail "security ratchet NOT CONFIRMED (exit 3) -- a listed scanner is not installed or did not answer." }
    if ($LASTEXITCODE -ne 0) { Fail "security ratchet failed (see findings above)." }

    # Port host ratchet: a port, LAN host or local hub address written in a script or code
    # file. Exit 3 (the tree could not be read through) is its own failure, never a pass.
    # Whole tree, never routed.
    Write-Host "==> port host ratchet (no new port, host or hub-address literal)..." -ForegroundColor Cyan
    & $python -m fleet_ratchets.port_host_ratchet
    $portHostExit = $LASTEXITCODE
    if ($portHostExit -eq 3) { Fail "port host ratchet NOT CONFIRMED (a file could not be listed, read or parsed)." }
    if ($portHostExit -ne 0) { Fail "port host ratchet failed (a file gained a port, host or hub-address literal, or a bad table or baseline)." }

    # Clean tree ratchet: a start that writes into the work tree breaks the next
    # `git pull --ff-only`. It boots a disposable webapp once ([clean_tree_ratchet] smoke).
    # Exit 3 (git unusable, or the smoke did not start) is its own failure, never a pass.
    Write-Host "==> clean tree ratchet (a start leaves git status unchanged)..." -ForegroundColor Cyan
    & $python -m fleet_ratchets.clean_tree_ratchet
    $cleanTreeExit = $LASTEXITCODE
    if ($cleanTreeExit -eq 3) { Fail "clean tree ratchet NOT CONFIRMED (the smoke or the tree could not be observed)." }
    if ($cleanTreeExit -ne 0) { Fail "clean tree ratchet failed (the start wrote a path, or a bad table or baseline)." }

    Write-Host "==> glossary ratchet (no new use of an avoided word)..." -ForegroundColor Cyan
    & $python -m fleet_ratchets.glossary_ratchet
    if ($LASTEXITCODE -ne 0) { Fail "glossary ratchet failed or was NOT CONFIRMED." }

    # Runtime write probe, first half: what already sits untracked or ignored under the
    # code folders, so the probe after the test runs names only what they wrote.
    $runtimeSnapshot = Join-Path ([IO.Path]::GetTempPath()) "runtime-write-snapshot-$PID.json"
    Write-Host "==> runtime write probe (snapshot)..." -ForegroundColor Cyan
    & $python -m fleet_ratchets.runtime_write_ratchet --snapshot $runtimeSnapshot
    if ($LASTEXITCODE -ne 0) { Fail "runtime write probe could not take its snapshot (exit $LASTEXITCODE)." }

    # The unit run is recorded in the run ledger, which the test value ratchet reads right after.
    # The ledger is this machine's history, shared by every worktree, so it sits outside the tree.
    Write-Host "==> pytest (non-e2e)..." -ForegroundColor Cyan
    $tvState = & $python -c "from src.runtime_data import runtime_data_dir; print(runtime_data_dir('voice-transcriber') / 'test-value')"
    if ($LASTEXITCODE -ne 0 -or -not $tvState) { Fail "the test value state folder could not be resolved." }
    $tvLedger = Join-Path $tvState "gate-unit-ledger.jsonl"
    $tvRun = [guid]::NewGuid().ToString("N")
    & $python scripts/ledger/unit_ledger.py run --ledger $tvLedger --label gate --run-id $tvRun -- $python -m pytest -q -p scripts.ledger.unit_ledger_pytest --ignore=tests/e2e
    if ($LASTEXITCODE -ne 0) {
        # The ledger wrapper hands its child no std handles, so the run above prints nothing:
        # a red run repeats unwrapped to show what failed.
        & $python -m pytest -q --ignore=tests/e2e
        Fail "non-e2e pytest suite failed."
    }

    Write-Host "==> test value ratchet (a new test module shows its value)..." -ForegroundColor Cyan
    # The ratchet gets a copy of the spawn probe from outside the tree: loaded from inside it, the
    # probe's own lines count as covered source no other module has, and every new module passes.
    $tvProbe = Join-Path $tvState "spawn_probe"
    New-Item -ItemType Directory -Force $tvProbe | Out-Null
    Copy-Item -Force scripts/ledger/spawn_probe/sitecustomize.py $tvProbe
    & $python -m fleet_ratchets.test_value_ratchet --rules new-test-value --ledger $tvLedger --run-id $tvRun --coverage-map (Join-Path $tvState "test-value-coverage-map.json") --probe-dir $tvProbe
    $testValueExit = $LASTEXITCODE
    if ($testValueExit -eq 3) { Fail "test value ratchet NOT CONFIRMED (no ledger run, coverage map or merge base to judge by)." }
    if ($testValueExit -ne 0) { Fail "test value ratchet failed (a new test module shows no value, or a bad table or baseline)." }

    # Diff-proportionate e2e: scripts/e2e_route.py wraps classify_e2e.py and
    # owns the fail-safe -- a router error, no verdict or an unknown tier is `full`,
    # never less. The only doubt left here is the wrapper dying before it prints a
    # tier, which also runs the whole suite. So does any run with CI=true.
    $tier = "full"; $e2eTarget = "tests/e2e"; $e2eBrowsers = ""
    if ($env:CI -eq "true") {
        $routeReason = "CI=true always runs the full e2e suite"
    } else {
        $routeReason = "e2e router gave no verdict -- running the full suite (fail-safe)"
        $routeOut = & $python -m scripts.e2e_route
        $routeExit = $LASTEXITCODE
        $kv = @{}
        foreach ($line in $routeOut) {
            if ($line -match '^(E2E_[A-Z_]+)=(.*)$') { $kv[$matches[1]] = $matches[2] }
        }
        if ($routeExit -eq 0 -and $kv["E2E_TIER"]) {
            $tier = $kv["E2E_TIER"]
            $e2eTarget = $kv["E2E_PYTEST_TARGET"]
            $e2eBrowsers = $kv["E2E_BROWSERS"]
            $routeReason = $kv["E2E_REASON"]
        }
    }

    # webkit-budget-covered:begin
    # True only when the e2e leg's own report shows the request-budget test ran and
    # passed on WebKit. A narrowed leg, a skipped test, a renamed module or an
    # unreadable report all answer false, so the WebKit stage below still runs.
    function Test-LegRanWebkitBudget([string]$Report) {
        try { [xml]$junit = Get-Content -LiteralPath $Report -Raw -Encoding UTF8 } catch { return $false }
        if ($null -eq $junit) { return $false }
        $cases = @($junit.SelectNodes("//testcase[@classname='tests.e2e.webapp.test_request_budget']") |
            Where-Object { $_.name -like '*`[webkit*' })
        if ($cases.Count -eq 0) { return $false }
        return @($cases | Where-Object { $_.SelectNodes("failure|error|skipped").Count -gt 0 }).Count -eq 0
    }
    # webkit-budget-covered:end
    $legReport = Join-Path ([IO.Path]::GetTempPath()) "vt-e2e-leg-$PID.xml"
    Remove-Item -LiteralPath $legReport -ErrorAction SilentlyContinue

    if ($tier -eq "skip") {
        Write-Host "==> pytest e2e: skipped, diff touches no e2e surface" -ForegroundColor Cyan
        Write-Host "    reason: $routeReason" -ForegroundColor DarkGray
        $e2eExit = 0
    } else {
        Write-Host "==> pytest e2e ($tier, Chromium + WebKit/iPhone unless narrowed, auto-booted)..." -ForegroundColor Cyan
        Write-Host "    reason: $routeReason" -ForegroundColor DarkGray
        # A `surface` slice over several modules arrives space-joined; pytest needs
        # each as its own argument. No browser named = the conftest's both projections.
        $e2eArgs = @($e2eTarget -split '\s+' | Where-Object { $_ })
        # Two workers, each with its own disposable webapp (pytest-xdist). Passed here
        # only: a bare run, the design review and the Mac nightly stay serial.
        $e2eArgs += @("-n", "2")
        foreach ($b in ($e2eBrowsers -split ',' | Where-Object { $_ })) {
            $e2eArgs += @("--browser", $b)
        }
        $env:VT_E2E_AUTOBOOT = "1"
        $env:VT_E2E_ROUTE_TIER = $tier
        try {
            # The plugin appends this run's per-test timings to the primary
            # checkout's `[e2e] progress_log` for /e2e-audit.
            & $python -m pytest @e2eArgs -q -p tests.e2e._progress_log "--junitxml=$legReport"
            $e2eExit = $LASTEXITCODE
        }
        finally {
            Remove-Item Env:\VT_E2E_AUTOBOOT, Env:\VT_E2E_ROUTE_TIER -ErrorAction SilentlyContinue
        }
    }
    if ($e2eExit -ne 0) { Fail "Playwright e2e suite failed." }

    if ($tier -eq "skip") {
        Write-Host "[SKIP] request budget on webkit - no e2e surface touched" -ForegroundColor DarkGray
    }
    elseif ($tier -eq "static") {
        Write-Host "[SKIP] request budget on webkit - an inert-asset diff runs only the smoke target" -ForegroundColor DarkGray
    }
    elseif (Test-LegRanWebkitBudget $legReport) {
        Write-Host "[SKIP] request budget on webkit - the e2e leg above ran it on WebKit and it passed" -ForegroundColor DarkGray
    }
    else {
        # The Mac nightly runs the request-budget tests on WebKit, so a leg that did
        # not prove it ran them there runs them here. 0 passed; 4 (WebKit not
        # installed) and 5 (the repo has no budget test) are "not run", printed as
        # such and never as a pass; anything else, 3 (not confirmed) included, fails.
        Write-Host "==> request budget on webkit..." -ForegroundColor Cyan
        $env:VT_E2E_AUTOBOOT = "1"
        try {
            & $python "scripts/tools/webkit_budget_check.py"
            $webkitBudget = $LASTEXITCODE
        }
        finally {
            Remove-Item Env:\VT_E2E_AUTOBOOT -ErrorAction SilentlyContinue
        }
        if ($webkitBudget -eq 4) {
            Write-Host "[NOT RUN] request budget on webkit - WebKit is not installed here, so the nightly's engine was not checked" -ForegroundColor Yellow
        }
        elseif ($webkitBudget -eq 5) {
            Write-Host "[NOT RUN] request budget on webkit - no request-budget test in this repo" -ForegroundColor Yellow
        }
        elseif ($webkitBudget -ne 0) {
            Fail "request budget on webkit failed (exit $webkitBudget): a budget test failed on WebKit, or the run could not be confirmed."
        }
    }

    Remove-Item -LiteralPath $legReport -ErrorAction SilentlyContinue

    # Runtime write probe, second half: any file the unit and e2e runs left under a code folder.
    Write-Host "==> runtime write probe..." -ForegroundColor Cyan
    & $python -m fleet_ratchets.runtime_write_ratchet --probe $runtimeSnapshot
    $probeExit = $LASTEXITCODE
    if ($probeExit -eq 3) { Fail "runtime write probe NOT CONFIRMED (the snapshot could not be read)." }
    if ($probeExit -ne 0) { Fail "runtime write probe failed: the test runs left a file under a code folder." }
}
finally {
    Pop-Location
}

$sw.Stop()
Write-Host ""
Write-Host ("[OK] Ready to ship -- all checks passed in {0:n1}s." -f $sw.Elapsed.TotalSeconds) -ForegroundColor Green
Complete-Gate 0
