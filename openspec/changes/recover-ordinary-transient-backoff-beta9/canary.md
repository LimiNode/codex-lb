# Canary runbook for the ordinary beta.9 correction

Use an owner-approved maintenance window. Keep a second PowerShell terminal
independent of Codex Desktop open for recovery. The desktop client relies on
the service being replaced.
From that terminal, run `docker context show`, `docker version` and section 1
before pausing the agents. Keep this runbook locally available there.

The [isolated rehearsal](canary-rehearsal.log) used the pinned images and
synthetic data. It checked drain, backup and restore, readiness in each
image, and account, credential, settings and sticky-owner preservation.

The observed instance is a standalone Docker container named `codex-lb`. It
has no Compose labels and uses the bridge network, default entry point,
restart policy `no`, ports `0.0.0.0:2455` and `127.0.0.1:1455`, and
`CODEX_LB_HTTP_RESPONSES_SESSION_BRIDGE_ENABLED=false`. The named volume
`codex-lb-data` at `/var/lib/codex-lb` stores the SQLite WAL database
`store.db`, the credential key `encryption.key` and other persistent state.
The Alembic revision is `20260913_000000_add_oidc_provider_flow`.

The observed downstream route was `/backend-api/codex/responses` over POST
and WebSocket. A read-only sample of the last 100 request rows showed
`gpt-6.2-sol` with 75 WS→WS and 25 HTTP→WS requests. Persisted settings used
`relative_availability`, sticky threads and WebSocket upstream, with one
ACTIVE and one PAUSED account. The create/stream caps were 8/32, with an
effective recovery reserve of 1. Capacity weighted was the earlier configuration
in the audit.

The [read-only preflight](canary-preflight.md) records the current launch
configuration and comparable request counts. Refresh the baseline before
the maintenance window.

## 1. Check the images and running configuration

```powershell
$OldImage = 'sha256:093344377e618acab906a36a4ed23d23e4b2f0fd2882e38df545b170d4278832'
$NewImage = 'sha256:4e3081a0be2da7361aecd7149450d826c51ff9d1d67717ab97ba31f05ae724df'
$OldRevision = '69f128afcbc616d9f8e924ca6583f7031d75cf82'
$NewRevision = 'c2202103fe70efaa1f4d6f13daffae4fc4b3f67c'
$Name = 'codex-lb'
$Volume = 'codex-lb-data'
$Stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$Parked = "$Name-beta9-$Stamp"

function Invoke-Docker {
    & docker @args
    if ($LASTEXITCODE -ne 0) { throw "Docker $($args[0]) failed ($LASTEXITCODE)" }
}

function Assert-Image([string]$Tag, [string]$Image, [string]$Revision) {
    $metadata = Invoke-Docker image inspect $Tag | ConvertFrom-Json | Select-Object -First 1
    $label = $metadata.Config.Labels.'org.opencontainers.image.revision'
    if ($metadata.Id -ne $Image -or $label -ne $Revision) { throw "Unexpected identity for $Tag" }
    [pscustomobject]@{Tag=$Tag; ImageID=$metadata.Id; OCIRevision=$label}
}
Assert-Image 'ghcr.io/soju06/codex-lb:1.25.0-beta.9' $OldImage $OldRevision
Assert-Image 'liminode/codex-lb:1.25.0-beta.9-ln.5-ordinary' $NewImage $NewRevision

$original = Invoke-Docker inspect $Name | ConvertFrom-Json | Select-Object -First 1
if (-not $original.State.Running -or $original.Image -ne $OldImage) {
    throw 'The verified beta.9 baseline must be running.'
}
$mount = $original.Mounts | Select-Object -First 1
if (@($original.Mounts).Count -ne 1 -or $mount.Name -ne $Volume -or
    $mount.Type -ne 'volume' -or $mount.Destination -ne '/var/lib/codex-lb' -or -not $mount.RW) {
    throw 'The state mount differs from the verified configuration.'
}
if ($original.Config.Env -notcontains 'CODEX_LB_HTTP_RESPONSES_SESSION_BRIDGE_ENABLED=false') {
    throw 'The HTTP bridge setting differs from the verified configuration.'
}
$base = Invoke-Docker image inspect $OldImage | ConvertFrom-Json | Select-Object -First 1
$candidate = Invoke-Docker image inspect $NewImage | ConvertFrom-Json | Select-Object -First 1
$expectedEnv = @($base.Config.Env | Where-Object {
    $_ -notlike 'CODEX_LB_HTTP_RESPONSES_SESSION_BRIDGE_ENABLED=*'
}) + @('CODEX_LB_HTTP_RESPONSES_SESSION_BRIDGE_ENABLED=false')
if (Compare-Object $expectedEnv @($original.Config.Env) -CaseSensitive) {
    throw 'The container has different environment overrides.'
}
foreach ($key in @('Entrypoint','Cmd','User','WorkingDir','Healthcheck','StopSignal','ExposedPorts','Volumes')) {
    $previous = ConvertTo-Json -InputObject $base.Config.$key -Depth 8 -Compress
    foreach ($config in @($original.Config, $candidate.Config)) {
        if ((ConvertTo-Json -InputObject $config.$key -Depth 8 -Compress) -cne $previous) {
            throw "Check the launch setting $key against the pinned beta.9 image."
        }
    }
}
$runners = @(Invoke-Docker ps --filter "volume=$Volume" --format '{{.Names}}')
if ($runners.Count -ne 1 -or $runners[0] -ne $Name) { throw 'Unexpected production volume users.' }
$original.Mounts | Select-Object Name,Destination,Type,RW
$original.HostConfig | Select-Object NetworkMode,RestartPolicy,PortBindings,AutoRemove,
    Privileged,ReadonlyRootfs,CapAdd,CapDrop,SecurityOpt,Memory,MemoryReservation,MemorySwap,
    NanoCpus,CpuShares,CpuQuota,CpuPeriod,CpusetCpus,CpusetMems,PidsLimit,ShmSize,Ulimits,
    Devices,DeviceRequests,Dns,DnsSearch,DnsOptions,ExtraHosts,Init,LogConfig |
    ConvertTo-Json -Depth 6
$original.NetworkSettings.Networks.PSObject.Properties.Name
```

Compare the displayed parameters with the observed values above. If they
drifted, adapt the launch command to the verified configuration before
cutover. Keep both local image IDs throughout the window. Any automatic
updater for this container must remain out of the window.

## 2. Drain, stop and back up A

Pause new requests at the desktop clients. The installed `app.core.prestop`
commits a 30-second drain deadline. Check `in_flight` separately because the
helper can exit successfully after its deadline with active work. Docker
sends SIGTERM with 90 seconds to cover drain and cleanup. After the stop,
the state backup includes the whole volume, including any SQLite sidecars.

```powershell
$Backup = Join-Path $env:LOCALAPPDATA "CodexLB-Canary-Backups/$Stamp"
New-Item -ItemType Directory -Path $Backup -ErrorAction Stop | Out-Null
$identity = [Security.Principal.WindowsIdentity]::GetCurrent().Name
& icacls $Backup /inheritance:r /grant:r "${identity}:(OI)(CI)F"
if ($LASTEXITCODE -ne 0) { throw 'Could not restrict backup directory ACL.' }
Invoke-Docker inspect $Name | Set-Content -Encoding UTF8 (Join-Path $Backup 'container-A.json')

function Get-DrainStatus([string]$Container) {
    Invoke-Docker exec $Container python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:2455/internal/drain/status', timeout=2).read().decode())" |
        ConvertFrom-Json
}
Get-DrainStatus $Name
Invoke-Docker exec $Name python -m app.core.prestop --base-url http://127.0.0.1:2455 --routing-dwell-seconds 0 --drain-timeout-seconds 30
$drain = Get-DrainStatus $Name
if ($drain.checks.in_flight -ne '0') { throw 'Drain still has active work.' }
Invoke-Docker stop --timeout 90 $Name
if (@(Invoke-Docker ps --quiet --filter "volume=$Volume").Count -ne 0) {
    throw 'A container still uses the production volume.'
}

$ReadOnlyState = "type=volume,source=$Volume,target=/state,readonly"
$WritableBackup = "type=bind,source=$Backup,target=/backup"
Invoke-Docker run --rm --pull never --network none --user 0:0 --mount $ReadOnlyState --mount $WritableBackup --entrypoint sh $OldImage -ec 'test -s /state/store.db && test -s /state/encryption.key && tar -C /state -cpf /backup/codex-lb-data.tar .'
$Archive = Join-Path $Backup 'codex-lb-data.tar'
$ArchiveHash = (Get-FileHash -Algorithm SHA256 $Archive).Hash
[IO.File]::WriteAllText((Join-Path $Backup 'archive.sha256'), $ArchiveHash)
```

Keep the archive and inspect file together inside the restricted directory.
The archive contains both the encrypted credentials and their decryption
key. Keep it local and outside Git and shared storage. If backup fails
while A is stopped, bring it back with
`Invoke-Docker start $Name` and defer the canary. If work outlives the drain
deadline, resolve it with the operator before continuing. A committed drain
takes a restart to clear.

## 3. Verify that the archive can be restored

```powershell
$Restore = "codex-lb-r6-restore-$Stamp"
Invoke-Docker volume create $Restore
if ((Get-FileHash -Algorithm SHA256 $Archive).Hash -ne $ArchiveHash) { throw 'Archive hash changed.' }
Invoke-Docker run --rm --pull never --network none --user 0:0 --mount "type=volume,source=$Restore,target=/restore" --mount "${WritableBackup},readonly" --entrypoint sh $OldImage -ec 'tar -C /restore -xpf /backup/codex-lb-data.tar && test -s /restore/encryption.key'
Invoke-Docker run --rm --pull never --network none --mount "type=volume,source=$Restore,target=/restore" --entrypoint python $OldImage -c "import sqlite3; db=sqlite3.connect('file:/restore/store.db?mode=ro', uri=True); assert db.execute('pragma quick_check').fetchall()==[('ok',)]; assert db.execute('select version_num from alembic_version').fetchall()==[('20260913_000000_add_oidc_provider_flow',)]; print('restored database validated')"
```

Keep this volume disconnected. It is the fallback if the live state must
be replaced. If verification fails, restart A and defer the canary.

## 4. Start B and observe a normal work period

The stopped original retains its exact launch parameters. Park it under
a new name, then start B by fixed image ID on the original volume.

```powershell
function Start-Instance([string]$Container, [string]$Image, [string]$StateVolume) {
    $options = @(
        '--detach', '--pull', 'never', '--name', $Container, '--network', 'bridge', '--restart', 'no',
        '-p', '0.0.0.0:2455:2455', '-p', '127.0.0.1:1455:1455',
        '-e', 'CODEX_LB_HTTP_RESPONSES_SESSION_BRIDGE_ENABLED=false',
        '--mount', "type=volume,source=$StateVolume,target=/var/lib/codex-lb"
    )
    Invoke-Docker run @options $Image
}
function Test-Ready {
    curl.exe --fail --silent --show-error --retry 20 --retry-connrefused --retry-delay 1 --max-time 2 http://127.0.0.1:2455/health/ready
    if ($LASTEXITCODE -ne 0) { throw 'Readiness failed. Follow the rollback section.' }
}

Invoke-Docker rename $Name $Parked
$CanaryStart = [DateTimeOffset]::UtcNow
Start-Instance $Name $NewImage $Volume
$running = Invoke-Docker inspect $Name | ConvertFrom-Json | Select-Object -First 1
if (-not $running.State.Running -or $running.Image -ne $NewImage) { throw 'Candidate did not start.' }
Test-Ready
```

Compare dashboard account status, routing settings and sticky sessions
with the baseline. Start one agent in the usual desktop client. Check a new
turn and a continuation of an already saved session. Resume the remaining
agents gradually. Capture the start time, request
count and upstream overload count for both the baseline and canary windows.

```powershell
$Since = $CanaryStart.ToString('o')
$Watch = 'server_is_overloaded|transient_backoff|resets_at|no_accounts|degraded|hard_affinity|continuity_owner|account_stream_cap|reclaimed stale account lease|budget exhausted'
$Rows = @(docker logs --timestamps --since $Since $Name 2>&1)
if ($LASTEXITCODE -ne 0) { throw 'Could not read the canary container logs.' }
if ($Rows.Count -eq 0) {
    # Docker Desktop can return an empty time-filtered slice while tail works.
    $Rows = @(docker logs --timestamps --tail 10000 $Name 2>&1)
    if ($LASTEXITCODE -ne 0) { throw 'Could not read the log fallback.' }
    $Rows = @($Rows | Where-Object {
        $time = ([string]$_ -split ' ', 2)[0]
        $time -match '^\d{4}-' -and [DateTimeOffset]::Parse($time) -ge $CanaryStart
    })
}
$Rows | Select-String $Watch
```

Use dashboard Request Logs for request totals and outcomes over a comparable
baseline window. Record counts per request and transport, along with upstream
overload counts. For each typed local failure, check the reported deadline
and confirm a later successful turn on the expected account. Readiness
measures infrastructure. With metrics disabled on this instance, lease
gauges are unavailable. Observe drain `in_flight`, active requests that stop
making progress, and stale-lease reclamation logs. A quiet window without
overload gives no observation of overload recovery.

End the canary and roll back on an ownership violation, missing state, cap
bypass, a lease leak, a new repeatable continuation failure, or repeatable
local degradation attributable to the change.

## 5. Roll back to A

Pause new requests. If B is responsive, drain it with the same helper and
check `in_flight`. For an unhealthy B, stop it with the same SIGTERM grace
and confirm it stopped. Preserve the candidate container and logs.

```powershell
$Failed = "$Name-canary-$Stamp"
Invoke-Docker stop --timeout 90 $Name
if (@(Invoke-Docker ps --quiet --filter "volume=$Volume").Count -ne 0) { throw 'Volume still has a live user.' }
Invoke-Docker rename $Name $Failed
Invoke-Docker rename $Parked $Name
Invoke-Docker start $Name
Test-Ready
if ((Invoke-Docker inspect $Name | ConvertFrom-Json | Select-Object -First 1).Image -ne $OldImage) {
    throw 'Unexpected rollback image.'
}
```

If B failed before its container was created, the name is free. Start
rollback at the step that restores the parked name. If the live volume is
damaged or missing data, stop the last container using it, park that
container under an unused name and use `Start-Instance $Name $OldImage
$Restore` on the previously verified backup volume. That restores the
cutover snapshot, so changes after backup are absent. Keep the original
volume and stopped containers available for investigation.
